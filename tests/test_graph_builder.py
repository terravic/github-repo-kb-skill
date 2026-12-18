import os
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from scripts.graph_builder import KnowledgeGraphBuilder


class TestKnowledgeGraphBuilder(unittest.TestCase):
    def setUp(self):
        self.builder = KnowledgeGraphBuilder()
        self.clusters = [
            {"id": "core-platform", "name": "Core Platform & Business Services"},
            {"id": "frontend-applications", "name": "User Applications & Web Portals"},
            {"id": "developer-tooling", "name": "Developer Tooling & SDKs"},
            {"id": "data-ai-analytics", "name": "Data Intelligence & AI/ML"},
            {"id": "infrastructure-devops", "name": "Infrastructure & Cloud Operations"},
            {"id": "utilities-libraries", "name": "Utilities & Shared Libraries"},
        ]

    def test_graph_construction_with_dependencies(self):
        repos = [
            {
                "id": 1,
                "name": "core-api",
                "cluster_id": "core-platform",
                "dependencies": [],
                "tech_stack": ["Go", "PostgreSQL"],
                "stars": 100,
            },
            {
                "id": 2,
                "name": "client-sdk",
                "cluster_id": "developer-tooling",
                "dependencies": ["core-api"],
                "tech_stack": ["TypeScript"],
                "stars": 50,
            },
            {
                "id": 3,
                "name": "web-portal",
                "cluster_id": "frontend-applications",
                "dependencies": ["client-sdk"],
                "tech_stack": ["TypeScript", "React"],
                "stars": 80,
            },
        ]
        graph = self.builder.build_graph(repos, self.clusters)
        self.assertEqual(graph["total_nodes"], 3)
        self.assertGreaterEqual(graph["total_edges"], 2)
        self.assertTrue(any(e["is_cross_cluster"] for e in graph["edges"]))

    def test_shared_tech_relationship(self):
        repos = [
            {
                "id": 1,
                "name": "service-alpha",
                "cluster_id": "core-platform",
                "dependencies": [],
                "tech_stack": ["Go", "Kafka"],
            },
            {
                "id": 2,
                "name": "service-beta",
                "cluster_id": "core-platform",
                "dependencies": [],
                "tech_stack": ["Python", "Kafka"],
            },
        ]
        graph = self.builder.build_graph(repos, self.clusters)
        self.assertTrue(any(e["type"] == "shares_tech" for e in graph["edges"]))

    def test_architectural_role_rules_emit_all_expected_relationships(self):
        repos = [
            {"id": 1, "name": "api-gateway", "cluster_id": "core-platform", "dependencies": [], "tech_stack": ["Go"]},
            {"id": 2, "name": "user-service", "cluster_id": "core-platform", "dependencies": [], "tech_stack": ["Go"]},
            {"id": 3, "name": "python-sdk", "cluster_id": "developer-tooling", "dependencies": [], "tech_stack": ["Python"]},
            {"id": 4, "name": "web-portal", "cluster_id": "frontend-applications", "dependencies": [], "tech_stack": ["TypeScript"]},
            {"id": 5, "name": "cloud-infra", "cluster_id": "infrastructure-devops", "dependencies": [], "tech_stack": ["HCL"]},
            {"id": 6, "name": "data-pipeline", "cluster_id": "data-ai-analytics", "dependencies": [], "tech_stack": ["Python"]},
            {"id": 7, "name": "common-utils", "cluster_id": "utilities-libraries", "dependencies": [], "tech_stack": ["Go"]},
        ]
        graph = self.builder.build_graph(repos, self.clusters)
        edge_triples = {(e["type"], e["label"], e["source"], e["target"]) for e in graph["edges"]}

        self.assertIn(("interfaces_with", "Client SDK for", 3, 1), edge_triples)
        self.assertIn(("routes_to", "Routes API to", 1, 2), edge_triples)
        self.assertIn(("depends_on", "Consumes SDK", 4, 3), edge_triples)
        self.assertIn(("provisions", "Provisions & Deploys", 5, 1), edge_triples)
        self.assertIn(("provisions", "Provisions & Deploys", 5, 6), edge_triples)
        self.assertIn(("depends_on", "Uses Shared Lib", 2, 7), edge_triples)

    def test_fallback_edge_cap_enforced_across_outer_and_inner_loops(self):
        repos = [
            {
                "id": i,
                "name": f"tool-{i}",
                "cluster_id": "general-utilities",
                "cluster_name": "General & Utilities",
                "primary_language": "Python",
                "dependencies": [],
                "tech_stack": ["Python"],
            }
            for i in range(1, 11)
        ]
        graph = self.builder.build_graph(repos, [{"id": "general-utilities", "name": "General & Utilities"}])
        self.assertLessEqual(graph["total_edges"], len(repos) * 2)

    def test_build_graph_handles_none_and_non_string_repo_fields(self):
        repos = [
            {
                "id": 1,
                "name": None,
                "cluster_id": "core-platform",
                "dependencies": None,
                "tech_stack": None,
                "primary_language": None,
            },
            {
                "id": 2,
                "name": "api-gateway",
                "cluster_id": "core-platform",
                "dependencies": [123, None, "missing-dep"],
                "tech_stack": [None, 42, "Redis"],
                "primary_language": "Go",
            },
        ]
        graph = self.builder.build_graph(repos, self.clusters)
        self.assertEqual(graph["total_nodes"], 2)


if __name__ == "__main__":
    unittest.main()
