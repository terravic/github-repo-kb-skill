"""
Repository Query and Semantic Matcher Engine.

Analyzes user software requests against a scanned repository knowledge base to identify
the best-suited repository or determine that no repository matches the query.
"""

import os
import re
from typing import Any, Dict, List, NamedTuple, Optional, Set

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

# Semantic synonym mappings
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


class _ScoredRepo(NamedTuple):
    score: float
    repo: Dict[str, Any]
    reasons: List[str]
    matched_specific: int


def _compile_word_pattern(term: str) -> re.Pattern:
    return re.compile(r"(?:^|[^a-z0-9_])" + re.escape(term) + r"(?:$|[^a-z0-9_])")


def _word_match(term: str, text: str) -> bool:
    """Match a keyword on token boundaries, supporting symbols like 'c++' and 'c#'."""
    return bool(_compile_word_pattern(term).search(text))


def _confidence_label(score: float) -> str:
    if score >= 6.0:
        return "High"
    if score >= 3.5:
        return "Moderate"
    return "Low"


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

        if knowledge_base is not None:
            self._set_kb(knowledge_base)
        elif kb_path and os.path.isfile(kb_path):
            self.load_kb_file(kb_path)

    def _set_kb(self, kb_data: Dict[str, Any]) -> None:
        self.kb = kb_data
        self.repositories = self.kb.get("repositories", [])
        self.clusters = self.kb.get("clusters", [])

        # Auto-cluster if loaded from raw fixture lacking cluster assignments
        if self.repositories and (not self.clusters or not self.repositories[0].get("cluster_name")):
            cluster_res = RepositoryClusterer().cluster_repositories(self.repositories)
            self.repositories = cluster_res.get("repositories", [])
            self.clusters = cluster_res.get("clusters", [])

    def load_kb_file(self, kb_path: str) -> None:
        """Load knowledge base from a JSON file path."""
        safe_path = validate_path_safe(kb_path, for_write=False)
        loaded = load_json_limited(safe_path, max_bytes=MAX_JSON_DATA_BYTES)
        if not isinstance(loaded, dict):
            raise ValueError("Knowledge base JSON root must be an object.")
        self._set_kb(loaded)

    @staticmethod
    def _score_repository(
        repo: Dict[str, Any],
        cleaned_query: str,
        search_terms: List[str],
        term_patterns: Dict[str, re.Pattern],
    ) -> Optional[_ScoredRepo]:
        score = 0.0
        reasons: List[str] = []
        matched_specific_count = 0

        repo_name = repo.get("name", "").lower()
        repo_desc = (repo.get("description") or "").lower()
        readme = (repo.get("readme_summary") or "").lower()
        lang = (repo.get("primary_language") or "").lower()
        topics = {t.lower() for t in repo.get("topics", [])}
        tech_stack = {t.lower() for t in repo.get("tech_stack", [])}
        cluster_name = (repo.get("cluster_name") or "").lower()
        name_parts = set(repo_name.split("-") + repo_name.split("_") + [repo_name])

        if len(cleaned_query) > 5 and (cleaned_query in repo_desc or cleaned_query in repo_name):
            score += 8.0
            reasons.append("Exact phrase match in repository title or description")

        for term in search_terms:
            is_generic = term in GENERIC_TERMS
            term_matched = False
            synonyms = SYNONYMS.get(term, set())

            if term in name_parts:
                score += 2.0 if is_generic else 6.0
                reasons.append(f"Repository name includes '{term}'")
                term_matched = True
            elif (matched_syn := next((s for s in synonyms if s in name_parts), None)) is not None:
                score += 1.5 if is_generic else 5.0
                reasons.append(f"Repository name matches '{matched_syn}' (related to '{term}')")
                term_matched = True
            elif len(term) >= 3 and term in repo_name:
                score += 1.0 if is_generic else 3.5
                reasons.append(f"Repository name contains keyword '{term}'")
                term_matched = True

            if term in topics:
                score += 1.5 if is_generic else 5.0
                reasons.append(f"Topic tag matches '{term}'")
                term_matched = True
            elif (matched_syn := next((s for s in synonyms if s in topics), None)) is not None:
                score += 1.0 if is_generic else 4.0
                reasons.append(f"Topic tag matches '{matched_syn}' (related to '{term}')")
                term_matched = True

            if term in tech_stack:
                score += 1.5 if is_generic else 4.0
                reasons.append(f"Tech stack includes '{term}'")
                term_matched = True
            elif (matched_syn := next((s for s in synonyms if s in tech_stack), None)) is not None:
                score += 1.0 if is_generic else 3.5
                reasons.append(f"Tech stack includes '{matched_syn}' (related to '{term}')")
                term_matched = True

            if term == lang:
                score += 4.0
                reasons.append(f"Primary programming language is '{term.title()}'")
                term_matched = True

            term_pat = term_patterns[term]
            if term_pat.search(repo_desc):
                score += 1.0 if is_generic else 3.5
                reasons.append(f"Description mentions '{term}'")
                term_matched = True
            elif (
                matched_syn := next((s for s in synonyms if term_patterns[s].search(repo_desc)), None)
            ) is not None:
                score += 0.5 if is_generic else 2.5
                reasons.append(f"Description mentions '{matched_syn}' (related to '{term}')")
                term_matched = True

            if term_pat.search(readme):
                score += 0.5 if is_generic else 2.0
                reasons.append(f"Readme mentions '{term}'")
                term_matched = True

            if term_pat.search(cluster_name):
                score += 0.5 if is_generic else 2.0
                reasons.append(f"Belongs to domain '{term}'")
                term_matched = True

            if term_matched and not is_generic:
                matched_specific_count += 1

        if score <= 0:
            return None
        return _ScoredRepo(score, repo, list(dict.fromkeys(reasons)), matched_specific_count)

    def query(self, user_query: str, top_k: int = 3, min_score_threshold: float = 3.5) -> Dict[str, Any]:
        """
        Evaluate user query against all repositories in the knowledge base.
        Returns match status, best suited repository, candidates, and reasoning.
        """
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

        # Precompile word-boundary patterns once for all unique query terms and synonyms
        term_patterns: Dict[str, re.Pattern] = {}
        for term in search_terms:
            if term not in term_patterns:
                term_patterns[term] = _compile_word_pattern(term)
            for syn in SYNONYMS.get(term, ()):
                if syn not in term_patterns:
                    term_patterns[syn] = _compile_word_pattern(syn)

        specific_terms = [t for t in search_terms if t not in GENERIC_TERMS]
        scored_results: List[_ScoredRepo] = []
        for repo in self.repositories:
            scored = self._score_repository(repo, cleaned_query, search_terms, term_patterns)
            if scored is not None:
                scored_results.append(scored)

        if specific_terms:
            scored_results = [r for r in scored_results if r.matched_specific > 0]

        scored_results.sort(key=lambda r: r.score, reverse=True)

        if not scored_results or scored_results[0].score < min_score_threshold:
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

        candidates = [
            {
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
            for item in scored_results[:top_k]
        ]

        best = scored_results[0]
        confidence = _confidence_label(best.score)
        best_match_payload = {
            "name": best.repo.get("name"),
            "html_url": best.repo.get("html_url"),
            "description": best.repo.get("description"),
            "primary_language": best.repo.get("primary_language"),
            "cluster_name": best.repo.get("cluster_name"),
            "stars": best.repo.get("stars", 0),
            "topics": best.repo.get("topics", []),
            "tech_stack": best.repo.get("tech_stack", []),
            "match_score": round(best.score, 2),
            "confidence": confidence,
            "justification": (
                f"Repository '{best.repo.get('name')}' is best suited because: "
                + "; ".join(best.reasons[:3])
                + "."
            ),
            "reasons": best.reasons,
        }

        return {
            "matched": True,
            "query": user_query,
            "message": f"Found best-suited repository: '{best.repo.get('name')}' ({confidence} confidence).",
            "best_match": best_match_payload,
            "candidates": candidates,
        }
