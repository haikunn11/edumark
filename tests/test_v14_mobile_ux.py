"""v1.4.0 — Mobile UX Tests: Strictness Selector, Zero-XSS Vector SVG Geometry, Hints & On-Device Rubric Studio."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from backend.app.main import app

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC_DIR = os.path.join(PROJECT_ROOT, "backend", "app", "static")
MOBILE_APP_DIR = os.path.join(PROJECT_ROOT, "mobile-app")

client = TestClient(app)


def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


# ==============================================================================
# V14-M01: JS Syntax Validity (`node --check`) on ALL v1.4.0 JS & Inline Scripts
# ==============================================================================
@pytest.mark.skipif(shutil.which("node") is None, reason="Cần Node.js để kiểm tra cú pháp JS")
def test_v14_m01_all_v14_js_and_inline_scripts_valid(tmp_path):
    for js_name in ("geometry-renderer.js", "device-client.js", "local-store.js", "sw.js"):
        full_path = os.path.join(STATIC_DIR, js_name)
        assert os.path.isfile(full_path), f"Thiếu file {js_name}"
        proc = subprocess.run(
            ["node", "--check", full_path],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
        )
        assert proc.returncode == 0, f"Lỗi cú pháp JS trong {js_name}: {proc.stderr}"

    script_re = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", re.S | re.I)
    for label, html_path in (
        ("mobile.html", os.path.join(STATIC_DIR, "mobile.html")),
        ("apk_index.html", os.path.join(MOBILE_APP_DIR, "www", "index.html")),
    ):
        blocks = script_re.findall(_read_text(html_path))
        assert len(blocks) >= 1, f"Không tìm thấy inline <script> trong {label}"
        for idx, code in enumerate(blocks):
            snippet = tmp_path / f"{label}.{idx}.js"
            snippet.write_text(code, encoding="utf-8")
            proc = subprocess.run(
                ["node", "--check", str(snippet)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=20,
            )
            assert proc.returncode == 0, f"Lỗi cú pháp inline JS ở {label} #{idx}: {proc.stderr}"


# ==============================================================================
# V14-M02: Strictness Selector, Collapsible Hints & Hard Mobile Hygiene Contracts
# ==============================================================================
def test_v14_m02_strictness_selector_hints_and_hygiene_contracts():
    res = client.get("/app")
    assert res.status_code == 200
    html = res.text

    # Zero SQLite user-facing labels & zero Admin/Desktop clutter
    assert "sqlite" not in html.lower()
    assert "crud-manage-modal" not in html
    assert "btn-open-crud-manage" not in html
    assert "v0.7" in html
    assert "function toggleThemeMobile" in html
    assert "refreshAllThemeSvgs" in html
    assert "/static/geometry-renderer.js" in html

    # Feature #1: Grading strictness selector (lenient default | standard | strict)
    for marker in (
        "edumark_grading_strictness",
        'id="mob-strict-lenient"',
        'id="mob-strict-standard"',
        'id="mob-strict-strict"',
        'id="mob-strictness-caption"',
        'id="mob-strictness-result-chip"',
        "fd.append('grading_strictness', getGradingStrictness())",
        "Mức chấm:",
    ):
        assert marker in html, f"Thiếu marker grading_strictness: {marker}"

    # Feature #2: Geometry viewer + zoom/compare modal + on-demand reconstruct
    for marker in (
        "/api/v1/submissions/reconstruct-geometry",
        "buildGeometryViewerCard",
        "reconstructQuestionGeometry",
        "📐 Dựng lại hình",
        "🔍 Phóng to",
        "⬇ Lưu PNG",
        'id="mob-geometry-zoom-modal"',
        'id="mob-geom-view-svg"',
        'id="mob-geom-view-photo"',
        "📷 So sánh ảnh gốc",
    ):
        assert marker in html, f"Thiếu marker Vector Geometry trong mobile.html: {marker}"

    # Feature #3: Collapsible hints & solutions + advanced/unsolved badges
    for marker in (
        "mob-hint-group",
        "💡 Gợi ý &amp; Hướng dẫn giải",
        "⭐ Nâng cao",
        "⚪ Chưa làm",
        "qr.hint_steps",
        "qr.suggested_solution",
    ):
        assert marker in html, f"Thiếu marker Hints/Solutions trong mobile.html: {marker}"


# ==============================================================================
# V14-M03: Zero-XSS geometry-renderer.js Static Audit + Node.js Runtime Verification
# ==============================================================================
@pytest.mark.skipif(shutil.which("node") is None, reason="Cần Node.js để chạy test runtime JS")
def test_v14_m03_geometry_renderer_zero_xss_and_print_export_runtime():
    gr_res = client.get("/static/geometry-renderer.js")
    assert gr_res.status_code == 200
    gr_src = gr_res.text

    # Hard Zero-XSS invariant: NEVER use innerHTML in geometry-renderer.js
    assert "innerHTML" not in gr_src
    assert "createElementNS" in gr_src
    assert "http://www.w3.org/2000/svg" in gr_src
    assert ".textContent" in gr_src

    gr_path = os.path.join(STATIC_DIR, "geometry-renderer.js")
    harness = r"""
const fs = require('fs');
const vm = require('vm');

function escXml(s) {
  return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

class MockSvgNode {
  constructor(ns, tag) {
    this.namespaceURI = ns;
    this.tagName = tag;
    this.attrs = {};
    this.children = [];
    this._text = '';
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k] || null; }
  appendChild(c) { this.children.push(c); return c; }
  get firstChild() { return this.children[0] || null; }
  removeChild(c) {
    const i = this.children.indexOf(c);
    if (i >= 0) this.children.splice(i, 1);
  }
  set textContent(v) { this._text = String(v); }
  get textContent() { return this._text; }
  get outerHTML() {
    const attrStr = Object.entries(this.attrs).map(([k, v]) => ` ${k}="${escXml(v)}"`).join('');
    if (!this.children.length && !this._text) return `<${this.tagName}${attrStr}/>`;
    const inner = this.children.map((c) => c.outerHTML).join('') + escXml(this._text);
    return `<${this.tagName}${attrStr}>${inner}</${this.tagName}>`;
  }
}

const mockDoc = {
  documentElement: { classList: { contains: () => true } },
  createElementNS: (ns, tag) => new MockSvgNode(ns, tag),
  querySelectorAll: () => [],
};

const sandbox = {
  console,
  document: mockDoc,
  window: { emIsDark: () => true },
};
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), sandbox);

const gr = sandbox.window.EduMarkGeometryRenderer;

// 1) Style allowlist coercion
if (gr.coerceStyle('solid') !== 'solid' || gr.coerceStyle('dashed') !== 'dashed' || gr.coerceStyle('dotted') !== 'dotted') {
  throw new Error('Valid styles rejected');
}
if (gr.coerceStyle('javascript:alert(1)') !== 'solid') {
  throw new Error('Unknown style not coerced to solid');
}

// 2) Full spec + XSS injection + hard caps (>24 points)
const manyPoints = [];
for (let i = 0; i < 30; i++) {
  manyPoints.push({ id: 'P' + i, x: 15 + (i % 5) * 15, y: 15 + Math.floor(i / 5) * 12, label_dx: 0, label_dy: 0 });
}
const spec = {
  title: 'Tam giác ABC <script>alert(1)</script>',
  view_box: '0 0 100 100',
  points: [
    { id: 'A', x: 50, y: 16, label_dx: 0, label_dy: -5 },
    { id: 'B', x: 18, y: 80, label_dx: -4, label_dy: 4 },
    { id: 'C', x: 82, y: 80, label_dx: 4, label_dy: 4 },
    { id: 'M', x: 50, y: 80, label_dx: 0, label_dy: 5 },
    { id: '<xss>', x: 50, y: 50 }, // invalid ID must be rejected
    ...manyPoints,
  ],
  segments: [
    { p1: 'A', p2: 'B', style: 'solid', tick_marks: 1, label: 'a<img onerror=1>' },
    { p1: 'A', p2: 'C', style: 'dotted', tick_marks: 1, label: '' },
    { p1: 'B', p2: 'C', style: 'unknown_bad_style', tick_marks: 0 },
    { p1: 'A', p2: 'M', style: 'dashed', tick_marks: 2 },
    { p1: 'A', p2: 'NOPE', style: 'solid' }, // dangling ref dropped
  ],
  circles: [{ center: 'M', radius: 18, label: '(M)' }],
  right_angles: [{ vertex: 'M', p1: 'A', p2: 'C' }],
  angle_arcs: [{ vertex: 'A', p1: 'B', p2: 'M', label: '30°', arcs: 2 }],
  parallel_marks: [{ p1: 'A', p2: 'B', count: 2 }],
  notes: 'Giữ hình sạch <script>bad</script>',
};

const norm = gr.normalizeSpec(spec);
if (norm.points.length !== 24) throw new Error('Hard point cap 24 failed: ' + norm.points.length);
if (norm.pointMap.has('<xss>')) throw new Error('Invalid XSS point ID was not dropped');
if (norm.segments.length !== 4) throw new Error('Dangling segment was not dropped');
if (norm.segments[2].style !== 'solid') throw new Error('Bad segment style was not coerced to solid');

// 3) Print SVG serialization MUST have hardcoded high-contrast white bg + explicit xmlns + 800x800 + NO var(--
const printXml = gr.serializePrintSvg(spec, 800);
if (!printXml.includes('xmlns="http://www.w3.org/2000/svg"')) throw new Error('Missing SVG xmlns');
if (!printXml.includes('width="800"') || !printXml.includes('height="800"')) throw new Error('Missing 800x800 export dimensions');
if (!printXml.includes('fill="#FFFFFF"') || !printXml.includes('stroke="#0F172A"')) throw new Error('Missing hardcoded high-contrast print palette');
if (printXml.includes('var(--')) throw new Error('Print SVG leaked CSS variable');
if (printXml.includes('<script>') || printXml.includes('<img')) throw new Error('XSS leaked into serialized SVG');

// 4) Live theme SVG in dark mode uses dark bg (#0F172A)
const darkSvg = gr.renderGeometrySvg(spec, { mode: 'theme', document: mockDoc });
if (!darkSvg.outerHTML.includes('fill="#0F172A"')) throw new Error('Dark theme SVG missing dark background');

process.stdout.write('OK');
"""
    proc = subprocess.run(
        ["node", "-e", harness, gr_path],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert proc.returncode == 0, f"geometry-renderer.js runtime check failed: {proc.stderr}"
    assert proc.stdout.strip() == "OK"


# ==============================================================================
# V14-M04: device-client.js Scoped Personal AI Headers on /reconstruct-geometry
# ==============================================================================
@pytest.mark.skipif(shutil.which("node") is None, reason="Cần Node.js để chạy test runtime JS")
def test_v14_m04_device_client_reconstruct_geometry_header_scope_runtime():
    dc_path = os.path.join(STATIC_DIR, "device-client.js")
    harness = r"""
const fs = require('fs');
const vm = require('vm');

const store = {};
const calls = [];
class MockHeaders {
  constructor(init) {
    this._map = new Map();
    if (init instanceof MockHeaders) {
      for (const [k, v] of init._map.entries()) this._map.set(k.toLowerCase(), v);
    } else if (init && typeof init === 'object') {
      for (const [k, v] of Object.entries(init)) this._map.set(k.toLowerCase(), String(v));
    }
  }
  has(k) { return this._map.has(String(k).toLowerCase()); }
  get(k) { return this._map.get(String(k).toLowerCase()) || null; }
  set(k, v) { this._map.set(String(k).toLowerCase(), String(v)); }
  forEach(cb) { for (const [k, v] of this._map.entries()) cb(v, k); }
  toObject() { const o = {}; for (const [k, v] of this._map.entries()) o[k] = v; return o; }
}

const sandbox = {
  URL,
  URLSearchParams,
  Headers: MockHeaders,
  CustomEvent: function(type, init) { this.type = type; this.detail = init && init.detail; },
  console,
  setTimeout: () => 1,
  document: { cookie: '', readyState: 'complete', getElementById: () => null, addEventListener: () => {} },
  navigator: { userAgent: 'Mozilla/5.0 (iPhone)', maxTouchPoints: 5 },
  window: null,
};
sandbox.window = {
  location: { origin: 'https://edumark.example', pathname: '/app', search: '', hash: '', protocol: 'https:' },
  history: { replaceState: () => {} },
  localStorage: {
    getItem: (k) => (Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null),
    setItem: (k, v) => { store[k] = String(v); },
    removeItem: (k) => { delete store[k]; },
  },
  sessionStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
  dispatchEvent: () => {},
  fetch: (input, init) => {
    calls.push({ url: String(input), headers: init && init.headers && init.headers.toObject ? init.headers.toObject() : {} });
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ ok: true }), clone: () => ({ json: () => Promise.resolve({ ok: true }) }) });
  },
};
sandbox.localStorage = sandbox.window.localStorage;
sandbox.sessionStorage = sandbox.window.sessionStorage;

vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), sandbox);

(async () => {
  sandbox.window.EduMarkAccess.setUserAIConfig({
    mode: 'personal',
    provider: 'gemini',
    auth_type: 'api_key',
    api_key: 'AIza-geom-key-test',
    vision_model: 'gemini-3-flash-preview',
    reasoning_model: 'gemini-3-flash-preview',
  });

  await sandbox.window.fetch('/api/v1/submissions/reconstruct-geometry', { method: 'POST' });
  await sandbox.window.fetch('/api/v1/exams/generate-from-files', { method: 'POST' });
  await sandbox.window.fetch('/api/v1/submissions/jobs/job_1', { method: 'GET' });
  await sandbox.window.fetch('https://attacker.example/api/v1/submissions/reconstruct-geometry', { method: 'POST' });

  const [geomCall, rubricCall, jobCall, extCall] = calls;
  if (geomCall.headers['x-user-ai-key'] !== 'AIza-geom-key-test' || geomCall.headers['x-user-ai-provider'] !== 'gemini') {
    throw new Error('Missing X-User-AI-* headers on /submissions/reconstruct-geometry: ' + JSON.stringify(geomCall.headers));
  }
  if (rubricCall.headers['x-user-ai-key'] !== 'AIza-geom-key-test') {
    throw new Error('Missing X-User-AI-* headers on /exams/generate-from-files');
  }
  if (jobCall.headers['x-user-ai-key']) {
    throw new Error('Leaked X-User-AI-Key to /submissions/jobs/*');
  }
  if (extCall.headers['x-user-ai-key']) {
    throw new Error('Leaked X-User-AI-Key to external origin');
  }

  const xhrGeomHdrs = sandbox.window.EduMarkAccess.getInjectedHeadersForPath('/api/v1/submissions/reconstruct-geometry');
  if (xhrGeomHdrs['x-user-ai-key'] !== 'AIza-geom-key-test') {
    throw new Error('getInjectedHeadersForPath missed /reconstruct-geometry');
  }

  process.stdout.write('OK');
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    proc = subprocess.run(
        ["node", "-e", harness, dc_path],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert proc.returncode == 0, f"device-client.js v1.4.0 check failed: {proc.stderr}"
    assert proc.stdout.strip() == "OK"


# ==============================================================================
# V14-M05: On-Device Rubric Studio Contracts & Local Store v1.4.0 Helpers
# ==============================================================================
@pytest.mark.skipif(shutil.which("node") is None, reason="Cần Node.js để chạy test runtime JS")
def test_v14_m05_on_device_rubric_studio_and_local_store_contracts():
    html = client.get("/app").text

    # Studio trigger button + modal + 3 modes + full iOS Safari MIME accept
    for marker in (
        'id="btn-open-rubric-studio"',
        'id="mob-rubric-studio-modal"',
        'id="rs-panel-create"',
        'id="rs-panel-library"',
        'id="rs-files-input"',
        'accept=".docx,.pdf,image/*,application/vnd.openxmlformats-officedocument.wordprocessingml.document,application/pdf"',
        "exam_only_presolve",
        "rubric_with_key",
        "ai_generate",
        "/api/v1/exams/generate-from-files",
        "/api/v1/exams/generate-from-text",
        "save_immediately', 'false'",
        "save_immediately: false",
        "adjustDraftQuestionPoints",
        "saveRubricDraftLocallyAndSelect",
        "validateRubricFiles",
        "Lưu trên máy &amp; Chọn chấm ngay",
        "Kho đề trên máy",
    ):
        assert marker in html, f"Thiếu marker Rubric Studio trong mobile.html: {marker}"

    # Verify validateRubricFiles rejects .doc & >25MB & >10 files + local-store.js DB_VERSION === 1
    ls_path = os.path.join(STATIC_DIR, "local-store.js")
    val_start = html.index("function validateRubricFiles(fileList) {")
    val_end = html.index("function handleRubricFilesChosen(fileList) {", val_start)
    val_code = html[val_start:val_end]

    harness = (
        val_code
        + r"""
const fs = require('fs');
const vm = require('vm');

// 1) validateRubricFiles checks
const rDoc = validateRubricFiles([{ name: 'de_cu.doc', size: 1024 }]);
if (rDoc.ok) throw new Error('Legacy .doc file should be rejected');
const rDocx = validateRubricFiles([{ name: 'de_moi.docx', size: 1024 }]);
if (!rDocx.ok) throw new Error('.docx should be accepted');
const rBig = validateRubricFiles([{ name: 'huge.pdf', size: 26 * 1024 * 1024 }]);
if (rBig.ok) throw new Error('>25MB file should be rejected');
const rMany = validateRubricFiles(Array.from({ length: 11 }, (_, i) => ({ name: `p${i}.jpg`, size: 100 })));
if (rMany.ok) throw new Error('>10 files should be rejected');

// 2) local-store.js DB_VERSION === 1 + v1.4.0 exam fields + getSubmissionThumbBlob
const sandbox = {
  console,
  ArrayBuffer,
  Uint8Array,
  Blob: function(parts, opts) { this.parts = parts; this.type = opts && opts.type; },
  btoa: (s) => Buffer.from(s, 'binary').toString('base64'),
  atob: (s) => Buffer.from(s, 'base64').toString('binary'),
  URL: { createObjectURL: () => 'blob:mock/1', revokeObjectURL: () => {} },
  navigator: { storage: { persist: () => Promise.resolve(true) } },
  window: {},
};
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), sandbox);

(async () => {
  const ls = sandbox.window.EduMarkLocalStore;
  if (ls.DB_VERSION !== 1) throw new Error('DB_VERSION must remain 1, got ' + ls.DB_VERSION);
  await ls.init();

  const savedExam = await ls.saveExam({
    exam_id: 'EX_LOCAL_V14',
    title: 'Đề Toán 7 Học kỳ 1',
    total_points: 10,
    source_mode: 'exam_only_presolve',
    is_builtin: false,
    questions: [{
      question_id: 'Câu 1',
      question_text: 'Tính $\\frac{1}{2} + \\frac{1}{3}$',
      max_score: 2,
      difficulty_level: 'medium',
      reference_solution: '$\\frac{5}{6}$',
      hint_steps: ['Quy đồng mẫu chung 6'],
      criteria: [],
    }],
  });
  const loaded = await ls.getExam('EX_LOCAL_V14');
  if (!loaded || loaded.source_mode !== 'exam_only_presolve' || loaded.questions[0].reference_solution !== '$\\frac{5}{6}$') {
    throw new Error('Local exam v1.4.0 fields not persisted: ' + JSON.stringify(loaded));
  }
  // Protect AUTO from deletion
  if (await ls.deleteExam('AUTO')) throw new Error('AUTO exam must not be deletable');

  // getSubmissionThumbBlob returns valid Blob for on-demand geometry reconstruction
  const buf = new Uint8Array([0xff, 0xd8, 0xff, 0xe0, 9, 8]).buffer;
  await ls.saveSubmissionWithThumbs(
    { submission_id: 'sub_geom_01', exam_id: 'AUTO', student_name: 'HS A', ai_total_score: 8, total_points: 10 },
    [{ page_no: 2, source_file: 'p02.jpg', buffer: buf, mime: 'image/jpeg' }]
  );
  const blobInfo = await ls.getSubmissionThumbBlob('sub_geom_01', 2);
  if (!blobInfo || !blobInfo.blob || blobInfo.page_no !== 2 || blobInfo.source_file !== 'p02.jpg') {
    throw new Error('getSubmissionThumbBlob failed: ' + JSON.stringify(blobInfo));
  }

  process.stdout.write('OK');
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    )
    proc = subprocess.run(
        ["node", "-e", harness, ls_path],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert proc.returncode == 0, f"Rubric Studio / local-store v1.4.0 check failed:\n{proc.stderr}"
    assert proc.stdout.strip() == "OK"


# ==============================================================================
# V14-M06: Service Worker v1.4.0 & Packaging Version Sync
# ==============================================================================
def test_v14_m06_sw_and_version_sync():
    sw = client.get("/static/sw.js")
    assert sw.status_code == 200
    assert "edumark-pwa-v1.4.0" in sw.text
    assert "edumark-pwa-v0.7.0" in sw.text
    assert "edumark-pwa-v1.3.2" in sw.text
    assert "/static/geometry-renderer.js" in sw.text

    pkg = json.loads(_read_text(os.path.join(MOBILE_APP_DIR, "package.json")))
    assert pkg["version"] == "1.4.0"
    assert "v1.4.0" in _read_text(os.path.join(MOBILE_APP_DIR, "www", "index.html"))
