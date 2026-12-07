from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
import sqlite3
import sys

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from backend.app.core.config import settings  # noqa: E402
from backend.app.core.crypto import (  # noqa: E402
    ENC_PREFIX,
    decrypt_secret_text,
    encrypt_secret_text,
    is_db_encryption_enabled,
    mask_database_url,
    mask_secret_code,
)
from backend.app.core.database import (  # noqa: E402
    EduMarkDatabase,
    _is_postgres_url,
    _translate_qmark_to_pg,
)


@dataclass(frozen=True)
class TableSpec:
    name: str
    columns: tuple[str, ...]
    pk_column: str
    has_serial_log_id: bool = False


TABLE_SPECS: tuple[TableSpec, ...] = (
    TableSpec("exams", ("exam_id", "payload_json", "updated_at"), "exam_id"),
    TableSpec("submissions", ("submission_id", "exam_id", "status", "created_at", "payload_json"), "submission_id"),
    TableSpec("batch_jobs", ("job_id", "exam_id", "status", "created_at", "payload_json"), "job_id"),
    TableSpec("gradebooks", ("gradebook_id", "name", "exam_id", "file_path", "config_json", "updated_at"), "gradebook_id"),
    TableSpec(
        "provider_accounts",
        (
            "account_id",
            "provider",
            "auth_type",
            "label",
            "account_email",
            "base_url",
            "vision_model",
            "reasoning_model",
            "secret_json",
            "is_active",
            "status",
            "last_tested_at",
            "last_error",
            "created_at",
            "updated_at",
        ),
        "account_id",
    ),
    TableSpec(
        "provider_auth_logs",
        ("log_id", "account_id", "provider", "event_type", "status", "detail", "client_ip", "created_at"),
        "log_id",
        has_serial_log_id=True,
    ),
    TableSpec(
        "oauth_states",
        (
            "state",
            "provider",
            "code_verifier",
            "redirect_uri",
            "label",
            "vision_model",
            "reasoning_model",
            "extra_json",
            "created_at",
            "expires_at",
        ),
        "state",
    ),
    TableSpec(
        "security_settings",
        (
            "id",
            "ip_check_mode",
            "allow_loopback_bypass",
            "device_limit_enabled",
            "global_max_devices",
            "require_access_key",
            "require_device_approval",
            "public_apk_url",
            "updated_at",
        ),
        "id",
    ),
    TableSpec(
        "ip_rules",
        (
            "rule_id",
            "ip_or_cidr",
            "rule_type",
            "label",
            "is_active",
            "expires_at",
            "hit_count",
            "last_hit_at",
            "created_at",
            "updated_at",
        ),
        "rule_id",
    ),
    TableSpec(
        "access_keys",
        (
            "key_id",
            "code",
            "owner_name",
            "max_devices",
            "allowed_cidr",
            "is_active",
            "expires_at",
            "note",
            "created_at",
            "updated_at",
        ),
        "key_id",
    ),
    TableSpec(
        "registered_devices",
        (
            "device_id",
            "access_key_id",
            "device_name",
            "platform",
            "user_agent",
            "first_ip",
            "last_ip",
            "status",
            "request_count",
            "created_at",
            "last_seen_at",
        ),
        "device_id",
    ),
    TableSpec(
        "access_audit_logs",
        ("log_id", "client_ip", "device_id", "access_key_code", "path", "action", "reason", "created_at"),
        "log_id",
        has_serial_log_id=True,
    ),
)


def _sqlite_table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def _sqlite_table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {str(r["name"]) for r in rows}


def _build_upsert_sql(table_name: str, columns: tuple[str, ...], pk_column: str) -> str:
    cols_csv = ", ".join(columns)
    placeholders = ", ".join("?" for _ in columns)
    update_cols = [c for c in columns if c != pk_column]
    if not update_cols:
        return f"INSERT INTO {table_name} ({cols_csv}) VALUES ({placeholders}) ON CONFLICT({pk_column}) DO NOTHING"
    updates_csv = ", ".join(f"{c} = excluded.{c}" for c in update_cols)
    return (
        f"INSERT INTO {table_name} ({cols_csv}) VALUES ({placeholders}) "
        f"ON CONFLICT({pk_column}) DO UPDATE SET {updates_csv}"
    )


def _transform_row(table_name: str, columns: tuple[str, ...], row: sqlite3.Row) -> tuple:
    vals = [row[col] for col in columns]
    if table_name == "provider_accounts" and "secret_json" in columns:
        idx = columns.index("secret_json")
        vals[idx] = encrypt_secret_text(str(vals[idx] or "{}"))
    elif table_name == "oauth_states":
        if "code_verifier" in columns:
            idx = columns.index("code_verifier")
            vals[idx] = encrypt_secret_text(str(vals[idx] or ""))
        if "extra_json" in columns:
            idx = columns.index("extra_json")
            vals[idx] = encrypt_secret_text(str(vals[idx] or "{}"))
    elif table_name == "access_audit_logs" and "access_key_code" in columns:
        idx = columns.index("access_key_code")
        vals[idx] = mask_secret_code(str(vals[idx] or ""))
    return tuple(vals)


def _remove_sqlite_source_files(abs_sqlite: str) -> list[str]:
    removed: list[str] = []
    for candidate in (abs_sqlite, f"{abs_sqlite}-wal", f"{abs_sqlite}-shm"):
        if os.path.isfile(candidate):
            os.remove(candidate)
            removed.append(candidate)
    return removed


def migrate_sqlite_to_postgres(
    sqlite_path: str,
    database_url: str = "",
    dry_run: bool = False,
    verify_only: bool = False,
    allow_plaintext: bool = False,
    remove_source: bool = False,
) -> dict:
    """
    Atomically and idempotently migrate all 12 SQLite tables into PostgreSQL and verify parity & decryption.

    Security & Ops guarantees:
    - Single PostgreSQL transaction with batched `executemany()` writes + sequence `setval()`.
    - Opens target DB with `seed_from_env=False` and resolves `access_keys.code` UNIQUE conflicts cleanly.
    - Intersects columns via `PRAGMA table_info` for legacy SQLite schema drift tolerance.
    - Skips expired `oauth_states` rows and encrypts `provider_accounts.secret_json` + `oauth_states.{code_verifier, extra_json}`.
    - Refuses migrating secret rows without `EDUMARK_DB_ENCRYPTION_KEY` unless `allow_plaintext=True`.
    - Verifies post-commit row counts and sample decryption; optionally removes plaintext `.db` (`-wal`/`-shm`) only when `all_ok=True`.
    """
    abs_sqlite = os.path.abspath(sqlite_path)
    if not os.path.isfile(abs_sqlite):
        raise FileNotFoundError(f"Không tìm thấy file SQLite nguồn: {abs_sqlite}")

    if not dry_run and not _is_postgres_url(database_url):
        raise ValueError("Cần cung cấp --database-url (hoặc biến môi trường DATABASE_URL) chuẩn postgresql://...")

    now_iso = datetime.now(timezone.utc).isoformat()
    encryption_enabled = is_db_encryption_enabled()
    extracted: dict[str, tuple[tuple[str, ...], list[sqlite3.Row]]] = {}
    report_rows: list[dict] = []
    all_ok = True
    decrypt_verified: bool | None = None
    source_removed = False
    removed_files: list[str] = []
    source_warning = ""

    src = sqlite3.connect(abs_sqlite, timeout=15.0)
    src.row_factory = sqlite3.Row
    target_db: EduMarkDatabase | None = None

    try:
        # 1. Extract SQLite rows using PRAGMA table_info column intersection (legacy drift safe)
        for spec in TABLE_SPECS:
            if not _sqlite_table_exists(src, spec.name):
                extracted[spec.name] = (spec.columns, [])
                continue
            existing_cols = _sqlite_table_columns(src, spec.name)
            cols = tuple(c for c in spec.columns if c in existing_cols)
            if spec.pk_column not in cols:
                extracted[spec.name] = ((), [])
                continue
            cols_sql = ", ".join(cols)
            if spec.name == "oauth_states" and "expires_at" in cols:
                rows = src.execute(
                    f"SELECT {cols_sql} FROM oauth_states WHERE expires_at >= ?",
                    (now_iso,),
                ).fetchall()
            else:
                rows = src.execute(f"SELECT {cols_sql} FROM {spec.name}").fetchall()
            extracted[spec.name] = (cols, rows)

        if dry_run:
            for spec in TABLE_SPECS:
                _, rows = extracted[spec.name]
                report_rows.append(
                    {
                        "table": spec.name,
                        "sqlite_rows": len(rows),
                        "pg_rows": None,
                        "migrated": len(rows),
                        "status": "DRY_RUN",
                    }
                )
            return {
                "ok": True,
                "sqlite_path": abs_sqlite,
                "database_url_masked": mask_database_url(database_url) if database_url else "",
                "dry_run": True,
                "verify_only": verify_only,
                "encryption_enabled": encryption_enabled,
                "decrypt_verified": None,
                "source_removed": False,
                "removed_files": [],
                "source_warning": "",
                "tables": report_rows,
            }

        has_provider_secrets = len(extracted["provider_accounts"][1]) > 0
        has_oauth_secrets = len(extracted["oauth_states"][1]) > 0
        if not verify_only and (has_provider_secrets or has_oauth_secrets) and not encryption_enabled and not allow_plaintext:
            raise RuntimeError(
                "SQLite nguồn chứa dữ liệu nhạy cảm (provider_accounts/oauth_states) nhưng chưa cấu hình "
                "EDUMARK_DB_ENCRYPTION_KEY! Hãy cấu hình khóa mã hóa trước khi migrate, hoặc thêm --allow-plaintext."
            )

        target_db = EduMarkDatabase(database_url=database_url, seed_from_env=False)

        # 2. Single atomic PostgreSQL transaction with batched executemany() writes + setval()
        if not verify_only:
            assert target_db._pool is not None
            with target_db._pool.connection() as raw_conn:
                with raw_conn.transaction():
                    with raw_conn.cursor() as cur:
                        for spec in TABLE_SPECS:
                            cols, rows = extracted[spec.name]
                            if not rows or not cols:
                                continue
                            batch = [_transform_row(spec.name, cols, r) for r in rows]
                            if spec.name == "access_keys" and "code" in cols and "key_id" in cols:
                                key_idx = cols.index("key_id")
                                code_idx = cols.index("code")
                                conflict_params = [
                                    (b[code_idx], b[key_idx]) for b in batch if str(b[code_idx] or "").strip()
                                ]
                                if conflict_params:
                                    cur.executemany(
                                        "DELETE FROM access_keys WHERE code = %s AND key_id != %s",
                                        conflict_params,
                                    )
                            upsert_sql = _translate_qmark_to_pg(_build_upsert_sql(spec.name, cols, spec.pk_column))
                            cur.executemany(upsert_sql, batch)
                            if spec.has_serial_log_id:
                                cur.execute(
                                    f"""
                                    SELECT setval(
                                        pg_get_serial_sequence('{spec.name}', '{spec.pk_column}'),
                                        GREATEST(COALESCE((SELECT MAX({spec.pk_column}) FROM {spec.name}), 1), 1),
                                        (SELECT COUNT(*) > 0 FROM {spec.name})
                                    )
                                    """
                                )

        # 3. Post-commit row parity + sample decrypt verification
        with target_db._connect() as pg_conn:
            for spec in TABLE_SPECS:
                _, rows = extracted[spec.name]
                src_count = len(rows)
                pg_row = pg_conn.execute(f"SELECT COUNT(*) AS c FROM {spec.name}").fetchone()
                pg_count = int(pg_row["c"]) if pg_row else 0
                ok = pg_count >= src_count
                if not ok:
                    all_ok = False
                report_rows.append(
                    {
                        "table": spec.name,
                        "sqlite_rows": src_count,
                        "pg_rows": pg_count,
                        "migrated": 0 if verify_only else src_count,
                        "status": "OK" if ok else "MISMATCH",
                    }
                )

            if encryption_enabled and (has_provider_secrets or has_oauth_secrets):
                decrypt_ok = True
                if has_provider_secrets:
                    sample_rows = pg_conn.execute(
                        "SELECT secret_json FROM provider_accounts LIMIT 5"
                    ).fetchall()
                    for sr in sample_rows:
                        raw_secret = str(sr["secret_json"] or "")
                        if not raw_secret:
                            continue
                        if not verify_only and not raw_secret.startswith(ENC_PREFIX):
                            decrypt_ok = False
                            break
                        sentinel = "__EDUMARK_DECRYPT_FAIL__"
                        dec = decrypt_secret_text(raw_secret, default=sentinel)
                        if dec == sentinel:
                            decrypt_ok = False
                            break
                        try:
                            json.loads(dec)
                        except Exception:
                            decrypt_ok = False
                            break
                if decrypt_ok and has_oauth_secrets:
                    oauth_samples = pg_conn.execute(
                        "SELECT code_verifier, extra_json FROM oauth_states LIMIT 5"
                    ).fetchall()
                    for osr in oauth_samples:
                        for col_name in ("code_verifier", "extra_json"):
                            val = str(osr[col_name] or "")
                            if not val:
                                continue
                            if not verify_only and not val.startswith(ENC_PREFIX):
                                decrypt_ok = False
                                break
                            sentinel = "__EDUMARK_DECRYPT_FAIL__"
                            if decrypt_secret_text(val, default=sentinel) == sentinel:
                                decrypt_ok = False
                                break
                        if not decrypt_ok:
                            break
                decrypt_verified = decrypt_ok
                if not decrypt_ok:
                    all_ok = False
    finally:
        src.close()
        if target_db is not None:
            target_db.close()

    # 4. Post-migration plaintext .db cleanup / warning (only after src is closed!)
    if not dry_run and not verify_only and all_ok:
        if remove_source:
            removed_files = _remove_sqlite_source_files(abs_sqlite)
            source_removed = len(removed_files) > 0
        else:
            source_warning = (
                f"CẢNH BÁO BẢO MẬT: File SQLite bản rõ vẫn còn trên đĩa ({abs_sqlite} và -wal/-shm nếu có). "
                "Hãy sao lưu an toàn rồi xóa thủ công, hoặc chạy lại với --remove-source."
            )

    return {
        "ok": all_ok,
        "sqlite_path": abs_sqlite,
        "database_url_masked": mask_database_url(database_url) if database_url else "",
        "dry_run": dry_run,
        "verify_only": verify_only,
        "encryption_enabled": encryption_enabled,
        "decrypt_verified": decrypt_verified,
        "source_removed": source_removed,
        "removed_files": removed_files,
        "source_warning": source_warning,
        "tables": report_rows,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Migrate EduMark AI data from SQLite to PostgreSQL.")
    parser.add_argument(
        "--sqlite-path",
        default=os.path.join(_REPO_ROOT, "backend", "data", "edumark.db"),
        help="Path to source SQLite database (default: backend/data/edumark.db)",
    )
    parser.add_argument(
        "--database-url",
        default=os.getenv("DATABASE_URL") or settings.DATABASE_URL,
        help="Target PostgreSQL URL (or set DATABASE_URL env var / .env)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Inspect SQLite rows without connecting to PostgreSQL")
    parser.add_argument("--verify-only", action="store_true", help="Compare row counts without writing rows")
    parser.add_argument(
        "--allow-plaintext",
        action="store_true",
        help="Allow migrating provider_accounts/oauth_states without EDUMARK_DB_ENCRYPTION_KEY (NOT recommended)",
    )
    parser.add_argument(
        "--remove-source",
        action="store_true",
        help="Remove plaintext source .db (-wal/-shm) ONLY after verified migration parity (all_ok=True)",
    )
    args = parser.parse_args(argv)

    summary = migrate_sqlite_to_postgres(
        sqlite_path=args.sqlite_path,
        database_url=args.database_url,
        dry_run=args.dry_run,
        verify_only=args.verify_only,
        allow_plaintext=args.allow_plaintext,
        remove_source=args.remove_source,
    )
    print(f"Source SQLite : {summary['sqlite_path']}")
    if summary["database_url_masked"]:
        print(f"Target PG     : {summary['database_url_masked']}")
    print(f"Encryption    : {'ENABLED' if summary['encryption_enabled'] else 'DISABLED'}")
    if summary["decrypt_verified"] is not None:
        print(f"Decrypt Check : {'PASS' if summary['decrypt_verified'] else 'FAIL'}")
    print(f"{'Table':<22} | {'SQLite':>8} | {'Postgres':>8} | {'Status':<10}")
    print("-" * 57)
    for r in summary["tables"]:
        pg_txt = "-" if r["pg_rows"] is None else str(r["pg_rows"])
        print(f"{r['table']:<22} | {r['sqlite_rows']:>8} | {pg_txt:>8} | {r['status']:<10}")
    if summary["source_removed"]:
        print(f"[OK] Đã xóa file SQLite nguồn sau khi xác minh toàn vẹn: {', '.join(summary['removed_files'])}")
    elif summary["source_warning"]:
        print(f"[WARNING] {summary['source_warning']}")
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
