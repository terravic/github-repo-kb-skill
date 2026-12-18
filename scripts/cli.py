"""
Command-line interface, pipeline runner, and repository query engine for the github-repo-kb skill.
"""

import argparse
import json
import os
import sys
from typing import Any, Dict, List, NamedTuple, Optional

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from scripts.scanner import GitHubScanner
from scripts.clusterer import RepositoryClusterer
from scripts.graph_builder import KnowledgeGraphBuilder
from scripts.kb_generator import KnowledgeBaseGenerator
from scripts.dashboard_generator import DashboardGenerator
from scripts.query_engine import RepositoryQueryEngine
from scripts.security_utils import (
    MAX_CONFIG_BYTES,
    delete_user_data,
    export_user_data,
    is_within_dir,
    load_json_limited,
    normalize_token,
    redact_secrets,
    strip_control_chars,
    validate_config_schema,
    validate_max_repos,
    validate_path_safe,
)


def _display_path(path: Optional[str]) -> str:
    """Format paths inside the repository root as relative paths for console output."""
    if not path:
        return ""
    try:
        real_repo = os.path.realpath(REPO_ROOT)
        real_target = os.path.realpath(path)
        if is_within_dir(real_target, real_repo):
            return os.path.relpath(real_target, real_repo)
    except (ValueError, OSError):
        pass
    return os.path.basename(path) if os.path.isabs(path) else path


def _peek_config_secret(config_path: Optional[str]) -> Optional[str]:
    """Extract auth_token from a config file solely for error-redaction coverage."""
    if not config_path or not isinstance(config_path, str) or "\x00" in config_path:
        return None
    try:
        raw = load_json_limited(config_path, max_bytes=MAX_CONFIG_BYTES)
        if isinstance(raw, dict):
            return normalize_token(raw.get("auth_token"))
    except Exception:
        return None
    return None


def load_config(config_path: str) -> Dict[str, Any]:
    """Load and validate scanner configuration JSON file against strict schema and size limits."""
    safe_path = validate_path_safe(config_path, for_write=False)
    try:
        data = load_json_limited(safe_path, max_bytes=MAX_CONFIG_BYTES)
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"Configuration file not found: '{config_path}'") from exc
    return validate_config_schema(data)


def _resolve_kb_path(kb_path: Optional[str]) -> str:
    if kb_path is not None:
        safe_kb_path = validate_path_safe(kb_path, for_write=False)
        if not os.path.isfile(safe_kb_path):
            raise FileNotFoundError(
                f"Knowledge base file not found at '{kb_path}'. "
                "Please run a repository scan first to generate the knowledge base."
            )
        return safe_kb_path

    default_kb = validate_path_safe(os.path.join("output", "knowledge_base.json"), for_write=False)
    if os.path.isfile(default_kb):
        return default_kb
    sample_kb = os.path.join(REPO_ROOT, "examples", "sample_output", "knowledge_base.json")
    if os.path.isfile(sample_kb):
        return sample_kb
    raise FileNotFoundError(
        "Knowledge base file not found at 'output/knowledge_base.json'. "
        "Please run a repository scan first to generate the knowledge base."
    )


def query_knowledge_base(user_query: str, kb_path: Optional[str] = None) -> Dict[str, Any]:
    """
    Search a generated knowledge base for the best matching repository for a given query.
    Fails closed when an explicit kb_path is provided and does not exist.
    """
    if not isinstance(user_query, str) or not user_query.strip():
        raise ValueError("Query string must not be empty.")

    safe_kb_path = _resolve_kb_path(kb_path)

    engine = RepositoryQueryEngine(kb_path=safe_kb_path)
    result = engine.query(user_query)

    print(f"\nQuery: \"{strip_control_chars(user_query)}\"")
    print("-" * 60)
    if result.get("matched"):
        best = result["best_match"]
        print(f"Best Matched Repository: {strip_control_chars(best.get('name'))}")
        print(f"Confidence: {strip_control_chars(best.get('confidence'))} (Score: {best.get('match_score')})")
        print(f"Domain Cluster: {strip_control_chars(best.get('cluster_name'))}")
        print(f"Primary Language: {strip_control_chars(best.get('primary_language'))}")
        print(f"GitHub URL: {strip_control_chars(best.get('html_url'))}")
        print(f"Description: {strip_control_chars(best.get('description'))}")
        print(f"Why this repo fits: {strip_control_chars(best.get('justification'))}")

        candidates = result.get("candidates", [])
        if len(candidates) > 1:
            print("\nAlternative Candidates:")
            for cand in candidates[1:]:
                print(
                    f"- {strip_control_chars(cand.get('name'))} "
                    f"({strip_control_chars(cand.get('primary_language'))}, "
                    f"{strip_control_chars(cand.get('cluster_name'))}) - "
                    f"{strip_control_chars(cand.get('description'))}"
                )
    else:
        print(f"Result: {strip_control_chars(result.get('message'))}")

    print("-" * 60)
    return result


def _resolve_token(token: Optional[str], config: Dict[str, Any]) -> Optional[str]:
    cli_token = normalize_token(token)
    cfg_token = normalize_token(config.get("auth_token"))
    env_token = normalize_token(os.environ.get("GITHUB_TOKEN"))

    if cli_token:
        print(
            "[Security Warning] Passing a GitHub token via --token exposes it in process listings "
            "and shell history. Prefer setting the GITHUB_TOKEN environment variable instead.",
            file=sys.stderr,
        )
    elif cfg_token:
        print(
            "[Security Warning] Plaintext 'auth_token' detected in configuration file. "
            "Prefer setting the GITHUB_TOKEN environment variable and leaving 'auth_token' empty.",
            file=sys.stderr,
        )

    return cli_token or cfg_token or env_token


class _PipelineOptions(NamedTuple):
    token: Optional[str]
    max_repos: int
    include_forks: bool
    include_archived: bool
    generate_json: bool
    generate_markdown: bool
    generate_dashboard: bool
    output_dir: str
    custom_rules: List[Dict[str, Any]]


def _resolve_pipeline_options(
    config: Dict[str, Any],
    config_base_dir: str,
    *,
    output_dir: Optional[str],
    token: Optional[str],
    max_repos: Optional[int],
    include_forks: Optional[bool],
    include_archived: Optional[bool],
) -> _PipelineOptions:
    scan_opts = config.get("scan_options", {})
    out_cfg = config.get("output", {})

    raw_max_repos = scan_opts.get("max_repos", 100) if max_repos is None else max_repos
    resolved_max_repos = validate_max_repos(raw_max_repos)

    resolved_include_forks = (
        scan_opts.get("include_forks", False) if include_forks is None else include_forks
    )
    if not isinstance(resolved_include_forks, bool):
        raise ValueError("include_forks must be a boolean.")

    resolved_include_archived = (
        scan_opts.get("include_archived", True) if include_archived is None else include_archived
    )
    if not isinstance(resolved_include_archived, bool):
        raise ValueError("include_archived must be a boolean.")

    if output_dir is not None:
        resolved_out_dir = validate_path_safe(output_dir, for_write=True)
    else:
        resolved_out_dir = validate_path_safe(
            out_cfg.get("output_dir", "output"),
            base_dir=config_base_dir,
            must_be_within_base=True,
            for_write=True,
        )

    return _PipelineOptions(
        token=_resolve_token(token, config),
        max_repos=resolved_max_repos,
        include_forks=resolved_include_forks,
        include_archived=resolved_include_archived,
        generate_json=out_cfg.get("generate_json", True),
        generate_markdown=out_cfg.get("generate_markdown", True),
        generate_dashboard=out_cfg.get("generate_dashboard", True),
        output_dir=resolved_out_dir,
        custom_rules=config.get("clustering_rules", []),
    )


def _ingest_repositories(
    scanner: GitHubScanner,
    fixture_path: Optional[str],
    target_url: Optional[str],
    config: Dict[str, Any],
    config_base_dir: str,
    opts: _PipelineOptions,
) -> Dict[str, Any]:
    def _scan_url(url: str) -> Dict[str, Any]:
        print(f"Scanning public GitHub target: {strip_control_chars(url)}")
        return scanner.scan_online(
            url=url,
            include_forks=opts.include_forks,
            include_archived=opts.include_archived,
            max_repos=opts.max_repos,
        )

    if fixture_path is not None:
        safe_fixture = validate_path_safe(fixture_path, for_write=False)
        print(f"Loading offline synthetic dataset: {_display_path(safe_fixture)}")
        return scanner.load_fixture(safe_fixture)

    if target_url is not None:
        # Explicit GitHub URL: fail closed on invalid URL, SSRF, or API error
        return _scan_url(target_url)

    offline_fixture = config.get("scan_options", {}).get("offline_fixture")
    if offline_fixture:
        # Config specifies an offline fixture -- confine within config base directory
        safe_cfg_fixture = validate_path_safe(
            offline_fixture,
            base_dir=config_base_dir,
            must_be_within_base=True,
            for_write=False,
        )
        print(f"Loading configured offline dataset: {_display_path(safe_cfg_fixture)}")
        return scanner.load_fixture(safe_cfg_fixture)

    cfg_target = config.get("target_url")
    if cfg_target:
        return _scan_url(cfg_target)

    fallback_fixture = os.path.join(REPO_ROOT, "examples", "synthetic_sample_org.json")
    if os.path.isfile(fallback_fixture):
        print(f"No target URL specified. Loading sample demonstration dataset: {_display_path(fallback_fixture)}")
        return scanner.load_fixture(fallback_fixture)

    raise ValueError("No target GitHub URL or fixture specified. Please provide --url <github-address>.")


def run_pipeline(
    target_url: Optional[str] = None,
    config_path: Optional[str] = None,
    fixture_path: Optional[str] = None,
    output_dir: Optional[str] = None,
    token: Optional[str] = None,
    max_repos: Optional[int] = None,
    include_forks: Optional[bool] = None,
    include_archived: Optional[bool] = None,
    verbose: bool = False,
) -> Dict[str, Any]:
    """
    Executes the full scan, clustering, graph construction, and artifact generation pipeline
    for any public GitHub account (organization or user), single repository, or offline fixture.
    """
    del verbose  # Retained in public signature for backwards compatibility.
    config: Dict[str, Any] = {}
    config_base_dir = os.getcwd()
    if config_path is not None:
        config = load_config(config_path)
        config_base_dir = os.path.dirname(os.path.abspath(config_path.strip()))

    opts = _resolve_pipeline_options(
        config,
        config_base_dir,
        output_dir=output_dir,
        token=token,
        max_repos=max_repos,
        include_forks=include_forks,
        include_archived=include_archived,
    )

    print("[Step 1/5] Ingesting repository metadata...")
    scanner = GitHubScanner(token=opts.token)
    raw_result = _ingest_repositories(
        scanner=scanner,
        fixture_path=fixture_path,
        target_url=target_url,
        config=config,
        config_base_dir=config_base_dir,
        opts=opts,
    )

    repositories = raw_result.get("repositories", [])
    metadata = raw_result.get("metadata", {})
    if metadata.get("is_offline_fixture"):
        repositories = [
            r for r in repositories
            if (opts.include_forks or not r.get("is_fork", False))
            and (opts.include_archived or not r.get("is_archived", False))
        ][:opts.max_repos]
    total_repos = len(repositories)
    print(f"Successfully processed {total_repos} repositories.")

    if total_repos == 0:
        print("[Warning] No repositories found matching the filter criteria.")
        return {"status": "empty", "total_repos": 0}

    print("[Step 2/5] Performing domain clustering and taxonomy assignment...")
    clusters_data = RepositoryClusterer(custom_rules=opts.custom_rules).cluster_repositories(repositories)
    print(f"Categorized into {clusters_data.get('cluster_count', 0)} functional domains.")

    print("[Step 3/5] Building architecture knowledge graph and calculating centrality...")
    graph_data = KnowledgeGraphBuilder().build_graph(
        repositories=clusters_data.get("repositories", []),
        clusters=clusters_data.get("clusters", []),
    )
    print(f"Constructed {graph_data.get('total_nodes', 0)} nodes and {graph_data.get('total_edges', 0)} graph relationships.")
    print(f"Detected {len(graph_data.get('hub_repositories', []))} hub architectures and {graph_data.get('cross_cluster_edges_count', 0)} cross-domain links.")

    print("[Step 4/5] Generating structured Knowledge Base files (JSON, Markdown)...")
    kb_files: Dict[str, str] = {}
    if opts.generate_json or opts.generate_markdown:
        kb_files = KnowledgeBaseGenerator(output_dir=opts.output_dir).generate_all(
            metadata=metadata,
            clusters_data=clusters_data,
            graph_data=graph_data,
            generate_json=opts.generate_json,
            generate_markdown=opts.generate_markdown,
        )
        for key in ("knowledge_base_json", "knowledge_graph_json", "knowledge_base_md"):
            if kb_files.get(key):
                print(f"Created: {_display_path(kb_files[key])}")
    else:
        print("Skipped JSON and Markdown generation per output configuration.")

    print("[Step 5/5] Generating interactive summary dashboard...")
    dash_path = ""
    if opts.generate_dashboard:
        dash_path = DashboardGenerator(output_dir=opts.output_dir).generate(
            metadata=metadata,
            clusters_data=clusters_data,
            graph_data=graph_data,
        )
        print(f"Created interactive dashboard: {_display_path(dash_path)}")
    else:
        print("Skipped dashboard generation per output configuration.")

    print("\nKnowledge base and summary dashboard generation completed successfully.")
    return {
        "status": "success",
        "output_directory": opts.output_dir,
        "dashboard_path": dash_path,
        "knowledge_base_json": kb_files.get("knowledge_base_json", ""),
        "knowledge_base_md": kb_files.get("knowledge_base_md", ""),
        "knowledge_graph_json": kb_files.get("knowledge_graph_json", ""),
        "total_repositories": total_repos,
        "total_clusters": clusters_data.get("cluster_count", 0),
        "total_edges": graph_data.get("total_edges", 0),
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="github-repo-kb: Scans any public GitHub account (organization or user), clusters codebases into functional domains, builds architecture knowledge graphs, generates interactive dashboards, and provides repository search."
    )
    parser.add_argument(
        "--url", "-u",
        type=str,
        default=None,
        help="GitHub URL or owner handle for any public account (e.g. 'https://github.com/pallets', 'github.com/tiangolo', 'octocat')"
    )
    parser.add_argument(
        "--config", "-c",
        type=str,
        default=None,
        help="Path to configuration JSON file (default: scanner_config.json if present)"
    )
    parser.add_argument(
        "--fixture", "-f",
        type=str,
        default=None,
        help="Path to offline synthetic dataset JSON (for offline testing)"
    )
    parser.add_argument(
        "--output-dir", "-o",
        type=str,
        default=None,
        help="Directory to save generated artifacts (default: output/)"
    )
    parser.add_argument(
        "--token", "-t",
        type=str,
        default=None,
        help="GitHub Personal Access Token (prefer GITHUB_TOKEN environment variable to avoid exposing tokens in process listings)"
    )
    parser.add_argument(
        "--max-repos",
        type=int,
        default=None,
        help="Maximum repositories to scan (1-1000; defaults to config or 100)"
    )
    parser.add_argument(
        "--include-forks",
        action="store_true",
        default=None,
        help="Include forked repositories in scan"
    )
    parser.add_argument(
        "--query", "-q",
        type=str,
        default=None,
        help="Ask about a software need or program to find the best suited repository in the knowledge base"
    )
    parser.add_argument(
        "--kb",
        type=str,
        default=None,
        help="Path to knowledge_base.json for query resolution (default: <output-dir>/knowledge_base.json)"
    )
    parser.add_argument(
        "--erase-user",
        type=str,
        default=None,
        help="Permanently purge all stored records and output artifacts associated with a GitHub handle"
    )
    parser.add_argument(
        "--export-user",
        type=str,
        default=None,
        help="Export all stored records associated with a GitHub handle in JSON or CSV format"
    )
    parser.add_argument(
        "--export-format",
        type=str,
        choices=["json", "csv"],
        default="json",
        help="Output format for --export-user (default: json)"
    )
    parser.add_argument(
        "--verbose", "-v",
        action="store_true",
        help="Enable verbose output"
    )
    return parser


def _resolve_explicit_config_output_dir(
    config_path: str, *, for_write: bool, override_output_dir: Optional[str] = None
) -> Optional[str]:
    """Validate an explicit --config path and resolve its confined output_dir unless overridden."""
    cfg = load_config(config_path)
    if override_output_dir is not None:
        return override_output_dir
    config_base_dir = os.path.dirname(os.path.abspath(config_path.strip()))
    out_dir = cfg.get("output", {}).get("output_dir", "output")
    return validate_path_safe(
        out_dir,
        base_dir=config_base_dir,
        must_be_within_base=True,
        for_write=for_write,
    )


def _handle_query_command(
    args: argparse.Namespace, pipeline_kwargs: Dict[str, Any]
) -> None:
    if not args.query.strip():
        raise ValueError("Query string must not be empty.")
    resolved_kb = args.kb
    if args.url is not None or args.fixture is not None:
        res = run_pipeline(**pipeline_kwargs)
        if res.get("status") == "empty":
            raise ValueError("Scan produced 0 repositories; cannot run query.")
        if resolved_kb is None:
            if not res.get("knowledge_base_json"):
                raise FileNotFoundError(
                    "Knowledge base JSON was not generated (check output.generate_json configuration)."
                )
            resolved_kb = res["knowledge_base_json"]
    else:
        cfg_out_dir: Optional[str] = None
        if args.config is not None:
            cfg_out_dir = _resolve_explicit_config_output_dir(
                args.config,
                for_write=False,
                override_output_dir=args.output_dir if resolved_kb is None else "",
            )
        if resolved_kb is None and args.output_dir is not None:
            safe_out_dir = validate_path_safe(args.output_dir, for_write=False)
            resolved_kb = os.path.join(safe_out_dir, "knowledge_base.json")
        elif resolved_kb is None and cfg_out_dir:
            resolved_kb = os.path.join(cfg_out_dir, "knowledge_base.json")
    query_knowledge_base(args.query, kb_path=resolved_kb)


def main():
    args = _build_parser().parse_args()
    if args.config is not None:
        effective_config = args.config
    elif os.path.isfile("scanner_config.json"):
        effective_config = "scanner_config.json"
    else:
        effective_config = None

    pipeline_kwargs = dict(
        target_url=args.url,
        config_path=effective_config,
        fixture_path=args.fixture,
        output_dir=args.output_dir,
        token=args.token,
        max_repos=args.max_repos,
        include_forks=args.include_forks,
        verbose=args.verbose,
    )

    try:
        if args.erase_user is not None:
            erase_out_dir = (
                _resolve_explicit_config_output_dir(
                    args.config, for_write=True, override_output_dir=args.output_dir
                )
                if args.config is not None
                else args.output_dir
            )
            erase_res = delete_user_data(
                user_id=args.erase_user,
                output_dir="output" if erase_out_dir is None else erase_out_dir,
            )
            print(json.dumps(erase_res, indent=2))
            return

        if args.export_user is not None:
            export_out_dir = (
                _resolve_explicit_config_output_dir(
                    args.config, for_write=False, override_output_dir=args.output_dir
                )
                if args.config is not None
                else args.output_dir
            )
            export_res = export_user_data(
                user_id=args.export_user,
                output_dir="output" if export_out_dir is None else export_out_dir,
                fmt=args.export_format,
            )
            print(export_res["serialized"])
            return

        if args.query is not None:
            _handle_query_command(args, pipeline_kwargs)
            return

        run_pipeline(**pipeline_kwargs)
    except KeyboardInterrupt:
        print("\nOperation interrupted by user.", file=sys.stderr)
        sys.exit(130)
    except Exception as e:
        runtime_secrets = [args.token, _peek_config_secret(effective_config), os.environ.get("GITHUB_TOKEN")]
        print(f"\n[Error] Operation failed: {redact_secrets(e, runtime_secrets)}", file=sys.stderr)
        if args.verbose:
            import traceback
            print(redact_secrets(traceback.format_exc(), runtime_secrets), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
