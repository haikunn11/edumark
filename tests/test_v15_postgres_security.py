from __future__ import annotations

import base64
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import os
import sqlite3
import tempfile
import uuid

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from backend.app.core.config import Settings, settings
from backend.app.core.crypto import (
    ENC_PREFIX,
    decrypt_secret_text,
    encrypt_secret_text,
    get_db_fernet,
    is_db_encryption_enabled,
    mask_database_url,
    mask_secret_code,
)
from backend.app.core.database import (
    EduMarkDatabase,
    _build_pg_pool_config,
    _is_pooler_postgres_url,
    _normalize_postgres_url,
    _translate_qmark_to_pg,
    db,
)
from backend.app.main import app
from backend.app.models.schemas import ExamRubric, SubmissionGradingRecord, SubmissionStatus
import scripts.migrate_sqlite_to_postgres as mig_mod
from scripts.migrate_sqlite_to_postgres import migrate_sqlite_to_postgres

client = TestClient(app)
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ==============================================================================
# 1. PostgreSQL Placeholder Translation & URL / TLS Normalization
# ==============================================================================


def test_v15_01_translate_qmark_to_pg_preserves_quotes_and_percents():
    sql = "SELECT * FROM submissions WHERE exam_id = ? AND notes = 'keep ? literal 50%' AND id IN (?, ?) RETURNING *"
    out = _translate_qmark_to_pg(sql)
    assert out == (
        "SELECT * FROM submissions WHERE exam_id = %s AND notes = 'keep ? literal 50%%' "
        "AND id IN (%s, %s) RETURNING *"
    )

    escaped_quote_sql = "SELECT * FROM exams WHERE title = 'can''t ask ?' AND exam_id = ?"
    out2 = _translate_qmark_to_pg(escaped_quote_sql)
    assert out2 == "SELECT * FROM exams WHERE title = 'can''t ask ?' AND exam_id = %s"

    # Hardened SQL lexer: double-quoted identifiers, line comments, nested block comments, dollar quotes
    complex_sql = (
        'SELECT "col?" , "weird""?%id" FROM t '
        "-- line comment ? 50%\n"
        "/* outer ? /* nested ? 10% */ still ? */ "
        "WHERE a = ? AND b = $$dollar ? 100%$$ AND c = $tag$tagged ? 25%$tag$ AND d = $1 AND e = ?"
    )
    out3 = _translate_qmark_to_pg(complex_sql)
    assert '"col?"' in out3
    assert '"weird""?%%id"' in out3
    assert "-- line comment ? 50%%\n" in out3
    assert "/* outer ? /* nested ? 10%% */ still ? */" in out3
    assert "$$dollar ? 100%%$$" in out3
    assert "$tag$tagged ? 25%%$tag$" in out3
    assert "AND d = $1 AND e = %s" in out3
    assert "WHERE a = %s AND" in out3


def test_v15_02_normalize_postgres_url_tls_and_masking():
    # Legacy postgres:// normalized and auto-enforces sslmode=require on remote production hosts
    remote = _normalize_postgres_url(
        "postgres://edumark_app:s3cr3tPass@db.internal-cloud.example:5432/edumark",
        ssl_mode="",
        environment="production",
    )
    assert remote.startswith("postgresql://")
    assert "sslmode=require" in remote

    # Localhost does not force sslmode=require unless explicitly requested
    local = _normalize_postgres_url(
        "postgresql://postgres:pw@127.0.0.1:5432/edumark",
        ssl_mode="",
        environment="production",
    )
    assert "sslmode=" not in local

    # Explicit ssl_mode wins
    explicit = _normalize_postgres_url(
        "postgresql://postgres:pw@127.0.0.1:5432/edumark",
        ssl_mode="verify-full",
        environment="local",
    )
    assert "sslmode=verify-full" in explicit

    masked = mask_database_url("postgresql://edumark_app:super_secret_pw@pg.example.com:5432/edumark?sslmode=require")
    assert "super_secret_pw" not in masked
    assert "edumark_app:***@pg.example.com:5432/edumark" in masked

    # Query-string password & passfile must also be redacted
    masked_q = mask_database_url(
        "postgresql://pg.example.com:5432/edumark?user=edumark&password=q_secret_99&passfile=/root/.pgpass&sslmode=require"
    )
    assert "q_secret_99" not in masked_q
    assert "/root/.pgpass" not in masked_q
    assert "password=***" in masked_q
    assert "passfile=***" in masked_q
    assert "sslmode=require" in masked_q

    # Both userinfo and query-string password redacted together
    masked_both = mask_database_url("postgresql://u:pw1@pg.example.com/db?password=pw2")
    assert "pw1" not in masked_both and "pw2" not in masked_both


# ==============================================================================
# 2. Fernet / HKDF / MultiFernet Encryption-at-Rest & Key Rotation
# ==============================================================================


def test_v15_03_fernet_encryption_at_rest_roundtrip_and_fallback(monkeypatch, tmp_path, caplog):
    fernet_key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "DB_ENCRYPTION_KEY", fernet_key)
    monkeypatch.setattr(settings, "DB_ENCRYPTION_KEY_PREV", "")
    monkeypatch.setattr(settings, "ADMIN_API_TOKEN", "")
    assert is_db_encryption_enabled() is True

    raw_secret = "AIzaSyTestSecretKey9876543210ABCDEF"
    secret_payload = json.dumps({"api_key": raw_secret})
    encrypted = encrypt_secret_text(secret_payload)
    assert encrypted.startswith(ENC_PREFIX)
    assert raw_secret not in encrypted
    assert encrypt_secret_text(encrypted) == encrypted  # idempotent
    assert decrypt_secret_text(encrypted) == secret_payload

    # Legacy plaintext JSON still decodes cleanly
    assert decrypt_secret_text('{"api_key":"legacy"}') == '{"api_key":"legacy"}'

    # Wrong key fails closed to `default` AND logs an error without leaking secret values
    monkeypatch.setattr(settings, "DB_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    with caplog.at_level(logging.ERROR, logger="backend.app.core.crypto"):
        assert decrypt_secret_text(encrypted) == "{}"
        assert decrypt_secret_text(encrypted, default="") == ""
    assert any("Failed to decrypt secret column" in r.message for r in caplog.records)
    assert all(raw_secret not in r.message and encrypted not in r.message for r in caplog.records)

    # Verify database writes ciphertext at rest and returns decrypted secret_json on read
    monkeypatch.setattr(settings, "DB_ENCRYPTION_KEY", fernet_key)
    local_db = EduMarkDatabase(db_path=str(tmp_path / "enc_test.db"))
    try:
        saved = local_db.save_provider_account(
            {
                "account_id": "acc_enc_1",
                "provider": "gemini",
                "auth_type": "api_key",
                "label": "Gemini Encrypted",
                "secret": {"api_key": raw_secret},
                "is_active": False,
            }
        )
        assert json.loads(saved["secret_json"])["api_key"] == raw_secret

        with sqlite3.connect(local_db.db_path) as raw_conn:
            stored_val = raw_conn.execute(
                "SELECT secret_json FROM provider_accounts WHERE account_id = 'acc_enc_1'"
            ).fetchone()[0]
        assert stored_val.startswith(ENC_PREFIX)
        assert raw_secret not in stored_val

        fetched = local_db.get_provider_account("acc_enc_1")
        assert fetched is not None
        assert json.loads(fetched["secret_json"])["api_key"] == raw_secret
    finally:
        local_db.close()


def test_v15_04_require_postgres_fails_closed_when_unconfigured(monkeypatch):
    monkeypatch.setattr(settings, "DATABASE_URL", "")
    monkeypatch.setattr(settings, "REQUIRE_POSTGRES", True)
    with pytest.raises(RuntimeError, match="REQUIRE_POSTGRES=true"):
        EduMarkDatabase()


def test_v15_05_health_hides_db_internals_and_admin_overview_exposes_them(monkeypatch):
    # Unauthenticated /api/v1/health & /health must NOT disclose db_backend or encryption flags
    for endpoint in ("/health", "/api/v1/health"):
        resp = client.get(endpoint)
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert body["db_ok"] is True
        assert "db_backend" not in body
        assert "secrets_encrypted_at_rest" not in body

    # Both /health and /api/v1/health must return HTTP 503 when db.ping() is False
    monkeypatch.setattr(db, "ping", lambda: False)
    for endpoint in ("/health", "/api/v1/health"):
        resp_down = client.get(endpoint)
        assert resp_down.status_code == 503
        down_body = resp_down.json()
        assert down_body["status"] == "degraded"
        assert down_body["db_ok"] is False

    # Restore ping & verify admin-guarded /api/v1/admin/overview exposes db_backend + encryption status
    monkeypatch.undo()
    monkeypatch.setattr(settings, "ADMIN_API_TOKEN", "admin-v15-test-token")
    res_unauth = client.get("/api/v1/admin/overview")
    assert res_unauth.status_code == 403

    res_admin = client.get("/api/v1/admin/overview", headers={"X-Admin-Token": "admin-v15-test-token"})
    assert res_admin.status_code == 200
    ov = res_admin.json()
    assert ov["db_backend"] in ("sqlite", "postgresql")
    assert isinstance(ov["secrets_encrypted_at_rest"], bool)


def test_v15_06_migrate_script_dry_run_on_synthetic_sqlite(tmp_path):
    src_path = str(tmp_path / "source.db")
    src_db = EduMarkDatabase(db_path=src_path)
    try:
        src_db.save_exam(ExamRubric(exam_id="MIG_EXAM", title="Đề Migration", total_points=10.0, questions=[]))
        src_db.save_submission(
            SubmissionGradingRecord(
                submission_id="sub_mig_1",
                exam_id="MIG_EXAM",
                student_name="Trần Minh An",
                status=SubmissionStatus.APPROVED,
            )
        )
        # Insert 1 active + 1 expired oauth_state directly to verify expired rows are skipped
        now = datetime.now(timezone.utc)
        with sqlite3.connect(src_path) as raw:
            raw.execute(
                """
                INSERT INTO oauth_states (state, provider, code_verifier, redirect_uri, extra_json, created_at, expires_at)
                VALUES (?, 'gemini', 'v_ok', 'https://cb', '{}', ?, ?),
                       (?, 'gemini', 'v_exp', 'https://cb', '{}', ?, ?)
                """,
                (
                    "st_active",
                    now.isoformat(),
                    (now + timedelta(minutes=10)).isoformat(),
                    "st_expired",
                    (now - timedelta(hours=2)).isoformat(),
                    (now - timedelta(hours=1)).isoformat(),
                ),
            )
    finally:
        src_db.close()

    summary = migrate_sqlite_to_postgres(sqlite_path=src_path, dry_run=True)
    assert summary["ok"] is True
    assert summary["dry_run"] is True
    by_tbl = {r["table"]: r for r in summary["tables"]}
    assert by_tbl["exams"]["sqlite_rows"] == 1
    assert by_tbl["submissions"]["sqlite_rows"] == 1
    assert by_tbl["security_settings"]["sqlite_rows"] == 1
    assert by_tbl["oauth_states"]["sqlite_rows"] == 1  # expired state skipped
    assert by_tbl["exams"]["status"] == "DRY_RUN"


def test_v15_08_env_file_alias_loading_and_blank_db_path_default(monkeypatch, tmp_path):
    for var in (
        "EDUMARK_DB_ENCRYPTION_KEY",
        "DB_ENCRYPTION_KEY",
        "EDUMARK_DB_ENCRYPTION_KEY_PREV",
        "DB_ENCRYPTION_KEY_PREV",
        "EDUMARK_DB_PATH",
        "DB_PATH",
        "DB_STATEMENT_TIMEOUT_MS",
        "DB_LOCK_TIMEOUT_MS",
        "ALLOW_SQLITE_IN_PROD",
        "ALLOW_PLAINTEXT_SECRETS_IN_PROD",
    ):
        monkeypatch.delenv(var, raising=False)

    dotenv = tmp_path / ".env.test"
    dotenv.write_text(
        "\n".join(
            [
                "EDUMARK_DB_ENCRYPTION_KEY=key-from-dotenv-alias",
                "EDUMARK_DB_ENCRYPTION_KEY_PREV=prev-key-from-dotenv",
                "EDUMARK_DB_PATH=",
                "DB_STATEMENT_TIMEOUT_MS=21000",
                "DB_LOCK_TIMEOUT_MS=4000",
                "ALLOW_SQLITE_IN_PROD=true",
                "ALLOW_PLAINTEXT_SECRETS_IN_PROD=true",
            ]
        ),
        encoding="utf-8",
    )
    loaded = Settings(_env_file=str(dotenv))
    assert loaded.DB_ENCRYPTION_KEY == "key-from-dotenv-alias"
    assert loaded.DB_ENCRYPTION_KEY_PREV == "prev-key-from-dotenv"
    assert loaded.DB_PATH.endswith("edumark.db")
    assert loaded.DB_STATEMENT_TIMEOUT_MS == 21000
    assert loaded.DB_LOCK_TIMEOUT_MS == 4000
    assert loaded.ALLOW_SQLITE_IN_PROD is True
    assert loaded.ALLOW_PLAINTEXT_SECRETS_IN_PROD is True


def test_v15_09_crypto_decoupled_from_admin_token_hkdf_and_multifernet_rotation(monkeypatch):
    # 1. ADMIN_API_TOKEN must NEVER activate DB encryption
    monkeypatch.setattr(settings, "DB_ENCRYPTION_KEY", "")
    monkeypatch.setattr(settings, "DB_ENCRYPTION_KEY_PREV", "")
    monkeypatch.setattr(settings, "ADMIN_API_TOKEN", "super-admin-token-rotating")
    assert is_db_encryption_enabled() is False
    assert get_db_fernet() is None

    # 2. DB_ENCRYPTION_KEY_PREV alone must NEVER activate DB encryption
    monkeypatch.setattr(settings, "DB_ENCRYPTION_KEY_PREV", Fernet.generate_key().decode("ascii"))
    assert is_db_encryption_enabled() is False
    assert get_db_fernet() is None

    # 3. Non-44-char key (e.g. Render 32-char generateValue) uses HKDF-SHA256 for new writes
    #    while still decrypting legacy bare-SHA256 blobs transparently
    render_key = "r3nd3r_g3n3r4t3d_32_ch4r_k3y_v15"
    monkeypatch.setattr(settings, "DB_ENCRYPTION_KEY", render_key)
    monkeypatch.setattr(settings, "DB_ENCRYPTION_KEY_PREV", "")
    hkdf_blob = encrypt_secret_text('{"k":"hkdf_ok"}')
    assert hkdf_blob.startswith(ENC_PREFIX)
    assert decrypt_secret_text(hkdf_blob) == '{"k":"hkdf_ok"}'

    # Legacy bare-SHA256 blob cannot decrypt hkdf_blob directly (proves domain-separated HKDF is used!)
    legacy_fernet = Fernet(base64.urlsafe_b64encode(hashlib.sha256(render_key.encode("utf-8")).digest()))
    with pytest.raises(Exception):
        legacy_fernet.decrypt(hkdf_blob[len(ENC_PREFIX) :].encode("ascii"))

    # Legacy bare-SHA256 blob still decrypts through decrypt_secret_text()
    legacy_blob = ENC_PREFIX + legacy_fernet.encrypt(b'{"k":"legacy_sha256"}').decode("ascii")
    assert decrypt_secret_text(legacy_blob) == '{"k":"legacy_sha256"}'

    # 4. Key rotation via MultiFernet: new primary Fernet + previous Render key
    new_primary = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "DB_ENCRYPTION_KEY", new_primary)
    monkeypatch.setattr(settings, "DB_ENCRYPTION_KEY_PREV", render_key)
    assert decrypt_secret_text(hkdf_blob) == '{"k":"hkdf_ok"}'
    assert decrypt_secret_text(legacy_blob) == '{"k":"legacy_sha256"}'

    rotated_blob = encrypt_secret_text('{"k":"new_primary"}')
    assert Fernet(new_primary.encode("ascii")).decrypt(rotated_blob[len(ENC_PREFIX) :].encode("ascii")) == b'{"k":"new_primary"}'


def test_v15_10_oauth_states_encrypted_atomic_pop_audit_mask_and_atomic_provider_active(monkeypatch, tmp_path):
    fernet_key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "DB_ENCRYPTION_KEY", fernet_key)
    monkeypatch.setattr(settings, "DB_ENCRYPTION_KEY_PREV", "")
    local_db = EduMarkDatabase(db_path=str(tmp_path / "sec_ops.db"))
    try:
        # A. oauth_states encrypts code_verifier & extra_json at rest + atomic DELETE ... RETURNING *
        expires = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
        local_db.save_oauth_state(
            {
                "state": "st_atomic_1",
                "provider": "gemini",
                "code_verifier": "pkce_secret_verifier_value_999",
                "redirect_uri": "https://edumark.example/cb",
                "extra": {"client_secret": "GOCSPX-super-secret-oauth"},
                "expires_at": expires,
            }
        )
        with sqlite3.connect(local_db.db_path) as raw:
            row = raw.execute(
                "SELECT code_verifier, extra_json FROM oauth_states WHERE state = 'st_atomic_1'"
            ).fetchone()
        assert row[0].startswith(ENC_PREFIX)
        assert row[1].startswith(ENC_PREFIX)
        assert "pkce_secret_verifier_value_999" not in row[0]
        assert "GOCSPX-super-secret-oauth" not in row[1]

        popped = local_db.pop_oauth_state("st_atomic_1")
        assert popped is not None
        assert popped["code_verifier"] == "pkce_secret_verifier_value_999"
        assert json.loads(popped["extra_json"])["client_secret"] == "GOCSPX-super-secret-oauth"
        # Second pop returns None (atomic delete prevents replay)
        assert local_db.pop_oauth_state("st_atomic_1") is None

        # B. access_audit_logs masks access_key_code before persisting
        assert mask_secret_code("TEACHER-SECRET-2026") == "TEA***026"
        assert mask_secret_code("GV001") == "GV***01"
        assert mask_secret_code("ABCD") == "****"
        assert mask_secret_code("") == ""

        audit_row = local_db.log_access_audit(
            client_ip="198.51.100.7",
            path="/api/v1/submissions/grade",
            action="key_invalid",
            reason="invalid",
            access_key_code="TEACHER-SECRET-2026",
        )
        assert audit_row["access_key_code"] == "TEA***026"
        with sqlite3.connect(local_db.db_path) as raw:
            stored_key = raw.execute(
                "SELECT access_key_code FROM access_audit_logs WHERE log_id = ?",
                (audit_row["log_id"],),
            ).fetchone()[0]
        assert stored_key == "TEA***026"
        assert "TEACHER-SECRET-2026" not in stored_key

        # C. Atomic single-active provider account switch
        local_db.save_provider_account(
            {"account_id": "p1", "provider": "gemini", "auth_type": "api_key", "secret": {"api_key": "k1"}, "is_active": True}
        )
        local_db.save_provider_account(
            {"account_id": "p2", "provider": "openai", "auth_type": "api_key", "secret": {"api_key": "k2"}, "is_active": True}
        )
        active_list = [a["account_id"] for a in local_db.list_provider_accounts() if a["is_active"]]
        assert active_list == ["p2"]
        local_db.set_active_provider_account("p1")
        active_list2 = [a["account_id"] for a in local_db.list_provider_accounts() if a["is_active"]]
        assert active_list2 == ["p1"]
    finally:
        local_db.close()


def test_v15_11_production_fail_closed_and_pooler_config_guards(monkeypatch, tmp_path):
    # A. Production without DATABASE_URL fails closed unless ALLOW_SQLITE_IN_PROD=True
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "DATABASE_URL", "")
    monkeypatch.setattr(settings, "REQUIRE_POSTGRES", False)
    monkeypatch.setattr(settings, "ALLOW_SQLITE_IN_PROD", False)
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        EduMarkDatabase()

    # Override ALLOW_SQLITE_IN_PROD=True succeeds
    monkeypatch.setattr(settings, "ALLOW_SQLITE_IN_PROD", True)
    monkeypatch.setattr(settings, "DB_PATH", str(tmp_path / "prod_override.db"))
    override_db = EduMarkDatabase()
    try:
        assert override_db.backend == "sqlite"
    finally:
        override_db.close()

    # B. Production + PostgreSQL without DB_ENCRYPTION_KEY fails closed unless ALLOW_PLAINTEXT_SECRETS_IN_PROD=True
    monkeypatch.setattr(settings, "DB_ENCRYPTION_KEY", "")
    monkeypatch.setattr(settings, "DB_ENCRYPTION_KEY_PREV", "")
    monkeypatch.setattr(settings, "ALLOW_PLAINTEXT_SECRETS_IN_PROD", False)
    with pytest.raises(RuntimeError, match="EDUMARK_DB_ENCRYPTION_KEY"):
        EduMarkDatabase(database_url="postgresql://u:p@db.example.com:5432/edumark")

    # C. Pooler detection + pool_max >= pool_min clamp + prepare_threshold=None
    monkeypatch.setattr(settings, "DB_POOL_MIN", 8)
    monkeypatch.setattr(settings, "DB_POOL_MAX", 3)
    monkeypatch.setattr(settings, "DB_STATEMENT_TIMEOUT_MS", 15000)
    monkeypatch.setattr(settings, "DB_LOCK_TIMEOUT_MS", 5000)

    direct_url = "postgresql://u:p@db.direct.example.com:5432/edumark?sslmode=require"
    pmin, pmax, kwargs = _build_pg_pool_config(direct_url)
    assert pmin == 8 and pmax == 8
    assert kwargs["prepare_threshold"] is None
    assert "statement_timeout=15000" in kwargs["options"]
    assert "lock_timeout=5000" in kwargs["options"]

    for pooler_url in (
        "postgresql://u:p@ep-cool-123-pooler.ap-southeast-1.aws.neon.tech/neondb?sslmode=require",
        "postgresql://u:p@aws-0-ap-southeast-1.pooler.supabase.com:6543/postgres?sslmode=require",
        "postgresql://u:p@custom.pgbouncer.local:6543/edumark",
        "postgresql://u:p@db.direct.example.com:5432/edumark?options=-c%20statement_timeout%3D9000",
    ):
        assert _is_pooler_postgres_url(pooler_url) is True
        _, _, pkwargs = _build_pg_pool_config(pooler_url)
        assert pkwargs["prepare_threshold"] is None
        assert "options" not in pkwargs


def test_v15_12_migration_guards_atomic_batch_and_remove_source(monkeypatch, tmp_path):
    # Build synthetic SQLite DB with plaintext provider_accounts, oauth_states (1 active + 1 expired),
    # access_keys, and access_audit_logs (raw code) + sibling -wal/-shm files
    src_path = str(tmp_path / "legacy_plain.db")
    monkeypatch.setattr(settings, "DB_ENCRYPTION_KEY", "")
    monkeypatch.setattr(settings, "DB_ENCRYPTION_KEY_PREV", "")
    src_db = EduMarkDatabase(db_path=src_path)
    try:
        src_db.save_provider_account(
            {
                "account_id": "acc_m1",
                "provider": "gemini",
                "auth_type": "api_key",
                "label": "Plain Gemini",
                "secret": {"api_key": "AIzaPlainMigrationKey"},
                "is_active": True,
            }
        )
        src_db.save_access_key({"key_id": "ak_1", "code": "GV-MIG-01", "owner_name": "Cô Lan"})
        now = datetime.now(timezone.utc)
        raw = sqlite3.connect(src_path)
        try:
            with raw:
                raw.execute(
                    """
                    INSERT INTO oauth_states (state, provider, code_verifier, redirect_uri, extra_json, created_at, expires_at)
                    VALUES (?, 'gemini', 'pkce_mig_live', 'https://cb', '{"client_secret":"cs_mig"}', ?, ?),
                           (?, 'gemini', 'pkce_mig_old', 'https://cb', '{}', ?, ?)
                    """,
                    (
                        "st_live",
                        now.isoformat(),
                        (now + timedelta(minutes=15)).isoformat(),
                        "st_old",
                        (now - timedelta(hours=3)).isoformat(),
                        (now - timedelta(hours=2)).isoformat(),
                    ),
                )
                raw.execute(
                    """
                    INSERT INTO access_audit_logs (client_ip, device_id, access_key_code, path, action, reason, created_at)
                    VALUES ('10.0.0.1', 'dev1', 'RAW-AUDIT-KEY-99', '/api/v1/x', 'key_invalid', 'bad', ?)
                    """,
                    (now.isoformat(),),
                )
            raw.execute("PRAGMA journal_mode=DELETE;")
        finally:
            raw.close()
    finally:
        src_db.close()

    # Create sibling -wal / -shm files to verify cleanup removes all 3 artifacts
    wal_path = f"{src_path}-wal"
    shm_path = f"{src_path}-shm"
    with open(wal_path, "wb") as f:
        f.write(b"wal")
    with open(shm_path, "wb") as f:
        f.write(b"shm")

    # 1. Refuses to migrate secrets without encryption unless allow_plaintext=True
    with pytest.raises(RuntimeError, match="--allow-plaintext"):
        migrate_sqlite_to_postgres(
            sqlite_path=src_path,
            database_url="postgresql://u:p@127.0.0.1:5432/edumark",
            allow_plaintext=False,
        )

    # 2. Fake atomic PostgreSQL pool capturing executemany batches, seed_from_env, and sample decrypts
    fernet_key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "DB_ENCRYPTION_KEY", fernet_key)

    state_capture: dict = {"seed_from_env": None, "tx_count": 0, "batches": [], "force_mismatch": False}

    class _FakeCursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def executemany(self, sql: str, params_seq):
            state_capture["batches"].append((sql, list(params_seq)))

        def execute(self, sql: str, params=None):
            state_capture["batches"].append((sql, [params] if params is not None else []))

    class _FakeRawConn:
        @contextmanager
        def transaction(self):
            state_capture["tx_count"] += 1
            yield

        def cursor(self):
            return _FakeCursor()

    class _FakePool:
        @contextmanager
        def connection(self):
            yield _FakeRawConn()

    class _FakeSelectResult:
        def __init__(self, rows):
            self._rows = rows

        def fetchone(self):
            return self._rows[0] if self._rows else None

        def fetchall(self):
            return list(self._rows)

    class _FakeConnectAdapter:
        def execute(self, sql: str, params=None):
            if "SELECT COUNT(*) AS c FROM " in sql:
                if state_capture["force_mismatch"] and "provider_accounts" in sql:
                    return _FakeSelectResult([{"c": 0}])
                return _FakeSelectResult([{"c": 10}])
            if "SELECT secret_json FROM provider_accounts" in sql:
                for b_sql, rows in state_capture["batches"]:
                    if "INSERT INTO provider_accounts" in b_sql:
                        return _FakeSelectResult([{"secret_json": rows[0][8]}])
                return _FakeSelectResult([])
            if "SELECT code_verifier, extra_json FROM oauth_states" in sql:
                for b_sql, rows in state_capture["batches"]:
                    if "INSERT INTO oauth_states" in b_sql:
                        return _FakeSelectResult([{"code_verifier": rows[0][2], "extra_json": rows[0][7]}])
                return _FakeSelectResult([])
            return _FakeSelectResult([])

    class _FakeTargetDB:
        def __init__(self, database_url: str = "", seed_from_env: bool = True):
            state_capture["seed_from_env"] = seed_from_env
            self._pool = _FakePool()

        @contextmanager
        def _connect(self):
            yield _FakeConnectAdapter()

        def close(self):
            pass

    monkeypatch.setattr(mig_mod, "EduMarkDatabase", _FakeTargetDB)

    # Run normal migration (remove_source=False): verifies single atomic txn, encryption, masking, warning
    res = migrate_sqlite_to_postgres(
        sqlite_path=src_path,
        database_url="postgresql://u:p@127.0.0.1:5432/edumark",
        remove_source=False,
    )
    assert res["ok"] is True
    assert res["decrypt_verified"] is True
    assert res["source_removed"] is False
    assert "CẢNH BÁO BẢO MẬT" in res["source_warning"]
    assert state_capture["seed_from_env"] is False
    assert state_capture["tx_count"] == 1
    assert os.path.isfile(src_path)

    # Check access_keys conflict DELETE, encrypted provider_accounts & oauth_states, and masked audit key
    assert any("DELETE FROM access_keys WHERE code = %s AND key_id != %s" in s for s, _ in state_capture["batches"])
    pa_batch = next(rows for s, rows in state_capture["batches"] if "INSERT INTO provider_accounts" in s)
    assert str(pa_batch[0][8]).startswith(ENC_PREFIX)
    assert "AIzaPlainMigrationKey" not in str(pa_batch[0][8])

    oa_batch = next(rows for s, rows in state_capture["batches"] if "INSERT INTO oauth_states" in s)
    assert len(oa_batch) == 1  # expired skipped
    assert str(oa_batch[0][2]).startswith(ENC_PREFIX)
    assert str(oa_batch[0][7]).startswith(ENC_PREFIX)

    audit_batch = next(rows for s, rows in state_capture["batches"] if "INSERT INTO access_audit_logs" in s)
    assert audit_batch[0][3] == "RAW***-99"

    # Run with remove_source=True when verification FAILS -> must NOT delete source files!
    state_capture["batches"].clear()
    state_capture["tx_count"] = 0
    state_capture["force_mismatch"] = True
    res_fail = migrate_sqlite_to_postgres(
        sqlite_path=src_path,
        database_url="postgresql://u:p@127.0.0.1:5432/edumark",
        remove_source=True,
    )
    assert res_fail["ok"] is False
    assert res_fail["source_removed"] is False
    assert os.path.isfile(src_path)

    # Run with remove_source=True when all_ok=True -> deletes .db, -wal, -shm cleanly!
    state_capture["batches"].clear()
    state_capture["tx_count"] = 0
    state_capture["force_mismatch"] = False
    res_rm = migrate_sqlite_to_postgres(
        sqlite_path=src_path,
        database_url="postgresql://u:p@127.0.0.1:5432/edumark",
        remove_source=True,
    )
    assert res_rm["ok"] is True
    assert res_rm["source_removed"] is True
    assert not os.path.exists(src_path)
    assert not os.path.exists(wal_path)
    assert not os.path.exists(shm_path)


def test_v15_13_ops_files_hardening_invariants():
    dockerfile = open(os.path.join(_REPO_ROOT, "Dockerfile"), encoding="utf-8").read()
    assert "USER edumark" in dockerfile
    assert "mkdir -p /app/backend/data/uploads /app/backend/app/static/icons /app/dist" in dockerfile
    assert "chown -R edumark:edumark /app/backend/data /app/backend/app/static /app/dist" in dockerfile
    assert "HEALTHCHECK" in dockerfile and "urllib.request" in dockerfile

    render_yaml = open(os.path.join(_REPO_ROOT, "render.yaml"), encoding="utf-8").read()
    assert "30 NGÀY" in render_yaml
    assert "DB_POOL_MAX" in render_yaml
    assert "CORS_ORIGINS" in render_yaml
    assert "EDUMARK_DB_ENCRYPTION_KEY_PREV" in render_yaml

    compose = open(os.path.join(_REPO_ROOT, "docker-compose.yml"), encoding="utf-8").read()
    assert "EDUMARK_DB_ENCRYPTION_KEY: ${EDUMARK_DB_ENCRYPTION_KEY:-}" in compose
    assert "ADMIN_API_TOKEN: ${ADMIN_API_TOKEN:-}" in compose
    assert "EDUMARK_DB_ENCRYPTION_KEY:?" not in compose


# ==============================================================================
# 3. Live PostgreSQL Integration & Migration Gate (when EDUMARK_TEST_DATABASE_URL set)
# ==============================================================================


@pytest.mark.skipif(
    not os.getenv("EDUMARK_TEST_DATABASE_URL", "").strip(),
    reason="Set EDUMARK_TEST_DATABASE_URL to run live PostgreSQL integration checks",
)
def test_v15_07_live_postgresql_crud_audit_ring_and_migration(monkeypatch):
    pg_url = os.environ["EDUMARK_TEST_DATABASE_URL"].strip()
    fernet_key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "DB_ENCRYPTION_KEY", fernet_key)

    pg_db = EduMarkDatabase(database_url=pg_url)
    try:
        assert pg_db.is_postgres is True
        assert pg_db.ping() is True

        # Unique key collision -> ValueError (not raw psycopg UniqueViolation)
        ak_code = f"PG-{uuid.uuid4().hex[:6].upper()}"
        ak = pg_db.save_access_key({"code": ak_code, "owner_name": "Cô Hà PG", "max_devices": 3})
        assert ak["code"] == ak_code
        with pytest.raises(ValueError, match="đã tồn tại"):
            pg_db.save_access_key({"code": ak_code, "owner_name": "Trùng Mã"})

        # RETURNING * on provider_auth_logs & access_audit_logs
        auth_ev = pg_db.log_provider_auth_event("gemini", "test_pg", "ok", "verified")
        assert int(auth_ev["log_id"]) >= 1
        audit_ev = pg_db.log_access_audit("127.0.0.1", "/api/v1/health", "allowed", "pg ok")
        assert int(audit_ev["log_id"]) >= 1

        # Fernet encrypted at rest inside real PostgreSQL
        raw_api_key = "AIzaSyLivePgTestKey1234567890"
        pg_db.save_provider_account(
            {
                "account_id": "acc_pg_live",
                "provider": "gemini",
                "auth_type": "api_key",
                "label": "PG Encrypted",
                "secret": {"api_key": raw_api_key},
                "is_active": False,
            }
        )
        with pg_db._connect() as conn:
            raw_row = conn.execute(
                "SELECT secret_json FROM provider_accounts WHERE account_id = ?",
                ("acc_pg_live",),
            ).fetchone()
        assert raw_row is not None
        assert str(raw_row["secret_json"]).startswith(ENC_PREFIX)
        assert raw_api_key not in str(raw_row["secret_json"])

        # Real SQLite -> PostgreSQL idempotent migration parity check
        with tempfile.TemporaryDirectory() as tmpdir:
            sqlite_file = os.path.join(tmpdir, "legacy.db")
            legacy = EduMarkDatabase(db_path=sqlite_file)
            try:
                legacy.save_exam(ExamRubric(exam_id="PG_MIG_EX", title="Từ SQLite", total_points=10.0, questions=[]))
                legacy.log_access_audit("10.0.0.5", "/api/v1/test", "allowed", "seed")
            finally:
                legacy.close()

            res1 = migrate_sqlite_to_postgres(sqlite_path=sqlite_file, database_url=pg_url)
            res2 = migrate_sqlite_to_postgres(sqlite_path=sqlite_file, database_url=pg_url)
            assert res1["ok"] is True and res2["ok"] is True
            assert pg_db.get_exam("PG_MIG_EX") is not None
    finally:
        pg_db.delete_access_key(ak["key_id"]) if "ak" in locals() else None
        pg_db.delete_provider_account("acc_pg_live")
        pg_db.delete_exam("PG_MIG_EX")
        pg_db.close()
