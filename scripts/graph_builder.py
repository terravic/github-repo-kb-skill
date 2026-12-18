"""
Knowledge Graph Construction and Centrality Analysis Engine.

Generates nodes and relationships (intra-cluster and inter-cluster) between repositories,
calculates centrality metrics, detects architecture hubs, and produces clean edge descriptions
for any public GitHub organization, user, or repository collection.
"""

import bisect
from collections import defaultdict
import re
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Set, Tuple

_WORD_TOKEN_RE = re.compile(r"\w+")

_REL_DEPENDS_ON = "depends_on"
_REL_INTEGRATES_WITH = "integrates_with"
_REL_INTERFACES_WITH = "interfaces_with"
_REL_ROUTES_TO = "routes_to"
_REL_PROVISIONS = "provisions"
_REL_SHARES_TECH = "shares_tech"

_HIGH_VALUE_TECH = frozenset({
    "kafka", "redis", "postgresql", "postgres", "grpc", "rabbitmq",
    "docker", "kubernetes", "fastapi", "flask", "react",
})
_INFRA_DEPLOY_KEYWORDS = ("gateway", "pipeline", "auth", "server", "app")
_GENERAL_CLUSTERS = frozenset({"general", "general-utilities"})


class _MentionEntry(NamedTuple):
    order_idx: int
    repo: Dict[str, Any]
    pattern: Optional[re.Pattern]


def _build_mention_index(
    repo_by_name: Dict[str, Dict[str, Any]],
) -> Tuple[Dict[str, List[_MentionEntry]], List[_MentionEntry]]:
    """Index repo names (>=3 chars) by anchor word token for O(|desc|) whole-word mention matching."""
    by_token: Dict[str, List[_MentionEntry]] = defaultdict(list)
    special: List[_MentionEntry] = []

    for idx, (other_name, other_repo) in enumerate(repo_by_name.items()):
        if len(other_name) < 3:
            continue
        word_parts = _WORD_TOKEN_RE.findall(other_name)
        if word_parts and other_name.startswith(word_parts[0]) and other_name.endswith(word_parts[-1]):
            if len(word_parts) == 1 and word_parts[0] == other_name:
                by_token[other_name].append(_MentionEntry(idx, other_repo, None))
            else:
                anchor = max(word_parts, key=len)
                pat = re.compile(r"\b" + re.escape(other_name) + r"\b")
                by_token[anchor].append(_MentionEntry(idx, other_repo, pat))
        else:
            pat = re.compile(r"\b" + re.escape(other_name) + r"\b")
            special.append(_MentionEntry(idx, other_repo, pat))

    return dict(by_token), special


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

        repo_by_name: Dict[str, Dict[str, Any]] = {}
        for r in repositories:
            r_name = str(r.get("name") or "").lower()
            if r_name:
                repo_by_name[r_name] = r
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
                rel_type == _REL_SHARES_TECH and (target_id, source_id, rel_type) in edge_keys_seen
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
            r_name = str(r.get("name") or "").lower()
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
            repo_display_name = str(repo.get("name") or f"repo-{repo_id}")
            repo_name = repo_display_name.lower()
            repo_cluster = repo.get("cluster_id")
            repo_desc = str(repo.get("description") or "").lower()

            raw_deps = repo.get("dependencies")
            for raw_dep in raw_deps if isinstance(raw_deps, list) else ():
                if not isinstance(raw_dep, str):
                    continue
                dep = raw_dep.lower()
                matched_target = repo_by_name.get(dep) or repo_by_name.get(dep.split("/")[-1])
                if matched_target:
                    add_edge(
                        source_id=repo_id,
                        target_id=matched_target["id"],
                        rel_type=_REL_DEPENDS_ON,
                        label="Depends on",
                        description=f"{repo_display_name} imports and depends on {matched_target.get('name', matched_target['id'])}.",
                        weight=2.5,
                    )

            if repo_desc:
                desc_tokens = set(_WORD_TOKEN_RE.findall(repo_desc))
                matched_mentions: List[Tuple[int, Dict[str, Any]]] = []
                for tok in desc_tokens:
                    for entry in mention_by_token.get(tok, ()):
                        if entry.repo["id"] != repo_id and (
                            entry.pattern is None or entry.pattern.search(repo_desc)
                        ):
                            matched_mentions.append((entry.order_idx, entry.repo))
                for entry in special_mentions:
                    if entry.repo["id"] != repo_id and entry.pattern is not None and entry.pattern.search(repo_desc):
                        matched_mentions.append((entry.order_idx, entry.repo))
                matched_mentions.sort(key=lambda item: item[0])
                for _, other_repo in matched_mentions:
                    add_edge(
                        source_id=repo_id,
                        target_id=other_repo["id"],
                        rel_type=_REL_INTEGRATES_WITH,
                        label="Integrates with",
                        description=f"{repo_display_name} references and integrates with {other_repo.get('name', other_repo['id'])}.",
                        weight=2.0,
                    )

            role_specs = (
                (
                    "sdk" in repo_name or "client" in repo_name,
                    core_api_gateways,
                    _REL_INTERFACES_WITH,
                    "Client SDK for",
                    "{src} provides client bindings for {tgt}.",
                    1.8,
                    False,
                ),
                (
                    "gateway" in repo_name or "proxy" in repo_name,
                    core_non_gateways,
                    _REL_ROUTES_TO,
                    "Routes API to",
                    "{src} routes API requests to {tgt}.",
                    2.0,
                    False,
                ),
                (
                    repo_cluster == "frontend-applications",
                    sdk_client_repos,
                    _REL_DEPENDS_ON,
                    "Consumes SDK",
                    "{src} uses {tgt} for API integration.",
                    2.0,
                    False,
                ),
                (
                    repo_cluster == "infrastructure-devops",
                    infra_targets,
                    _REL_PROVISIONS,
                    "Provisions & Deploys",
                    "{src} manages infrastructure and deployment for {tgt}.",
                    1.2,
                    False,
                ),
                (
                    repo_cluster == "utilities-libraries",
                    core_platform_repos,
                    _REL_DEPENDS_ON,
                    "Uses Shared Lib",
                    "{src} leverages common utilities from {tgt}.",
                    1.5,
                    True,
                ),
            )
            for matches_role, targets, rel_type, label, desc_fmt, weight, reverse in role_specs:
                if not matches_role:
                    continue
                for other in targets:
                    src, tgt = (other, repo) if reverse else (repo, other)
                    add_edge(
                        source_id=src["id"],
                        target_id=tgt["id"],
                        rel_type=rel_type,
                        label=label,
                        description=desc_fmt.format(
                            src=src.get("name", src["id"]), tgt=tgt.get("name", tgt["id"])
                        ),
                        weight=weight,
                    )

    def _add_shared_tech_edges(
        self,
        repositories: List[Dict[str, Any]],
        has_edge_pair: Callable[[Any, Any, str], bool],
        add_edge: Callable[..., None],
    ) -> None:
        repo_high_tech: List[List[str]] = []
        tech_to_indices: Dict[str, List[int]] = defaultdict(list)
        for idx, repo in enumerate(repositories):
            raw_tech = repo.get("tech_stack")
            techs = sorted(
                {
                    tl
                    for t in (raw_tech if isinstance(raw_tech, list) else ())
                    if isinstance(t, str) and (tl := t.lower()) in _HIGH_VALUE_TECH
                }
            )
            repo_high_tech.append(techs)
            for tech in techs:
                tech_to_indices[tech].append(idx)

        threshold = self.min_shared_tech_threshold
        for i, repo_a in enumerate(repositories):
            tech_a = repo_high_tech[i]
            if not tech_a:
                continue
            shared_by_j: Dict[int, List[str]] = defaultdict(list)
            for tech in tech_a:
                peers = tech_to_indices[tech]
                start = bisect.bisect_right(peers, i)
                for j in peers[start:]:
                    shared_by_j[j].append(tech)

            for j in sorted(shared_by_j):
                common = shared_by_j[j]
                if len(common) < threshold:
                    continue
                repo_b = repositories[j]
                if has_edge_pair(repo_a["id"], repo_b["id"], _REL_DEPENDS_ON):
                    continue
                tech_list_str = ", ".join(common)
                add_edge(
                    source_id=repo_a["id"],
                    target_id=repo_b["id"],
                    rel_type=_REL_SHARES_TECH,
                    label=f"Shared Tech ({tech_list_str})",
                    description=f"{repo_a.get('name', repo_a['id'])} and {repo_b.get('name', repo_b['id'])} both utilize {tech_list_str}.",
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
        repo_langs = [str(r.get("primary_language") or "").lower() for r in repositories]

        by_cluster: Dict[str, List[int]] = defaultdict(list)
        by_lang: Dict[str, List[int]] = defaultdict(list)
        for idx, repo in enumerate(repositories):
            cid = repo.get("cluster_id")
            if cid and cid not in _GENERAL_CLUSTERS:
                by_cluster[cid].append(idx)
            lang = repo_langs[idx]
            if lang and lang != "other":
                by_lang[lang].append(idx)

        for i, repo_a in enumerate(repositories):
            if len(edges) >= edge_cap:
                break
            lang_a = repo_langs[i]
            cluster_a = repo_a.get("cluster_id")

            candidate_js: Set[int] = set()
            if cluster_a and cluster_a not in _GENERAL_CLUSTERS:
                c_peers = by_cluster[cluster_a]
                candidate_js.update(c_peers[bisect.bisect_right(c_peers, i):])
            if lang_a and lang_a != "other":
                l_peers = by_lang[lang_a]
                candidate_js.update(l_peers[bisect.bisect_right(l_peers, i):])

            for j in sorted(candidate_js):
                if len(edges) >= edge_cap:
                    break
                repo_b = repositories[j]
                if has_edge_pair(repo_a["id"], repo_b["id"], _REL_SHARES_TECH) or has_edge_pair(
                    repo_a["id"], repo_b["id"], _REL_DEPENDS_ON
                ):
                    continue

                same_lang = bool(lang_a) and lang_a == repo_langs[j] and lang_a != "other"
                reason = (
                    f"Shared {repo_a.get('primary_language')} stack"
                    if same_lang
                    else f"Shared domain ({repo_a.get('cluster_name')})"
                )
                add_edge(
                    source_id=repo_a["id"],
                    target_id=repo_b["id"],
                    rel_type=_REL_SHARES_TECH,
                    label=reason,
                    description=f"{repo_a.get('name', repo_a['id'])} and {repo_b.get('name', repo_b['id'])} share {reason.lower()}.",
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
