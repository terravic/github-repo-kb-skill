"""
Repository Query and Semantic Matcher Engine.

Analyzes user software requests against a scanned repository knowledge base to identify
the best-suited repository or determine that no repository matches the query.
"""

from functools import lru_cache
import heapq
import os
import re
from typing import Any, Dict, FrozenSet, List, NamedTuple, Optional, Set, Tuple

from scripts.clusterer import RepositoryClusterer
from scripts.security_utils import MAX_JSON_DATA_BYTES, load_json_limited, validate_path_safe


GENERIC_TERMS: Set[str] = {
    "service", "engine", "system", "app", "application", "platform",
    "manager", "data", "tool", "module", "base", "core", "handler", "worker"
}

STOP_WORDS: Set[str] = {
    "a", "an", "the", "in", "on", "of", "for", "to", "with", "and", "or",
    "is", "are", "do", "does", "have", "has", "want", "need", "looking",
    "find", "which", "repo", "repository", "software", "program", "code",
    "project", "i", "we", "can", "should", "me", "there", "any", "best",
    "tell", "show", "give", "help", "about", "handling", "suited"
}

SYNONYMS: Dict[str, Set[str]] = {
    "auth": {"authentication", "oauth", "oauth2", "oidc", "login", "identity", "jwt", "rbac", "security", "sso"},
    "authentication": {"auth", "oauth", "oauth2", "oidc", "login", "identity", "jwt", "security"},
    "login": {"auth", "authentication", "oauth", "identity", "session", "signin"},
    "sdk": {"client", "library", "bindings", "api-client"},
    "client": {"sdk", "library", "frontend", "ui"},
    "ui": {"frontend", "portal", "dashboard", "interface", "react", "vue", "web"},
    "dashboard": {"ui", "portal", "frontend", "console", "admin"},
    "database": {"db", "sql", "postgres", "postgresql", "redis", "warehouse", "store"},
    "stream": {"streaming", "kafka", "pipeline", "queue", "events", "real-time"},
    "streaming": {"stream", "kafka", "pipeline", "events", "real-time"},
    "ai": {"ml", "model", "llm", "embeddings", "rag", "neural", "deep-learning"},
    "ml": {"ai", "model", "inference", "prediction", "anomaly"},
    "infra": {"infrastructure", "terraform", "kubernetes", "k8s", "helm", "devops", "deploy"},
    "infrastructure": {"infra", "terraform", "kubernetes", "k8s", "helm", "devops", "cloud"},
    "docs": {"documentation", "spec", "guide", "tutorial", "rfc", "openapi"},
    "documentation": {"docs", "spec", "guide", "reference"},
}

_QUERY_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_\-\.\+#]*")
_EMPTY_FROZENSET: FrozenSet[str] = frozenset()


class _ScoredRepo(NamedTuple):
    score: float
    repo: Dict[str, Any]
    reasons: List[str]
    matched_specific: int


class _IndexedRepo(NamedTuple):
    repo: Dict[str, Any]
    name: str
    desc: str
    readme: str
    lang: str
    topics: FrozenSet[str]
    tech_stack: FrozenSet[str]
    cluster_name: str
    name_parts: FrozenSet[str]


def _index_repo(repo: Dict[str, Any]) -> _IndexedRepo:
    repo_name = str(repo.get("name") or "").lower()
    raw_topics = repo.get("topics")
    raw_tech = repo.get("tech_stack")
    return _IndexedRepo(
        repo=repo,
        name=repo_name,
        desc=str(repo.get("description") or "").lower(),
        readme=str(repo.get("readme_summary") or "").lower(),
        lang=str(repo.get("primary_language") or "").lower(),
        topics=frozenset(
            str(t).lower()
            for t in (raw_topics if isinstance(raw_topics, list) else ())
            if isinstance(t, (str, int)) and not isinstance(t, bool)
        ),
        tech_stack=frozenset(
            str(t).lower()
            for t in (raw_tech if isinstance(raw_tech, list) else ())
            if isinstance(t, (str, int)) and not isinstance(t, bool)
        ),
        cluster_name=str(repo.get("cluster_name") or "").lower(),
        name_parts=frozenset((*repo_name.split("-"), *repo_name.split("_"), repo_name)),
    )


@lru_cache(maxsize=256)
def _compile_word_pattern(term: str) -> re.Pattern:
    return re.compile(r"(?:^|[^a-z0-9_])" + re.escape(term) + r"(?:$|[^a-z0-9_])")


@lru_cache(maxsize=64)
def _compile_synonym_group_pattern(synonyms: Tuple[str, ...]) -> re.Pattern:
    return re.compile(
        r"(?:^|[^a-z0-9_])(" + "|".join(re.escape(s) for s in synonyms) + r")(?:$|[^a-z0-9_])"
    )


_SORTED_SYNONYMS: Dict[str, Tuple[FrozenSet[str], re.Pattern]] = {
    term: (frozenset(syns), _compile_synonym_group_pattern(tuple(sorted(syns))))
    for term, syns in SYNONYMS.items()
    if syns
}


def _first_shared(synonyms: FrozenSet[str], field_set: FrozenSet[str]) -> Optional[str]:
    if not synonyms or synonyms.isdisjoint(field_set):
        return None
    return min(synonyms & field_set)


def _confidence_label(score: float) -> str:
    if score >= 6.0:
        return "High"
    if score >= 3.5:
        return "Moderate"
    return "Low"


def _format_candidate(item: _ScoredRepo) -> Dict[str, Any]:
    return {
        "id": item.repo.get("id"),
        "name": item.repo.get("name"),
        "html_url": item.repo.get("html_url"),
        "description": item.repo.get("description"),
        "primary_language": item.repo.get("primary_language"),
        "cluster_name": item.repo.get("cluster_name"),
        "stars": item.repo.get("stars", 0),
        "match_score": round(item.score, 2),
        "confidence": _confidence_label(item.score),
        "reasons": item.reasons,
    }


def _no_match_response(user_query: str, message: str, **extra: Any) -> Dict[str, Any]:
    return {
        "matched": False,
        "query": user_query,
        "message": message,
        "best_match": None,
        "candidates": [],
        **extra,
    }


class RepositoryQueryEngine:
    """Matches user capability queries against repository metadata and returns ranked recommendations."""

    def __init__(self, knowledge_base: Optional[Dict[str, Any]] = None, kb_path: Optional[str] = None):
        self.kb: Dict[str, Any] = {}
        self.repositories: List[Dict[str, Any]] = []
        self.clusters: List[Dict[str, Any]] = []
        self._indexed_repos: List[_IndexedRepo] = []
        self._indexed_source_id: int = -1

        if knowledge_base is not None:
            self._set_kb(knowledge_base)
        elif kb_path is not None:
            self.load_kb_file(kb_path)

    def _set_kb(self, kb_data: Dict[str, Any]) -> None:
        if not isinstance(kb_data, dict):
            raise ValueError("Knowledge base JSON root must be an object.")
        self.kb = kb_data
        raw_repos = self.kb.get("repositories")
        self.repositories = [r for r in raw_repos if isinstance(r, dict)] if isinstance(raw_repos, list) else []
        raw_clusters = self.kb.get("clusters")
        self.clusters = raw_clusters if isinstance(raw_clusters, list) else []

        # Auto-cluster if loaded from raw fixture lacking cluster assignments
        if self.repositories and (not self.clusters or not self.repositories[0].get("cluster_name")):
            cluster_res = RepositoryClusterer().cluster_repositories(self.repositories)
            self.repositories = cluster_res.get("repositories", [])
            self.clusters = cluster_res.get("clusters", [])

        self._rebuild_repo_index()

    def _rebuild_repo_index(self) -> None:
        self._indexed_repos = [_index_repo(r) for r in self.repositories]
        self._indexed_source_id = id(self.repositories)

    def load_kb_file(self, kb_path: str) -> None:
        """Load knowledge base from a JSON file path."""
        safe_path = validate_path_safe(kb_path, for_write=False)
        loaded = load_json_limited(safe_path, max_bytes=MAX_JSON_DATA_BYTES)
        if not isinstance(loaded, dict):
            raise ValueError("Knowledge base JSON root must be an object.")
        self._set_kb(loaded)

    @staticmethod
    def _score_indexed_repo(
        indexed: _IndexedRepo,
        cleaned_query: str,
        search_terms: List[str],
        term_patterns: Dict[str, re.Pattern],
        require_specific: bool = False,
    ) -> Optional[_ScoredRepo]:
        score = 0.0
        reasons: List[str] = []
        matched_specific_count = 0

        if len(cleaned_query) > 5 and (cleaned_query in indexed.desc or cleaned_query in indexed.name):
            score += 8.0
            reasons.append("Exact phrase match in repository title or description")

        for term in search_terms:
            is_generic = term in GENERIC_TERMS
            term_matched = False
            syn_entry = _SORTED_SYNONYMS.get(term)
            synonyms = syn_entry[0] if syn_entry else _EMPTY_FROZENSET
            syn_pat = syn_entry[1] if syn_entry else None

            if term in indexed.name_parts:
                score += 2.0 if is_generic else 6.0
                reasons.append(f"Repository name includes '{term}'")
                term_matched = True
            elif (matched_syn := _first_shared(synonyms, indexed.name_parts)) is not None:
                score += 1.5 if is_generic else 5.0
                reasons.append(f"Repository name matches '{matched_syn}' (related to '{term}')")
                term_matched = True
            elif len(term) >= 3 and term in indexed.name:
                score += 1.0 if is_generic else 3.5
                reasons.append(f"Repository name contains keyword '{term}'")
                term_matched = True

            for field_set, exact_w, syn_w, exact_tpl, syn_tpl in (
                (
                    indexed.topics,
                    1.5 if is_generic else 5.0,
                    1.0 if is_generic else 4.0,
                    "Topic tag matches '{term}'",
                    "Topic tag matches '{syn}' (related to '{term}')",
                ),
                (
                    indexed.tech_stack,
                    1.5 if is_generic else 4.0,
                    1.0 if is_generic else 3.5,
                    "Tech stack includes '{term}'",
                    "Tech stack includes '{syn}' (related to '{term}')",
                ),
            ):
                if term in field_set:
                    score += exact_w
                    reasons.append(exact_tpl.format(term=term))
                    term_matched = True
                elif (matched_syn := _first_shared(synonyms, field_set)) is not None:
                    score += syn_w
                    reasons.append(syn_tpl.format(syn=matched_syn, term=term))
                    term_matched = True

            if term == indexed.lang:
                score += 4.0
                reasons.append(f"Primary programming language is '{term.title()}'")
                term_matched = True

            term_pat = term_patterns[term]
            if indexed.desc:
                if term_pat.search(indexed.desc):
                    score += 1.0 if is_generic else 3.5
                    reasons.append(f"Description mentions '{term}'")
                    term_matched = True
                elif syn_pat is not None and (syn_match := syn_pat.search(indexed.desc)) is not None:
                    score += 0.5 if is_generic else 2.5
                    reasons.append(
                        f"Description mentions '{syn_match.group(1)}' (related to '{term}')"
                    )
                    term_matched = True

            if indexed.readme and term_pat.search(indexed.readme):
                score += 0.5 if is_generic else 2.0
                reasons.append(f"Readme mentions '{term}'")
                term_matched = True

            if indexed.cluster_name and term_pat.search(indexed.cluster_name):
                score += 0.5 if is_generic else 2.0
                reasons.append(f"Belongs to domain '{term}'")
                term_matched = True

            if term_matched and not is_generic:
                matched_specific_count += 1

        if score <= 0 or (require_specific and matched_specific_count == 0):
            return None
        return _ScoredRepo(score, indexed.repo, list(dict.fromkeys(reasons)), matched_specific_count)

    @classmethod
    def _score_repository(
        cls,
        repo: Dict[str, Any],
        cleaned_query: str,
        search_terms: List[str],
        term_patterns: Dict[str, re.Pattern],
    ) -> Optional[_ScoredRepo]:
        return cls._score_indexed_repo(_index_repo(repo), cleaned_query, search_terms, term_patterns)

    def query(self, user_query: str, top_k: int = 3, min_score_threshold: float = 3.5) -> Dict[str, Any]:
        """
        Evaluate user query against all repositories in the knowledge base.
        Returns match status, best suited repository, candidates, and reasoning.
        """
        if not isinstance(user_query, str):
            return _no_match_response(
                "",
                "Query string is empty. Please describe the program or software capability you are looking for.",
            )
        cleaned_query = user_query.strip().lower()
        if not cleaned_query:
            return _no_match_response(
                user_query,
                "Query string is empty. Please describe the program or software capability you are looking for.",
            )

        if not self.repositories:
            return _no_match_response(
                user_query,
                "No repositories are loaded in the knowledge base.",
            )

        # Preserve tokens with trailing '+'/'#' such as c++ and c#
        raw_tokens = [tok.rstrip(".-") for tok in _QUERY_TOKEN_RE.findall(cleaned_query)]
        search_terms = [t for t in raw_tokens if t and t not in STOP_WORDS and len(t) > 1]

        if not search_terms:
            return _no_match_response(
                user_query,
                "No specific keywords found in query. Please describe specific functionality or technology.",
            )

        if (
            self._indexed_source_id != id(self.repositories)
            or len(self._indexed_repos) != len(self.repositories)
        ):
            self._rebuild_repo_index()

        term_patterns = {term: _compile_word_pattern(term) for term in set(search_terms)}
        require_specific = any(t not in GENERIC_TERMS for t in search_terms)

        scored_results: List[_ScoredRepo] = []
        for indexed in self._indexed_repos:
            scored = self._score_indexed_repo(
                indexed,
                cleaned_query,
                search_terms,
                term_patterns,
                require_specific=require_specific,
            )
            if scored is not None:
                scored_results.append(scored)

        effective_top_k = max(top_k, 1)
        top_results = heapq.nlargest(effective_top_k, scored_results, key=lambda r: r.score)

        if not top_results or top_results[0].score < min_score_threshold:
            available_domains = [
                c["name"].strip()
                for c in self.clusters
                if isinstance(c, dict) and isinstance(c.get("name"), str) and c["name"].strip()
            ]
            domain_list_str = ", ".join(available_domains) if available_domains else "None"
            return _no_match_response(
                user_query,
                (
                    f"No repository in this organization can answer your need for '{user_query}'. "
                    f"The scanned organization contains repositories across these domains: {domain_list_str}."
                ),
                available_domains=available_domains,
            )

        candidates = [_format_candidate(item) for item in top_results[:effective_top_k]]
        best = top_results[0]
        best_candidate = candidates[0] if candidates else _format_candidate(best)
        confidence = best_candidate["confidence"]
        best_match_payload = {
            **{k: v for k, v in best_candidate.items() if k != "id"},
            "topics": best.repo.get("topics", []),
            "tech_stack": best.repo.get("tech_stack", []),
            "justification": (
                f"Repository '{best.repo.get('name')}' is best suited because: "
                + "; ".join(best.reasons[:3])
                + "."
            ),
        }

        return {
            "matched": True,
            "query": user_query,
            "message": f"Found best-suited repository: '{best.repo.get('name')}' ({confidence} confidence).",
            "best_match": best_match_payload,
            "candidates": candidates,
        }
