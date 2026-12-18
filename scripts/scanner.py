"""
GitHub Repository Scanner and Ingestion Module.

Fetches and normalizes repository metadata from any public GitHub account (organization or user),
individual repository, or offline synthetic fixtures.
"""

import itertools
import json
import os
import re
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, NoReturn, Optional, Tuple

from scripts.security_utils import (
    ALLOWED_GITHUB_HOSTS,
    MAX_JSON_DATA_BYTES,
    MAX_STRING_FIELD_LENGTH,
    MAX_TOPIC_ITEMS,
    deterministic_id,
    is_public_ip,
    load_json_limited,
    normalize_token,
    redact_secrets,
    sanitize_http_url,
    validate_max_repos,
    validate_path_safe,
)

ALLOWED_API_HOST = "api.github.com"
_OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9_-]{0,38})$")
_REPO_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_COMMON_TECH_KEYWORDS = (
    "postgresql", "kubernetes", "tensorflow", "clickhouse", "terraform",
    "postgres", "tailwind", "graphql", "pytorch", "fastapi", "angular",
    "next.js", "express", "django", "spring", "docker", "react", "flask",
    "kafka", "flink", "redis", "grpc", "vue",
)
_TECH_KEYWORDS_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(kw) for kw in _COMMON_TECH_KEYWORDS) + r")\b"
)
MAX_API_RESPONSE_BYTES = 10 * 1024 * 1024  # 10 MB per API page
MAX_ERROR_BODY_BYTES = 4096
MAX_PAGES = 50
_PER_PAGE = 100


def _assert_safe_api_url(url: str, check_dns: bool = False) -> None:
    """Ensure outbound API requests target HTTPS api.github.com and non-private IPs."""
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme.lower() != "https":
        raise ValueError(f"Blocked non-HTTPS API URL scheme: '{parsed.scheme}'")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Blocked API URL containing embedded userinfo credentials.")
    host = (parsed.hostname or "").lower()
    if host != ALLOWED_API_HOST:
        raise ValueError(f"Blocked outbound request to disallowed host: '{host}'")
    if parsed.port not in (None, 443):
        raise ValueError(f"Blocked outbound request to non-standard port: '{parsed.port}'")
    if check_dns:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        if not infos:
            raise ValueError(f"Unable to resolve host '{host}'")
        for info in infos:
            ip_str = info[4][0]
            if not is_public_ip(ip_str):
                raise ValueError(f"Blocked SSRF resolution to non-public IP: {ip_str}")


class _SafeGitHubRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Restrict HTTP redirects strictly to HTTPS api.github.com (max 3 hops)."""

    max_redirections = 3
    max_repeats = 2

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        _assert_safe_api_url(resolved, check_dns=True)
        orig_host = (urllib.parse.urlsplit(req.full_url).hostname or "").lower()
        new_host = (urllib.parse.urlsplit(resolved).hostname or "").lower()
        redirected = super().redirect_request(req, fp, code, msg, headers, resolved)
        if redirected is not None and orig_host != new_host:
            for hdr_dict in (redirected.headers, redirected.unredirected_hdrs):
                for key in list(hdr_dict.keys()):
                    if key.lower() == "authorization":
                        del hdr_dict[key]
        return redirected


class GitHubScanner:
    """Scanner for extracting repository data from any GitHub organization, user, or fixture."""

    def __init__(self, token: Optional[str] = None, user_agent: str = "github-repo-kb-scanner/1.0"):
        self.token = normalize_token(token) or normalize_token(os.environ.get("GITHUB_TOKEN"))
        self.user_agent = user_agent
        self._ssl_ctx: Optional[ssl.SSLContext] = None
        self._opener: Optional[urllib.request.OpenerDirector] = None

    @staticmethod
    def _extract_github_path(cleaned: str, original_url: str) -> str:
        if "://" in cleaned:
            parsed = urllib.parse.urlsplit(cleaned)
            if parsed.scheme.lower() not in ("http", "https"):
                raise ValueError(
                    f"Unsupported URL scheme '{parsed.scheme}': only http/https github.com URLs are allowed."
                )
            if parsed.username is not None or parsed.password is not None:
                raise ValueError("GitHub target URL must not contain embedded credentials.")
            if parsed.port not in (None, 80, 443):
                raise ValueError(f"Unsupported port '{parsed.port}' in GitHub URL.")
            host = (parsed.hostname or "").lower()
            if host not in ALLOWED_GITHUB_HOSTS:
                raise ValueError(f"Unsupported host '{host}': only github.com targets are allowed.")
            if parsed.query or parsed.fragment:
                raise ValueError("GitHub target URL must not contain query parameters or fragments.")
            return parsed.path

        if any(ch in cleaned for ch in (":", "@", "?", "#")):
            raise ValueError(f"Invalid GitHub URL or identifier: '{original_url}'")
        raw_parts = [p for p in cleaned.split("/") if p]
        if not raw_parts:
            raise ValueError(f"Invalid GitHub URL or identifier: '{original_url}'")
        if raw_parts[0].lower() in ALLOWED_GITHUB_HOSTS:
            return "/".join(raw_parts[1:])
        if "." in raw_parts[0]:
            raise ValueError(f"Unsupported host '{raw_parts[0]}': only github.com targets are allowed.")
        return cleaned

    @classmethod
    def parse_github_url(cls, url: str) -> Tuple[str, str, Optional[str]]:
        """
        Parse GitHub URL or handle to determine target type (org/user vs single repo).
        Returns tuple: (target_type, owner, repo_name)
        target_type is either 'owner' (for user or org) or 'repo'.
        """
        if not isinstance(url, str):
            raise ValueError("GitHub URL or identifier must be a string.")
        cleaned = url.strip()
        if not cleaned or any(ch in cleaned for ch in ("\r", "\n", "\x00", "\t", " ")):
            raise ValueError(f"Invalid GitHub URL or identifier: '{url}'")

        path = cls._extract_github_path(cleaned, url)
        raw_segments = [p for p in path.strip("/").split("/") if p]
        if any(seg in (".", "..") or "%" in seg or "\\" in seg for seg in raw_segments):
            raise ValueError(f"Path traversal or encoded segment rejected in GitHub target: '{url}'")

        if raw_segments and raw_segments[0].lower() in ("orgs", "users"):
            raw_segments = raw_segments[1:]
        if len(raw_segments) >= 2 and raw_segments[-1].lower() == "repositories":
            raw_segments = raw_segments[:-1]

        if not raw_segments:
            raise ValueError(f"Invalid GitHub URL or identifier: '{url}'")

        owner = raw_segments[0]
        if not _OWNER_RE.match(owner):
            raise ValueError(f"Invalid GitHub owner handle: '{owner}'")

        if len(raw_segments) == 1:
            return ("owner", owner, None)

        raw_repo_name = raw_segments[1]
        repo_name = raw_repo_name[:-4] if raw_repo_name.lower().endswith(".git") else raw_repo_name
        if not repo_name or repo_name in (".", "..") or not _REPO_RE.match(repo_name):
            raise ValueError(f"Invalid GitHub repository name: '{raw_repo_name}'")

        return ("repo", owner, repo_name)

    def _build_opener(self) -> urllib.request.OpenerDirector:
        """Build a direct HTTPS-only opener (no ambient proxy) with TLS >= 1.2 and restricted redirects."""
        if self._ssl_ctx is None:
            ssl_ctx = ssl.create_default_context()
            ssl_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            self._ssl_ctx = ssl_ctx
        proxy_handler = urllib.request.ProxyHandler({})
        https_handler = urllib.request.HTTPSHandler(context=self._ssl_ctx)
        return urllib.request.build_opener(proxy_handler, https_handler, _SafeGitHubRedirectHandler())

    def _make_api_request(self, url: str) -> Tuple[int, Any, Dict[str, str]]:
        """Perform a hardened HTTPS GET request against the GitHub REST API."""
        try:
            _assert_safe_api_url(url, check_dns=True)
        except Exception as e:
            return (0, {"error": redact_secrets(e, [self.token])}, {})

        headers = {
            "User-Agent": self.user_agent,
            "Accept": "application/vnd.github.v3+json",
        }
        if self.token:
            headers["Authorization"] = f"token {self.token}"

        req = urllib.request.Request(url, headers=headers)
        if self._opener is None:
            self._opener = self._build_opener()
        try:
            with self._opener.open(req, timeout=30) as response:
                status = response.status
                headers_dict = dict(response.headers)
                raw_bytes = response.read(MAX_API_RESPONSE_BYTES + 1)
                if len(raw_bytes) > MAX_API_RESPONSE_BYTES:
                    return (
                        0,
                        {"error": f"GitHub API response exceeded {MAX_API_RESPONSE_BYTES} byte limit."},
                        headers_dict,
                    )
                return (status, json.loads(raw_bytes), headers_dict)
        except urllib.error.HTTPError as e:
            error_body = ""
            headers_dict = dict(e.headers) if e.headers else {}
            try:
                error_body = e.read(MAX_ERROR_BODY_BYTES).decode("utf-8", errors="replace")
            except Exception:
                pass
            finally:
                try:
                    e.close()
                except Exception:
                    pass
            return (
                e.code,
                {
                    "error": redact_secrets(e, [self.token]),
                    "body": redact_secrets(error_body, [self.token]),
                },
                headers_dict,
            )
        except Exception as e:
            return (0, {"error": redact_secrets(e, [self.token])}, {})

    def _raise_api_error(self, status: int, data: Any, context: str) -> NoReturn:
        if status == 403 or "rate limit" in str(data).lower():
            raise PermissionError(
                f"GitHub API rate limit exceeded ({status}). "
                "Provide a GITHUB_TOKEN environment variable or use an offline fixture."
            )
        raw_err = data.get("error", "Unknown error") if isinstance(data, dict) else "Unknown error"
        err_msg = redact_secrets(raw_err, [self.token])
        raise RuntimeError(f"{context} (HTTP {status}): {err_msg}")

    def _fetch_single_repo(self, owner: str, repo_name: str, owner_q: str, repo_q: str) -> List[Dict[str, Any]]:
        api_url = f"https://api.github.com/repos/{owner_q}/{repo_q}"
        status, data, _ = self._make_api_request(api_url)
        if status == 200 and isinstance(data, dict):
            return [self._normalize_repo(data)]
        self._raise_api_error(status, data, f"Failed to fetch repository {owner}/{repo_name}")

    @staticmethod
    def _owner_repos_url(endpoint: str, owner_q: str, page: int) -> str:
        return f"https://api.github.com/{endpoint}/{owner_q}/repos?per_page={_PER_PAGE}&page={page}&sort=updated"

    def _fetch_owner_repos(
        self,
        owner: str,
        owner_q: str,
        include_forks: bool,
        include_archived: bool,
        bounded_max_repos: int,
    ) -> Tuple[List[Dict[str, Any]], str]:
        repos: List[Dict[str, Any]] = []
        page = 1
        is_org = True
        while len(repos) < bounded_max_repos and page <= MAX_PAGES:
            endpoint = "orgs" if is_org else "users"
            status, data, _ = self._make_api_request(self._owner_repos_url(endpoint, owner_q, page))

            if status == 404 and page == 1 and is_org:
                is_org = False
                status, data, _ = self._make_api_request(self._owner_repos_url("users", owner_q, page))

            if status != 200:
                if page == 1 and status == 404:
                    raise ValueError(f"GitHub public account '{owner}' not found as an organization or user.")
                self._raise_api_error(status, data, f"GitHub API request failed for '{owner}' on page {page}")

            if not isinstance(data, list):
                raise RuntimeError(
                    f"Unexpected GitHub API payload for '{owner}' on page {page}: expected repository list."
                )
            if not data:
                break

            for raw_repo in data:
                if (
                    not isinstance(raw_repo, dict)
                    or (not include_forks and raw_repo.get("fork", False))
                    or (not include_archived and raw_repo.get("archived", False))
                ):
                    continue
                repos.append(self._normalize_repo(raw_repo))
                if len(repos) >= bounded_max_repos:
                    break

            if len(data) < _PER_PAGE:
                break
            page += 1

        return repos, ("organization" if is_org else "user")

    def scan_online(
        self,
        url: str,
        include_forks: bool = False,
        include_archived: bool = True,
        max_repos: int = 100,
    ) -> Dict[str, Any]:
        """
        Scan any live public GitHub URL (organization, user, or single repository).
        """
        bounded_max_repos = validate_max_repos(max_repos, clamp_upper=True)

        target_type, owner, repo_name = self.parse_github_url(url)
        owner_q = urllib.parse.quote(owner, safe="")
        repo_q = urllib.parse.quote(repo_name, safe="") if repo_name else None

        target_info: Dict[str, Any] = {
            "input_url": url,
            "target_url": (
                f"https://github.com/{owner_q}"
                if target_type == "owner"
                else f"https://github.com/{owner_q}/{repo_q}"
            ),
            "target_type": target_type,
            "owner": owner,
            "repo_name": repo_name,
            "scanned_at": None,
            "is_offline_fixture": False,
        }

        if target_type == "repo":
            repos = self._fetch_single_repo(owner, repo_name or "", owner_q, repo_q or "")
        else:
            repos, entity_type = self._fetch_owner_repos(
                owner, owner_q, include_forks, include_archived, bounded_max_repos
            )
            target_info["entity_type"] = entity_type

        return {
            "metadata": target_info,
            "repositories": repos,
            "total_count": len(repos),
        }

    def load_fixture(self, fixture_path: str) -> Dict[str, Any]:
        """
        Load synthetic repository dataset from a local JSON fixture file.
        """
        safe_path = validate_path_safe(fixture_path)
        try:
            raw_data = load_json_limited(safe_path, max_bytes=MAX_JSON_DATA_BYTES)
        except FileNotFoundError as exc:
            raise FileNotFoundError(f"Fixture file not found: {fixture_path}") from exc

        if isinstance(raw_data, list):
            repos = [self._normalize_repo(r) for r in raw_data if isinstance(r, dict)]
            meta = {
                "input_url": "fixture://" + os.path.basename(safe_path),
                "target_url": "fixture://" + os.path.basename(safe_path),
                "target_type": "fixture",
                "owner": "synthetic-org",
                "is_offline_fixture": True,
            }
        elif isinstance(raw_data, dict):
            raw_repos = raw_data.get("repositories", raw_data.get("repos", []))
            if not isinstance(raw_repos, list):
                raise ValueError(f"Fixture 'repositories' must be a list: {fixture_path}")
            repos = [self._normalize_repo(r) for r in raw_repos if isinstance(r, dict)]
            raw_meta = raw_data.get("metadata", {})
            if not isinstance(raw_meta, dict):
                raw_meta = {}
            input_url = (
                raw_meta.get("input_url")
                or raw_meta.get("target_url")
                or raw_data.get("target_url")
                or ("fixture://" + os.path.basename(safe_path))
            )
            owner = raw_meta.get("owner") or raw_data.get("owner") or "synthetic-org"
            meta = {
                "input_url": input_url,
                "target_url": input_url,
                "target_type": raw_meta.get("target_type", "organization"),
                "owner": owner,
                "description": raw_meta.get("description", "Synthetic repository dataset"),
                "is_offline_fixture": True,
            }
        else:
            raise ValueError(f"Unexpected JSON format in fixture: {fixture_path}")

        return {
            "metadata": meta,
            "repositories": repos,
            "total_count": len(repos),
        }

    @staticmethod
    def _clean_str_list(items: Any, max_len: int, lower: bool = False) -> List[str]:
        if not isinstance(items, list):
            return []
        cleaned: List[str] = []
        for item in items[:MAX_TOPIC_ITEMS]:
            if isinstance(item, (str, int)) and not isinstance(item, bool):
                val = str(item)
                if lower:
                    val = val.lower()
                cleaned.append(val[:max_len])
        return cleaned

    @staticmethod
    def _coerce_nonneg_int(value: Any, default: int = 0) -> int:
        if isinstance(value, bool) or value is None:
            return default
        try:
            return max(0, int(value))
        except (TypeError, ValueError, OverflowError):
            return default

    @staticmethod
    def _extract_license_name(license_info: Any) -> str:
        if isinstance(license_info, dict):
            return str(license_info.get("spdx_id") or license_info.get("name") or "None")[:128]
        if isinstance(license_info, str):
            return license_info[:128]
        return "None"

    @staticmethod
    def _extract_safe_id(raw_id: Any, full_name: str) -> Any:
        if isinstance(raw_id, int) and not isinstance(raw_id, bool):
            return raw_id
        if isinstance(raw_id, str) and raw_id.strip() and len(raw_id) <= 128:
            return raw_id.strip()
        return deterministic_id(full_name)

    def _normalize_repo(self, raw: Dict[str, Any]) -> Dict[str, Any]:
        """Standardize repository metadata dictionary and infer technology stack."""
        raw_name = raw.get("name")
        name = (str(raw_name) if raw_name not in (None, "") else "unnamed-repo")[:256]
        raw_full = raw.get("full_name")
        full_name = (str(raw_full) if raw_full not in (None, "") else f"account/{name}")[:512]
        raw_html_url = raw.get("html_url", f"https://github.com/{full_name}")
        html_url = sanitize_http_url(
            raw_html_url,
            default=f"https://github.com/{urllib.parse.quote(full_name, safe='/')}",
        )
        description = str(raw.get("description") or "No description provided.")[:MAX_STRING_FIELD_LENGTH]
        language = str(raw.get("language") or raw.get("primary_language") or "Other")[:128]
        stars = self._coerce_nonneg_int(raw.get("stargazers_count", raw.get("stars", 0)))
        forks = self._coerce_nonneg_int(raw.get("forks_count", raw.get("forks", 0)))
        open_issues = self._coerce_nonneg_int(raw.get("open_issues_count", raw.get("open_issues", 0)))
        updated_at = str(raw.get("updated_at") or "")[:64]
        created_at = str(raw.get("created_at") or "")[:64]
        default_branch = str(raw.get("default_branch") or "main")[:128]
        is_fork = bool(raw.get("fork", False))
        is_archived = bool(raw.get("archived", False))

        license_name = self._extract_license_name(raw.get("license"))

        raw_deps = raw.get("dependencies", [])
        if isinstance(raw_deps, dict):
            dependencies = [str(k)[:256] for k in itertools.islice(raw_deps, MAX_TOPIC_ITEMS)]
        else:
            dependencies = self._clean_str_list(raw_deps, max_len=256)

        tags = sorted(set(self._clean_str_list(raw.get("topics"), max_len=128, lower=True)))

        tech_set = set(self._clean_str_list(raw.get("tech_stack"), max_len=128))
        if language and language != "Other":
            tech_set.add(language)

        text_corpus = f"{name} {description} {' '.join(tags)}".lower()
        for match in _TECH_KEYWORDS_RE.finditer(text_corpus):
            tech_set.add(match.group(0).title())

        safe_id = self._extract_safe_id(raw.get("id"), full_name)

        return {
            "id": safe_id,
            "name": name,
            "full_name": full_name,
            "html_url": html_url,
            "description": description,
            "primary_language": language,
            "topics": tags,
            "stars": stars,
            "forks": forks,
            "open_issues": open_issues,
            "updated_at": updated_at,
            "created_at": created_at,
            "default_branch": default_branch,
            "is_fork": is_fork,
            "is_archived": is_archived,
            "license": license_name,
            "dependencies": dependencies,
            "tech_stack": sorted(tech_set),
            "readme_summary": str(raw.get("readme_summary") or "")[:MAX_STRING_FIELD_LENGTH],
        }
