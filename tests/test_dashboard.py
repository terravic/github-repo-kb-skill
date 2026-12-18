import os
import re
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
        with self.assertRaises(ValueError):
            DashboardGenerator._safe_json_for_script({"bad": float("nan")})
        with self.assertRaises(ValueError):
            DashboardGenerator._safe_json_for_script({"bad": float("inf")})

    def _run_node_probe(self, dash_path: str, probe_body: str, label: str) -> None:
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest(f"Node.js not available for {label}")
        preamble = r"""
const fs = require('fs');
const vm = require('vm');
const html = fs.readFileSync(process.argv[1], 'utf8');
const dataMatch = html.match(/<script id="kb-data" type="application\/json">([\s\S]*?)<\/script>/);
const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)];
const themeInitCode = scripts[0][1];
const appCode = scripts[scripts.length - 1][1];

const assert = (cond, msg) => { if (!cond) throw new Error('ASSERT FAILED: ' + msg); };
const assertEq = (a, b, msg) => {
  if (JSON.stringify(a) !== JSON.stringify(b)) {
    throw new Error(msg + ': got ' + JSON.stringify(a) + ', expected ' + JSON.stringify(b));
  }
};
"""
        proc = subprocess.run(
            [node_bin, "-e", preamble + probe_body, dash_path],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"{label} failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )

    def test_dashboard_js_runtime_behaviors_with_node(self):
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

  // 6. classifyClientRepos trims/rejects whitespace IDs; renderClusterCards matches string/numeric IDs
  const classified = ctx.classifyClientRepos('acme', [
    { id: '   ', name: 'blank-id-repo', language: 'Go' },
    { id: '  str-id  ', name: 'trimmed-id-repo', language: 'Go' },
  ]);
  assertEq(classified[0].id, 1, 'whitespace-only ID falls back to index');
  assertEq(classified[1].id, 'str-id', 'string ID trimmed');

  mkEl('cluster-cards-container');
  vm.runInContext(`
    KB_DATA = {
      clusters: [{ id: 'c1', name: 'Domain', description: 'd', color: '#3B82F6', repo_count: 1, total_stars: 1, repositories: ['1'] }],
      repositories: [{ id: 1, name: 'numeric-id-repo', primary_language: 'Go' }],
      graph: { nodes: [], links: [] }
    };
  `, ctx);
  ctx.renderClusterCards();
  assert(elements['cluster-cards-container'].innerHTML.includes('numeric-id-repo'), 'renderClusterCards matches string/number IDs');

  // 7. resetFiltersForDataset resets stale graph/table filters and matcher results
  mkEl('graph-edge-filter', { value: 'depends_on' });
  mkEl('graph-search', { value: 'stale' });
  elements['repo-table-search'].value = 'stale';
  elements['matcher-result-area'].innerHTML = '<div>stale match</div>';
  vm.runInContext(`
    activeClusterFilter = 'medical-healthcare';
    activeEdgeFilter = 'depends_on';
    activeSearchQuery = 'stale';
    activeMatrixPair = { src: 'a', tgt: 'b' };
  `, ctx);
  ctx.resetFiltersForDataset();
  assertEq(vm.runInContext('activeClusterFilter', ctx), 'all', 'activeClusterFilter reset');
  assertEq(vm.runInContext('activeEdgeFilter', ctx), 'all', 'activeEdgeFilter reset');
  assertEq(vm.runInContext('activeSearchQuery', ctx), '', 'activeSearchQuery reset');
  assertEq(vm.runInContext('activeMatrixPair', ctx), null, 'activeMatrixPair reset');
  assertEq(elements['graph-search'].value, '', 'graph-search DOM input reset');
  assertEq(elements['repo-table-search'].value, '', 'repo-table-search DOM input reset');
  assert(!elements['matcher-result-area'].innerHTML.includes('stale match'), 'stale matcher result cleared');

  // 8. copyRawJson falls back to execCommand when clipboard.writeText rejects asynchronously
  let execCopyCalled = false;
  let lastToast = '';
  mkEl('raw-json-viewer', { value: '{"ok":true}', select() {} });
  ctx.navigator = { clipboard: { writeText: () => Promise.reject(new Error('file:// blocked')) } };
  ctx.document.execCommand = (cmd) => { if (cmd === 'copy') { execCopyCalled = true; return true; } return false; };
  vm.runInContext('showToast = (m) => { __lastToast = m; };', Object.assign(ctx, { __lastToast: '' }));
  ctx.copyRawJson();
  await new Promise(resolve => setTimeout(resolve, 20));
  assert(execCopyCalled, 'copyRawJson fell back to document.execCommand on async rejection');
  assertEq(ctx.__lastToast, 'JSON copied to clipboard!', 'copyRawJson reported fallback copy success');
})().catch(err => { console.error(err); process.exit(1); });
"""
        self._run_node_probe(dash_path, js_probe, "Dashboard JS runtime assertions")

    def test_theme_selector_icon_only_and_system_mode_runtime(self):
        dash_path = self.generator.generate(
            {"owner": "theme-org", "input_url": "https://github.com/theme-org"},
            {"clusters": [], "repositories": []},
            {"nodes": [], "edges": [], "cluster_connectivity_matrix": {}},
        )
        paths_to_check = [
            dash_path,
            os.path.join(REPO_ROOT, "output", "dashboard.html"),
            os.path.join(REPO_ROOT, "examples", "sample_output", "dashboard.html"),
        ]
        for path in paths_to_check:
            with open(path, "r", encoding="utf-8") as f:
                html_out = f.read()
            self.assertNotIn('id="btn-toggle-theme"', html_out, path)
            self.assertIn('id="themeSelector"', html_out, path)
            style_match = re.search(r"<style>(.*?)</style>", html_out, re.DOTALL)
            self.assertIsNotNone(style_match, path)
            self.assertIn(':root[data-theme="light"]', style_match.group(1), path)
            self.assertIsNone(
                re.search(r'(?<!:root)(?<!html)\[data-theme="(?:light|dark)"\]', style_match.group(1)),
                f"{path}: bare [data-theme] CSS selector would match theme buttons",
            )
            for btn_id, mode in (
                ("themeBtnLight", "light"),
                ("themeBtnDark", "dark"),
                ("themeBtnSystem", "system"),
            ):
                m = re.search(rf'<button\b[^>]*id="{btn_id}"[^>]*>(.*?)</button>', html_out, re.DOTALL)
                self.assertIsNotNone(m, f"{path}: missing {btn_id}")
                self.assertIn(f'data-theme="{mode}"', m.group(0))
                self.assertIn("<svg", m.group(1))
                self.assertEqual(re.sub(r"<[^>]+>", "", m.group(1)).strip(), "", f"{path}: {btn_id} has visible text")

        js_probe = r"""
// 1. Anti-FOUC head script: default system, explicit stored, and storage failure fallback
function runAntiFouc(stored, prefersDark, throwOnStorage = false) {
  const rootAttrs = {};
  const ctx = {
    localStorage: {
      getItem: () => { if (throwOnStorage) throw new Error('blocked'); return stored; },
    },
    window: { matchMedia: () => ({ matches: prefersDark }) },
    document: { documentElement: { setAttribute: (k, v) => { rootAttrs[k] = String(v); } } },
  };
  vm.createContext(ctx);
  vm.runInContext(themeInitCode, ctx);
  return rootAttrs;
}
assertEq(runAntiFouc(null, true)['data-theme'], 'dark', 'Anti-FOUC default system dark');
assertEq(runAntiFouc(null, false)['data-theme'], 'light', 'Anti-FOUC default system light');
assertEq(runAntiFouc('light', true)['data-theme'], 'light', 'Anti-FOUC stored light overrides dark OS');
assertEq(runAntiFouc('dark', false)['data-theme'], 'dark', 'Anti-FOUC stored dark overrides light OS');
assertEq(runAntiFouc('invalid', false)['data-theme'], 'light', 'Anti-FOUC invalid value falls back to system');
assertEq(runAntiFouc('light', true, true)['data-theme'], 'dark', 'Anti-FOUC storage error falls back to system');

// 2. App controller: 3-way buttons, aria-pressed, active class, localStorage, live matchMedia change, graph refresh
const rootAttrs = {};
const store = {};
let storageThrows = false;
let prefersDark = false;
let mqListeners = [];

function mkBtn(id, theme) {
  const attrs = { 'data-theme': theme, 'aria-pressed': 'false' };
  const classes = new Set(['theme-selector-btn']);
  const listeners = {};
  return {
    id,
    attrs,
    classes,
    classList: {
      toggle(cls, force) { if (force) classes.add(cls); else classes.delete(cls); },
      contains(cls) { return classes.has(cls); },
    },
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return attrs[k] ?? null; },
    addEventListener(ev, fn) { (listeners[ev] = listeners[ev] || []).push(fn); },
    click() { (listeners.click || []).forEach(fn => fn()); },
  };
}

const btnLight = mkBtn('themeBtnLight', 'light');
const btnDark = mkBtn('themeBtnDark', 'dark');
const btnSystem = mkBtn('themeBtnSystem', 'system');
const selectorEl = {
  id: 'themeSelector',
  querySelectorAll: () => [btnLight, btnDark, btnSystem],
};
const elements = {
  'kb-data': { textContent: dataMatch[1] },
  themeSelector: selectorEl,
  themeBtnLight: btnLight,
  themeBtnDark: btnDark,
  themeBtnSystem: btnSystem,
  toast: { textContent: '', style: {} },
};

const appCtx = {
  console, URL, AbortController, setTimeout, clearTimeout,
  localStorage: {
    getItem(k) { if (storageThrows) throw new Error('denied'); return k in store ? store[k] : null; },
    setItem(k, v) { if (storageThrows) throw new Error('denied'); store[k] = String(v); },
  },
  window: {
    matchMedia: (q) => ({
      media: q,
      get matches() { return q === '(prefers-color-scheme: dark)' ? prefersDark : false; },
      addEventListener(ev, fn) { if (ev === 'change') mqListeners.push(fn); },
    }),
    addEventListener: () => {},
  },
  document: {
    documentElement: {
      setAttribute(k, v) { rootAttrs[k] = String(v); },
      getAttribute(k) { return rootAttrs[k] ?? null; },
    },
    getElementById: (id) => elements[id] || null,
    querySelectorAll: () => [],
    addEventListener: () => {},
  },
};
vm.createContext(appCtx);
vm.runInContext(appCode, appCtx);
vm.runInContext('updateSemanticZoom = () => { __zoomCount++; }; showToast = () => {};', Object.assign(appCtx, { __zoomCount: 0 }));

appCtx.initThemeController();
assertEq(rootAttrs['data-theme'], 'light', 'Init system with light OS');
assertEq(btnSystem.getAttribute('aria-pressed'), 'true', 'System button pressed by default');
assert(btnSystem.classList.contains('active'), 'System button has active class');
assertEq(btnLight.getAttribute('aria-pressed'), 'false', 'Light button not pressed');
assertEq(btnDark.getAttribute('aria-pressed'), 'false', 'Dark button not pressed');

// Live OS change in system mode updates theme & re-renders graph
prefersDark = true;
const prevZoom = appCtx.__zoomCount;
mqListeners.forEach(fn => fn({ matches: true }));
assertEq(rootAttrs['data-theme'], 'dark', 'Live OS dark change updates data-theme in system mode');
assert(appCtx.__zoomCount > prevZoom, 'Live OS change triggers graph semantic zoom refresh');

// Click Light button
btnLight.click();
assertEq(rootAttrs['data-theme'], 'light', 'Light click sets data-theme=light');
assertEq(store['github-repo-kb-theme'], 'light', 'Light persisted to localStorage');
assertEq(btnLight.getAttribute('aria-pressed'), 'true', 'Light button pressed');
assertEq(btnDark.getAttribute('aria-pressed'), 'false', 'Dark button unpressed');
assertEq(btnSystem.getAttribute('aria-pressed'), 'false', 'System button unpressed');

// OS change while in explicit Light mode does not override
prefersDark = true;
mqListeners.forEach(fn => fn({ matches: true }));
assertEq(rootAttrs['data-theme'], 'light', 'OS change ignored in explicit light mode');

// Click Dark button even when localStorage throws
storageThrows = true;
btnDark.click();
assertEq(rootAttrs['data-theme'], 'dark', 'Dark click works when storage throws');
assertEq(btnDark.getAttribute('aria-pressed'), 'true', 'Dark button pressed');
assert(btnDark.classList.contains('active'), 'Dark button active');
assert(!btnLight.classList.contains('active'), 'Light button no longer active');

// Switch back to System
storageThrows = false;
prefersDark = false;
btnSystem.click();
assertEq(rootAttrs['data-theme'], 'light', 'System click resolves current OS preference');
assertEq(store['github-repo-kb-theme'], 'system', 'System persisted to localStorage');
assertEq(btnSystem.getAttribute('aria-pressed'), 'true', 'System button pressed');
"""
        self._run_node_probe(dash_path, js_probe, "Theme selector runtime assertions")


if __name__ == "__main__":
    unittest.main()
