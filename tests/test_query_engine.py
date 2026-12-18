import os
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from scripts.query_engine import RepositoryQueryEngine


class TestRepositoryQueryEngine(unittest.TestCase):
    def setUp(self):
        fixture_path = os.path.join(REPO_ROOT, "examples", "synthetic_sample_org.json")
        self.engine = RepositoryQueryEngine(kb_path=fixture_path)

    def test_medical_query(self):
        res = self.engine.query("Clinical patient electronic health records and FHIR")
        self.assertTrue(res["matched"])
        self.assertIsNotNone(res["best_match"])
        self.assertEqual(res["best_match"]["name"], "sample-patient-records")
        self.assertEqual(res["best_match"]["cluster_name"], "Medical & Healthcare")

    def test_genomics_query(self):
        res = self.engine.query("Bioinformatics DNA and RNA sequencing variant analysis")
        self.assertTrue(res["matched"])
        self.assertIsNotNone(res["best_match"])
        self.assertEqual(res["best_match"]["name"], "sample-genomics-pipeline")
        self.assertEqual(res["best_match"]["cluster_name"], "Life Sciences & Bioinformatics")

    def test_exact_technology_query(self):
        res = self.engine.query("Python client SDK for platform API")
        self.assertTrue(res["matched"])
        self.assertIsNotNone(res["best_match"])
        self.assertEqual(res["best_match"]["name"], "sample-python-sdk")
        self.assertEqual(res["best_match"]["confidence"], "High")

    def test_domain_capability_query(self):
        res = self.engine.query("OAuth2 and user login authentication service")
        self.assertTrue(res["matched"])
        self.assertIsNotNone(res["best_match"])
        self.assertEqual(res["best_match"]["name"], "sample-auth-service")

    def test_telehealth_portal_query(self):
        res = self.engine.query("Next.js telehealth web portal and physician appointments")
        self.assertTrue(res["matched"])
        self.assertEqual(res["best_match"]["name"], "sample-telehealth-portal")

    def test_non_matching_query(self):
        res = self.engine.query("Blockchain cryptocurrency mining smart contract engine")
        self.assertFalse(res["matched"])
        self.assertIsNone(res["best_match"])
        self.assertIn("No repository in this organization can answer your need", res["message"])

    def test_empty_query(self):
        res = self.engine.query("")
        self.assertFalse(res["matched"])
        self.assertIn("Query string is empty", res["message"])

    def test_cpp_tokenization_and_word_boundary_matching(self):
        res_cpp = self.engine.query("C++ bioinformatics")
        self.assertTrue(res_cpp["matched"])
        self.assertEqual(res_cpp["best_match"]["name"], "sample-genomics-pipeline")

        isolated_engine = RepositoryQueryEngine(knowledge_base={
            "clusters": [{"id": "c1", "name": None}, {"id": "c2"}],
            "repositories": [
                {
                    "id": 1,
                    "name": "main-container",
                    "description": "Maintains plain container storage",
                    "primary_language": "Go",
                    "topics": [],
                    "tech_stack": ["Go"],
                    "cluster_name": "Storage",
                }
            ],
        })
        res_ai = isolated_engine.query("ai")
        self.assertFalse(res_ai["matched"])
        self.assertEqual(res_ai["available_domains"], [])

    def test_explicit_missing_or_empty_kb_path_fails_closed_and_malformed_kb_safe(self):
        with self.assertRaises(FileNotFoundError):
            RepositoryQueryEngine(kb_path=os.path.join(REPO_ROOT, "does_not_exist_kb.json"))
        with self.assertRaises(ValueError):
            RepositoryQueryEngine(kb_path="")

        malformed_engine = RepositoryQueryEngine(knowledge_base={
            "clusters": None,
            "repositories": [
                {"id": 1, "name": None, "description": "OAuth2 login service", "topics": None, "tech_stack": None, "cluster_name": "Security"},
                "not-a-dict",
            ],
        })
        res = malformed_engine.query("oauth2 login", top_k=0)
        self.assertTrue(res["matched"])
        self.assertEqual(len(res["candidates"]), 1)
        self.assertFalse(malformed_engine.query(None)["matched"])  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
