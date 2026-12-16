#!/usr/bin/env python3
"""
Offline Pre-Deployment Security, Supply-Chain, and CSP Verification Gate.

Checks:
  1. Pinned SHA-256 integrity of vendored client-side dependencies (d3@7.9.0).
  2. Secret pattern scan across repository text files.
  3. Generated dashboard CSP hash integrity, Referrer-Policy, zero inline event handlers,
     and zero unauthorized third-party script/CDN hosts.
  4. Presence of required security, license, and governance files.

Exit status: 0 if all checks pass, 1 if any check fails.
"""

import base64
import hashlib
import os
import re
import sys
from typing import Dict, List, Set, Tuple

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_VENDOR_D3_RELPATH = os.path.join("scripts", "vendor", "d3.v7.min.js")

EXPECTED_VENDOR_HASHES = {
    _VENDOR_D3_RELPATH: (
        "f2094bbf6141b359722c4fe454eb6c4b0f0e42cc10cc7af921fc158fceb86539"
    ),
    os.path.join("scripts", "vendor", "D3_LICENSE"): (
        "3e6849627f74ff73c257a3ae1efb574015d94fc1035c05ec3c15805165efcbc4"
    ),
}

REQUIRED_FILES = [
    "SECURITY_AUDIT.md",
    "THIRD_PARTY_LICENSES.md",
    ".env.example",
    "DESIGN.md",
    "prd.md",
    os.path.join("scripts", "security_utils.py"),
    os.path.join("docs", "legal", "PRIVACY_POLICY.md"),
    os.path.join("docs", "legal", "TERMS_OF_USE.md"),
    os.path.join("docs", "legal", "REFUND_POLICY.md"),
    os.path.join("docs", "legal", "COOKIE_AND_STORAGE_POLICY.md"),
    os.path.join("docs", "legal", "ROPA_AND_GOVERNANCE.md"),
    os.path.join("docs", "legal", "ACCESSIBILITY_STATEMENT.md"),
]

# High-confidence credential patterns (skipping vendor minified bundle and binary files)
SECRET_REGEXES: List[Tuple[str, re.Pattern]] = [
    ("GitHub Classic PAT", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{12,}\b")),
    ("GitHub Fine-Grained PAT", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("Provider API Key (sk-ant)", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{16,}\b")),
    ("Provider API Key (sk-proj)", re.compile(r"\bsk-proj-[A-Za-z0-9_-]{16,}\b")),
    ("Provider API Key (sk-)", re.compile(r"\bsk-(?:live-|test-)?[A-Za-z0-9]{20,}\b")),
    ("Cloud Access Key (AKIA)", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Cloud API Key (AIza)", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("OAuth Access Token (ya29)", re.compile(r"\bya29\.[0-9A-Za-z_-]{16,}\b")),
    ("Workspace Token (xox)", re.compile(r"\bxox[bpas]-[0-9A-Za-z-]{10,}\b")),
    (
        "Private Key Header",
        re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?PRIVATE KEY-----"),
    ),
]

# Combine into a single named-group alternation regex so each file is scanned in one pass.
_SECRET_GROUP_LABELS: Dict[str, str] = {
    f"p{idx}": label for idx, (label, _) in enumerate(SECRET_REGEXES)
}
_COMBINED_SECRET_RE = re.compile(
    "|".join(f"(?P<p{idx}>{pat.pattern})" for idx, (_, pat) in enumerate(SECRET_REGEXES))
)

SKIP_DIRS = {".git", "__pycache__", ".venv", "venv", "node_modules", ".pytest_cache"}
SKIP_SECRET_SCAN_RELPATHS = {
    _VENDOR_D3_RELPATH,
}
BINARY_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".pdf", ".woff", ".woff2", ".zip"}

INLINE_HANDLER_RE = re.compile(
    r"\son(?:click|dblclick|keydown|keyup|keypress|input|change|submit|focus|blur|mouseover|mousemove|mouseout|load|error)\s*=",
    re.IGNORECASE,
)


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def check_required_files() -> List[str]:
    errors: List[str] = []
    for rel in REQUIRED_FILES:
        if not os.path.isfile(os.path.join(REPO_ROOT, rel)):
            errors.append(f"[MISSING] Required compliance/security file missing: {rel}")
    return errors


def check_vendor_integrity() -> List[str]:
    errors: List[str] = []
    for rel, expected in EXPECTED_VENDOR_HASHES.items():
        full = os.path.join(REPO_ROOT, rel)
        if not os.path.isfile(full):
            errors.append(f"[VENDOR] Missing vendored file: {rel}")
            continue
        actual = sha256_file(full)
        if actual != expected:
            errors.append(
                f"[VENDOR] SHA-256 mismatch for {rel}: expected {expected}, got {actual}"
            )
    return errors


def _scan_file_for_secrets(full_path: str, rel_path: str) -> List[str]:
    try:
        with open(full_path, "r", encoding="utf-8", errors="ignore") as f:
            content = f.read()
    except OSError:
        return []
    found: List[str] = []
    for match in _COMBINED_SECRET_RE.finditer(content):
        label = _SECRET_GROUP_LABELS[match.lastgroup or "p0"]
        line_no = content.count("\n", 0, match.start()) + 1
        found.append(f"[SECRET] Potential {label} detected in {rel_path}:{line_no}")
    return found


def check_secrets() -> List[str]:
    errors: List[str] = []
    for root, dirs, files in os.walk(REPO_ROOT):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for fname in files:
            _, ext = os.path.splitext(fname)
            if ext.lower() in BINARY_EXTS:
                continue
            full = os.path.join(root, fname)
            rel = os.path.relpath(full, REPO_ROOT)
            if rel in SKIP_SECRET_SCAN_RELPATHS:
                continue
            errors.extend(_scan_file_for_secrets(full, rel))
    return errors


ALLOWED_RUNTIME_HOSTS = {"api.github.com", "github.com", "www.github.com"}


def _audit_dashboard_scripts(
    html_text: str, allowed_hashes: Set[str], rel_path: str
) -> Tuple[List[str], str, str]:
    errors: List[str] = []
    expected_d3_hex = EXPECTED_VENDOR_HASHES[_VENDOR_D3_RELPATH]
    found_vendored_d3 = False
    exec_script_count = 0
    non_vendor_parts: List[str] = []
    html_only_parts: List[str] = []
    last_end = 0

    for m in re.finditer(r"<script\b([^>]*)>(.*?)</script>", html_text, re.DOTALL | re.IGNORECASE):
        attrs, body = m.group(1), m.group(2)
        outside_chunk = html_text[last_end : m.start()]
        non_vendor_parts.append(outside_chunk)
        html_only_parts.append(outside_chunk)
        last_end = m.end()

        if re.search(r'type\s*=\s*["\']application/json["\']', attrs, re.IGNORECASE):
            continue

        exec_script_count += 1
        sha = hashlib.sha256(body.encode("utf-8"))
        b64_digest = base64.b64encode(sha.digest()).decode("ascii")
        token = f"'sha256-{b64_digest}'"
        if token not in allowed_hashes:
            errors.append(
                f"[DASHBOARD] Executable <script> block #{exec_script_count} hash {token} "
                f"not listed in CSP script-src in {rel_path}"
            )
        if sha.hexdigest() == expected_d3_hex:
            found_vendored_d3 = True
        else:
            non_vendor_parts.append(body)

    tail_chunk = html_text[last_end:]
    non_vendor_parts.append(tail_chunk)
    html_only_parts.append(tail_chunk)

    if exec_script_count < 3:
        errors.append(
            f"[DASHBOARD] Expected at least 3 executable script blocks (theme-init + D3 + app) "
            f"in {rel_path}, found {exec_script_count}"
        )
    if not found_vendored_d3:
        errors.append(
            f"[DASHBOARD] Verified vendored D3 v7.9.0 script block not found in {rel_path}"
        )

    return errors, "\n".join(non_vendor_parts), "".join(html_only_parts)


def check_dashboard_html(rel_path: str) -> List[str]:
    errors: List[str] = []
    full = os.path.join(REPO_ROOT, rel_path)
    if not os.path.isfile(full):
        return [f"[DASHBOARD] Missing dashboard artifact: {rel_path}"]

    with open(full, "r", encoding="utf-8") as f:
        html_text = f.read()

    if re.search(r"<script[^>]+src\s*=", html_text, re.IGNORECASE):
        errors.append(f"[DASHBOARD] External <script src=...> tag found in {rel_path}")
    if re.search(r"<link[^>]+href\s*=\s*[\"']https?://", html_text, re.IGNORECASE):
        errors.append(f"[DASHBOARD] External <link href=http...> found in {rel_path}")

    if not re.search(
        r'<meta\s+name="referrer"\s+content="no-referrer"\s*/?>', html_text, re.IGNORECASE
    ):
        errors.append(f"[DASHBOARD] Missing Referrer-Policy no-referrer meta tag in {rel_path}")
    for landmark in ("header", "nav", "main", "footer"):
        if not re.search(rf"<{landmark}\b", html_text, re.IGNORECASE):
            errors.append(f"[DASHBOARD] Missing semantic <{landmark}> landmark in {rel_path}")

    csp_match = re.search(
        r'<meta\s+http-equiv="Content-Security-Policy"\s+content="([^"]+)"\s*/?>',
        html_text,
        re.IGNORECASE,
    )
    if not csp_match:
        errors.append(f"[DASHBOARD] Missing Content-Security-Policy meta tag in {rel_path}")
        return errors

    csp_val = csp_match.group(1)
    script_src_match = re.search(r"script-src\s+([^;]+)", csp_val)
    if not script_src_match:
        errors.append(f"[DASHBOARD] Missing script-src directive in CSP in {rel_path}")
        return errors

    script_src = script_src_match.group(1)
    if "'unsafe-inline'" in script_src or "'unsafe-eval'" in script_src:
        errors.append(
            f"[DASHBOARD] Unsafe directive in CSP script-src in {rel_path}: {script_src}"
        )

    allowed_hashes = set(re.findall(r"'sha256-[A-Za-z0-9+/=]+'", script_src))
    script_errors, non_vendor_text, html_only_text = _audit_dashboard_scripts(
        html_text, allowed_hashes, rel_path
    )
    errors.extend(script_errors)

    # Verify all external URLs outside vendored D3/data block belong strictly to runtime host allowlist
    for url_match in re.finditer(r"https?://([A-Za-z0-9._-]+)", non_vendor_text, re.IGNORECASE):
        host = url_match.group(1).lower()
        if host not in ALLOWED_RUNTIME_HOSTS:
            errors.append(
                f"[DASHBOARD] Unauthorized third-party host '{host}' referenced in {rel_path}"
            )

    # Verify zero inline HTML event handlers outside <script> blocks
    handler_match = INLINE_HANDLER_RE.search(html_only_text)
    if handler_match:
        errors.append(
            f"[DASHBOARD] Inline HTML event handler '{handler_match.group(0).strip()}' found in {rel_path}"
        )
    return errors


def main() -> int:
    errors: List[str] = []
    errors.extend(check_required_files())
    errors.extend(check_vendor_integrity())
    errors.extend(check_secrets())
    errors.extend(check_dashboard_html(os.path.join("output", "dashboard.html")))
    errors.extend(check_dashboard_html(os.path.join("examples", "sample_output", "dashboard.html")))

    if errors:
        print("SECURITY CHECK FAILED:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print("SECURITY CHECK PASSED: vendored SHA-256, secret scan, CSP hashes, Referrer-Policy, and offline checks all succeeded.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
