import os
import sys
import unittest
import urllib.request
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from scripts.scanner import GitHubScanner, _assert_safe_api_url

_ISOLATED_ENV_VARS = (
    "GITHUB_TOKEN",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "http_proxy",
    "https_proxy",
    "ALL_PROXY",
    "all_proxy",
)


class TestGitHubScanner(unittest.TestCase):
    def setUp(self):
        env_patcher = mock.patch.dict(os.environ, {}, clear=False)
        env_patcher.start()
        self.addCleanup(env_patcher.stop)
        for key in _ISOLATED_ENV_VARS:
            os.environ.pop(key, None)

        self.scanner = GitHubScanner()
        self.fixture_path = os.path.join(REPO_ROOT, "examples", "synthetic_sample_org.json")

    def test_parse_github_url_org(self):
        target_type, owner, repo = GitHubScanner.parse_github_url("https://github.com/pallets")
        self.assertEqual(target_type, "owner")
        self.assertEqual(owner, "pallets")
        self.assertIsNone(repo)

    def test_parse_github_url_user(self):
        target_type, owner, repo = GitHubScanner.parse_github_url("github.com/octocat")
        self.assertEqual(target_type, "owner")
        self.assertEqual(owner, "octocat")
        self.assertIsNone(repo)

    def test_parse_github_url_repo(self):
        target_type, owner, repo = GitHubScanner.parse_github_url("https://github.com/pallets/flask")
        self.assertEqual(target_type, "repo")
        self.assertEqual(owner, "pallets")
        self.assertEqual(repo, "flask")

    def test_parse_github_url_raw_handle(self):
        target_type, owner, repo = GitHubScanner.parse_github_url("pallets")
        self.assertEqual(target_type, "owner")
        self.assertEqual(owner, "pallets")
        self.assertIsNone(repo)

    def test_load_fixture(self):
        result = self.scanner.load_fixture(self.fixture_path)
        self.assertIn("repositories", result)
        self.assertIn("metadata", result)
        self.assertEqual(result["total_count"], 16)
        self.assertEqual(result["metadata"]["owner"], "sample-platform")

    def test_normalize_repo(self):
        raw = {
            "name": "sample-repo",
            "description": "A sample repository",
            "language": "Python",
            "stargazers_count": 42,
            "topics": ["python", "api"],
        }
        norm = self.scanner._normalize_repo(raw)
        self.assertEqual(norm["name"], "sample-repo")
        self.assertEqual(norm["primary_language"], "Python")
        self.assertEqual(norm["stars"], 42)
        self.assertIn("python", norm["topics"])

    def test_parse_github_url_rejects_userinfo_and_nonstandard_ports_and_handles_git_suffix(self):
        for bad in (
            "https://user:secret@github.com/pallets",
            "https://user@github.com/pallets/flask",
            "https://github.com:8443/pallets",
            "user@github.com/pallets",
            "https://github.com/pallets/.git",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    GitHubScanner.parse_github_url(bad)

        with self.assertRaises(ValueError):
            _assert_safe_api_url("https://attacker:pass@api.github.com/orgs/pallets/repos")

        self.assertEqual(
            GitHubScanner.parse_github_url("https://github.com/pallets/flask.git"),
            ("repo", "pallets", "flask"),
        )
        self.assertEqual(
            GitHubScanner.parse_github_url("pallets/flask.py"),
            ("repo", "pallets", "flask.py"),
        )
        self.assertEqual(
            GitHubScanner.parse_github_url("https://github.com/ORGS/pallets/repositories"),
            ("owner", "pallets", None),
        )

    def test_build_opener_disables_ambient_proxies(self):
        with mock.patch.dict(os.environ, {"HTTPS_PROXY": "http://127.0.0.1:9999", "HTTP_PROXY": "http://127.0.0.1:9999"}):
            opener = self.scanner._build_opener()
        proxy_handlers = [h for h in opener.handlers if isinstance(h, urllib.request.ProxyHandler)]
        self.assertEqual(proxy_handlers, [])

    def test_scan_online_user_pagination_uses_users_endpoint_on_page_2(self):
        requested_urls = []
        page1_repos = [{"id": i, "name": f"repo-{i}", "full_name": f"someuser/repo-{i}"} for i in range(1, 101)]
        page2_repos = [{"id": 101, "name": "repo-101", "full_name": "someuser/repo-101"}]

        def fake_request(url):
            requested_urls.append(url)
            if "/orgs/someuser/repos" in url and "&page=1&" in url:
                return (404, {"error": "Not Found"}, {})
            if "/users/someuser/repos" in url and "&page=1&" in url:
                return (200, page1_repos, {})
            if "/users/someuser/repos" in url and "&page=2&" in url:
                return (200, page2_repos, {})
            if "/users/someuser/repos" in url and "&page=3&" in url:
                return (200, [], {})
            return (404, {"error": f"Unexpected URL: {url}"}, {})

        with mock.patch.object(self.scanner, "_make_api_request", side_effect=fake_request):
            result = self.scanner.scan_online("https://github.com/someuser", max_repos=150)

        self.assertEqual(result["total_count"], 101)
        self.assertEqual(result["metadata"]["entity_type"], "user")
        self.assertTrue(any("/users/someuser/repos?per_page=100&page=2" in u for u in requested_urls))
        self.assertFalse(any("/orgs/someuser/repos?per_page=100&page=2" in u for u in requested_urls))

    def test_scan_online_fails_closed_on_network_auth_and_server_errors(self):
        for status, payload in (
            (0, {"error": "DNS failure"}),
            (401, {"error": "Bad credentials"}),
            (500, {"error": "Internal server error"}),
            (503, {"error": "Service unavailable"}),
        ):
            with self.subTest(status=status):
                with mock.patch.object(self.scanner, "_make_api_request", return_value=(status, payload, {})):
                    with self.assertRaises(RuntimeError):
                        self.scanner.scan_online("https://github.com/someorg")

    def test_normalize_repo_ignores_bool_items_and_scan_online_rejects_bool_max_repos(self):
        norm = self.scanner._normalize_repo({
            "name": "typed-repo",
            "topics": [True, False, "python", 42],
            "dependencies": [True, "core-lib"],
            "tech_stack": [False, "Go"],
        })
        self.assertEqual(norm["topics"], ["42", "python"])
        self.assertEqual(norm["dependencies"], ["core-lib"])
        self.assertIn("Go", norm["tech_stack"])
        self.assertNotIn("False", norm["tech_stack"])

        with self.assertRaises(ValueError):
            self.scanner.scan_online("https://github.com/pallets", max_repos=True)

    def test_http_error_closes_response_and_nonfinite_ints_coerce_safely(self):
        import io
        import urllib.error

        fake_fp = io.BytesIO(b'{"message": "Not Found"}')
        http_err = urllib.error.HTTPError(
            "https://api.github.com/orgs/missing/repos",
            404,
            "Not Found",
            {"X-Test": "1"},
            fake_fp,
        )
        close_mock = mock.MagicMock(wraps=http_err.close)
        http_err.close = close_mock

        fake_opener = mock.MagicMock()
        fake_opener.open.side_effect = http_err
        self.scanner._opener = fake_opener

        with mock.patch("scripts.scanner._assert_safe_api_url"):
            status, payload, headers = self.scanner._make_api_request(
                "https://api.github.com/orgs/missing/repos"
            )
        self.assertEqual(status, 404)
        self.assertIn("Not Found", payload["body"])
        self.assertEqual(headers.get("X-Test"), "1")
        close_mock.assert_called_once()

        norm = self.scanner._normalize_repo({
            "name": "inf-repo",
            "stars": float("inf"),
            "forks": float("-inf"),
            "open_issues": float("nan"),
        })
        self.assertEqual(norm["stars"], 0)
        self.assertEqual(norm["forks"], 0)
        self.assertEqual(norm["open_issues"], 0)


if __name__ == "__main__":
    unittest.main()
