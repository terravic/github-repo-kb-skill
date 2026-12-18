"""
Centralized Security, Input Validation, and Redaction Utilities.

Zero-dependency standard-library helpers shared across scanner, clusterer,
knowledge base generator, dashboard generator, query engine, and CLI.
"""

import base64
import csv
import errno
import hashlib
import io
import ipaddress
import json
import os
import re
import stat
import urllib.parse
from typing import Any, Dict, Iterable, List, Optional, Tuple, Union

MAX_CONFIG_BYTES = 1 * 1024 * 1024      # 1 MB
MAX_JSON_DATA_BYTES = 25 * 1024 * 1024  # 25 MB
MAX_REGEX_LENGTH = 256
MAX_STRING_FIELD_LENGTH = 4096
MAX_TOPIC_ITEMS = 100
MAX_REPOS_LIMIT = 1000
ALLOWED_GITHUB_HOSTS = frozenset({"github.com", "www.github.com"})

_ALLOWED_CONFIG_ROOT_KEYS = frozenset(
    {"target_url", "auth_token", "scan_options", "clustering_rules", "output"}
)
_ALLOWED_SCAN_OPTION_KEYS = frozenset(
    {"include_forks", "include_archived", "max_repos", "offline_fixture"}
)
_ALLOWED_OUTPUT_KEYS = frozenset(
    {"output_dir", "generate_dashboard", "generate_markdown", "generate_json"}
)
_ALLOWED_RULE_KEYS = frozenset(
    {"pattern", "cluster_id", "name", "description", "color"}
)

# ANSI CSI / OSC / single-char escape sequences
_ANSI_ESCAPE_RE = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])"
)
_CONTROL_CHARS_NO_NL_TRANS = str.maketrans({c: " " for c in (*range(0x20), 0x7F)})
_CONTROL_CHARS_KEEP_NL_TRANS = str.maketrans(
    {c: None for c in (*range(0x09), 0x0B, 0x0C, *range(0x0E, 0x20), 0x7F)}
)

# Known credential / secret token patterns for log redaction
_SECRET_PATTERNS = [
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{8,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{12,}\b"),
    re.compile(r"\bsk-ant-[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"\bsk-proj-[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"\bsk-(?:live-|test-|)?[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\bya29\.[0-9A-Za-z_-]{10,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[bpas]-[0-9A-Za-z-]{10,}\b"),
    re.compile(r"\b(?:SG|glpat|npm|hf)_[0-9A-Za-z._-]{10,}\b"),
    re.compile(r"(?i)(authorization\s*[:=]\s*)(?:bearer\s+|token\s+)?[^\s,;'\"]+",),
    re.compile(r"(?i)\b(bearer|token)\s+[A-Za-z0-9._~+/=-]{8,}"),
]

# Regex parser for AST-based ReDoS validation (Python 3.11+ re._parser, fallback sre_parse)
_RE_PARSER = getattr(re, "_parser", None)
if _RE_PARSER is None:  # pragma: no cover
    import sre_parse as _RE_PARSER  # type: ignore[no-redef]

_MAX_REGEX_FINITE_REPEAT = 100
_MAX_REGEX_UNBOUNDED_PER_BRANCH = 3
_MAX_REGEX_DEPTH = 10
_REGEX_REPEAT_OPS = frozenset(
    op
    for op in (
        _RE_PARSER.MAX_REPEAT,
        _RE_PARSER.MIN_REPEAT,
        getattr(_RE_PARSER, "POSSESSIVE_REPEAT", None),
    )
    if op is not None
)
_REGEX_FORBIDDEN_OPS = frozenset(
    {
        _RE_PARSER.GROUPREF,
        _RE_PARSER.GROUPREF_EXISTS,
        _RE_PARSER.ASSERT,
        _RE_PARSER.ASSERT_NOT,
    }
)
_HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")

_PLACEHOLDER_TOKEN_PATTERNS = [
    re.compile(r"^YOUR_.*TOKEN", re.IGNORECASE),
    re.compile(r"^<YOUR_.*>$", re.IGNORECASE),
    re.compile(r"^REPLACE_ME", re.IGNORECASE),
    re.compile(r"^ghp_x+$", re.IGNORECASE),
    re.compile(r"^ghp_your", re.IGNORECASE),
]

# Protected OS / credential directories that generated artifacts must never target
_PROTECTED_SYSTEM_DIRS = (
    "/etc",
    "/bin",
    "/sbin",
    "/boot",
    "/proc",
    "/sys",
    "/dev",
    "/root",
    "/usr/bin",
    "/usr/sbin",
    "/usr/lib",
    "/usr/etc",
    "/var/run",
)


def is_placeholder_token(token: Optional[str]) -> bool:
    """Return True if a token value is empty or an unedited documentation placeholder."""
    if not token or not isinstance(token, str):
        return True
    cleaned = token.strip()
    if not cleaned:
        return True
    return any(p.search(cleaned) for p in _PLACEHOLDER_TOKEN_PATTERNS)


def normalize_token(token: Optional[str]) -> Optional[str]:
    """Return stripped token string, or None when empty/placeholder/non-string."""
    if is_placeholder_token(token):
        return None
    return token.strip()  # type: ignore[union-attr]


def redact_secrets(text: Any, extra_secrets: Iterable[Optional[str]] = ()) -> str:
    """Scrub known secret patterns and explicit runtime credentials from log/error text."""
    result = str(text)
    for secret in extra_secrets:
        if isinstance(secret, str) and len(secret) >= 4 and not is_placeholder_token(secret):
            result = result.replace(secret, "[REDACTED]")
    for pattern in _SECRET_PATTERNS:
        if pattern.groups:
            result = pattern.sub(r"\1[REDACTED]", result)
        else:
            result = pattern.sub("[REDACTED]", result)
    return result


def strip_control_chars(text: Any, allow_newlines: bool = False) -> str:
    """Remove ANSI escape sequences and non-printable ASCII control characters."""
    if text is None:
        return ""
    cleaned = str(text)
    if "\x1b" in cleaned:
        cleaned = _ANSI_ESCAPE_RE.sub("", cleaned)
    return cleaned.translate(
        _CONTROL_CHARS_KEEP_NL_TRANS if allow_newlines else _CONTROL_CHARS_NO_NL_TRANS
    )


def csp_sha256_token(data: Union[str, bytes]) -> str:
    """Return a CSP script-src hash token (`'sha256-...'`) for a UTF-8 script body or raw bytes."""
    raw = data.encode("utf-8") if isinstance(data, str) else data
    digest = base64.b64encode(hashlib.sha256(raw).digest()).decode("ascii")
    return f"'sha256-{digest}'"


def validate_max_repos(
    value: Any,
    field_name: str = "max_repos",
    *,
    clamp_upper: bool = False,
) -> int:
    """Validate max_repos as a positive non-bool integer, optionally clamping at MAX_REPOS_LIMIT."""
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        if clamp_upper:
            raise ValueError(f"{field_name} must be a positive integer.")
        raise ValueError(f"{field_name} must be an integer between 1 and {MAX_REPOS_LIMIT}.")
    if clamp_upper:
        return min(value, MAX_REPOS_LIMIT)
    if value > MAX_REPOS_LIMIT:
        raise ValueError(f"{field_name} must be an integer between 1 and {MAX_REPOS_LIMIT}.")
    return value


def sanitize_http_url(url: Any, default: str = "#") -> str:
    """Validate that a URL uses http:// or https:// with a valid host and no embedded credentials."""
    if not isinstance(url, str):
        return default
    cleaned = url.strip()
    if not cleaned or any(ch in cleaned for ch in ("\r", "\n", "\x00", "\t")):
        return default
    try:
        parsed = urllib.parse.urlsplit(cleaned)
    except ValueError:
        return default
    if (
        parsed.scheme.lower() not in ("http", "https")
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        return default
    return cleaned


def sanitize_hex_color(color: Any, default: str = "#3B82F6") -> str:
    """Allow only strict 3- or 6-digit hexadecimal color codes."""
    if isinstance(color, str) and _HEX_COLOR_RE.match(color.strip()):
        return color.strip()
    return default


def _get_protected_system_dirs() -> List[str]:
    """Return platform-appropriate protected OS directories that artifacts must never target."""
    dirs = list(_PROTECTED_SYSTEM_DIRS)
    if os.name == "nt":
        for env_var in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
            val = os.environ.get(env_var)
            if val:
                dirs.append(val)
    return dirs


def is_within_dir(path_real: str, dir_real: str) -> bool:
    """Return True if resolved path_real resides inside dir_real."""
    try:
        norm_dir = os.path.normcase(os.path.normpath(dir_real))
        norm_path = os.path.normcase(os.path.normpath(path_real))
        return os.path.commonpath([norm_dir, norm_path]) == norm_dir
    except ValueError:
        return False


_is_within = is_within_dir


def _assert_not_protected_dir(real_candidate: str, raw_path: str) -> None:
    home_dir = os.path.expanduser("~")
    sensitive_dirs = _get_protected_system_dirs() + [
        os.path.join(home_dir, ".ssh"),
        os.path.join(home_dir, ".gnupg"),
        os.path.join(home_dir, ".config", "gh"),
    ]
    for protected in sensitive_dirs:
        if is_within_dir(real_candidate, os.path.realpath(protected)):
            raise ValueError(
                f"Refusing to write into protected system/credential directory: '{raw_path}'."
            )


def validate_path_safe(
    path: str,
    base_dir: Optional[str] = None,
    must_be_within_base: bool = False,
    for_write: bool = False,
) -> str:
    """
    Validate a filesystem path against NUL injection, traversal escapes,
    symlink targets, and protected OS directories.
    """
    if not isinstance(path, str) or not path.strip():
        raise ValueError("Path must be a non-empty string.")
    if "\x00" in path:
        raise ValueError("Path contains invalid NUL byte.")

    raw_path = path.strip()
    if base_dir is not None and not os.path.isabs(raw_path):
        candidate = os.path.join(base_dir, raw_path)
    else:
        candidate = raw_path

    real_candidate = os.path.realpath(candidate)

    if must_be_within_base:
        effective_base = os.path.realpath(base_dir or os.getcwd())
        if not is_within_dir(real_candidate, effective_base):
            raise ValueError(
                f"Path '{raw_path}' escapes allowed base directory '{effective_base}'."
            )

    if for_write:
        if os.path.islink(os.path.normpath(candidate)):
            raise ValueError(f"Refusing to write to symlink path: '{raw_path}'.")
        _assert_not_protected_dir(real_candidate, raw_path)

    return candidate


def assert_not_symlink_file(file_path: str) -> None:
    """Raise ValueError if a specific target file is a symbolic link."""
    if os.path.islink(os.path.normpath(file_path)):
        raise ValueError(f"Refusing to overwrite symlink file: '{file_path}'.")


def write_text_safe(file_path: str, content: str) -> None:
    """Write UTF-8 text (LF newlines) to file_path while atomically refusing symlink targets via O_NOFOLLOW."""
    assert_not_symlink_file(file_path)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(file_path, flags, 0o644)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError(f"Refusing to overwrite symlink file: '{file_path}'.") from exc
        raise
    try:
        handle = os.fdopen(fd, "w", encoding="utf-8", newline="\n")
    except Exception:
        os.close(fd)
        raise
    with handle:
        handle.write(content)


def _reject_unknown_keys(mapping: Dict[str, Any], allowed: frozenset, label: str) -> None:
    unknown = set(mapping.keys()) - allowed
    if unknown:
        raise ValueError(f"Undefined {label}: {sorted(unknown)}")


def _validate_scan_options(scan_opts: Any) -> None:
    if not isinstance(scan_opts, dict):
        raise ValueError("'scan_options' must be a JSON object.")
    _reject_unknown_keys(scan_opts, _ALLOWED_SCAN_OPTION_KEYS, "'scan_options' keys")
    for bkey in ("include_forks", "include_archived"):
        if bkey in scan_opts and not isinstance(scan_opts[bkey], bool):
            raise ValueError(f"'scan_options.{bkey}' must be a boolean.")
    if "max_repos" in scan_opts:
        validate_max_repos(scan_opts["max_repos"], field_name="'scan_options.max_repos'")
    if "offline_fixture" in scan_opts and not isinstance(scan_opts["offline_fixture"], str):
        raise ValueError("'scan_options.offline_fixture' must be a string.")


def _validate_output_options(out_opts: Any) -> None:
    if not isinstance(out_opts, dict):
        raise ValueError("'output' must be a JSON object.")
    _reject_unknown_keys(out_opts, _ALLOWED_OUTPUT_KEYS, "'output' keys")
    if "output_dir" in out_opts and (
        not isinstance(out_opts["output_dir"], str) or not out_opts["output_dir"].strip()
    ):
        raise ValueError("'output.output_dir' must be a non-empty string.")
    for bkey in ("generate_dashboard", "generate_markdown", "generate_json"):
        if bkey in out_opts and not isinstance(out_opts[bkey], bool):
            raise ValueError(f"'output.{bkey}' must be a boolean.")


def _validate_clustering_rules(rules: Any) -> List[Dict[str, Any]]:
    if not isinstance(rules, list):
        raise ValueError("'clustering_rules' must be a list of rule objects.")
    validated_rules: List[Dict[str, Any]] = []
    for idx, rule in enumerate(rules):
        if not isinstance(rule, dict):
            raise ValueError(f"Clustering rule at index {idx} must be an object.")
        _reject_unknown_keys(rule, _ALLOWED_RULE_KEYS, f"keys in clustering rule at index {idx}")
        for rkey in _ALLOWED_RULE_KEYS:
            if rkey in rule and not isinstance(rule[rkey], str):
                raise ValueError(f"'clustering_rules[{idx}].{rkey}' must be a string.")
        validated_rules.append(rule)
    return validated_rules


def validate_config_schema(data: Any) -> Dict[str, Any]:
    """Validate configuration JSON against strict allowed keys and expected value types."""
    if not isinstance(data, dict):
        raise ValueError("Configuration root must be a JSON object.")

    _reject_unknown_keys(data, _ALLOWED_CONFIG_ROOT_KEYS, "top-level configuration keys")

    cleaned: Dict[str, Any] = dict(data)
    if "target_url" in cleaned and not isinstance(cleaned["target_url"], str):
        raise ValueError("'target_url' must be a string.")
    if "auth_token" in cleaned and not isinstance(cleaned["auth_token"], str):
        raise ValueError("'auth_token' must be a string.")
    if "scan_options" in cleaned:
        _validate_scan_options(cleaned["scan_options"])
    if "output" in cleaned:
        _validate_output_options(cleaned["output"])
    if "clustering_rules" in cleaned:
        cleaned["clustering_rules"] = _validate_clustering_rules(cleaned["clustering_rules"])

    return cleaned


def load_json_limited(path: str, max_bytes: int = MAX_JSON_DATA_BYTES) -> Any:
    """Safely load a UTF-8 JSON file (supporting optional BOM) enforcing a strict byte-size limit."""
    try:
        f = open(path, "rb")
    except (FileNotFoundError, IsADirectoryError) as exc:
        raise FileNotFoundError(f"JSON file not found: {path}") from exc
    except PermissionError as exc:
        if os.path.isdir(path):
            raise FileNotFoundError(f"JSON file not found: {path}") from exc
        raise
    with f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise FileNotFoundError(f"JSON file not found: {path}")
        # Fast-fail via fstat before reading, then re-verify actual read bytes against TOCTOU growth.
        if st.st_size > max_bytes:
            raise ValueError(
                f"JSON file '{os.path.basename(path)}' exceeds maximum allowed size "
                f"({max_bytes} bytes)."
            )
        raw = f.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ValueError(
            f"JSON file '{os.path.basename(path)}' exceeds maximum allowed size "
            f"({max_bytes} bytes)."
        )
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    return json.loads(raw)


def _is_safe_regex_ast(
    nodes: Any,
    in_repeat: bool = False,
    depth: int = 0,
) -> bool:
    """Walk parsed regex AST and reject ReDoS-prone constructs."""
    if depth > _MAX_REGEX_DEPTH:
        return False

    prev_was_multi_repeat = False
    unbounded_in_seq = 0

    for op, av in nodes:
        if op in _REGEX_FORBIDDEN_OPS:
            return False

        if op in _REGEX_REPEAT_OPS:
            min_c, max_c, sub = av
            is_multi = (max_c == _RE_PARSER.MAXREPEAT) or (max_c > 1)
            is_variable = is_multi or (min_c != max_c)

            if in_repeat and is_variable:
                return False
            if max_c != _RE_PARSER.MAXREPEAT and max_c > _MAX_REGEX_FINITE_REPEAT:
                return False
            if is_multi and prev_was_multi_repeat:
                return False
            if max_c == _RE_PARSER.MAXREPEAT:
                unbounded_in_seq += 1
                if unbounded_in_seq > _MAX_REGEX_UNBOUNDED_PER_BRANCH:
                    return False

            if not _is_safe_regex_ast(sub, in_repeat=in_repeat or is_multi, depth=depth + 1):
                return False
            prev_was_multi_repeat = is_multi
            continue

        prev_was_multi_repeat = False

        if op == _RE_PARSER.SUBPATTERN:
            if not _is_safe_regex_ast(av[-1], in_repeat=in_repeat, depth=depth + 1):
                return False
        elif op == _RE_PARSER.BRANCH:
            if in_repeat:
                return False
            _, branches = av
            if any(
                not _is_safe_regex_ast(branch, in_repeat=in_repeat, depth=depth + 1)
                for branch in branches
            ):
                return False

    return True


def validate_safe_regex(pattern: Any, max_len: int = MAX_REGEX_LENGTH) -> Optional[re.Pattern]:
    """
    Validate and pre-compile a user-supplied regex pattern.
    Rejects overly long patterns, nested quantifiers, repeated alternations,
    backreferences, lookarounds, chained repeats, and invalid syntax.
    """
    if not isinstance(pattern, str):
        return None
    if not pattern or len(pattern) > max_len:
        return None
    try:
        parsed = _RE_PARSER.parse(pattern)
    except re.error:
        return None
    if not _is_safe_regex_ast(parsed):
        return None
    try:
        return re.compile(pattern, re.IGNORECASE)
    except re.error:
        return None


def deterministic_id(key: str, modulo: int = 10_000_000) -> int:
    """Compute a deterministic, cross-process stable integer ID using SHA-256."""
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    return int(digest[:12], 16) % modulo


def is_public_ip(ip_str: str) -> bool:
    """Return True only if ip_str parses to a globally routable public IP address."""
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    return bool(
        addr.is_global
        and not addr.is_private
        and not addr.is_loopback
        and not addr.is_link_local
        and not addr.is_multicast
        and not addr.is_reserved
        and not addr.is_unspecified
    )


def _repo_belongs_to_user(repo: Dict[str, Any], user_lower: str) -> bool:
    """Return True if a normalized repository record belongs to user_lower."""
    full_name = str(repo.get("full_name") or "").lower()
    if full_name.startswith(user_lower + "/"):
        return True
    html_url = str(repo.get("html_url") or "").strip()
    if not html_url:
        return False
    try:
        parsed = urllib.parse.urlsplit(html_url)
    except ValueError:
        return False
    if parsed.scheme.lower() not in ("http", "https"):
        return False
    if (parsed.hostname or "").lower() not in ALLOWED_GITHUB_HOSTS:
        return False
    path_parts = [seg for seg in parsed.path.split("/") if seg]
    return len(path_parts) >= 2 and path_parts[0].lower() == user_lower


def _neutralize_csv_cell(value: Any) -> str:
    """Prefix spreadsheet formula triggers so exported CSV cells cannot execute formulas."""
    text = "" if value is None else str(value)
    if not text:
        return ""
    stripped = text.lstrip(" ")
    if text[0] in ("=", "+", "-", "@", "\t", "\r") or (
        stripped and stripped[0] in ("=", "+", "-", "@")
    ):
        return "'" + text
    return text


_CSV_EXPORT_FIELDS = (
    "id",
    "name",
    "full_name",
    "html_url",
    "primary_language",
    "cluster_id",
    "cluster_name",
    "stars",
    "forks",
    "open_issues",
    "license",
    "topics",
    "description",
)


def _normalize_user_id(user_id: Any) -> str:
    if not isinstance(user_id, str):
        raise ValueError("user_id must be a non-empty GitHub handle.")
    clean_uid = strip_control_chars(user_id).strip()
    if not clean_uid:
        raise ValueError("user_id must be a non-empty GitHub handle.")
    return clean_uid


def _load_user_kb(safe_dir: str) -> Optional[Tuple[Dict[str, Any], List[Any]]]:
    kb_path = os.path.join(safe_dir, "knowledge_base.json")
    try:
        kb_data = load_json_limited(kb_path, max_bytes=MAX_JSON_DATA_BYTES)
    except FileNotFoundError:
        return None
    if not isinstance(kb_data, dict):
        raise ValueError("Knowledge base JSON root must be an object.")
    meta = kb_data.get("metadata", {}) if isinstance(kb_data.get("metadata"), dict) else {}
    repos = kb_data.get("repositories", []) if isinstance(kb_data.get("repositories"), list) else []
    return meta, repos


def _serialize_repos_csv(repos: List[Dict[str, Any]]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=_CSV_EXPORT_FIELDS)
    writer.writeheader()
    for repo in repos:
        row = {}
        for field in _CSV_EXPORT_FIELDS:
            val = repo.get(field, "")
            if isinstance(val, list):
                val = ";".join(str(x) for x in val)
            row[field] = _neutralize_csv_cell(val)
        writer.writerow(row)
    return buf.getvalue()


def _safe_unlink(file_path: str) -> bool:
    if not os.path.lexists(file_path):
        return False
    assert_not_symlink_file(file_path)
    os.remove(file_path)
    return True


def export_user_data(
    user_id: str,
    output_dir: str = "output",
    fmt: str = "json",
) -> Dict[str, Any]:
    """
    Export all stored repository records associated with a GitHub account handle
    in machine-readable JSON or CSV format (GDPR Art. 20 data portability).
    """
    clean_uid = _normalize_user_id(user_id)

    if not isinstance(fmt, str):
        raise ValueError("Export format must be 'json' or 'csv'.")
    fmt_lower = fmt.strip().lower()
    if fmt_lower not in ("json", "csv"):
        raise ValueError("Export format must be 'json' or 'csv'.")

    safe_dir = validate_path_safe(output_dir, for_write=False)
    loaded = _load_user_kb(safe_dir)
    if loaded is None:
        empty_payload = {
            "user_id": clean_uid,
            "metadata": {},
            "record_count": 0,
            "records": [],
        }
        return {
            "user_id": clean_uid,
            "matched_owner": False,
            "record_count": 0,
            "metadata": {},
            "records": [],
            "format": fmt_lower,
            "serialized": json.dumps(empty_payload, indent=2) if fmt_lower == "json" else "",
        }

    meta, repos = loaded
    uid_lower = clean_uid.lower()
    matched_owner = str(meta.get("owner") or "").strip().lower() == uid_lower

    if matched_owner:
        matched_repos = [r for r in repos if isinstance(r, dict)]
    else:
        matched_repos = [
            r for r in repos if isinstance(r, dict) and _repo_belongs_to_user(r, uid_lower)
        ]

    if fmt_lower == "json":
        payload = {
            "user_id": clean_uid,
            "metadata": meta if matched_owner else {},
            "record_count": len(matched_repos),
            "records": matched_repos,
        }
        serialized = json.dumps(payload, indent=2)
    else:
        serialized = _serialize_repos_csv(matched_repos)

    return {
        "user_id": clean_uid,
        "matched_owner": matched_owner,
        "record_count": len(matched_repos),
        "metadata": meta if matched_owner else {},
        "records": matched_repos,
        "format": fmt_lower,
        "serialized": serialized,
    }


def _purge_result(
    user_id: str,
    *,
    purged: bool = False,
    deleted_repositories: int = 0,
    removed_files: Optional[List[str]] = None,
    regenerated_files: Optional[List[str]] = None,
) -> Dict[str, Any]:
    return {
        "user_id": user_id,
        "purged": purged,
        "deleted_repositories": deleted_repositories,
        "removed_files": removed_files or [],
        "regenerated_files": regenerated_files or [],
    }


def _regenerate_after_partial_purge(
    safe_dir: str,
    meta: Dict[str, Any],
    remaining_repos: List[Dict[str, Any]],
) -> Tuple[List[str], List[str]]:
    # Deferred imports prevent circular dependencies with modules that import security_utils.
    from scripts.clusterer import RepositoryClusterer
    from scripts.dashboard_generator import DashboardGenerator
    from scripts.graph_builder import KnowledgeGraphBuilder
    from scripts.kb_generator import KnowledgeBaseGenerator

    clusters_data = RepositoryClusterer().cluster_repositories(remaining_repos)
    graph_data = KnowledgeGraphBuilder().build_graph(
        repositories=clusters_data.get("repositories", []),
        clusters=clusters_data.get("clusters", []),
    )
    kb_files = KnowledgeBaseGenerator(output_dir=safe_dir).generate_all(
        metadata=dict(meta),
        clusters_data=clusters_data,
        graph_data=graph_data,
    )
    dash_path = DashboardGenerator(output_dir=safe_dir).generate(
        metadata=dict(meta),
        clusters_data=clusters_data,
        graph_data=graph_data,
    )
    export_path = os.path.join(safe_dir, "knowledge_base_export.json")
    removed_files = [export_path] if _safe_unlink(export_path) else []
    regenerated_files = [
        kb_files["knowledge_base_json"],
        kb_files["knowledge_graph_json"],
        kb_files["knowledge_base_md"],
        dash_path,
    ]
    return removed_files, regenerated_files


def delete_user_data(user_id: str, output_dir: str = "output") -> Dict[str, Any]:
    """
    Permanently purge all stored metadata and generated artifacts associated with a
    GitHub user/owner handle across output files without soft-delete remnants (GDPR Art. 17).
    """
    clean_uid = _normalize_user_id(user_id)

    safe_dir = validate_path_safe(output_dir, for_write=True)
    artifact_names = (
        "knowledge_base.json",
        "knowledge_graph.json",
        "KNOWLEDGE_BASE.md",
        "dashboard.html",
        "knowledge_base_export.json",
    )
    loaded = _load_user_kb(safe_dir)
    if loaded is None:
        return _purge_result(clean_uid)

    meta, repos = loaded
    uid_lower = clean_uid.lower()
    owner_matches = str(meta.get("owner") or "").strip().lower() == uid_lower

    dict_repos = [r for r in repos if isinstance(r, dict)]
    remaining_repos = [r for r in dict_repos if not _repo_belongs_to_user(r, uid_lower)]
    deleted_count = len(dict_repos) - len(remaining_repos)

    if not owner_matches and deleted_count == 0:
        return _purge_result(clean_uid)

    if owner_matches or not remaining_repos:
        removed_files = [
            fpath
            for fname in artifact_names
            if _safe_unlink(fpath := os.path.join(safe_dir, fname))
        ]
        return _purge_result(
            clean_uid,
            purged=True,
            deleted_repositories=len(dict_repos) if owner_matches else deleted_count,
            removed_files=removed_files,
        )

    removed_files, regenerated_files = _regenerate_after_partial_purge(
        safe_dir, meta, remaining_repos
    )
    return _purge_result(
        clean_uid,
        purged=True,
        deleted_repositories=deleted_count,
        removed_files=removed_files,
        regenerated_files=regenerated_files,
    )


# CamelCase alias retained per FR-7.1 compatibility contract.
deleteUserData = delete_user_data
