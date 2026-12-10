import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from scripts.cli import run_pipeline

_ISOLATED_ENV_VARS = (
    "GITHUB_TOKEN",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "http_proxy",
    "https_proxy",
    "ALL_PROXY",
    "all_proxy",
)


class TestEndToEndPipeline(unittest.TestCase):
    def setUp(self):
        env_patcher = mock.patch.dict(os.environ, {}, clear=False)
        env_patcher.start()
        self.addCleanup(env_patcher.stop)
        for key in _ISOLATED_ENV_VARS:
            os.environ.pop(key, None)

        self.temp_dir = tempfile.mkdtemp()
        self.fixture_path = os.path.join(REPO_ROOT, "examples", "synthetic_sample_org.json")

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_e2e_pipeline_with_fixture(self):
        result = run_pipeline(
            fixture_path=self.fixture_path,
            output_dir=self.temp_dir,
            include_forks=False,
            include_archived=True,
        )

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["total_repositories"], 16)
        self.assertGreaterEqual(result["total_clusters"], 5)
        self.assertGreaterEqual(result["total_edges"], 10)

        self.assertTrue(os.path.isfile(result["dashboard_path"]))
        self.assertTrue(os.path.isfile(result["knowledge_base_json"]))
        self.assertTrue(os.path.isfile(result["knowledge_base_md"]))
        self.assertTrue(os.path.isfile(result["knowledge_graph_json"]))

        with open(result["knowledge_base_json"], "r", encoding="utf-8") as f:
            kb = json.load(f)
        edge_types = {e["type"] for e in kb["knowledge_graph"]["edges"]}
        self.assertTrue({"routes_to", "interfaces_with", "provisions"}.issubset(edge_types))

        with open(result["knowledge_base_md"], "r", encoding="utf-8") as f:
            md = f.read()
        self.assertNotIn("- Key Technologies: None", md)


if __name__ == "__main__":
    unittest.main()
