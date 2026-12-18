import json
import os
import shutil
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from scripts.kb_generator import KnowledgeBaseGenerator


class TestKnowledgeBaseGenerator(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.generator = KnowledgeBaseGenerator(output_dir=self.temp_dir)

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_generate_all(self):
        metadata = {"owner": "test-org", "input_url": "https://github.com/test-org"}
        clusters_data = {
            "cluster_count": 1,
            "clusters": [
                {
                    "id": "core-services",
                    "name": "Core Services",
                    "description": "Backend services",
                    "repositories": [1],
                    "total_stars": 10,
                }
            ],
            "repositories": [
                {
                    "id": 1,
                    "name": "service-one",
                    "primary_language": "Python",
                    "stars": 10,
                    "description": "A backend service",
                    "cluster_id": "core-services",
                }
            ],
        }
        graph_data = {
            "total_nodes": 1,
            "total_edges": 0,
            "cross_cluster_edges_count": 0,
            "intra_cluster_edges_count": 0,
            "nodes": [{"id": 1, "name": "service-one"}],
            "edges": [],
            "hub_repositories": ["service-one"],
            "bridge_repositories": [],
            "cluster_connectivity_matrix": {},
        }

        files = self.generator.generate_all(metadata, clusters_data, graph_data)

        self.assertTrue(os.path.isfile(files["knowledge_base_json"]))
        self.assertTrue(os.path.isfile(files["knowledge_graph_json"]))
        self.assertTrue(os.path.isfile(files["knowledge_base_md"]))

        with open(files["knowledge_base_json"], "r", encoding="utf-8") as f:
            kb_data = json.load(f)
            self.assertEqual(kb_data["summary"]["total_repositories"], 1)

        with open(files["knowledge_base_md"], "r", encoding="utf-8") as f:
            md_text = f.read()
            self.assertIn("# Knowledge Base: test-org", md_text)
            self.assertIn("Core Services", md_text)

    def test_markdown_includes_cluster_key_technologies_and_respects_output_flags(self):
        metadata = {"owner": "tech-org", "input_url": "https://github.com/tech-org"}
        clusters_data = {
            "cluster_count": 1,
            "clusters": [
                {
                    "id": "core-platform",
                    "name": "Core Platform",
                    "description": "Backend services",
                    "repositories": [1],
                    "total_stars": 10,
                    "top_languages": ["Go"],
                    "tech_stack": ["Go", "gRPC", "Redis"],
                }
            ],
            "repositories": [
                {
                    "id": 1,
                    "name": "api-gateway",
                    "primary_language": "Go",
                    "stars": 10,
                    "description": "API gateway",
                    "cluster_id": "core-platform",
                    "tech_stack": ["Go", "gRPC", "Redis"],
                }
            ],
        }
        graph_data = {
            "total_nodes": 1,
            "total_edges": 0,
            "cross_cluster_edges_count": 0,
            "intra_cluster_edges_count": 0,
            "nodes": [{"id": 1, "name": "api-gateway"}],
            "edges": [],
            "hub_repositories": [],
            "bridge_repositories": [],
            "cluster_connectivity_matrix": {},
        }

        md_only_dir = os.path.join(self.temp_dir, "md_only")
        md_gen = KnowledgeBaseGenerator(output_dir=md_only_dir)
        files = md_gen.generate_all(
            metadata, clusters_data, graph_data, generate_json=False, generate_markdown=True
        )
        self.assertEqual(files["knowledge_base_json"], "")
        self.assertEqual(files["knowledge_graph_json"], "")
        self.assertTrue(os.path.isfile(files["knowledge_base_md"]))
        self.assertFalse(os.path.exists(os.path.join(md_only_dir, "knowledge_base.json")))
        with open(files["knowledge_base_md"], "r", encoding="utf-8") as f:
            md_text = f.read()
        self.assertIn("- Key Technologies: Go, gRPC, Redis", md_text)
        self.assertNotIn("- Key Technologies: None", md_text)

        none_dir = os.path.join(self.temp_dir, "none_out")
        none_gen = KnowledgeBaseGenerator(output_dir=none_dir)
        none_files = none_gen.generate_all(
            metadata, clusters_data, graph_data, generate_json=False, generate_markdown=False
        )
        self.assertFalse(os.path.exists(none_dir))
        self.assertEqual(none_files["knowledge_base_md"], "")

    def test_generate_all_handles_null_metadata_without_mutating_input(self):
        original_meta = {"owner": "immut-org", "input_url": "https://github.com/immut-org"}
        clusters_data = {"cluster_count": 0, "clusters": [], "repositories": []}
        graph_data = {"total_nodes": 0, "total_edges": 0, "nodes": [], "edges": [], "cluster_connectivity_matrix": {}}

        files = self.generator.generate_all(original_meta, clusters_data, graph_data)
        self.assertNotIn("generated_at", original_meta)
        self.assertTrue(os.path.isfile(files["knowledge_base_json"]))

        null_dir = os.path.join(self.temp_dir, "null_meta")
        null_gen = KnowledgeBaseGenerator(output_dir=null_dir)
        null_files = null_gen.generate_all(None, clusters_data, graph_data)  # type: ignore[arg-type]
        self.assertTrue(os.path.isfile(null_files["knowledge_base_md"]))


if __name__ == "__main__":
    unittest.main()
