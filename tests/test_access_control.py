from __future__ import annotations

import concurrent.futures
import ipaddress
import json
import uuid

import pytest
from fastapi.testclient import TestClient

from backend.app.core.config import Settings, settings
from backend.app.core.database import db
from backend.app.core.security import resolve_client_ip
from backend.app.main import app
from backend.app.services import auth_service


@pytest.fixture()
def secure_env(tmp_path, monkeypatch):
    """Cô lập mỗi test auth vào một SQLite DB riêng ở mode staging (auth bắt buộc)."""
    test_db = str(tmp_path / "auth_test.db")
    monkeypatch.setattr(db, "db_path", test_db)
    monkeypatch.setattr(settings, "ENVIRONMENT", "staging")
    monkeypatch.setattr(settings, "AUTH_DISABLED_LOCAL", False)
    monkeypatch.setattr(settings, "CORS_ORIGINS", "https://edumark.example.edu")
    monkeypatch.setattr(settings, "BOOTSTRAP_ADMIN_EMAIL", "admin@edumark.edu")
    monkeypatch.setattr(settings, "BOOTSTRAP_ADMIN_PASSWORD", "Admin#StrongPass2026!")
    monkeypatch.setattr(settings, "TRUSTED_PROXY_CIDRS", "")
    auth_service.ensure_bootstrap_admin()
    return test_db


def _https_client() -> TestClient:
    return TestClient(app, base_url="https://edumark.example.edu")


def _login(client: TestClient, email: str, password: str, device_id: str | None = None, headers: dict | None = None):
    did = device_id or str(uuid.uuid4())
    return client.post(
        "/api/v1/auth/login",
        json={
            "email": email,
            "password": password,
            "device_id": did,
            "device_label": "Pytest Browser",
        },
        headers=headers or {},
    ), did


def test_a01_migration_idempotent_and_preserves_existing_data(tmp_path, monkeypatch):
    test_db = str(tmp_path / "mig_test.db")
    monkeypatch.setattr(db, "db_path", test_db)
    db._init_schema()
    from backend.app.models.schemas import ExamRubric
    db.save_exam(ExamRubric(exam_id="EXAM_KEEP", title="Đề giữ nguyên", grade=7, total_points=10.0, questions=[]))

    v1 = db.run_migrations()
    v2 = db.run_migrations()
    assert v1 == [1]
    assert v2 == [1]
    assert db.get_exam("EXAM_KEEP") is not None


def test_a02_a03_auth_cookies_csrf_origin_and_password_change(secure_env):
    client = _https_client()

    # Unauthenticated request -> 401 AUTH_REQUIRED
    r_unauth = client.get("/api/v1/exams")
    assert r_unauth.status_code == 401
    assert r_unauth.json()["detail"]["error_code"] == "AUTH_REQUIRED"

    # Nonexistent & wrong password -> identical LOGIN_FAILED
    r_no_user, _ = _login(client, "nobody@edumark.edu", "SomePass!12345")
    r_bad_pw, _ = _login(client, "admin@edumark.edu", "WrongPass!12345")
    assert r_no_user.status_code == 401
    assert r_bad_pw.status_code == 401
    assert r_no_user.json()["detail"]["error_code"] == "LOGIN_FAILED"
    assert r_bad_pw.json()["detail"]["error_code"] == "LOGIN_FAILED"

    # Admin login
    r_ok, _ = _login(client, "admin@edumark.edu", "Admin#StrongPass2026!")
    assert r_ok.status_code == 200
    body = r_ok.json()
    csrf = body["csrf_token"]
    assert "password_hash" not in json.dumps(body)
    set_cookie = r_ok.headers.get("set-cookie", "")
    assert "HttpOnly" in set_cookie
    assert "SameSite=lax" in set_cookie or "SameSite=Lax" in set_cookie

    # Missing CSRF on mutation -> 403 CSRF_INVALID
    r_no_csrf = client.post(
        "/api/v1/admin/users",
        json={
            "email": "teacher1@edumark.edu",
            "display_name": "Cô Lan",
            "role": "teacher",
            "temporary_password": "Temp!TeacherPass2026",
            "max_devices": 3,
        },
    )
    assert r_no_csrf.status_code == 403
    assert r_no_csrf.json()["detail"]["error_code"] == "CSRF_INVALID"

    # Wrong Origin -> 403 CSRF_INVALID
    r_bad_origin = client.post(
        "/api/v1/admin/users",
        headers={"X-CSRF-Token": csrf, "Origin": "https://evil.attacker.com"},
        json={
            "email": "teacher1@edumark.edu",
            "display_name": "Cô Lan",
            "role": "teacher",
            "temporary_password": "Temp!TeacherPass2026",
            "max_devices": 3,
        },
    )
    assert r_bad_origin.status_code == 403
    assert r_bad_origin.json()["detail"]["error_code"] == "CSRF_INVALID"

    # Create teacher legitimately
    r_create = client.post(
        "/api/v1/admin/users",
        headers={"X-CSRF-Token": csrf},
        json={
            "email": "teacher1@edumark.edu",
            "display_name": "Cô Lan",
            "role": "teacher",
            "temporary_password": "Temp!TeacherPass2026",
            "max_devices": 3,
        },
    )
    assert r_create.status_code == 201
    t_summary = r_create.json()
    assert t_summary["must_change_password"] is True
    assert "password_hash" not in t_summary

    # Teacher logs in on separate client -> forced password change blocks normal routes
    t_client = _https_client()
    rt_login, _ = _login(t_client, "teacher1@edumark.edu", "Temp!TeacherPass2026")
    assert rt_login.status_code == 200
    t_csrf = rt_login.json()["csrf_token"]
    assert t_client.get("/api/v1/exams").status_code == 403

    # Change password
    r_pwd = t_client.post(
        "/api/v1/auth/password",
        headers={"X-CSRF-Token": t_csrf},
        json={
            "current_password": "Temp!TeacherPass2026",
            "new_password": "New!TeacherPass2026#",
        },
    )
    assert r_pwd.status_code == 204
    assert t_client.get("/api/v1/exams").status_code == 200

    # Logout revokes session
    assert t_client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": t_csrf}).status_code == 204
    r_after = t_client.get("/api/v1/exams")
    assert r_after.status_code == 401


def test_a04_ip_resolver_and_policy_spoof_resistance(secure_env, monkeypatch):
    class FakeClient:
        def __init__(self, host):
            self.host = host

    class FakeReq:
        def __init__(self, host, headers):
            self.client = FakeClient(host)
            self.headers = headers

    # Untrusted peer spoofing X-Forwarded-For -> ignored
    trusted = [ipaddress.ip_network("10.0.0.0/8")]
    req_spoof = FakeReq("198.51.100.25", {"x-forwarded-for": "203.0.113.5"})
    assert str(resolve_client_ip(req_spoof, trusted)) == "198.51.100.25"

    # Trusted proxy chain -> walks right-to-left, picks first untrusted
    req_proxy = FakeReq("10.1.2.3", {"x-forwarded-for": "198.51.100.9, 203.0.113.42, 10.9.9.9"})
    assert str(resolve_client_ip(req_proxy, trusted)) == "203.0.113.42"

    # IPv6 trusted proxy + malformed chain -> None (fail closed)
    req_bad = FakeReq("10.1.2.3", {"x-forwarded-for": "not-an-ip, 10.9.9.9"})
    assert resolve_client_ip(req_bad, trusted) is None

    # End-to-end IP allowlist check on login & protected request
    admin_client = _https_client()
    r_adm, _ = _login(admin_client, "admin@edumark.edu", "Admin#StrongPass2026!")
    csrf = r_adm.json()["csrf_token"]
    u = admin_client.post(
        "/api/v1/admin/users",
        headers={"X-CSRF-Token": csrf},
        json={
            "email": "ipuser@edumark.edu",
            "display_name": "IP Teacher",
            "role": "teacher",
            "temporary_password": "Valid!SecretA#2026",
            "max_devices": 3,
        },
    ).json()
    # Restrict ipuser to 203.0.113.0/24; TestClient peer is 'testclient' -> unresolved -> denied
    r_pol = admin_client.put(
        f"/api/v1/admin/users/{u['user_id']}/ip-policy",
        headers={"X-CSRF-Token": csrf},
        json={"allowed_cidrs": ["203.0.113.0/24"]},
    )
    assert r_pol.status_code == 200
    t_client = _https_client()
    r_denied, _ = _login(t_client, "ipuser@edumark.edu", "Valid!SecretA#2026")
    assert r_denied.status_code == 401
    assert r_denied.json()["detail"]["error_code"] == "LOGIN_FAILED"


def test_a05_device_cap_concurrency_and_revocation(secure_env):
    admin_client = _https_client()
    r_adm, _ = _login(admin_client, "admin@edumark.edu", "Admin#StrongPass2026!")
    csrf = r_adm.json()["csrf_token"]
    u = admin_client.post(
        "/api/v1/admin/users",
        headers={"X-CSRF-Token": csrf},
        json={
            "email": "cap@edumark.edu",
            "display_name": "Cap Teacher",
            "role": "teacher",
            "temporary_password": "Valid!SecretB#2026",
            "max_devices": 3,
        },
    ).json()

    # Concurrent login across 5 distinct devices -> max 3 succeed, 2 get 409
    def attempt_login(_idx):
        c = _https_client()
        resp, did = _login(c, "cap@edumark.edu", "Valid!SecretB#2026")
        return resp.status_code, did, resp.json().get("csrf_token", ""), c

    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as ex:
        results = list(ex.map(attempt_login, range(5)))

    statuses = [r[0] for r in results]
    assert statuses.count(200) == 3
    assert statuses.count(409) == 2

    # Same-device re-login does not consume extra slot
    ok_res = [r for r in results if r[0] == 200]
    first_did = ok_res[0][1]
    re_client = _https_client()
    r_re, _ = _login(re_client, "cap@edumark.edu", "Valid!SecretB#2026", device_id=first_did)
    assert r_re.status_code == 200

    # Admin revokes first device -> active session fails immediately
    r_rev = admin_client.delete(
        f"/api/v1/admin/users/{u['user_id']}/devices/{first_did}",
        headers={"X-CSRF-Token": csrf},
    )
    assert r_rev.status_code == 204
    r_next = re_client.get("/api/v1/auth/me")
    assert r_next.status_code == 401
    assert r_next.json()["detail"]["error_code"] == "SESSION_INVALID"


def test_a06_a07_rbac_conflicts_rate_limit_and_audit(secure_env):
    admin_client = _https_client()
    r_adm, _ = _login(admin_client, "admin@edumark.edu", "Admin#StrongPass2026!")
    csrf = r_adm.json()["csrf_token"]
    adm_id = r_adm.json()["user"]["user_id"]

    # Create teacher & duplicate email check
    r_t = admin_client.post(
        "/api/v1/admin/users",
        headers={"X-CSRF-Token": csrf},
        json={
            "email": "rbac@edumark.edu",
            "display_name": "RBAC Teacher",
            "role": "teacher",
            "temporary_password": "Valid!SecretC#2026",
            "max_devices": 3,
        },
    )
    assert r_t.status_code == 201
    r_dup = admin_client.post(
        "/api/v1/admin/users",
        headers={"X-CSRF-Token": csrf},
        json={
            "email": "RBAC@edumark.edu ",
            "display_name": "Dup",
            "role": "teacher",
            "temporary_password": "Valid!SecretC#2026",
            "max_devices": 3,
        },
    )
    assert r_dup.status_code == 409
    assert r_dup.json()["detail"]["error_code"] == "USER_EXISTS"

    # Cannot disable last active admin
    r_last = admin_client.delete(f"/api/v1/admin/users/{adm_id}", headers={"X-CSRF-Token": csrf})
    assert r_last.status_code == 409

    # Teacher cannot call admin endpoints or /config/key
    t_client = _https_client()
    rt, _ = _login(t_client, "rbac@edumark.edu", "Valid!SecretC#2026")
    t_csrf = rt.json()["csrf_token"]
    t_client.post(
        "/api/v1/auth/password",
        headers={"X-CSRF-Token": t_csrf},
        json={"current_password": "Valid!SecretC#2026", "new_password": "Changed!SecretC#2026"},
    )
    assert t_client.get("/api/v1/admin/users").status_code == 403
    assert t_client.post("/api/v1/config/key", headers={"X-CSRF-Token": t_csrf}, json={"api_key": "mock_123"}).status_code == 403

    # Rate limit: 5 failures -> 6th returns 429 + Retry-After
    rl_client = _https_client()
    for _ in range(5):
        rf, _ = _login(rl_client, "rbac@edumark.edu", "Wrong!Pass123456")
        assert rf.status_code == 401
    r6, _ = _login(rl_client, "rbac@edumark.edu", "Wrong!Pass123456")
    assert r6.status_code == 429
    assert r6.json()["detail"]["error_code"] == "LOGIN_RATE_LIMITED"
    assert int(r6.headers.get("retry-after", "0")) >= 1

    # Audit redaction check
    with db._connect() as conn:
        rows = conn.execute("SELECT details_json FROM security_audit_events").fetchall()
    joined = "\n".join(r["details_json"] for r in rows)
    assert "Valid!SecretC#2026" not in joined
    assert "Admin#StrongPass2026!" not in joined


def test_a09_pwa_manifest_icons_and_sw_isolation():
    client = _https_client()
    r_man = client.get("/static/manifest.json")
    assert r_man.status_code == 200
    man = r_man.json()
    assert man["start_url"] == "/app"
    assert man["display"] == "standalone"
    assert len(man["icons"]) == 2
    for icon in man["icons"]:
        ri = client.get(icon["src"])
        assert ri.status_code == 200
        assert ri.headers["content-type"].startswith("image/png")

    r_sw = client.get("/static/sw.js")
    assert r_sw.status_code == 200
    assert "/api/" in r_sw.text
    assert "/auth/" in r_sw.text


def test_deployment_config_rejects_unsafe_staging():
    bad_bypass = Settings(ENVIRONMENT="staging", AUTH_DISABLED_LOCAL=True, CORS_ORIGINS="https://a.example.com")
    with pytest.raises(RuntimeError):
        bad_bypass.validate_deployment_security()

    bad_cors = Settings(ENVIRONMENT="production", AUTH_DISABLED_LOCAL=False, CORS_ORIGINS="*")
    with pytest.raises(RuntimeError):
        bad_cors.validate_deployment_security()
