"""
Knowledge Graph Construction and Centrality Analysis Engine.

Generates nodes and relationships (intra-cluster and inter-cluster) between repositories,
calculates centrality metrics, detects architecture hubs, and produces clean edge descriptions
for any public GitHub organization, user, or repository collection.
"""

import re
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

_WORD_TOKEN_RE = re.compile(r"\w+")

_HIGH_VALUE_TECH = frozenset({
    "kafka", "redis", "postgresql", "postgres", "grpc", "rabbitmq",
    "docker", "kubernetes", "fastapi", "flask", "react",
})
_INFRA_DEPLOY_KEYWORDS = ("gateway", "pipeline", "auth", "server", "app")
_GENERAL_CLUSTERS = frozenset({"general", "general-utilities"})


def _build_mention_index(
    repo_by_name: Dict[str, Dict[str, Any]],
) -> Tuple[
    Dict[str, List[Tuple[int, Dict[str, Any], Optional[re.Pattern]]]],
    List[Tuple[int, Dict[str, Any], re.Pattern]],
]:
    """Index repo names (>=3 chars) by anchor word token for O(|desc|) whole-word mention matching."""
    by_token: Dict[str, List[Tuple[int, Dict[str, Any], Optional[re.Pattern]]]] = {}
    special: List[Tuple[int, Dict[str, Any], re.Pattern]] = []

    for idx, (other_name, other_repo) in enumerate(repo_by_name.items()):
        if len(other_name) < 3:
            continue
        word_parts = _WORD_TOKEN_RE.findall(other_name)
        if word_parts and other_name.startswith(word_parts[0]) and other_name.endswith(word_parts[-1]):
            if len(word_parts) == 1 and word_parts[0] == other_name:
                by_token.setdefault(other_name, []).append((idx, other_repo, None))
            else:
                anchor = max(word_parts, key=len)
                pat = re.compile(r"\b" + re.escape(other_name) + r"\b")
                by_token.setdefault(anchor, []).append((idx, other_repo, pat))
        else:
            special.append((idx, other_repo, re.compile(r"\b" + re.escape(other_name) + r"\b")))

    return by_token, special


class KnowledgeGraphBuilder:
    """Builds a structured knowledge graph representing repository relationships and architecture."""

    def __init__(self, min_shared_tech_threshold: int = 1):
        self.min_shared_tech_threshold = min_shared_tech_threshold

    def build_graph(
        self,
        repositories: List[Dict[str, Any]],
        clusters: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """
        Construct nodes and edges from repository metadata, dependencies, and cluster domains.
        """
        edges: List[Dict[str, Any]] = []

        repo_by_name: Dict[str, Dict[str, Any]] = {
            r["name"].lower(): r for r in repositories
        }
        repo_by_id: Dict[Any, Dict[str, Any]] = {
            r["id"]: r for r in repositories
        }

        in_degree: Dict[Any, int] = {r["id"]: 0 for r in repositories}
        out_degree: Dict[Any, int] = {r["id"]: 0 for r in repositories}
        connected_clusters: Dict[Any, Set[str]] = {r["id"]: set() for r in repositories}
        edge_keys_seen: Set[Tuple[Any, Any, str]] = set()

        def has_edge_pair(a_id: Any, b_id: Any, rel_type: str) -> bool:
            return (a_id, b_id, rel_type) in edge_keys_seen or (b_id, a_id, rel_type) in edge_keys_seen

        def add_edge(
            source_id: Any,
            target_id: Any,
            rel_type: str,
            label: str,
            description: str,
            weight: float = 1.0,
        ) -> None:
            if source_id == target_id:
                return
            edge_key = (source_id, target_id, rel_type)
            if edge_key in edge_keys_seen or (
                rel_type == "shares_tech" and (target_id, source_id, rel_type) in edge_keys_seen
            ):
                return

            edge_keys_seen.add(edge_key)
            src_cluster = repo_by_id[source_id].get("cluster_id", "general")
            tgt_cluster = repo_by_id[target_id].get("cluster_id", "general")
            is_cross = src_cluster != tgt_cluster

            edges.append({
                "source": source_id,
                "target": target_id,
                "type": rel_type,
                "label": label,
                "description": description,
                "weight": weight,
                "is_cross_cluster": is_cross,
                "source_cluster": src_cluster,
                "target_cluster": tgt_cluster,
            })

            out_degree[source_id] += 1
            in_degree[target_id] += 1
            if is_cross:
                connected_clusters[source_id].add(tgt_cluster)
                connected_clusters[target_id].add(src_cluster)

        self._add_dependency_mention_and_role_edges(repositories, repo_by_name, add_edge)
        self._add_shared_tech_edges(repositories, has_edge_pair, add_edge)
        self._add_fallback_affinity_edges(repositories, edges, has_edge_pair, add_edge)

        nodes = self._build_nodes(
            repositories, clusters, in_degree, out_degree, connected_clusters
        )
        connectivity_matrix, cross_cluster_count, intra_cluster_count = (
            self._build_connectivity_matrix(clusters, edges)
        )

        hubs = [n["name"] for n in nodes if n["is_hub"]]
        bridges = [n["name"] for n in nodes if n["is_bridge"]]

        return {
            "nodes": nodes,
            "edges": edges,
            "total_nodes": len(nodes),
            "total_edges": len(edges),
            "hub_repositories": hubs,
            "bridge_repositories": bridges,
            "cross_cluster_edges_count": cross_cluster_count,
            "intra_cluster_edges_count": intra_cluster_count,
            "cluster_connectivity_matrix": connectivity_matrix,
        }

    @staticmethod
    def _add_dependency_mention_and_role_edges(
        repositories: List[Dict[str, Any]],
        repo_by_name: Dict[str, Dict[str, Any]],
        add_edge: Callable[..., None],
    ) -> None:
        mention_by_token, special_mentions = _build_mention_index(repo_by_name)

        # Pre-filter static architectural target sets once in O(N) to avoid 5x O(N^2) scans
        core_api_gateways: List[Dict[str, Any]] = []
        core_non_gateways: List[Dict[str, Any]] = []
        sdk_client_repos: List[Dict[str, Any]] = []
        infra_targets: List[Dict[str, Any]] = []
        core_platform_repos: List[Dict[str, Any]] = []

        for r in repositories:
            r_name = r["name"].lower()
            r_cluster = r.get("cluster_id")
            if r_cluster == "core-platform":
                core_platform_repos.append(r)
                if "api" in r_name or "gateway" in r_name:
                    core_api_gateways.append(r)
                if "gateway" not in r_name:
                    core_non_gateways.append(r)
            if "sdk" in r_name or "client" in r_name:
                sdk_client_repos.append(r)
            if r_cluster in ("core-platform", "data-ai-analytics") and any(
                term in r_name for term in _INFRA_DEPLOY_KEYWORDS
            ):
                infra_targets.append(r)

        for repo in repositories:
            repo_id = repo["id"]
            repo_name = repo["name"].lower()
            repo_cluster = repo.get("cluster_id")
            repo_desc = (repo.get("description") or "").lower()

            for raw_dep in repo.get("dependencies", []):
                dep = raw_dep.lower()
                matched_target = repo_by_name.get(dep) or repo_by_name.get(dep.split("/")[-1])
                if matched_target and matched_target["id"] != repo_id:
                    add_edge(
                        source_id=repo_id,
                        target_id=matched_target["id"],
                        rel_type="depends_on",
                        label="Depends on",
                        description=f"{repo['name']} imports and depends on {matched_target['name']}.",
                        weight=2.5,
                    )

            if repo_desc:
                desc_tokens = set(_WORD_TOKEN_RE.findall(repo_desc))
                matched_mentions: List[Tuple[int, Dict[str, Any]]] = []
                for tok in desc_tokens:
                    for order_idx, other_repo, pat in mention_by_token.get(tok, ()):
                        if other_repo["id"] != repo_id and (pat is None or pat.search(repo_desc)):
                            matched_mentions.append((order_idx, other_repo))
                for order_idx, other_repo, pat in special_mentions:
                    if other_repo["id"] != repo_id and pat.search(repo_desc):
                        matched_mentions.append((order_idx, other_repo))
                matched_mentions.sort(key=lambda item: item[0])
                for _, other_repo in matched_mentions:
                    add_edge(
                        source_id=repo_id,
                        target_id=other_repo["id"],
                        rel_type="integrates_with",
                        label="Integrates with",
                        description=f"{repo['name']} references and integrates with {other_repo['name']}.",
                        weight=2.0,
                    )

            if "sdk" in repo_name or "client" in repo_name:
                for other in core_api_gateways:
                    if other["id"] != repo_id:
                        add_edge(
                            source_id=repo_id,
                            target_id=other["id"],
                            rel_type="interfaces_with",
                            label="Client SDK for",
                            description=f"{repo['name']} provides client bindings for {other['name']}.",
                            weight=1.8,
                        )

            if "gateway" in repo_name or "proxy" in repo_name:
                for other in core_non_gateways:
                    if other["id"] != repo_id:
                        add_edge(
                            source_id=repo_id,
                            target_id=other["id"],
                            rel_type="routes_to",
                            label="Routes API to",
                            description=f"{repo['name']} routes API requests to {other['name']}.",
                            weight=2.0,
                        )

            if repo_cluster == "frontend-applications":
                for other in sdk_client_repos:
                    if other["id"] != repo_id:
                        add_edge(
                            source_id=repo_id,
                            target_id=other["id"],
                            rel_type="depends_on",
                            label="Consumes SDK",
                            description=f"{repo['name']} uses {other['name']} for API integration.",
                            weight=2.0,
                        )

            if repo_cluster == "infrastructure-devops":
                for other in infra_targets:
                    if other["id"] != repo_id:
                        add_edge(
                            source_id=repo_id,
                            target_id=other["id"],
                            rel_type="provisions",
                            label="Provisions & Deploys",
                            description=f"{repo['name']} manages infrastructure and deployment for {other['name']}.",
                            weight=1.2,
                        )

            if repo_cluster == "utilities-libraries":
                for other in core_platform_repos:
                    if other["id"] != repo_id:
                        add_edge(
                            source_id=other["id"],
                            target_id=repo_id,
                            rel_type="depends_on",
                            label="Uses Shared Lib",
                            description=f"{other['name']} leverages common utilities from {repo['name']}.",
                            weight=1.5,
                        )

    def _add_shared_tech_edges(
        self,
        repositories: List[Dict[str, Any]],
        has_edge_pair: Callable[[Any, Any, str], bool],
        add_edge: Callable[..., None],
    ) -> None:
        repo_high_tech = [
            {tl for t in repo.get("tech_stack", []) if (tl := t.lower()) in _HIGH_VALUE_TECH}
            for repo in repositories
        ]
        total_repos = len(repositories)
        for i, repo_a in enumerate(repositories):
            tech_a = repo_high_tech[i]
            if not tech_a:
                continue
            for j in range(i + 1, total_repos):
                tech_b = repo_high_tech[j]
                if not tech_b:
                    continue
                common = tech_a.intersection(tech_b)
                if len(common) < self.min_shared_tech_threshold:
                    continue
                repo_b = repositories[j]
                if has_edge_pair(repo_a["id"], repo_b["id"], "depends_on"):
                    continue
                tech_list_str = ", ".join(sorted(common))
                add_edge(
                    source_id=repo_a["id"],
                    target_id=repo_b["id"],
                    rel_type="shares_tech",
                    label=f"Shared Tech ({tech_list_str})",
                    description=f"{repo_a['name']} and {repo_b['name']} both utilize {tech_list_str}.",
                    weight=1.0,
                )

    @staticmethod
    def _add_fallback_affinity_edges(
        repositories: List[Dict[str, Any]],
        edges: List[Dict[str, Any]],
        has_edge_pair: Callable[[Any, Any, str], bool],
        add_edge: Callable[..., None],
    ) -> None:
        total_repos = len(repositories)
        if len(edges) >= total_repos or total_repos <= 1:
            return
        edge_cap = total_repos * 2
        repo_langs = [(r.get("primary_language") or "").lower() for r in repositories]

        for i, repo_a in enumerate(repositories):
            if len(edges) >= edge_cap:
                break
            lang_a = repo_langs[i]
            cluster_a = repo_a.get("cluster_id")
            for j in range(i + 1, total_repos):
                if len(edges) >= edge_cap:
                    break
                repo_b = repositories[j]
                lang_b = repo_langs[j]
                cluster_b = repo_b.get("cluster_id")

                same_domain = cluster_a == cluster_b and cluster_a not in _GENERAL_CLUSTERS
                same_lang = bool(lang_a) and lang_a == lang_b and lang_a != "other"
                if not (same_domain or same_lang):
                    continue
                if has_edge_pair(repo_a["id"], repo_b["id"], "shares_tech") or has_edge_pair(
                    repo_a["id"], repo_b["id"], "depends_on"
                ):
                    continue

                reason = (
                    f"Shared {repo_a.get('primary_language')} stack"
                    if lang_a == lang_b
                    else f"Shared domain ({repo_a.get('cluster_name')})"
                )
                add_edge(
                    source_id=repo_a["id"],
                    target_id=repo_b["id"],
                    rel_type="shares_tech",
                    label=reason,
                    description=f"{repo_a['name']} and {repo_b['name']} share {reason.lower()}.",
                    weight=0.8,
                )

    @staticmethod
    def _build_nodes(
        repositories: List[Dict[str, Any]],
        clusters: List[Dict[str, Any]],
        in_degree: Dict[Any, int],
        out_degree: Dict[Any, int],
        connected_clusters: Dict[Any, Set[str]],
    ) -> List[Dict[str, Any]]:
        total_repos = len(repositories)
        cluster_lookup = {c["id"]: c for c in clusters}
        nodes: List[Dict[str, Any]] = []

        for repo in repositories:
            rid = repo["id"]
            in_deg = in_degree[rid]
            out_deg = out_degree[rid]
            total_deg = in_deg + out_deg
            centrality_score = round(total_deg / (total_repos - 1), 3) if total_repos > 1 else 0.0

            cluster_info = cluster_lookup.get(repo.get("cluster_id"), {})
            is_hub = (total_deg >= 4) or (centrality_score >= 0.35 and total_deg >= 2)
            is_bridge = len(connected_clusters[rid]) >= 2

            nodes.append({
                "id": rid,
                "name": repo.get("name", f"repo-{rid}"),
                "full_name": repo.get("full_name", repo.get("name", f"repo-{rid}")),
                "html_url": repo.get("html_url", f"https://github.com/{repo.get('name', '')}"),
                "description": repo.get("description", "No description provided."),
                "primary_language": repo.get("primary_language", "Other"),
                "topics": repo.get("topics", []),
                "tech_stack": repo.get("tech_stack", []),
                "stars": repo.get("stars", 0),
                "forks": repo.get("forks", 0),
                "open_issues": repo.get("open_issues", 0),
                "cluster_id": repo.get("cluster_id", "general"),
                "cluster_name": cluster_info.get("name", "General"),
                "cluster_color": cluster_info.get("color", "#3B82F6"),
                "in_degree": in_deg,
                "out_degree": out_deg,
                "total_degree": total_deg,
                "centrality_score": centrality_score,
                "is_hub": is_hub,
                "is_bridge": is_bridge,
            })
        return nodes

    @staticmethod
    def _build_connectivity_matrix(
        clusters: List[Dict[str, Any]],
        edges: List[Dict[str, Any]],
    ) -> Tuple[Dict[str, Dict[str, int]], int, int]:
        connectivity_matrix: Dict[str, Dict[str, int]] = {
            c1["id"]: {c2["id"]: 0 for c2 in clusters} for c1 in clusters
        }
        cross_cluster_count = 0
        intra_cluster_count = 0

        for e in edges:
            src_c = e["source_cluster"]
            tgt_c = e["target_cluster"]
            if src_c in connectivity_matrix and tgt_c in connectivity_matrix[src_c]:
                connectivity_matrix[src_c][tgt_c] += 1
            if e["is_cross_cluster"]:
                cross_cluster_count += 1
            else:
                intra_cluster_count += 1

        return connectivity_matrix, cross_cluster_count, intra_cluster_count
