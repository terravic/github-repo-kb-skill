import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from scripts.dashboard_generator import DashboardGenerator


class TestDashboardGenerator(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.generator = DashboardGenerator(output_dir=self.temp_dir)

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_generate_dashboard_html(self):
        metadata = {"owner": "test-org", "input_url": "https://github.com/test-org"}
        clusters_data = {
            "clusters": [
                {
                    "id": "core-services",
                    "name": "Core Services",
                    "description": "Backend services",
                    "repo_count": 1,
                    "total_stars": 25,
                    "repositories": [1],
                }
            ],
            "repositories": [
                {
                    "id": 1,
                    "name": "sample-service",
                    "description": "Test description",
                    "primary_language": "Go",
                    "stars": 25,
                    "cluster_id": "core-services",
                    "cluster_name": "Core Services",
                    "cluster_color": "#3B82F6",
                }
            ],
        }
        graph_data = {
            "nodes": [
                {
                    "id": 1,
                    "name": "sample-service",
                    "cluster_id": "core-services",
                    "cluster_name": "Core Services",
                    "cluster_color": "#3B82F6",
                    "is_hub": True,
                    "is_bridge": False,
                }
            ],
            "edges": [],
            "cluster_connectivity_matrix": {},
            "hub_repositories": ["sample-service"],
            "bridge_repositories": [],
            "cross_cluster_edges_count": 0,
            "intra_cluster_edges_count": 0,
        }

        dash_path = self.generator.generate(metadata, clusters_data, graph_data)

        self.assertTrue(os.path.isfile(dash_path))
        with open(dash_path, "r", encoding="utf-8") as f:
            html = f.read()

        self.assertIn("<!DOCTYPE html>", html)
        self.assertIn("test-org", html)
        self.assertIn("d3.forceSimulation", html)
        self.assertIn("sample-service", html)
        self.assertIn('id="graph-label-mode"', html)
        self.assertIn('id="graph-spacing-mode"', html)
        self.assertIn('id="graph-zoom-level"', html)
        self.assertIn("computeClusterCenters", html)
        self.assertIn("updateSemanticZoom", html)
        self.assertIn("updateClusterRegions", html)
        self.assertIn("updateLinkPaths", html)

    def test_generate_multi_cluster_graph_dashboard(self):
        metadata = {"owner": "multi-org", "input_url": "https://github.com/multi-org"}
        clusters_data = {
            "clusters": [
                {
                    "id": "core",
                    "name": "Core Services",
                    "description": "Core backend",
                    "color": "#3B82F6",
                    "repo_count": 2,
                    "total_stars": 120,
                    "repositories": [1, 2],
                },
                {
                    "id": "frontend",
                    "name": "Frontend Apps",
                    "description": "Web portals",
                    "color": "#06B6D4",
                    "repo_count": 1,
                    "total_stars": 80,
                    "repositories": [3],
                },
            ],
            "repositories": [
                {"id": 1, "name": "api-gateway", "cluster_id": "core", "cluster_name": "Core Services", "cluster_color": "#3B82F6", "stars": 70},
                {"id": 2, "name": "user-service", "cluster_id": "core", "cluster_name": "Core Services", "cluster_color": "#3B82F6", "stars": 50},
                {"id": 3, "name": "web-console", "cluster_id": "frontend", "cluster_name": "Frontend Apps", "cluster_color": "#06B6D4", "stars": 80},
            ],
        }
        graph_data = {
            "nodes": [
                {"id": 1, "name": "api-gateway", "cluster_id": "core", "cluster_name": "Core Services", "cluster_color": "#3B82F6", "is_hub": True, "is_bridge": True, "total_degree": 2},
                {"id": 2, "name": "user-service", "cluster_id": "core", "cluster_name": "Core Services", "cluster_color": "#3B82F6", "is_hub": False, "is_bridge": False, "total_degree": 1},
                {"id": 3, "name": "web-console", "cluster_id": "frontend", "cluster_name": "Frontend Apps", "cluster_color": "#06B6D4", "is_hub": False, "is_bridge": True, "total_degree": 1},
            ],
            "edges": [
                {"source": 1, "target": 2, "type": "depends_on", "label": "Depends on", "is_cross_cluster": False, "source_cluster": "core", "target_cluster": "core", "weight": 2.0},
                {"source": 3, "target": 1, "type": "depends_on", "label": "Consumes API", "is_cross_cluster": True, "source_cluster": "frontend", "target_cluster": "core", "weight": 2.0},
            ],
            "cluster_connectivity_matrix": {"core": {"core": 1, "frontend": 0}, "frontend": {"core": 1, "frontend": 0}},
            "hub_repositories": ["api-gateway"],
            "bridge_repositories": ["api-gateway", "web-console"],
            "cross_cluster_edges_count": 1,
            "intra_cluster_edges_count": 1,
        }

        dash_path = self.generator.generate(metadata, clusters_data, graph_data)
        with open(dash_path, "r", encoding="utf-8") as f:
            html = f.read()

        self.assertIn("api-gateway", html)
        self.assertIn("web-console", html)
        self.assertIn("graph-zoom-bar", html)
        self.assertIn("recomputeGraphSpacing", html)

    def test_build_html_handles_null_metadata(self):
        dash_path = self.generator.generate(
            None,  # type: ignore[arg-type]
            {"clusters": [], "repositories": []},
            {"nodes": [], "edges": [], "cluster_connectivity_matrix": {}},
        )
        self.assertTrue(os.path.isfile(dash_path))
        with open(dash_path, "r", encoding="utf-8") as f:
            html_out = f.read()
        self.assertIn("Repository Architecture Dashboard", html_out)

    def test_dashboard_js_runtime_behaviors_with_node(self):
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("Node.js not available for dashboard JS runtime verification")

        metadata = {"owner": "live-org", "input_url": "https://github.com/live-org", "is_offline_fixture": False}
        clusters_data = {
            "clusters": [
                {
                    "id": "security-identity",
                    "name": "Security, Identity & Access",
                    "description": "Auth services",
                    "color": "#EC4899",
                    "repo_count": 1,
                    "total_stars": 50,
                    "repositories": [1],
                },
                {
                    "id": "life-sciences-bio",
                    "name": "Life Sciences & Bioinformatics",
                    "description": "Bio pipelines",
                    "color": "#14B8A6",
                    "repo_count": 2,
                    "total_stars": 120,
                    "repositories": [2, 3],
                },
            ],
            "repositories": [
                {
                    "id": 1,
                    "name": "2fa-auth-service",
                    "html_url": "https://github.com/live-org/2fa-auth-service",
                    "description": "OAuth2 authentication and RBAC token provider",
                    "primary_language": "Go",
                    "topics": ["oauth2", "identity"],
                    "tech_stack": ["Go"],
                    "stars": 50,
                    "cluster_id": "security-identity",
                    "cluster_name": "Security, Identity & Access",
                    "cluster_color": "#EC4899",
                },
                {
                    "id": 2,
                    "name": "10x-genomics-core",
                    "html_url": "https://github.com/live-org/10x-genomics-core",
                    "description": "High-performance C++ sequencing engine",
                    "primary_language": "C++",
                    "topics": ["genomics", "fhir"],
                    "tech_stack": ["C++"],
                    "stars": 100,
                    "cluster_id": "life-sciences-bio",
                    "cluster_name": "Life Sciences & Bioinformatics",
                    "cluster_color": "#14B8A6",
                },
                {
                    "id": 3,
                    "name": "main-container",
                    "html_url": "https://github.com/live-org/main-container",
                    "description": "Maintains plain container storage",
                    "primary_language": "Rust",
                    "topics": ["storage"],
                    "tech_stack": ["Rust"],
                    "stars": 20,
                    "cluster_id": "life-sciences-bio",
                    "cluster_name": "Life Sciences & Bioinformatics",
                    "cluster_color": "#14B8A6",
                },
            ],
        }
        graph_data = {
            "nodes": [
                {"id": 1, "name": "2fa-auth-service", "in_degree": 3, "out_degree": 2, "total_degree": 5, "centrality_score": 1.0, "is_hub": True, "is_bridge": False},
                {"id": 2, "name": "10x-genomics-core", "in_degree": 1, "out_degree": 1, "total_degree": 2, "centrality_score": 0.5, "is_hub": False, "is_bridge": True},
                {"id": 3, "name": "main-container", "in_degree": 0, "out_degree": 1, "total_degree": 1, "centrality_score": 0.25, "is_hub": False, "is_bridge": False},
            ],
            "edges": [],
            "cluster_connectivity_matrix": {},
            "hub_repositories": ["2fa-auth-service"],
            "bridge_repositories": ["10x-genomics-core"],
            "cross_cluster_edges_count": 0,
            "intra_cluster_edges_count": 0,
        }

        dash_path = self.generator.generate(metadata, clusters_data, graph_data)
        js_probe = r"""
const fs = require('fs');
const vm = require('vm');
const html = fs.readFileSync(process.argv[1], 'utf8');
const dataMatch = html.match(/<script id="kb-data" type="application\/json">([\s\S]*?)<\/script>/);
const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)];
const appCode = scripts[1][1];

const assert = (cond, msg) => { if (!cond) throw new Error('ASSERT FAILED: ' + msg); };
const assertEq = (a, b, msg) => {
  if (JSON.stringify(a) !== JSON.stringify(b)) {
    throw new Error(msg + ': got ' + JSON.stringify(a) + ', expected ' + JSON.stringify(b));
  }
};

const elements = {};
let tableRows = [];
const mkEl = (id, props = {}) => {
  const attrs = {};
  const el = {
    id, innerHTML: '', textContent: '', value: '', disabled: false, style: {}, children: [],
    classList: { add(){}, remove(){}, toggle(){ return true; } },
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return attrs[k] ?? null; },
    addEventListener(){}, querySelector(){ return null; }, querySelectorAll(){ return []; },
    ...props,
  };
  elements[id] = el;
  return el;
};

mkEl('kb-data', { textContent: dataMatch[1] });
mkEl('repo-table-body');
mkEl('repo-table-search', { value: '' });
mkEl('table-cluster-filter', { value: 'all' });
mkEl('matcher-query-input', { value: '' });
mkEl('matcher-result-area');
mkEl('scan-target-input', { value: '' });
mkEl('btn-scan-address');
mkEl('active-target-display');
mkEl('toast');

let fetchedUrls = [];
let mockFetchImpl = async () => ({ status: 404, json: async () => ({}) });

const ctx = {
  console, URL, AbortController, setTimeout, clearTimeout,
  window: { matchMedia: () => ({ matches: false }), addEventListener: () => {} },
  document: {
    getElementById: (id) => elements[id] || null,
    querySelectorAll: (sel) => (sel === '#repo-table-body tr' ? tableRows : []),
    addEventListener: () => {},
  },
  fetch: async (url, opts) => { fetchedUrls.push(url); return mockFetchImpl(url, opts); },
};
vm.createContext(ctx);
vm.runInContext(appCode, ctx);
vm.runInContext('refreshAllViews = () => { renderRepoTable(); }; showToast = () => {};', ctx);

// 1. Repository Catalog reads connections & roles from graph.nodes and supports topic filtering
ctx.renderRepoTable();
const tbodyHtml = elements['repo-table-body'].innerHTML;
assert(tbodyHtml.includes('<td>5</td>'), 'Expected connections=5 from graph.nodes');
assert(tbodyHtml.includes('badge-hub'), 'Expected [HUB] badge from graph.nodes');
assert(tbodyHtml.includes('badge-bridge'), 'Expected [BRIDGE] badge from graph.nodes');
assert(tbodyHtml.includes('data-topics="genomics fhir"'), 'Expected data-topics on row');

const mkRow = (name, cluster, lang, topics, stars, conns) => {
  const attrs = { 'data-name': name, 'data-cluster': cluster, 'data-lang': lang, 'data-topics': topics };
  return {
    style: { display: '' },
    children: [
      { textContent: name },
      { textContent: cluster },
      { textContent: lang },
      { textContent: String(stars) },
      { textContent: String(conns) },
      { textContent: '-' },
    ],
    getAttribute: (k) => attrs[k] || '',
  };
};
tableRows = [
  mkRow('2fa-auth-service', 'security-identity', 'go', 'oauth2 identity', 50, 5),
  mkRow('10x-genomics-core', 'life-sciences-bio', 'c++', 'genomics fhir', 100, 2),
];
elements['repo-table-search'].value = 'fhir';
ctx.filterRepoTable();
assertEq(tableRows[0].style.display, 'none', 'Non-matching topic hidden');
assertEq(tableRows[1].style.display, '', 'Matching topic visible');

// sortTable: column 0 sorts digit-prefixed names lexicographically (first click toggles default col 0 to desc, second to asc)
const mockTbody = {
  querySelectorAll: () => tableRows,
  appendChild: (r) => { mockTbody._appended.push(r.children[0].textContent); },
  _appended: [],
};
elements['repo-data-table'] = {
  querySelector: () => mockTbody,
  querySelectorAll: () => [],
};
ctx.sortTable(0);
assertEq(mockTbody._appended, ['2fa-auth-service', '10x-genomics-core'], 'Digit-prefixed names sort lexicographically desc');
mockTbody._appended = [];
ctx.sortTable(0);
assertEq(mockTbody._appended, ['10x-genomics-core', '2fa-auth-service'], 'Digit-prefixed names sort lexicographically asc');
// Numeric Stars column (3) sorts numerically (50 before 100)
mockTbody._appended = [];
ctx.sortTable(3);
assertEq(mockTbody._appended, ['2fa-auth-service', '10x-genomics-core'], 'Stars column sorts numerically asc');

// 2. Matcher SYNONYMS, C++, and word-boundary protection
elements['matcher-query-input'].value = 'login';
ctx.executeMatcherQuery();
assert(elements['matcher-result-area'].innerHTML.includes('2fa-auth-service'), 'login synonym matches auth repo');

elements['matcher-query-input'].value = 'C++';
ctx.executeMatcherQuery();
assert(elements['matcher-result-area'].innerHTML.includes('10x-genomics-core'), 'C++ matches C++ repo');

elements['matcher-query-input'].value = 'ai';
ctx.executeMatcherQuery();
assert(elements['matcher-result-area'].innerHTML.includes('[NO MATCH]'), 'ai does not false-match maintains/main-container');

// 3. URL parser parity
assertEq(ctx.parseClientGitHubTarget('https://user:secret@github.com/pallets'), null, 'userinfo rejected');
assertEq(ctx.parseClientGitHubTarget('https://github.com:8443/pallets'), null, 'nonstandard port rejected');
assertEq(ctx.parseClientGitHubTarget('https://github.com/ORGS/pallets/repositories'), { owner: 'pallets', repoName: null }, 'ORGS/repositories');
assertEq(ctx.parseClientGitHubTarget('pallets/flask.py'), { owner: 'pallets', repoName: 'flask.py' }, 'dotted repo');
assertEq(ctx.parseClientGitHubTarget('https://github.com/pallets/flask.git'), { owner: 'pallets', repoName: 'flask' }, '.git strip');

// 4. processClientRepos: null safety, word boundaries, matrix, top_languages, bounded edges, hub sync
const rawList = [null, undefined].concat(Array.from({ length: 30 }, (_, i) => ({
  id: i + 1,
  name: i === 0 ? 'main-container' : (i % 2 === 0 ? 'patient-service-' + i : 'billing-service-' + i),
  description: i === 0 ? 'Maintains plain container' : 'Service ' + i,
  language: 'Python',
  topics: i === 0 ? ['FHIR'] : [],
  stargazers_count: 10 + i,
  html_url: 'https://github.com/acme/repo-' + i,
})));
ctx.processClientRepos('acme', 'https://github.com/acme', rawList);
const liveKb = vm.runInContext('KB_DATA', ctx);
assertEq(liveKb.repositories.length, 30, 'null entries filtered');
assertEq(liveKb.repositories[0].cluster_id, 'medical-healthcare', 'FHIR topic overrides substring ai');
assert(liveKb.graph.links.length <= 60, 'bounded links <= 60');
assert(Object.keys(liveKb.graph.connectivity_matrix).length > 0, 'connectivity_matrix populated');
assert(liveKb.clusters.every(c => c.top_languages.length > 0), 'top_languages populated');
assertEq(liveKb.graph.nodes.filter(n => n.is_hub).map(n => n.name), liveKb.graph.hub_repositories, 'is_hub synced');

// 5. Single-repo 404 does not fall through to /orgs/ and synthetic preset differs from current
(async () => {
  fetchedUrls = [];
  mockFetchImpl = async () => ({ status: 404, json: async () => ({}) });
  elements['scan-target-input'].value = 'https://github.com/pallets/missing-repo';
  await ctx.scanAddressInput();
  assertEq(fetchedUrls, ['https://api.github.com/repos/pallets/missing-repo'], 'No org scan fallthrough');

  ctx.onPresetChange('synthetic');
  const synthKb = vm.runInContext('KB_DATA', ctx);
  assertEq(synthKb.metadata.owner, 'sample-platform', 'synthetic preset distinct from live-org');
  assertEq(synthKb.repositories.length, 16, 'synthetic preset loads 16 repos');

  ctx.onPresetChange('current');
  const currKb = vm.runInContext('KB_DATA', ctx);
  assertEq(currKb.metadata.owner, 'live-org', 'current preset restores live-org');
})().catch(err => { console.error(err); process.exit(1); });
"""
        proc = subprocess.run(
            [node_bin, "-e", js_probe, dash_path],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Dashboard JS runtime assertions failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )


if __name__ == "__main__":
    unittest.main()
