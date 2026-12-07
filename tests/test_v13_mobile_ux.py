"""v1.3.0 — Mobile UX, 100% On-Device Storage, Instant Photo Add, Access Key UX & Stateless Mobile OAuth Tests."""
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
# V13-M01: JS Syntax Validity (`node --check`) on ALL Mobile JS & Inline Scripts
# ==============================================================================
@pytest.mark.skipif(shutil.which("node") is None, reason="Cần Node.js để kiểm tra cú pháp JS")
def test_v13_m01_all_mobile_js_and_inline_scripts_valid(tmp_path):
    for js_name in ("local-store.js", "device-client.js", "sw.js"):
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
    html_targets = [
        ("mobile.html", os.path.join(STATIC_DIR, "mobile.html")),
        ("apk_index.html", os.path.join(MOBILE_APP_DIR, "www", "index.html")),
    ]
    for label, html_path in html_targets:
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
# V13-M02: On-Device Storage Contracts & Zero Server Persistence Calls in mobile.html
# ==============================================================================
def test_v13_m02_on_device_storage_and_zero_server_persistence():
    res = client.get("/app")
    assert res.status_code == 200
    html = res.text

    # Asset /static/local-store.js served & loaded in mobile.html
    ls_res = client.get("/static/local-store.js")
    assert ls_res.status_code == 200
    assert "edumark_device_db" in ls_res.text
    assert "ArrayBuffer" in ls_res.text
    assert "page_thumbs" in ls_res.text
    assert "gradebooks" in ls_res.text
    assert "navigator.storage.persist" in ls_res.text
    assert "/static/local-store.js" in html

    # No SQLite user-facing labels anywhere in mobile.html
    assert "sqlite" not in html.lower(), "mobile.html không được còn chữ SQLite — phải thay bằng Lưu trên máy"
    assert "Lưu trên máy" in html

    # Must send persist=false, deterministic filenames, and support rubric_json
    assert "fd.append('persist', 'false')" in html
    assert "rubric_json" in html
    assert "p${String(idx + 1).padStart(2, '0')}.jpg" in html

    # Zero blocking /quality-check loop and zero server persistence endpoints
    forbidden_patterns = [
        "/api/v1/submissions/quality-check",
        "/api/v1/submissions/review",
        "/api/v1/submissions?limit=",
        "/api/v1/gradebooks",
        "/api/v1/batches/",
        "fetch('/api/v1/exams')",
        "/pages`",
        "/student`",
    ]
    for pat in forbidden_patterns:
        assert pat not in html, f"mobile.html vẫn còn gọi persistence endpoint cấm: {pat}"

    # Stateless Excel export + iOS Web Share API
    assert "/api/v1/exports/excel-stateless" in html
    assert "navigator.canShare" in html
    assert "navigator.share" in html

    # Preserve #quality-banner in DOM for V7-03 test contract
    assert 'id="quality-banner"' in html


# ==============================================================================
# V13-M03: Student Name Polish, Multi-Page Readability, 4th Tab Account & Access Key UX
# ==============================================================================
def test_v13_m03_ux_tabs_name_multipage_access_key_and_oauth():
    html = client.get("/app").text

    # Must NOT hardcode 'Học sinh ẩn danh' when submitting blank student_name
    assert "|| 'Học sinh ẩn danh'" not in html
    assert "✨ AI tự đọc" in html
    assert "Chưa rõ tên · Chạm nhập" in html
    assert "rec.detected_student_name" in html
    assert "format_type: 'standard'" in html
    assert "format_type: 'detailed'" not in html
    assert "matchesSaved" in html

    # Multi-page readability polish
    assert 'id="mob-question-strip"' in html
    assert 'id="mob-graded-summary-badge"' in html
    assert "Đã chấm" in html
    assert "mob-ocr-group" in html

    # 4-tab bottom nav + Account tab + 2 header status pills
    assert "grid-cols-4" in html
    for dom_id in (
        "nav-capture",
        "nav-result",
        "nav-history",
        "nav-account",
        "tab-account",
        "provider-pill",
        "mob-access-status-pill",
        "mob-oauth-webclip-done",
        "acc-access-key-input",
        "acc-storage-meter",
        "acc-restore-input",
        "mob-install-btn",
        "mob-access-gate-modal",
        "mob-gate-access-key-input",
        "mob-gate-activate-btn",
    ):
        assert f'id="{dom_id}"' in html, f"Thiếu phần tử #{dom_id} trong mobile.html"

    # Plain 1-line Vietnamese Access Key explanation
    plain_explain = "Mã do Quản trị viên cấp để bảo vệ server AI chung và giới hạn số thiết bị kết nối"
    assert plain_explain in html

    # Dual-secret Mobile OAuth endpoints + WebClip completion UX
    for oauth_marker in (
        "edumark_pending_oauth",
        "/api/v1/auth/mobile/oauth/start",
        "/api/v1/auth/mobile/oauth/claim",
        "/api/v1/auth/mobile/test",
        "https://aistudio.google.com/apikey",
        "Xác thực xong!",
        "controllerchange",
        "reg.update()",
    ):
        assert oauth_marker in html, f"Thiếu marker OAuth/SW trong mobile.html: {oauth_marker}"


# ==============================================================================
# V13-M04: Service Worker v1.4.0 & APK Launcher v1.4.0 Contracts
# ==============================================================================
def test_v13_m04_service_worker_and_apk_launcher_contracts():
    sw_text = client.get("/static/sw.js").text
    assert "edumark-pwa-v1.4.0" in sw_text
    assert "edumark-pwa-v1.3.2" in sw_text
    assert "edumark-pwa-v1.3.1" in sw_text
    assert "edumark-pwa-v1.3.0" in sw_text
    assert "edumark-pwa-v0.7.0" in sw_text
    assert "edumark-pwa-v1.2.0" in sw_text
    assert "/static/local-store.js" in sw_text
    assert "/static/geometry-renderer.js" in sw_text
    assert "/static/theme.css" in sw_text
    assert "/static/theme.js" in sw_text
    assert "cache: 'reload'" in sw_text

    pkg = json.loads(_read_text(os.path.join(MOBILE_APP_DIR, "package.json")))
    assert pkg["version"] == "1.4.0"

    apk_html = _read_text(os.path.join(MOBILE_APP_DIR, "www", "index.html"))
    assert "v1.4.0" in apk_html
    assert "/api/v1/access/check?register=false" in apk_html
    assert "Mã do Quản trị viên cấp để bảo vệ server AI chung" in apk_html


# ==============================================================================
# V13-M05: Runtime Node.js Verification of device-client.js Scoped AI Headers & Probe
# ==============================================================================
@pytest.mark.skipif(shutil.which("node") is None, reason="Cần Node.js để chạy test runtime JS")
def test_v13_m05_device_client_scoped_headers_and_zero_write_probe():
    dc_path = os.path.join(STATIC_DIR, "device-client.js")
    harness = r"""
const fs = require('fs');
const vm = require('vm');

const store = {};
const calls = [];
const events = [];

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
  toObject() {
    const out = {};
    for (const [k, v] of this._map.entries()) out[k] = v;
    return out;
  }
}

let checkPayload = {
  allowed: true,
  device_limit_enabled: false,
  require_access_key: false,
  client_ip: '127.0.0.1',
};

const sandbox = {
  URL,
  URLSearchParams,
  Headers: MockHeaders,
  CustomEvent: function(type, init) { this.type = type; this.detail = init && init.detail; },
  console,
  setTimeout: (fn) => { sandbox._timers.push(fn); return 1; },
  _timers: [],
  document: {
    cookie: '',
    readyState: 'complete',
    getElementById: () => null,
    addEventListener: () => {},
  },
  navigator: { userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)', maxTouchPoints: 5 },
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
  sessionStorage: {
    getItem: () => null,
    setItem: () => {},
    removeItem: () => {},
  },
  dispatchEvent: (ev) => { events.push(ev); },
  fetch: (input, init) => {
    const hdrs = init && init.headers && init.headers.toObject ? init.headers.toObject() : {};
    calls.push({ url: String(input), method: (init && init.method) || 'GET', headers: hdrs });
    if (String(input).includes('/api/v1/access/check')) {
      return Promise.resolve({
        ok: true,
        status: 200,
        json: () => Promise.resolve(checkPayload),
        clone: () => ({ json: () => Promise.resolve(checkPayload) }),
      });
    }
    return Promise.resolve({
      ok: true,
      status: 200,
      json: () => Promise.resolve({ ok: true }),
      clone: () => ({ json: () => Promise.resolve({ ok: true }) }),
    });
  },
};
sandbox.localStorage = sandbox.window.localStorage;
sandbox.sessionStorage = sandbox.window.sessionStorage;

const code = fs.readFileSync(process.argv[1], 'utf8');
vm.runInNewContext(code, sandbox);

(async () => {
  // 1) Run autoRegisterOnReady when server is open -> must ONLY probe ?register=false, NOT call register-device!
  for (const fn of sandbox._timers) fn();
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));

  const bootUrls = calls.map((c) => c.url);
  if (!bootUrls.includes('/api/v1/access/check?register=false')) {
    throw new Error('Expected probe to /api/v1/access/check?register=false, got: ' + JSON.stringify(bootUrls));
  }
  if (bootUrls.includes('/api/v1/access/register-device')) {
    throw new Error('Must NOT call register-device when server is open and no Access Key set');
  }
  if (!events.some((e) => e.type === 'edumark:access-checked')) {
    throw new Error('Expected edumark:access-checked event');
  }

  // 2) Configure personal AI key and verify strict route scoping
  sandbox.window.EduMarkAccess.setUserAIConfig({
    mode: 'personal',
    provider: 'openrouter',
    auth_type: 'api_key',
    api_key: 'sk-or-secret-test-key',
    base_url: 'https://openrouter.ai/api/v1',
    vision_model: 'google/gemini-2.5-flash',
    reasoning_model: 'google/gemini-2.5-flash',
  });

  calls.length = 0;
  await sandbox.window.fetch('/api/v1/submissions/grade-multipage', { method: 'POST' });
  await sandbox.window.fetch('/api/v1/exams/generate-text', { method: 'POST' });
  await sandbox.window.fetch('/api/v1/config/key-status', { method: 'GET' });
  await sandbox.window.fetch('https://evil.example.com/api/v1/submissions/grade-multipage', { method: 'POST' });

  const [gradeCall, genCall, statusCall, extCall] = calls;
  if (gradeCall.headers['x-user-ai-provider'] !== 'openrouter' || gradeCall.headers['x-user-ai-key'] !== 'sk-or-secret-test-key') {
    throw new Error('Missing X-User-AI-* headers on grade route: ' + JSON.stringify(gradeCall.headers));
  }
  if (genCall.headers['x-user-ai-key'] !== 'sk-or-secret-test-key') {
    throw new Error('Missing X-User-AI-* headers on generate route: ' + JSON.stringify(genCall.headers));
  }
  if (statusCall.headers['x-user-ai-key']) {
    throw new Error('Leaked X-User-AI-Key to non-grading route /config/key-status!');
  }
  if (extCall.headers['x-user-ai-key']) {
    throw new Error('Leaked X-User-AI-Key to external origin!');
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
    assert proc.returncode == 0, f"device-client.js runtime check failed: {proc.stderr}"
    assert proc.stdout.strip() == "OK"


# ==============================================================================
# V13-M06: Runtime Node.js Verification of local-store.js (IDB Fallback, Gradebooks, Backup/Restore)
# ==============================================================================
@pytest.mark.skipif(shutil.which("node") is None, reason="Cần Node.js để chạy test runtime JS")
def test_v13_m06_local_store_crud_gradebook_and_backup_restore():
    ls_path = os.path.join(STATIC_DIR, "local-store.js")
    harness = r"""
const fs = require('fs');
const vm = require('vm');

const createdBlobs = [];
const revokedUrls = [];

const sandbox = {
  console,
  btoa: (str) => Buffer.from(str, 'binary').toString('base64'),
  atob: (b64) => Buffer.from(b64, 'base64').toString('binary'),
  ArrayBuffer,
  Uint8Array,
  Blob: function(parts, opts) {
    this.parts = parts;
    this.type = opts && opts.type;
    createdBlobs.push(this);
  },
  URL: {
    createObjectURL: () => 'blob:mock/' + createdBlobs.length,
    revokeObjectURL: (u) => { revokedUrls.push(u); },
  },
  navigator: { storage: { persist: () => Promise.resolve(true) } },
  window: {},
};

const code = fs.readFileSync(process.argv[1], 'utf8');
vm.runInNewContext(code, sandbox);

(async () => {
  const store = sandbox.window.EduMarkLocalStore;
  await store.init();

  // 1) Default exams seeded locally (AUTO + TOAN9_01)
  const exams = await store.listExams();
  const examIds = exams.map((e) => e.exam_id);
  if (!examIds.includes('AUTO') || !examIds.includes('TOAN9_01')) {
    throw new Error('Missing seeded local exams: ' + JSON.stringify(examIds));
  }

  // 2) Save submission + ArrayBuffer thumb -> read thumb URL -> revoke -> update -> export/import backup
  const fakeJpeg = new Uint8Array([0xff, 0xd8, 0xff, 0xe0, 1, 2, 3, 4]).buffer;
  const saved = await store.saveSubmissionWithThumbs(
    { submission_id: 'sub_test_01', exam_id: 'AUTO', student_name: 'Trần Minh Quân', ai_total_score: 8.5, total_points: 10.0, status: 'GRADED_DRAFT' },
    [{ page_no: 1, source_file: 'p01.jpg', buffer: fakeJpeg, mime: 'image/jpeg', questions: ['Câu 1'] }]
  );
  if (saved.submission_id !== 'sub_test_01') throw new Error('Save failed');

  const urls = await store.getSubmissionThumbUrls('sub_test_01', saved);
  if (urls.length !== 1 || !urls[0].url.startsWith('blob:mock/')) {
    throw new Error('Thumb URL generation failed: ' + JSON.stringify(urls));
  }
  store.revokeThumbUrls(urls);
  if (revokedUrls.length !== 1) throw new Error('revokeThumbUrls did not revoke');

  // 3) Local gradebook token-safe matching ('An' must NOT overwrite 'Trần Minh Quân')
  const gb = await store.createGradebook({ name: 'Lớp 9A1', exam_id: 'AUTO', student_names: ['Trần Minh Quân'] });
  const fillAn = await store.fillSubmissionIntoGradebook(gb.gradebook_id, {
    submission_id: 'sub_an_01',
    student_name: 'An',
    ai_total_score: 7.0,
    total_points: 10.0,
  });
  if (fillAn.filled_row_index !== 3) {
    throw new Error('Token-safe match failed: An overwrote Trần Minh Quân! Row=' + fillAn.filled_row_index);
  }
  // 3b) Class-mode unknown placeholders must be treated as unknown & NEVER overwrite each other in gradebook
  if (!store.isUnknownStudentName('Học sinh 01 (Chưa rõ tên)') || !store.isUnknownStudentName('Học sinh 01 (Giấy Hồng Hà)')) {
    throw new Error('Class-mode unknown placeholders were not recognized as unknown');
  }
  if (store.isUnknownStudentName('Nguyễn Văn An')) {
    throw new Error('Real student name falsely marked unknown');
  }
  const fillUnk1 = await store.fillSubmissionIntoGradebook(gb.gradebook_id, {
    submission_id: 'sub_unk_b1',
    student_name: 'Học sinh 01 (Chưa rõ tên)',
    ai_total_score: 6.5,
    total_points: 10.0,
  });
  const fillUnk2 = await store.fillSubmissionIntoGradebook(gb.gradebook_id, {
    submission_id: 'sub_unk_b2',
    student_name: 'Học sinh 01 (Chưa rõ tên)',
    ai_total_score: 9.0,
    total_points: 10.0,
  });
  if (fillUnk1.filled_row_index === fillUnk2.filled_row_index) {
    throw new Error('Unnamed batch 2 student overwrote unnamed batch 1 row!');
  }

  const gbFull = await store.getGradebook(gb.gradebook_id);
  const exp = store.gradebookToExportPayload(gbFull);
  if (exp.columns.length !== 4 || exp.rows.length !== 4) {
    throw new Error('Unexpected export payload: ' + JSON.stringify(exp));
  }

  // 4) JSON backup & restore
  const backup = await store.exportBackupJson();
  if (backup.format !== 'edumark_device_backup' || backup.submissions.length !== 1 || backup.page_thumbs.length !== 1) {
    throw new Error('Backup export invalid: ' + JSON.stringify(backup));
  }
  await store.deleteSubmission('sub_test_01');
  if ((await store.listSubmissions()).length !== 0) throw new Error('Delete failed');

  const restored = await store.importBackupJson(backup);
  if (restored.submissions !== 1 || restored.thumbs !== 1) {
    throw new Error('Restore counts invalid: ' + JSON.stringify(restored));
  }
  const afterRestoreUrls = await store.getSubmissionThumbUrls('sub_test_01');
  if (afterRestoreUrls.length !== 1) throw new Error('Restored thumb missing');

  // 5) Verify LRU soft cap prunes oldest page_thumbs when exceeding 200 items while keeping submission JSON!
  const tinyBuf = new Uint8Array([0xff, 0xd8, 0xff, 0xd9]).buffer;
  for (let i = 1; i <= 203; i++) {
    const sid = 'sub_lru_' + String(i).padStart(3, '0');
    await store.saveSubmissionWithThumbs(
      {
        submission_id: sid,
        exam_id: 'AUTO',
        student_name: 'HS ' + i,
        ai_total_score: 8.0,
        total_points: 10.0,
        created_at: new Date(1700000000000 + i * 1000).toISOString(),
      },
      [{ page_no: 1, source_file: 'p01.jpg', buffer: tinyBuf, mime: 'image/jpeg' }]
    );
  }
  const oldestSub = await store.getSubmission('sub_lru_001');
  const oldestThumbs = await store.getSubmissionThumbUrls('sub_lru_001');
  const newestThumbs = await store.getSubmissionThumbUrls('sub_lru_203');
  if (!oldestSub || oldestSub.ai_total_score !== 8.0) {
    throw new Error('Oldest submission JSON was lost during LRU pruning!');
  }
  if (oldestThumbs.length !== 0) {
    throw new Error('Expected oldest submission thumbs to be pruned under 200-item LRU cap');
  }
  if (newestThumbs.length !== 1) {
    throw new Error('Newest submission thumb should remain intact');
  }

  process.stdout.write('OK');
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    proc = subprocess.run(
        ["node", "-e", harness, ls_path],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert proc.returncode == 0, f"local-store.js runtime check failed: {proc.stderr}"
    assert proc.stdout.strip() == "OK"


# ==============================================================================
# V13-M07: Runtime Node.js Verification of OAuth Auto-Refresh (<120s) & Restricted Auto-Register
# ==============================================================================
@pytest.mark.skipif(shutil.which("node") is None, reason="Cần Node.js để chạy test runtime JS")
def test_v13_m07_device_client_oauth_refresh_and_restricted_register():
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
}

const sandbox = {
  URL,
  URLSearchParams,
  Headers: MockHeaders,
  CustomEvent: function(type, init) { this.type = type; this.detail = init && init.detail; },
  console,
  setTimeout: (fn) => { sandbox._timers.push(fn); return 1; },
  _timers: [],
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
    calls.push({ url: String(input), body: init && init.body });
    if (String(input).includes('/api/v1/access/check')) {
      return Promise.resolve({
        ok: true,
        status: 200,
        json: () => Promise.resolve({ allowed: true, require_access_key: true, device_limit_enabled: true }),
      });
    }
    if (String(input).includes('/api/v1/auth/mobile/refresh')) {
      return Promise.resolve({
        ok: true,
        status: 200,
        json: () => Promise.resolve({
          access_token: 'ya29.fresh-refreshed-token',
          expires_at: new Date(Date.now() + 3600 * 1000).toISOString(),
        }),
      });
    }
    return Promise.resolve({
      ok: true,
      status: 200,
      json: () => Promise.resolve({ allowed: true }),
      clone: () => ({ json: () => Promise.resolve({ allowed: true }) }),
    });
  },
};
sandbox.localStorage = sandbox.window.localStorage;
sandbox.sessionStorage = sandbox.window.sessionStorage;

vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), sandbox);

(async () => {
  // 1) When server has require_access_key/device_limit_enabled, autoRegisterOnReady MUST call register-device
  for (const fn of sandbox._timers) fn();
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  const urls = calls.map((c) => c.url);
  if (!urls.includes('/api/v1/access/register-device')) {
    throw new Error('Expected register-device when require_access_key=true, got: ' + JSON.stringify(urls));
  }

  // 2) OAuth token expiring in 30s (<120s leeway) triggers /api/v1/auth/mobile/refresh & updates localStorage
  sandbox.window.EduMarkAccess.setUserAIConfig({
    mode: 'personal',
    provider: 'gemini',
    auth_type: 'oauth',
    access_token: 'ya29.expiring-soon',
    refresh_token: '1//mock-refresh-tok',
    expires_at: new Date(Date.now() + 30 * 1000).toISOString(),
  });
  const res = await sandbox.window.EduMarkAccess.ensureFreshUserAIToken();
  if (!res.ok || !res.refreshed) {
    throw new Error('Expected OAuth refresh to succeed: ' + JSON.stringify(res));
  }
  const updated = sandbox.window.EduMarkAccess.getUserAIConfig();
  if (updated.access_token !== 'ya29.fresh-refreshed-token') {
    throw new Error('Updated access_token not persisted in localStorage: ' + JSON.stringify(updated));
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
    assert proc.returncode == 0, f"OAuth refresh/register runtime check failed: {proc.stderr}"
    assert proc.stdout.strip() == "OK"


# ==============================================================================
# V13-M08: v1.3.1 2-Phase Async Progress/ETA, Background Resume & OpenRouter $0 Presets
# ==============================================================================
def test_v13_m08_v131_async_progress_eta_and_openrouter_presets():
    html = client.get("/app").text

    # Vision model default upgraded to gemini-3-flash-preview
    assert "v1.4.0" in html
    assert "vision_model: 'gemini-3-flash-preview'" in html

    # 2-phase async grading endpoints & XHR upload progress + job lifecycle
    for marker in (
        "/api/v1/submissions/grade-multipage-async",
        "/api/v1/submissions/grade-folder-smart-upload-async",
        "/api/v1/submissions/jobs/",
        "X-Job-Secret",
        "XMLHttpRequest",
        "xhr.upload.onprogress",
        "getInjectedHeadersForPath",
        "edumark_active_grade_job",
        "stagePendingJobThumbs",
        "getPendingJobThumbs",
        "clearPendingJobThumbs",
        "pageshow",
        "readActiveGradeJob()",
        "Đang hoàn tất bước cuối...",
    ):
        assert marker in html, f"Thiếu marker v1.3.1 async/progress trong mobile.html: {marker}"

    for dom_id in (
        "mob-grade-progress-card",
        "mob-grade-phase-banner",
        "mob-grade-stage-detail",
        "mob-grade-progress-pct",
        "mob-grade-progress-bar",
        "mob-grade-elapsed",
        "mob-grade-eta",
        "mob-grade-stepper",
        "mob-grade-retry-btn",
        "mob-grade-cancel-btn",
        "mob-floating-job-bar",
        "mob-credits-402-banner",
        "acc-credits-402-box",
        "btn-or-preset-paid",
        "btn-or-preset-free",
    ):
        assert f'id="{dom_id}"' in html, f"Thiếu phần tử v1.3.1 #{dom_id} trong mobile.html"

    # OpenRouter $0 presets & 402 recovery flow
    for or_marker in (
        "google/gemini-2.5-flash",
        "google/gemma-3-27b-it:free",
        "openrouter/free",
        "E_CREDITS_402",
        "applyOpenRouterFreePresetAndSave",
        "switchToFreeGeminiKeyFlow",
    ):
        assert or_marker in html, f"Thiếu marker OpenRouter $0 trong mobile.html: {or_marker}"


# ==============================================================================
# V13-M09: Runtime Node.js Verification of XHR Header Scoping & IDB Pending Job Thumbs
# ==============================================================================
@pytest.mark.skipif(shutil.which("node") is None, reason="Cần Node.js để chạy test runtime JS")
def test_v13_m09_xhr_header_helper_and_staged_pending_thumbs():
    dc_path = os.path.join(STATIC_DIR, "device-client.js")
    ls_path = os.path.join(STATIC_DIR, "local-store.js")
    harness = r"""
const fs = require('fs');
const vm = require('vm');

const store = {};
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
}

const sandbox = {
  URL,
  URLSearchParams,
  Headers: MockHeaders,
  ArrayBuffer,
  Uint8Array,
  Blob: function(parts, opts) { this.parts = parts; this.type = opts && opts.type; },
  btoa: (str) => Buffer.from(str, 'binary').toString('base64'),
  atob: (b64) => Buffer.from(b64, 'base64').toString('binary'),
  CustomEvent: function(type, init) { this.type = type; this.detail = init && init.detail; },
  console,
  setTimeout: () => 1,
  document: { cookie: '', readyState: 'complete', getElementById: () => null, addEventListener: () => {} },
  navigator: { userAgent: 'Mozilla/5.0 (iPhone)', maxTouchPoints: 5, storage: { persist: () => Promise.resolve(true) } },
  window: null,
};
sandbox.URL.createObjectURL = () => 'blob:mock/staged';
sandbox.URL.revokeObjectURL = () => {};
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
  fetch: () => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ allowed: true }), clone: () => ({ json: () => Promise.resolve({ allowed: true }) }) }),
};
sandbox.localStorage = sandbox.window.localStorage;
sandbox.sessionStorage = sandbox.window.sessionStorage;

vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), sandbox);
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), sandbox);

(async () => {
  // 1) Verify getInjectedHeadersForPath scopes X-User-AI-* strictly to grade* async routes, NOT /jobs/*
  sandbox.window.EduMarkAccess.setUserAIConfig({
    mode: 'personal',
    provider: 'gemini',
    auth_type: 'api_key',
    api_key: 'AIza-secret-xhr-key',
    vision_model: 'gemini-3-flash-preview',
    reasoning_model: 'gemini-3-flash-preview',
  });
  const hSingle = sandbox.window.EduMarkAccess.getInjectedHeadersForPath('/api/v1/submissions/grade-multipage-async');
  const hClass = sandbox.window.EduMarkAccess.getInjectedHeadersForPath('/api/v1/submissions/grade-folder-smart-upload-async');
  const hPoll = sandbox.window.EduMarkAccess.getInjectedHeadersForPath('/api/v1/submissions/jobs/job_abc');
  if (hSingle['x-user-ai-key'] !== 'AIza-secret-xhr-key' || hClass['x-user-ai-key'] !== 'AIza-secret-xhr-key') {
    throw new Error('Expected X-User-AI-Key on async grade endpoints: ' + JSON.stringify({ hSingle, hClass }));
  }
  if (hPoll['x-user-ai-key']) {
    throw new Error('Leaked X-User-AI-Key onto /submissions/jobs/* polling route!');
  }
  if (!hPoll['x-device-id']) {
    throw new Error('Missing X-Device-Id on /submissions/jobs/*');
  }

  // 2) Verify local-store DB_VERSION === 1 + staged pending job thumbs promote/clear/sweep
  const ls = sandbox.window.EduMarkLocalStore;
  if (ls.DB_VERSION !== 1) {
    throw new Error('DB_VERSION must stay 1 (no iOS onblocked migration bump), got ' + ls.DB_VERSION);
  }
  await ls.init();
  const buf1 = new Uint8Array([0xff, 0xd8, 1, 2]).buffer;
  const buf2 = new Uint8Array([0xff, 0xd8, 3, 4]).buffer;
  const manifest = await ls.stagePendingJobThumbs('job_001', [
    { page_no: 1, source_file: 'p01.jpg', buffer: buf1, mime: 'image/jpeg' },
    { page_no: 2, source_file: 'p02.jpg', buffer: buf2, mime: 'image/jpeg' },
  ]);
  if (manifest.length !== 2) throw new Error('Expected 2 staged thumbs');

  // Pending thumbs must NOT pollute user storage stats or JSON backup
  const statsWhilePending = await ls.getStorageStats();
  if (statsWhilePending.thumbCount !== 0) {
    throw new Error('Pending thumbs leaked into getStorageStats: ' + JSON.stringify(statsWhilePending));
  }
  const backupWhilePending = await ls.exportBackupJson();
  if (backupWhilePending.page_thumbs.length !== 0) {
    throw new Error('Pending thumbs leaked into exportBackupJson');
  }

  // Promote staged thumbs to final submission_id and auto-clear pending keys
  const promoted = await ls.promotePendingJobThumbs('job_001', 'sub_final_01', [
    { page_no: 1, source_file: 'p01.jpg', questions: ['Câu 1'] },
    { page_no: 2, source_file: 'p02.jpg', questions: ['Câu 2'] },
  ]);
  if (promoted.length !== 2) throw new Error('Expected 2 promoted thumbs');
  const remainingPending = await ls.getPendingJobThumbs('job_001');
  if (remainingPending.length !== 0) throw new Error('Pending thumbs were not cleaned after promote');
  const finalUrls = await ls.getSubmissionThumbUrls('sub_final_01');
  if (finalUrls.length !== 2) throw new Error('Promoted thumbs missing on sub_final_01');

  // Stage an orphan job and sweep with maxAgeMs = -1000 to verify sweepOrphanPendingThumbs removes it
  await ls.stagePendingJobThumbs('job_orphan', [{ page_no: 1, source_file: 'p01.jpg', buffer: buf1, mime: 'image/jpeg' }]);
  const swept = await ls.sweepOrphanPendingThumbs(-1000);
  if (swept !== 1) throw new Error('Expected 1 orphan swept, got ' + swept);
  if ((await ls.getPendingJobThumbs('job_orphan')).length !== 0) throw new Error('Orphan still present');

  process.stdout.write('OK');
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    proc = subprocess.run(
        ["node", "-e", harness, dc_path, ls_path],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert proc.returncode == 0, f"v1.3.1 XHR/staged thumbs runtime test failed: {proc.stderr}"
    assert proc.stdout.strip() == "OK"


# ==============================================================================
# V13-M10: v1.3.2 Client LaTeX Normalizer, Smart OCR Mixed-Line & XSS Runtime Tests
# ==============================================================================
@pytest.mark.skipif(shutil.which("node") is None, reason="Cần Node.js để chạy test runtime JS")
def test_v13_m10_v132_latex_normalizer_ocr_formatting_and_xss_runtime():
    html = client.get("/app").text
    assert "formatMathTextForDisplay" in html
    assert "formatOcrLineForDisplay" in html
    assert "formatStructuredFeedbackHtml" in html
    assert "renderKaTeXSafe" in html
    assert "Nhận xét tổng quát" in html
    assert "rec.overall_comment" in html
    assert "left: '\\\\['" in html and "left: '\\\\('" in html

    esc_start = html.index("function mobEscapeHtml(s) {")
    esc_end = html.index("function openApkServerSettings()", esc_start)
    esc_code = html[esc_start:esc_end]

    norm_start = html.index("// ===================== v1.3.2 STRICT LATEX NORMALIZER")
    norm_end = html.index("function toggleAllMobileOcrGroups()", norm_start)
    norm_code = html[norm_start:norm_end]

    harness = (
        esc_code
        + "\n"
        + norm_code
        + r"""
function assertEq(actual, expected, label) {
  if (actual !== expected) {
    throw new Error(`${label} failed:\n  actual:   ${JSON.stringify(actual)}\n  expected: ${JSON.stringify(expected)}`);
  }
}
function assertHas(actual, sub, label) {
  if (!String(actual).includes(sub)) {
    throw new Error(`${label} missing ${JSON.stringify(sub)} in ${JSON.stringify(actual)}`);
  }
}

// 1) sqrt(2), sqrt(4/25), nested sqrt
assertEq(formatMathTextForDisplay('Giá trị sqrt(2)'), 'Giá trị $\\sqrt{2}$', 'sqrt(2)');
assertEq(formatMathTextForDisplay('Tính sqrt(4/25)'), 'Tính $\\sqrt{\\frac{4}{25}}$', 'sqrt(4/25)');
assertEq(formatMathTextForDisplay('sqrt(7 + sqrt(4))'), '$\\sqrt{7 + \\sqrt{4}}$', 'nested sqrt');

// 2) Signed & unsigned fractions in prose
assertEq(formatMathTextForDisplay('Sai dấu -3/4 thành 11/16, kết quả 1/12'), 'Sai dấu $-\\frac{3}{4}$ thành $\\frac{11}{16}$, kết quả $\\frac{1}{12}$', 'prose fractions');
assertEq(formatMathTextForDisplay('Tính (-1/3)^2 = 1/9'), 'Tính $\\left(-\\frac{1}{3}\\right)^{2}$ = $\\frac{1}{9}$', 'fraction power');

// 3) Delimiter normalization \(...\) & \[...\] + inside-math cleanup
const delimRes = formatMathTextForDisplay('Ta có \\(x = -3/4 => y = sqrt(2)\\) và \\[a/b != 0\\]');
assertHas(delimRes, '$x = -\\frac{3}{4} \\Rightarrow  y = \\sqrt{2}$', 'inline paren delimiter');
assertHas(delimRes, '$$\\frac{a}{b} \\neq  0$$', 'display bracket delimiter');

// 4) Geometry & relational symbols
const geoRes = formatMathTextForDisplay('Xét ΔAMB và ΔDMC => AB // DC, x <= 5, y >= 1, z != 0');
assertHas(geoRes, '$\\triangle AMB$', 'triangle AMB');
assertHas(geoRes, '$\\triangle DMC$', 'triangle DMC');
assertHas(geoRes, '$\\Rightarrow$', 'Rightarrow');
assertHas(geoRes, '$AB \\parallel DC$', 'parallel');
assertHas(geoRes, '$\\le$', 'le');
assertHas(geoRes, '$\\ge$', 'ge');
assertHas(geoRes, '$\\neq$', 'neq');

// 5) STRICT protection of scores, dates, counters, abbreviations, URLs, existing \frac
const safeProse = 'Điểm 0.75/1.0đ, đạt 8/10 ngày 04/12/2026 trang 2/4 khối THCS/THPT trường hợp c/g/c tại https://edumark.ai/a/b với $\\frac{1}{2}$';
assertEq(formatMathTextForDisplay(safeProse), safeProse, 'protected non-math slashes');

// 6) XSS safety via formatMathHtml & formatStructuredFeedbackHtml
const xssHtml = formatMathHtml('<script>alert("xss")</script> sqrt(2)');
if (xssHtml.includes('<script>')) throw new Error('XSS not escaped: ' + xssHtml);
assertHas(xssHtml, '&lt;script&gt;', 'XSS escaped');
assertHas(xssHtml, '$\\sqrt{2}$', 'sqrt converted alongside escaped XSS');

const fbHtml = formatStructuredFeedbackHtml('Đạt: $\\frac{1}{2}$ | Lỗi sai: viết -3/4 | Khắc phục: sửa sqrt(4/25) <img onerror=alert(1)>');
if (fbHtml.includes('<img')) throw new Error('XSS tag leaked in structured feedback');
assertHas(fbHtml, 'text-emerald-300', 'Đạt label styled');
assertHas(fbHtml, 'text-rose-300', 'Lỗi sai label styled');
assertHas(fbHtml, 'text-sky-300', 'Khắc phục label styled');
assertHas(fbHtml, '$-\\frac{3}{4}$', 'fraction converted in feedback');
assertHas(fbHtml, '$\\sqrt{\\frac{4}{25}}$', 'sqrt fraction converted in feedback');

// 7) Smart OCR line rendering: pure math vs mixed Vietnamese prose
const pureEq = formatOcrLineForDisplay({ line_type: 'equation', latex: '\\frac{1}{3} - 1/4 = 1/12' });
assertEq(pureEq, '$\\frac{1}{3} - \\frac{1}{4} = \\frac{1}{12}$', 'pure math OCR');

const mixedConclusion = formatOcrLineForDisplay({ line_type: 'conclusion', latex: 'Vậy x = \\frac{17}{12}' });
if (mixedConclusion.startsWith('$Vậy')) throw new Error('Vietnamese prose was wrapped inside $...$: ' + mixedConclusion);
assertHas(mixedConclusion, 'Vậy ', 'Vietnamese prefix outside math');
assertHas(mixedConclusion, '$x = \\frac{17}{12}$', 'equation wrapped cleanly');

const mixedGeo = formatOcrLineForDisplay({ line_type: 'text', latex: 'BM = CM (Vì M là trung điểm của BC)' });
if (mixedGeo.includes('$BM = CM (Vì')) throw new Error('Vietnamese explanation was wrapped inside $...$: ' + mixedGeo);
assertHas(mixedGeo, '$BM = CM$', 'geometry equality wrapped');
assertHas(mixedGeo, '(Vì M là trung điểm của BC)', 'Vietnamese explanation preserved');

const mixedTri = formatOcrLineForDisplay({ line_type: 'text', latex: 'Xét \\triangle AMB và \\triangle DMC có:' });
assertHas(mixedTri, 'Xét $\\triangle AMB$ và $\\triangle DMC$ có:', 'mixed triangles wrapped individually');

process.stdout.write('OK');
"""
    )
    proc = subprocess.run(
        ["node", "-e", harness],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert proc.returncode == 0, f"v1.3.2 LaTeX normalizer runtime check failed:\n{proc.stderr}\n{proc.stdout}"
    assert proc.stdout.strip() == "OK"
