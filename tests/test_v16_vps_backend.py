from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
import json
import os
import re
import threading

from fastapi.testclient import TestClient
from starlette.requests import Request

from backend.app.api import routes
from backend.app.core.config import settings
from backend.app.core.database import db
from backend.app.main import app
from backend.app.services.access_control import clear_auth_rate_limits
from scripts.start_admin_portal import (
    MAX_BODY_BYTES,
    _safe_resolve_static_file,
    create_admin_portal_server,
)

client = TestClient(app)
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ==============================================================================
# 1. Backend Auth Hardening (Admin Brute-Force 429, Non-Root /config/key, _client_ip)
# ==============================================================================


def test_v16_01_admin_bruteforce_rate_limit_and_valid_token_bypass(monkeypatch):
    clear_auth_rate_limits()
    monkeypatch.setattr(settings, "ADMIN_API_TOKEN", "adm_secret_v16_token")
    monkeypatch.setattr(settings, "TRUST_PROXY_HEADERS", True)
    attacker_ip = "198.51.100.77"
    try:
        # 15 bad-token attempts -> 403 E007
        for i in range(15):
            r = client.get(
                "/api/v1/admin/overview",
                headers={"X-Admin-Token": f"wrong_{i}", "X-Forwarded-For": attacker_ip},
            )
            assert r.status_code == 403
            assert r.json()["detail"]["error_code"] == "E007"

        # 16th bad-token attempt from same IP -> 429 E010 rate-limited
        r16 = client.get(
            "/api/v1/admin/overview",
            headers={"X-Admin-Token": "wrong_16", "X-Forwarded-For": attacker_ip},
        )
        assert r16.status_code == 429
        assert r16.json()["detail"]["error_code"] == "E010"

        # Audit log recorded rate_limited event for attacker_ip
        logs = db.list_access_audit_logs(limit=30, action="rate_limited")
        assert any(lg.get("client_ip") == attacker_ip for lg in logs)

        # Anti-Lockout B2: valid X-Admin-Token ALWAYS bypasses rate-limit even from same IP
        r_ok = client.get(
            "/api/v1/admin/overview",
            headers={"X-Admin-Token": "adm_secret_v16_token", "X-Forwarded-For": attacker_ip},
        )
        assert r_ok.status_code == 200
        assert r_ok.json()["db_backend"] in ("sqlite", "postgresql")
    finally:
        clear_auth_rate_limits()


def test_v16_02_config_key_skips_env_write_in_non_local_and_handles_oserror(monkeypatch):
    clear_auth_rate_limits()
    monkeypatch.setattr(settings, "ADMIN_API_TOKEN", "adm_prod_v16")
    calls: list[str] = []

    def _boom_upsert(env_path: str, updates: dict[str, str]) -> None:
        calls.append(env_path)
        raise PermissionError("read-only /app/.env under non-root USER edumark")

    monkeypatch.setattr(routes, "_upsert_env_file", _boom_upsert)

    # A. Non-local (production) -> skips _upsert_env_file completely, returns 200
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    r_prod = client.post(
        "/api/v1/config/key",
        json={"api_key": "mock_gemini_prod_v16"},
        headers={"X-Admin-Token": "adm_prod_v16"},
    )
    assert r_prod.status_code == 200
    assert calls == []

    # B. Local env where .env is read-only -> catches OSError gracefully, returns 200
    monkeypatch.setattr(settings, "ENVIRONMENT", "local")
    r_local = client.post(
        "/api/v1/config/key",
        json={"api_key": "mock_gemini_local_v16"},
        headers={"X-Admin-Token": "adm_prod_v16"},
    )
    assert r_local.status_code == 200
    assert len(calls) == 1


def test_v16_03_client_ip_honors_trust_proxy_headers(monkeypatch):
    def _make_req(client_host: str, xff: str) -> Request:
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/api/v1/config/key-status",
            "headers": [(b"x-forwarded-for", xff.encode("ascii"))],
            "client": (client_host, 54321),
        }
        return Request(scope)

    req = _make_req("192.0.2.5", "203.0.113.10, 203.0.113.99")
    monkeypatch.setattr(settings, "TRUST_PROXY_HEADERS", True)
    assert routes._client_ip(req) == "203.0.113.99"

    monkeypatch.setattr(settings, "TRUST_PROXY_HEADERS", False)
    assert routes._client_ip(req) == "192.0.2.5"


# ==============================================================================
# 2. Local Dual-Port Admin Portal Proxy (`scripts/start_admin_portal.py`)
# ==============================================================================


def test_v16_04_start_admin_portal_static_traversal_proxy_host_and_size_cap(tmp_path):
    assert MAX_BODY_BYTES == 160 * 1024 * 1024

    # Prepare synthetic admin-portal directory + outside secret file
    static_dir = tmp_path / "admin-portal"
    static_dir.mkdir()
    (static_dir / "index.html").write_text("<!doctype html><html><body>Admin SPA</body></html>", encoding="utf-8")
    (static_dir / "app.js").write_text("console.log('ok');", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("TOP_SECRET_OUTSIDE", encoding="utf-8")

    # Unit check path traversal guard directly
    assert _safe_resolve_static_file(str(static_dir), "/../secret.txt") == (None, 403)
    assert _safe_resolve_static_file(str(static_dir), "/%2e%2e/secret.txt") == (None, 403)
    assert _safe_resolve_static_file(str(static_dir), "/sub/../../secret.txt") == (None, 403)
    assert _safe_resolve_static_file(str(static_dir), "/index.html")[1] == 200

    # Spin up mock upstream API server
    captured: list[dict] = []

    class _MockUpstream(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            pass

        def _handle(self):
            cl = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(cl) if cl > 0 else b""
            captured.append(
                {
                    "method": self.command,
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": body,
                }
            )
            if self.path == "/api/v1/admin/fail":
                payload = json.dumps({"detail": {"error_code": "E007", "message": "Denied"}}).encode("utf-8")
                self.send_response(403)
            else:
                payload = json.dumps({"ok": True, "host_seen": self.headers.get("Host")}).encode("utf-8")
                self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        do_GET = _handle
        do_POST = _handle
        do_PATCH = _handle
        do_DELETE = _handle

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), _MockUpstream)
    up_port = upstream.server_address[1]
    up_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    up_thread.start()

    portal = create_admin_portal_server(
        port=0,
        api_url=f"http://127.0.0.1:{up_port}",
        static_dir=str(static_dir),
        host="127.0.0.1",
        max_body_bytes=1024,
    )
    portal_port = portal.server_address[1]
    portal_thread = threading.Thread(target=portal.serve_forever, daemon=True)
    portal_thread.start()

    def _req(method: str, path: str, headers: dict | None = None, body: bytes | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", portal_port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            r = conn.getresponse()
            return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
        finally:
            conn.close()

    try:
        # 1. /healthz
        st, hdrs, raw = _req("GET", "/healthz")
        assert st == 200
        assert json.loads(raw)["status"] == "ok"

        # 2. Static index.html with CSP & security headers
        st, hdrs, raw = _req("GET", "/")
        assert st == 200
        assert b"Admin SPA" in raw
        assert "default-src 'self'" in hdrs.get("content-security-policy", "")
        assert hdrs.get("x-frame-options") == "DENY"
        assert hdrs.get("x-content-type-options") == "nosniff"
        assert hdrs.get("referrer-policy") == "no-referrer"

        # 3. Path traversal blocked over HTTP
        st_tr, _, raw_tr = _req("GET", "/%2e%2e/secret.txt")
        assert st_tr == 403
        assert b"TOP_SECRET_OUTSIDE" not in raw_tr

        # 4. API proxy: rewrites Host to upstream, forwards X-Admin-Token, strips X-Forwarded-Host/For
        st_api, hdrs_api, raw_api = _req(
            "GET",
            "/api/v1/app/install-info",
            headers={
                "X-Admin-Token": "tok_secret_888",
                "X-Forwarded-Host": f"127.0.0.1:{portal_port}",
                "X-Forwarded-For": "203.0.113.55",
            },
        )
        assert st_api == 200
        assert hdrs_api.get("cache-control") == "no-store"
        body_api = json.loads(raw_api)
        assert body_api["host_seen"] == f"127.0.0.1:{up_port}"
        last = captured[-1]
        assert last["headers"]["host"] == f"127.0.0.1:{up_port}"
        assert last["headers"]["x-admin-token"] == "tok_secret_888"
        assert "x-forwarded-host" not in last["headers"]
        assert "x-forwarded-for" not in last["headers"]

        # 5. Exact 4xx JSON relay
        st_403, _, raw_403 = _req("POST", "/api/v1/admin/fail", body=b"{}")
        assert st_403 == 403
        assert json.loads(raw_403)["detail"]["error_code"] == "E007"

        # 6. Oversized upload rejected with 413 before hitting upstream
        before_cnt = len(captured)
        st_413, _, raw_413 = _req(
            "POST",
            "/api/v1/admin/app/upload-apk",
            headers={"Content-Length": "2048", "Content-Type": "application/octet-stream"},
            body=b"x" * 2048,
        )
        assert st_413 == 413
        assert json.loads(raw_413)["detail"]["error_code"] == "E003"
        assert len(captured) == before_cnt
    finally:
        portal.shutdown()
        portal.server_close()
        upstream.shutdown()
        upstream.server_close()


# ==============================================================================
# 3. VPS Stack Contracts (`Caddyfile`, `docker-compose.vps.yml`, LF-only `.sh`)
# ==============================================================================


def test_v16_05_caddyfile_go_re2_safe_blocklist_and_1hop_admin_routing():
    caddy_path = os.path.join(_REPO_ROOT, "deploy", "vps", "Caddyfile")
    text = open(caddy_path, encoding="utf-8").read()

    # Go RE2 forbids lookahead/lookbehind assertions
    for forbidden in ("(?!", "(?=", "(?<=", "(?<!"):
        assert forbidden not in text, f"Go RE2 unsupported construct found in Caddyfile: {forbidden}"

    # Verify path_regexp expressions compile and preserve teacher /student & /config routes
    sub_patch_re = re.compile(r"^/api/v1/submissions/[^/]+/?$")
    assert sub_patch_re.match("/api/v1/submissions/sub_123") is not None
    assert sub_patch_re.match("/api/v1/submissions/sub_123/student") is None

    gb_patch_re = re.compile(r"^/api/v1/gradebooks/[^/]+/?$")
    assert gb_patch_re.match("/api/v1/gradebooks/gb_123") is not None
    assert gb_patch_re.match("/api/v1/gradebooks/gb_123/config") is None

    assert r"path_regexp ^/api/v1/submissions/[^/]+/?$" in text
    assert r"path_regexp ^/api/v1/gradebooks/[^/]+/?$" in text

    # Split into Teacher block & Admin block
    app_idx = text.index("{$APP_DOMAIN}")
    admin_idx = text.index("{$ADMIN_DOMAIN}")
    teacher_block = text[app_idx:admin_idx]
    admin_block = text[admin_idx:]

    # Teacher domain assertions
    assert "max_size 60MB" in teacher_block
    assert "redir @root_exact /app" in teacher_block
    assert "not path /api/v1/submissions/jobs/*" in teacher_block
    for blocked in (
        "/api/v1/admin",
        "/api/v1/admin/*",
        "/api/v1/auth/providers/accounts",
        "/api/v1/auth/providers/logs",
        "/api/v1/auth/providers/oauth/start",
        "/api/v1/config/key",
        "/api/v1/config/key/",
        "/api/v1/system/mobile-access",
        "/api/v1/submissions/bulk-delete",
        "/api/v1/submissions/grade-folder-path",
        "/api/v1/submissions/grade-folder-smart-path",
        "/api/v1/exams/*",
        "/api/v1/gradebooks/*",
    ):
        assert blocked in teacher_block

    # Teacher allowlisted mobile/OAuth endpoints must NOT be in blocked_admin_paths
    blocked_section = teacher_block[teacher_block.index("@blocked_admin_paths") : teacher_block.index("@blocked_exam_delete")]
    for allowed in (
        "/api/v1/config/key-status",
        "/api/v1/auth/providers/catalog",
        "/api/v1/auth/mobile",
        "/callback",
    ):
        assert allowed not in blocked_section

    # Admin domain assertions: 1-hop direct /api/v1/* -> edumark-api:8000 & static -> edumark-admin:8080
    assert "path /api/v1/* /health" in admin_block
    assert "max_size 160MB" in admin_block
    assert 'Cache-Control "no-store"' in admin_block
    assert "reverse_proxy edumark-api:8000" in admin_block
    assert "reverse_proxy edumark-admin:8080" in admin_block
    assert 'X-Frame-Options "DENY"' in admin_block
    assert 'X-Content-Type-Options "nosniff"' in admin_block
    assert 'Referrer-Policy "no-referrer"' in admin_block
    assert 'X-Robots-Tag "noindex, nofollow"' in admin_block
    assert "Strict-Transport-Security" in admin_block


def test_v16_06_vps_compose_zero_exposed_db_api_ports_and_lf_only_shell_scripts():
    compose_path = os.path.join(_REPO_ROOT, "deploy", "vps", "docker-compose.vps.yml")
    compose_text = open(compose_path, encoding="utf-8").read()

    # Slice per service block in docker-compose.vps.yml
    def _service_block(name: str, next_marker: str) -> str:
        start = compose_text.index(f"  {name}:")
        end = compose_text.index(next_marker, start)
        return compose_text[start:end]

    db_blk = _service_block("db", "  edumark-api:")
    api_blk = _service_block("edumark-api", "  edumark-admin:")
    adm_blk = _service_block("edumark-admin", "  caddy:")
    caddy_blk = _service_block("caddy", "networks:")

    # ZERO host ports on db, edumark-api, edumark-admin; ONLY caddy exposes 80 & 443
    assert "ports:" not in db_blk
    assert "ports:" not in api_blk
    assert "ports:" not in adm_blk
    assert '"80:80"' in caddy_blk and '"443:443"' in caddy_blk

    # Backend API production hardening + persistent data volume + healthcheck
    assert "ENVIRONMENT: production" in api_blk
    assert 'REQUIRE_POSTGRES: "true"' in api_blk
    assert "edumark_data:/app/backend/data" in api_blk
    assert "EDUMARK_DB_ENCRYPTION_KEY: ${EDUMARK_DB_ENCRYPTION_KEY:?" in api_blk
    assert "ADMIN_API_TOKEN: ${ADMIN_API_TOKEN:?" in api_blk
    assert "PUBLIC_BASE_URL: https://${APP_DOMAIN:?" in api_blk
    assert "TRUST_PROXY_HEADERS: \"true\"" in api_blk
    assert "healthcheck:" in api_blk and "urllib.request" in api_blk

    # Admin container read-only + tmpfs + /healthz healthcheck
    assert "read_only: true" in adm_blk
    assert "/var/cache/nginx" in adm_blk
    assert "healthcheck:" in adm_blk and "/healthz" in adm_blk

    # Caddy waits for both healthy
    assert "edumark-api:" in caddy_blk and "edumark-admin:" in caddy_blk
    assert caddy_blk.count("condition: service_healthy") == 2

    # Strictly LF (\n) ONLY on deploy/vps/*.sh (ZERO \r bytes!)
    for sh_name in ("backup_postgres.sh", "deploy.sh"):
        sh_path = os.path.join(_REPO_ROOT, "deploy", "vps", sh_name)
        raw = open(sh_path, "rb").read()
        assert b"\r" not in raw, f"{sh_name} contains CRLF (\\r) bytes!"
        assert raw.startswith(b"#!/usr/bin/env bash\n")

    backup_txt = open(os.path.join(_REPO_ROOT, "deploy", "vps", "backup_postgres.sh"), encoding="utf-8").read()
    assert "exec -T db" in backup_txt
    assert "pg_dump" in backup_txt and "--no-owner --no-acl" in backup_txt
    assert "gzip -t" in backup_txt and "chmod 600" in backup_txt
    assert "RETENTION_DAYS" in backup_txt

    deploy_txt = open(os.path.join(_REPO_ROOT, "deploy", "vps", "deploy.sh"), encoding="utf-8").read()
    assert "CHANGE_ME" in deploy_txt
    assert "up -d --build" in deploy_txt
    assert "port db 5432" in deploy_txt

    env_example = open(os.path.join(_REPO_ROOT, "deploy", "vps", ".env.vps.example"), encoding="utf-8").read()
    for k in ("APP_DOMAIN=", "ADMIN_DOMAIN=", "ACME_EMAIL=", "POSTGRES_PASSWORD=", "EDUMARK_DB_ENCRYPTION_KEY=", "ADMIN_API_TOKEN="):
        assert k in env_example

    readme = open(os.path.join(_REPO_ROOT, "deploy", "vps", "README-VPS.md"), encoding="utf-8").read()
    assert "ufw allow 443/tcp" in readme
    assert "backup_postgres.sh" in readme
    assert "start_admin_portal.py" in readme
