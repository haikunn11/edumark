from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parent.parent
ADMIN_DIR = ROOT / "admin-portal"
INDEX_HTML = ADMIN_DIR / "index.html"
STYLES_CSS = ADMIN_DIR / "styles.css"
APP_JS = ADMIN_DIR / "app.js"
NGINX_CONF = ADMIN_DIR / "nginx.conf"
DOCKERFILE = ADMIN_DIR / "Dockerfile"


def test_v16_ap01_syntax_and_file_completeness():
    for path in (INDEX_HTML, STYLES_CSS, APP_JS, NGINX_CONF, DOCKERFILE):
        assert path.is_file(), f"Missing required file: {path}"
        assert path.read_text(encoding="utf-8").strip(), f"Empty file: {path}"

    node_bin = shutil.which("node")
    assert node_bin, "Node.js is required to validate admin-portal/app.js syntax"
    proc = subprocess.run(
        [node_bin, "--check", str(APP_JS)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"node --check failed:\n{proc.stderr}"


def test_v16_ap02_zero_xss_and_zero_cdn_isolation():
    html = INDEX_HTML.read_text(encoding="utf-8")
    css = STYLES_CSS.read_text(encoding="utf-8")
    js = APP_JS.read_text(encoding="utf-8")

    # Zero raw HTML sinks / code execution sinks
    forbidden_sinks = (
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write",
        "eval(",
        "new Function",
    )
    for sink in forbidden_sinks:
        assert sink not in js, f"Forbidden XSS/exec sink '{sink}' found in admin-portal/app.js"
        assert sink not in html, f"Forbidden XSS/exec sink '{sink}' found in admin-portal/index.html"

    # Zero inline event handlers in HTML (onclick=, onchange=, onsubmit=, etc.)
    inline_handlers = re.findall(r"\son[a-z]+\s*=", html, flags=re.IGNORECASE)
    assert not inline_handlers, f"Inline HTML event handlers forbidden: {inline_handlers}"

    # Zero external CDN URLs in HTML/CSS/JS
    cdn_patterns = (
        r"https?://cdn\.",
        r"fonts\.googleapis\.com",
        r"fonts\.gstatic\.com",
        r"unpkg\.com",
        r"cdn\.jsdelivr\.net",
        r"cdnjs\.cloudflare\.com",
        r"cdn\.tailwindcss\.com",
    )
    for pat in cdn_patterns:
        assert not re.search(pat, html, flags=re.IGNORECASE), f"External CDN matched '{pat}' in index.html"
        assert not re.search(pat, css, flags=re.IGNORECASE), f"External CDN matched '{pat}' in styles.css"
        assert not re.search(pat, js, flags=re.IGNORECASE), f"External CDN matched '{pat}' in app.js"

    # Confirms safe DOM builder usage
    assert "document.createElement" in js
    assert ".textContent" in js
    assert "addEventListener" in js


def test_v16_ap03_session_only_auth_boot_probe_and_rate_limit():
    js = APP_JS.read_text(encoding="utf-8")

    # Token stored strictly in sessionStorage, NEVER in localStorage or cookies
    assert "sessionStorage.getItem(SESSION_TOKEN_KEY)" in js
    assert "sessionStorage.setItem(SESSION_TOKEN_KEY" in js
    assert "sessionStorage.removeItem(SESSION_TOKEN_KEY)" in js
    assert "localStorage.setItem(SESSION_TOKEN_KEY" not in js
    assert "document.cookie" not in js

    # X-Admin-Token sent on EVERY /api/v1/ request (both fetch and XHR upload)
    assert "path.indexOf('/api/v1/') === 0" in js
    assert "headers['X-Admin-Token'] = token" in js
    assert "xhr.setRequestHeader('X-Admin-Token', token)" in js

    # Boot probe uses /api/v1/config/key-status and checks requires_admin_token === false
    assert "/api/v1/config/key-status" in js
    assert "requires_admin_token === false" in js

    # 403 E007 lockout + 429 cooldown handling
    assert "errorCode === 'E007'" in js
    assert "response.status === 429" in js
    assert "startRateLimitCooldown" in js
    assert "lockToLoginGate" in js

    # Must NEVER call legacy POST /api/v1/config/key (which tries to write /app/.env)
    assert not re.search(r"['\"]/api/v1/config/key['\"]", js), (
        "admin-portal must never call legacy /api/v1/config/key"
    )


def test_v16_ap04_all_six_admin_modules_and_self_origin_guard():
    html = INDEX_HTML.read_text(encoding="utf-8")
    js = APP_JS.read_text(encoding="utf-8")

    for mod_id in (
        'id="module-overview"',
        'id="module-security"',
        'id="module-keys"',
        'id="module-devices"',
        'id="module-audit"',
        'id="module-data"',
    ):
        assert mod_id in html, f"Missing module panel {mod_id}"

    for sub_id in (
        'id="subtab-submissions"',
        'id="subtab-exams"',
        'id="subtab-gradebooks"',
        'id="subtab-apk"',
        'id="subtab-ai"',
    ):
        assert sub_id in html, f"Missing data sub-tab {sub_id}"

    expected_endpoints = (
        "/api/v1/admin/overview",
        "/api/v1/admin/security/settings",
        "/api/v1/admin/ip-rules",
        "/api/v1/admin/access-keys",
        "/api/v1/admin/devices",
        "/api/v1/admin/devices/revoke-all",
        "/api/v1/admin/audit-logs",
        "/api/v1/admin/app/upload-apk",
        "/api/v1/submissions/bulk-delete",
        "/api/v1/submissions/",
        "/api/v1/exams",
        "/api/v1/gradebooks",
        "/api/v1/app/install-info",
        "/api/v1/auth/providers/accounts",
        "/api/v1/auth/providers/logs",
    )
    for ep in expected_endpoints:
        assert ep in js, f"Expected backend endpoint '{ep}' not wired in app.js"

    # Anti-lockout + AUTO exam protection + Teacher origin self-origin guard
    assert "auto_whitelist_caller" in js
    assert "ex.exam_id === 'AUTO'" in js
    assert "candidate !== window.location.origin" in js
    assert "http://127.0.0.1:8008" in js
    assert "'?akey='" in js
    assert "'/app'" in js
    assert "'/install'" in js

    # Exact 6 backend access_audit_logs.action values in filter dropdown (no stale values)
    for exact_action in (
        'value="allowed"',
        'value="ip_blocked"',
        'value="device_blocked"',
        'value="key_invalid"',
        'value="device_limit"',
        'value="rate_limited"',
    ):
        assert exact_action in html, f"Missing exact audit action option {exact_action} in index.html"
    for stale_action in ("blocked_ip", "blocked_device", "blocked_key", "pending_approval"):
        assert stale_action not in html, f"Stale audit action '{stale_action}' found in index.html"
        assert stale_action not in js, f"Stale audit action '{stale_action}' found in app.js"


def test_v16_ap05_unprivileged_nginx_and_dockerfile_hardening():
    nginx = NGINX_CONF.read_text(encoding="utf-8")
    dockerfile = DOCKERFILE.read_text(encoding="utf-8")

    # Static-only unprivileged Nginx config on :8080
    assert "listen 8080;" in nginx
    assert "server_tokens off;" in nginx
    assert "client_max_body_size 160m;" in nginx
    assert "location = /healthz" in nginx
    assert "Content-Security-Policy" in nginx
    assert "frame-ancestors 'none'" in nginx
    assert "X-Content-Type-Options" in nginx
    assert "X-Frame-Options" in nginx
    assert "Referrer-Policy" in nginx
    assert "X-Robots-Tag" in nginx
    assert "try_files $uri $uri/ /index.html;" in nginx
    assert "proxy_pass" not in nginx, "nginx.conf must stay static-only (Caddy proxies /api/v1/* directly)"

    # Unprivileged Dockerfile with BusyBox wget HEALTHCHECK
    assert "FROM nginxinc/nginx-unprivileged:1.27-alpine" in dockerfile
    assert "COPY nginx.conf /etc/nginx/conf.d/default.conf" in dockerfile
    assert "COPY index.html styles.css app.js /usr/share/nginx/html/" in dockerfile
    assert "EXPOSE 8080" in dockerfile
    assert "HEALTHCHECK" in dockerfile
    assert "wget -qO- http://127.0.0.1:8080/healthz >/dev/null || exit 1" in dockerfile


def test_v16_ap06_runtime_js_behavior_in_node_vm():
    node_bin = shutil.which("node")
    assert node_bin, "Node.js is required for runtime behavior checks"

    harness = r"""
const fs = require('fs');
const vm = require('vm');
const appPath = process.argv[1];
const appCode = fs.readFileSync(appPath, 'utf8');

function makeStorage() {
  const map = new Map();
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => { map.set(String(k), String(v)); },
    removeItem: (k) => { map.delete(String(k)); },
    _dump: () => Object.fromEntries(map.entries()),
  };
}

function makeElement(id) {
  const classes = new Set();
  const listeners = {};
  const el = {
    id: id || '',
    value: '',
    checked: false,
    disabled: false,
    textContent: '',
    dataset: {},
    style: {},
    children: [],
    classList: {
      add: (...cs) => cs.forEach((c) => classes.add(c)),
      remove: (...cs) => cs.forEach((c) => classes.delete(c)),
      toggle: (c, force) => {
        if (force === undefined) {
          if (classes.has(c)) classes.delete(c);
          else classes.add(c);
        } else if (force) classes.add(c);
        else classes.delete(c);
      },
      contains: (c) => classes.has(c),
    },
    get firstChild() { return el.children[0] || null; },
    appendChild: (child) => { el.children.push(child); child.parentNode = el; return child; },
    removeChild: (child) => {
      const idx = el.children.indexOf(child);
      if (idx >= 0) el.children.splice(idx, 1);
      return child;
    },
    setAttribute: () => {},
    getAttribute: () => '',
    addEventListener: (ev, fn) => { (listeners[ev] = listeners[ev] || []).push(fn); },
    _emit: (ev, evtObj) => (listeners[ev] || []).forEach((fn) => fn(evtObj || {})),
  };
  return el;
}

async function runScenario(name, fetchHandler) {
  const elements = new Map();
  const getEl = (id) => {
    if (!elements.has(id)) elements.set(id, makeElement(id));
    return elements.get(id);
  };
  getEl('app-shell').classList.add('hidden');
  getEl('local-dev-banner').classList.add('hidden');

  const docListeners = {};
  const sessionStore = makeStorage();
  const localStore = makeStorage();
  const fetchCalls = [];

  const sandbox = {
    console,
    URL,
    URLSearchParams,
    Date,
    Math,
    Number,
    String,
    Boolean,
    Array,
    Object,
    Set,
    Map,
    JSON,
    encodeURIComponent,
    Node: function Node() {},
    FormData: function FormData() {},
    XMLHttpRequest: function XMLHttpRequest() {},
    sessionStorage: sessionStore,
    localStorage: localStore,
    navigator: {},
    window: {
      location: { origin: 'https://admin.example.vn' },
      setTimeout: () => 1,
      setInterval: () => 1,
      clearInterval: () => {},
      matchMedia: () => ({ matches: false }),
    },
    document: {
      documentElement: makeElement('html'),
      body: makeElement('body'),
      getElementById: getEl,
      querySelectorAll: () => [],
      createElement: (tag) => {
        const node = makeElement('');
        node.tagName = tag.toUpperCase();
        Object.setPrototypeOf(node, sandbox.Node.prototype);
        return node;
      },
      createTextNode: (txt) => {
        const node = { textContent: String(txt) };
        Object.setPrototypeOf(node, sandbox.Node.prototype);
        return node;
      },
      addEventListener: (ev, fn) => { (docListeners[ev] = docListeners[ev] || []).push(fn); },
    },
    fetch: async (url, opts) => {
      fetchCalls.push({ url, opts });
      return fetchHandler(url, opts);
    },
  };
  sandbox.window.document = sandbox.document;
  sandbox.window.sessionStorage = sessionStore;
  sandbox.window.localStorage = localStore;

  vm.runInNewContext(appCode, sandbox, { filename: 'app.js' });
  for (const fn of docListeners['DOMContentLoaded'] || []) {
    fn();
  }
  await new Promise((r) => setTimeout(r, 30));
  return { name, elements, fetchCalls, sessionStore, localStore };
}

(async () => {
  // Scenario 1: IP whitelist / access-key gate returns 403 on /config/key-status -> 0 calls to /admin/*
  const s1 = await runScenario('whitelist_blocked_probe', async (url) => ({
    ok: false,
    status: 403,
    headers: { get: () => 'application/json' },
    json: async () => ({ detail: { error_code: 'E006', message: 'Blocked' } }),
  }));
  const adminCallsS1 = s1.fetchCalls.filter((c) => c.url.includes('/api/v1/admin/'));
  if (adminCallsS1.length !== 0) {
    throw new Error('Scenario 1 failed: made /admin/* calls when key-status returned 403');
  }
  if (s1.elements.get('login-view').classList.contains('hidden')) {
    throw new Error('Scenario 1 failed: login-view should stay visible');
  }

  // Scenario 2: Local dev mode (requires_admin_token: false) unlocks + shows local-dev-banner + guards self-origin
  const s2 = await runScenario('local_dev_unlock', async (url) => {
    if (url === '/api/v1/config/key-status') {
      return {
        ok: true,
        status: 200,
        headers: { get: () => 'application/json' },
        json: async () => ({ requires_admin_token: false, configured: false, provider: 'mock' }),
      };
    }
    if (url === '/api/v1/admin/overview') {
      return {
        ok: true,
        status: 200,
        headers: { get: () => 'application/json' },
        json: async () => ({
          caller_ip: '127.0.0.1',
          db_backend: 'postgresql',
          secrets_encrypted_at_rest: true,
          counts: {},
          settings: {},
          recent_logs: [],
        }),
      };
    }
    if (url === '/health') {
      return {
        ok: true,
        status: 200,
        headers: { get: () => 'application/json' },
        json: async () => ({ status: 'ok', version: '1.4.0', db_ok: true }),
      };
    }
    return {
      ok: true,
      status: 200,
      headers: { get: () => 'application/json' },
      json: async () => ({}),
    };
  });
  if (s2.elements.get('app-shell').classList.contains('hidden')) {
    throw new Error('Scenario 2 failed: app-shell should be visible in local dev mode');
  }
  if (s2.elements.get('local-dev-banner').classList.contains('hidden')) {
    throw new Error('Scenario 2 failed: local-dev-banner should be visible in local dev mode');
  }
  if ('edumark_admin_portal_token' in s2.localStore._dump()) {
    throw new Error('Scenario 2 failed: token must never be written to localStorage');
  }

  console.log(JSON.stringify({ ok: true, s1Calls: s1.fetchCalls.length, s2Calls: s2.fetchCalls.length }));
})().catch((err) => {
  console.error(err.stack || err.message);
  process.exit(1);
});
"""
    proc = subprocess.run(
        [node_bin, "-e", harness, str(APP_JS)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Runtime VM harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    parsed = json.loads(proc.stdout.strip())
    assert parsed["ok"] is True
