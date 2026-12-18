"""
Repository Clustering and Thematic Domain Taxonomy Classifier.

Groups repositories into meaningful thematic clusters based on domain purpose,
subject matter, topics, keywords, and custom configuration rules rather than
merely technical frameworks or programming languages.
"""

from collections import Counter
import heapq
import re
import sys
from typing import Any, Dict, FrozenSet, List, NamedTuple, Optional, Set, Tuple

from scripts.security_utils import deterministic_id, sanitize_hex_color, validate_safe_regex

_TOKEN_RE = re.compile(r"\b[a-z0-9_\-]+\b")
_SPLIT_RE = re.compile(r"[-_]+")

_GENERAL_CLUSTER: Dict[str, Any] = {
    "id": "general-utilities",
    "name": "General & Utilities",
    "description": "General purpose repositories and multi-disciplinary tools.",
    "color": "#64748B",
}


class _TaxonomyEntry(NamedTuple):
    cluster: Dict[str, Any]
    keywords: FrozenSet[str]
    languages: FrozenSet[str]
    name_weight: float
    desc_weight: float


THEMATIC_TAXONOMY = [
    {
        "id": "medical-healthcare",
        "name": "Medical & Healthcare",
        "description": "Clinical workflows, electronic health records (EHR/EMR), patient portals, FHIR/HL7 interoperability, medical imaging (DICOM), and telehealth systems.",
        "color": "#0EA5E9",  # Sky Blue
        "priority": 10,
        "keywords": [
            "medical", "healthcare", "clinical", "patient", "health", "ehr", "emr",
            "fhir", "hl7", "dicom", "radiology", "hospital", "telehealth", "telemedicine",
            "hipaa", "diagnosis", "pathology", "vital", "prescription", "pharmacy",
            "care", "medication", "doctor", "nurse", "clinic"
        ],
        "languages": [],
    },
    {
        "id": "life-sciences-bio",
        "name": "Life Sciences & Bioinformatics",
        "description": "Genomics analysis, DNA/RNA sequencing pipelines, molecular biology, clinical trials, proteomics, and biotechnology research.",
        "color": "#14B8A6",  # Teal
        "priority": 10,
        "keywords": [
            "genomics", "bioinformatics", "biology", "dna", "rna", "sequencing",
            "protein", "crispr", "pharma", "biotech", "molecular", "chemistry",
            "clinical-trials", "laboratory", "specimen", "genetics", "assay", "biomarker"
        ],
        "languages": ["Python", "R", "Julia", "C++"],
    },
    {
        "id": "finance-billing",
        "name": "Finance, Billing & Commerce",
        "description": "Payment processing, subscription billing, invoicing, banking integrations, accounting ledgers, and e-commerce checkout systems.",
        "color": "#10B981",  # Emerald
        "priority": 9,
        "keywords": [
            "billing", "payment", "invoice", "subscription", "checkout",
            "finance", "banking", "accounting", "tax", "ecommerce", "order",
            "cart", "currency", "wallet", "ledger", "transaction", "pricing"
        ],
        "languages": [],
    },
    {
        "id": "security-identity",
        "name": "Security, Identity & Access",
        "description": "Authentication, OAuth2/OIDC identity providers, access management (RBAC/ABAC), cryptographic services, token management, and security compliance.",
        "color": "#EC4899",  # Pink / Rose
        "priority": 9,
        "keywords": [
            "auth", "authentication", "oauth", "oauth2", "oidc", "identity",
            "security", "rbac", "abac", "iam", "jwt", "token", "encryption",
            "compliance", "audit", "firewall", "crypto", "keycloak", "secrets",
            "sso", "login", "credentials", "permission"
        ],
        "languages": [],
    },
    {
        "id": "data-ai-analytics",
        "name": "Data Intelligence & AI/ML",
        "description": "Machine learning models, inference engines, vector search, streaming data pipelines, ETL workflows, and business intelligence analytics.",
        "color": "#8B5CF6",  # Purple
        "priority": 8,
        "keywords": [
            "ai", "ml", "analytics", "pipeline", "etl", "kafka", "flink", "warehouse",
            "lake", "embeddings", "rag", "llm", "model", "inference", "nlp", "vision",
            "dataset", "clickhouse", "dbt", "vector", "telemetry", "prediction", "forecast"
        ],
        "languages": ["Python", "Scala", "SQL", "R", "Julia"],
    },
    {
        "id": "developer-tooling",
        "name": "Developer Tooling & SDKs",
        "description": "Client SDKs, CLI command-line tools, API wrappers, code generators, testing harnesses, and developer plugins.",
        "color": "#F59E0B",  # Amber
        "priority": 7,
        "keywords": [
            "sdk", "cli", "client-library", "tooling", "generator", "plugin",
            "agent", "skill", "linter", "mock", "test", "benchmark", "devtools",
            "compiler", "extension", "wrapper", "action", "bindings"
        ],
        "languages": [],
    },
    {
        "id": "infrastructure-devops",
        "name": "Infrastructure & Cloud Operations",
        "description": "Cloud infrastructure as code, Terraform configs, Kubernetes manifests, CI/CD automation, Docker containers, and operational monitoring.",
        "color": "#EF4444",  # Red
        "priority": 7,
        "keywords": [
            "infra", "infrastructure", "terraform", "k8s", "kubernetes", "docker",
            "helm", "ansible", "ci-cd", "actions", "monitoring", "prometheus",
            "grafana", "cloud", "deployment", "cluster", "gitops"
        ],
        "languages": ["HCL", "Dockerfile", "Shell", "Yaml"],
    },
    {
        "id": "core-platform",
        "name": "Core Platform & Business Services",
        "description": "Core routing gateways, user management, organization tenancy, notification dispatchers, and foundational backend domain engines.",
        "color": "#3B82F6",  # Blue
        "priority": 6,
        "keywords": [
            "gateway", "proxy", "user-service", "tenancy", "notification", "email",
            "sms", "dispatch", "engine", "core-service", "backend-service", "router",
            "membership", "tenant", "organization"
        ],
        "languages": [],
    },
    {
        "id": "frontend-applications",
        "name": "User Applications & Web Portals",
        "description": "User-facing web applications, administrative dashboards, customer portals, mobile apps, and interactive web interfaces.",
        "color": "#06B6D4",  # Cyan
        "priority": 6,
        "keywords": [
            "portal", "app", "ui", "dashboard", "web", "frontend", "client-app",
            "mobile", "ios", "android", "viewer", "console", "interface", "react", "vue"
        ],
        "languages": ["TypeScript", "JavaScript", "HTML", "CSS", "Swift", "Dart"],
    },
    {
        "id": "utilities-libraries",
        "name": "Utilities & Shared Libraries",
        "description": "Cross-cutting shared utilities, protocol buffers, common data schemas, serialization helpers, and shared base contracts.",
        "color": "#64748B",  # Slate
        "priority": 5,
        "keywords": [
            "utils", "utilities", "common", "shared", "core-lib", "proto",
            "contracts", "schemas", "helpers", "types", "base-lib", "constants"
        ],
        "languages": [],
    },
    {
        "id": "documentation-specs",
        "name": "Documentation & Specifications",
        "description": "Architectural blueprints, technical guides, OpenAPI specifications, RFC standards, and research documentation.",
        "color": "#475569",  # Slate Dark
        "priority": 5,
        "keywords": [
            "docs", "documentation", "spec", "specification", "rfc", "guide",
            "tutorial", "architecture", "standard", "wiki", "book", "papers", "manual"
        ],
        "languages": ["Markdown", "TeX"],
    },
]


class RepositoryClusterer:
    """Classifies repositories into domain clusters using thematic rules and keyword scoring."""

    def __init__(self, custom_rules: Optional[List[Dict[str, Any]]] = None):
        self.taxonomy = [dict(c) for c in THEMATIC_TAXONOMY]
        self.custom_rules = custom_rules or []
        self.taxonomy_by_id = {c["id"]: c for c in self.taxonomy}
        self._scored_taxonomy: List[_TaxonomyEntry] = [
            _TaxonomyEntry(
                cluster=cluster,
                keywords=frozenset(cluster["keywords"]),
                languages=frozenset(cluster.get("languages", ())),
                name_weight=6.0 + cluster.get("priority", 5) * 0.5,
                desc_weight=2.0 + cluster.get("priority", 5) * 0.2,
            )
            for cluster in self.taxonomy
        ]
        self._compiled_custom_rules: List[Tuple[re.Pattern, Dict[str, Any]]] = []

        for rule in self.custom_rules:
            if not isinstance(rule, dict):
                print("[Warning] Skipping non-object custom clustering rule.", file=sys.stderr)
                continue
            pattern = rule.get("pattern", "")
            cluster_id = rule.get("cluster_id", "")
            if not pattern or not isinstance(cluster_id, str) or not cluster_id.strip():
                continue
            compiled = validate_safe_regex(pattern)
            if compiled is None:
                print(
                    f"[Warning] Skipping invalid or unsafe regex pattern in custom clustering rule for '{cluster_id}'.",
                    file=sys.stderr,
                )
                continue
            self._compiled_custom_rules.append((compiled, rule))

    @staticmethod
    def _tokenize(text: str) -> Set[str]:
        """Extract both compound tokens and hyphen/underscore-delimited sub-tokens."""
        tokens = set(_TOKEN_RE.findall(text))
        if "-" in text or "_" in text:
            sub_tokens: List[str] = []
            for tok in tokens:
                if "-" in tok or "_" in tok:
                    sub_tokens.extend(part for part in _SPLIT_RE.split(tok) if part)
            tokens.update(sub_tokens)
        return tokens

    def _build_custom_cluster(self, rule: Dict[str, Any]) -> Dict[str, Any]:
        cluster_id = rule.get("cluster_id", "")
        custom_name = rule.get("name")
        custom_desc = rule.get("description")
        clean_name = custom_name.strip() if isinstance(custom_name, str) and custom_name.strip() else None
        clean_desc = custom_desc.strip() if isinstance(custom_desc, str) and custom_desc.strip() else None

        if cluster_id in self.taxonomy_by_id:
            base = dict(self.taxonomy_by_id[cluster_id])
            if clean_name:
                base["name"] = clean_name
            if clean_desc:
                base["description"] = clean_desc
            if "color" in rule:
                base["color"] = sanitize_hex_color(rule.get("color"), default=base["color"])
            return base

        return {
            "id": cluster_id,
            "name": clean_name or cluster_id.replace("-", " ").title(),
            "description": clean_desc or "Custom configured thematic domain.",
            "color": sanitize_hex_color(rule.get("color"), default="#6366F1"),
        }

    def classify_repository(self, repo: Dict[str, Any]) -> Dict[str, Any]:
        """
        Determine the best thematic cluster for a single repository.
        Returns cluster metadata dictionary.
        """
        name = str(repo.get("name") or "").lower()

        # Custom user rules from config take highest precedence over keyword scoring
        for compiled_pattern, rule in self._compiled_custom_rules:
            if compiled_pattern.search(name):
                return self._build_custom_cluster(rule)

        description = str(repo.get("description") or "").lower()
        readme = str(repo.get("readme_summary") or "").lower()
        raw_topics = repo.get("topics")
        topics = (
            [str(t).lower() for t in raw_topics if isinstance(t, (str, int)) and not isinstance(t, bool)]
            if isinstance(raw_topics, list)
            else []
        )
        raw_lang = repo.get("primary_language")
        lang = raw_lang if isinstance(raw_lang, str) else ""

        tokens = self._tokenize(f"{name} {' '.join(topics)}")
        desc_tokens = self._tokenize(f"{description} {readme}")

        best_cluster: Optional[Dict[str, Any]] = None
        best_score = 0.0

        for entry in self._scored_taxonomy:
            score = 0.0
            # Name/topic hits outweigh prose matches so explicit repo tags dominate noisy READMEs
            name_topic_hits = len(entry.keywords & tokens)
            if name_topic_hits:
                score += name_topic_hits * entry.name_weight

            desc_hits = len(entry.keywords & desc_tokens)
            if desc_hits:
                score += desc_hits * entry.desc_weight

            if lang in entry.languages:
                score += 1.5

            if score > best_score:
                best_score = score
                best_cluster = entry.cluster

        if best_cluster is not None:
            return best_cluster

        return dict(_GENERAL_CLUSTER)

    def cluster_repositories(self, repositories: List[Dict[str, Any]]) -> Dict[str, Any]:
        """
        Classifies all repositories and aggregates them into active thematic clusters.
        """
        cluster_map: Dict[str, Dict[str, Any]] = {}
        classified_repos: List[Dict[str, Any]] = []

        for idx, repo in enumerate(repositories):
            if not isinstance(repo, dict):
                continue
            cluster = self.classify_repository(repo)
            cid = cluster["id"]
            cdata = cluster_map.get(cid)
            if cdata is None:
                safe_color = sanitize_hex_color(cluster.get("color"), default="#3B82F6")
                cdata = {
                    "id": cid,
                    "name": cluster["name"],
                    "description": cluster["description"],
                    "color": safe_color,
                    "repositories": [],
                    "total_stars": 0,
                    "languages": Counter(),
                    "tech_counts": Counter(),
                }
                cluster_map[cid] = cdata

            repo_copy = dict(repo)
            repo_id = repo_copy.get("id")
            if repo_id is None or isinstance(repo_id, (bool, list, dict)):
                repo_id = deterministic_id(str(repo_copy.get("full_name") or repo_copy.get("name") or f"repo-{idx}"))
                repo_copy["id"] = repo_id
            repo_copy["cluster_id"] = cid
            repo_copy["cluster_name"] = cdata["name"]
            repo_copy["cluster_color"] = cdata["color"]

            cdata["repositories"].append(repo_id)
            raw_stars = repo_copy.get("stars", 0)
            if isinstance(raw_stars, int) and not isinstance(raw_stars, bool) and raw_stars > 0:
                cdata["total_stars"] += raw_stars
            raw_lang = repo_copy.get("primary_language")
            cdata["languages"][raw_lang if isinstance(raw_lang, str) and raw_lang else "Other"] += 1

            raw_tech = repo_copy.get("tech_stack")
            if isinstance(raw_tech, list):
                for tech in raw_tech:
                    if isinstance(tech, str):
                        stripped = tech.strip()
                        if stripped:
                            cdata["tech_counts"][stripped] += 1

            classified_repos.append(repo_copy)

        active_clusters: List[Dict[str, Any]] = []
        for cid, cdata in cluster_map.items():
            top_tech = heapq.nsmallest(
                8, cdata["tech_counts"].items(), key=lambda x: (-x[1], x[0].lower())
            )
            active_clusters.append({
                "id": cid,
                "name": cdata["name"],
                "description": cdata["description"],
                "color": cdata["color"],
                "repo_count": len(cdata["repositories"]),
                "repositories": cdata["repositories"],
                "total_stars": cdata["total_stars"],
                "top_languages": [lang for lang, _ in cdata["languages"].most_common(3)],
                "tech_stack": [tech for tech, _ in top_tech],
            })

        active_clusters.sort(key=lambda x: x["repo_count"], reverse=True)

        return {
            "clusters": active_clusters,
            "repositories": classified_repos,
            "cluster_count": len(active_clusters),
        }
