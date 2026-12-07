from __future__ import annotations

from contextlib import contextmanager
import ipaddress
import json
import logging
import os
import secrets
import sqlite3
import uuid
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlencode, urlparse, urlsplit, urlunsplit

from backend.app.core.config import settings
from backend.app.core.crypto import (
    decrypt_secret_text,
    encrypt_secret_text,
    is_db_encryption_enabled,
    mask_secret_code,
)
from backend.app.models.schemas import ExamRubric, SubmissionGradingRecord

logger = logging.getLogger(__name__)

try:
    import psycopg
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool

    _PG_INTEGRITY_ERROR: tuple[type[BaseException], ...] = (psycopg.IntegrityError,)
except ImportError:  # pragma: no cover - runtime fallback when psycopg absent
    psycopg = None  # type: ignore[assignment]
    dict_row = None  # type: ignore[assignment]
    ConnectionPool = None  # type: ignore[assignment]
    _PG_INTEGRITY_ERROR = ()


def _is_postgres_url(val: str | None) -> bool:
    s = str(val or "").strip().lower()
    return s.startswith("postgresql://") or s.startswith("postgres://")


def _normalize_postgres_url(
    raw_url: str,
    ssl_mode: str = "",
    environment: str = "local",
) -> str:
    """Normalize postgres:// URLs and enforce sslmode=require for remote cloud hosts."""
    raw = str(raw_url or "").strip()
    if raw.startswith("postgres://"):
        raw = "postgresql://" + raw[len("postgres://") :]
    if not raw.startswith("postgresql://"):
        raise ValueError("DATABASE_URL phải có định dạng postgresql://... hoặc postgres://...")

    parts = urlsplit(raw)
    query_pairs = parse_qsl(parts.query, keep_blank_values=True)
    has_sslmode = any(k.lower() == "sslmode" for k, _ in query_pairs)
    if not has_sslmode:
        chosen_ssl = str(ssl_mode or "").strip()
        if not chosen_ssl and str(environment or "local").strip().lower() != "local":
            host = str(parts.hostname or "").strip().lower()
            if host not in ("localhost", "127.0.0.1", "::1", ""):
                chosen_ssl = "require"
        if chosen_ssl:
            query_pairs.append(("sslmode", chosen_ssl))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query_pairs), parts.fragment))


def _is_pooler_postgres_url(url: str) -> bool:
    """Detect PgBouncer / Neon pooler / Supabase Supavisor (:6543) or DSNs with explicit options."""
    try:
        parts = urlsplit(str(url or "").strip())
    except ValueError:
        return False
    host = str(parts.hostname or "").strip().lower()
    if "pooler" in host:
        return True
    try:
        if parts.port == 6543:
            return True
    except ValueError:
        pass
    query_keys = {k.lower() for k, _ in parse_qsl(parts.query, keep_blank_values=True)}
    if "options" in query_keys:
        return True
    return False


def _build_pg_pool_config(norm_url: str) -> tuple[int, int, dict]:
    """Compute safe psycopg_pool (min_size, max_size, conn_kwargs) for direct PG and poolers."""
    pool_min = max(1, int(settings.DB_POOL_MIN or 1))
    pool_max = max(pool_min, max(2, int(settings.DB_POOL_MAX or 10)))
    pool_kwargs: dict = {
        "row_factory": dict_row,
        "connect_timeout": 10,
        "prepare_threshold": None,
    }
    if not _is_pooler_postgres_url(norm_url):
        stmt_ms = max(0, int(getattr(settings, "DB_STATEMENT_TIMEOUT_MS", 15000) or 0))
        lock_ms = max(0, int(getattr(settings, "DB_LOCK_TIMEOUT_MS", 5000) or 0))
        opt_parts: list[str] = []
        if stmt_ms > 0:
            opt_parts.append(f"-c statement_timeout={stmt_ms}")
        if lock_ms > 0:
            opt_parts.append(f"-c lock_timeout={lock_ms}")
        if opt_parts:
            pool_kwargs["options"] = " ".join(opt_parts)
    return pool_min, pool_max, pool_kwargs


def _match_dollar_quote_tag(sql: str, start: int) -> str | None:
    """Return PostgreSQL dollar-quote delimiter ($$ or $tag$) at sql[start:], or None."""
    n = len(sql)
    if start >= n or sql[start] != "$":
        return None
    if start + 1 < n and sql[start + 1] == "$":
        return "$$"
    j = start + 1
    if j >= n or not (sql[j].isalpha() or sql[j] == "_"):
        return None
    j += 1
    while j < n and (sql[j].isalnum() or sql[j] == "_"):
        j += 1
    if j < n and sql[j] == "$":
        return sql[start : j + 1]
    return None


def _translate_qmark_to_pg(sql: str) -> str:
    """Translate SQLite '?' placeholders to psycopg '%s' across all PostgreSQL lexical contexts."""
    out: list[str] = []
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]

        # 1. Single-quoted string literal ('...') with '' escape
        if ch == "'":
            out.append("'")
            i += 1
            while i < n:
                c = sql[i]
                if c == "'":
                    out.append("'")
                    if i + 1 < n and sql[i + 1] == "'":
                        out.append("'")
                        i += 2
                        continue
                    i += 1
                    break
                out.append("%%" if c == "%" else c)
                i += 1
            continue

        # 2. Double-quoted identifier ("...") with "" escape
        if ch == '"':
            out.append('"')
            i += 1
            while i < n:
                c = sql[i]
                if c == '"':
                    out.append('"')
                    if i + 1 < n and sql[i + 1] == '"':
                        out.append('"')
                        i += 2
                        continue
                    i += 1
                    break
                out.append("%%" if c == "%" else c)
                i += 1
            continue

        # 3. Line comment (-- ... \n)
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            out.append("--")
            i += 2
            while i < n:
                c = sql[i]
                out.append("%%" if c == "%" else c)
                i += 1
                if c == "\n":
                    break
            continue

        # 4. Block comment (/* ... */, supporting PostgreSQL nesting)
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            out.append("/*")
            i += 2
            depth = 1
            while i < n and depth > 0:
                if sql[i] == "/" and i + 1 < n and sql[i + 1] == "*":
                    out.append("/*")
                    depth += 1
                    i += 2
                elif sql[i] == "*" and i + 1 < n and sql[i + 1] == "/":
                    out.append("*/")
                    depth -= 1
                    i += 2
                else:
                    c = sql[i]
                    out.append("%%" if c == "%" else c)
                    i += 1
            continue

        # 5. Dollar-quoted string ($$...$$ or $tag$...$tag$)
        if ch == "$":
            tag = _match_dollar_quote_tag(sql, i)
            if tag is not None:
                out.append(tag)
                tag_len = len(tag)
                i += tag_len
                while i < n:
                    if sql.startswith(tag, i):
                        out.append(tag)
                        i += tag_len
                        break
                    c = sql[i]
                    out.append("%%" if c == "%" else c)
                    i += 1
                continue

        if ch == "?":
            out.append("%s")
        elif ch == "%":
            out.append("%%")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


class _PgConnectionAdapter:
    """Adapter exposing a sqlite3-compatible .execute(sql, params) interface over psycopg."""

    def __init__(self, conn) -> None:
        self._conn = conn

    def execute(self, sql: str, params=None):
        if params is None or (isinstance(params, (list, tuple)) and len(params) == 0):
            return self._conn.execute(sql)
        return self._conn.execute(_translate_qmark_to_pg(sql), params)


def _to_bool(val: object, default: bool = False) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    s = str(val).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off", ""):
        return False
    return default


def _normalize_ip_or_cidr_db(raw: str) -> str:
    s = (raw or "").strip()
    if not s:
        raise ValueError("Địa chỉ IP hoặc dải CIDR không hợp lệ")
    if s.lower() == "testclient":
        return "testclient"
    try:
        if "/" in s:
            net = ipaddress.ip_network(s, strict=False)
            return str(net)
        addr = ipaddress.ip_address(s)
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        return str(addr)
    except ValueError as exc:
        raise ValueError("Địa chỉ IP hoặc dải CIDR không hợp lệ") from exc


class EduMarkDatabase:
    """Dual-engine persistence layer (PostgreSQL + SQLite fallback) cho ExamRubric, SubmissionGradingRecord, BatchJob và Access/Device Hub."""

    def __init__(
        self,
        db_path: str | None = None,
        database_url: str | None = None,
        seed_from_env: bool = True,
    ) -> None:
        self.backend = "sqlite"
        self.is_postgres = False
        self.database_url = ""
        self.db_path = settings.DB_PATH
        self._seed_from_env = bool(seed_from_env)
        self._pool = None
        self._memory_conn: sqlite3.Connection | None = None
        self._configure_target(db_path=db_path, database_url=database_url)
        self._init_schema(seed_from_env=self._seed_from_env)

    def _configure_target(self, db_path: str | None = None, database_url: str | None = None) -> None:
        raw_pg_url = ""
        raw_sqlite_path = ""
        env_lower = str(settings.ENVIRONMENT or "local").strip().lower()
        is_prod = env_lower in ("production", "prod")

        if database_url is not None and str(database_url).strip():
            cand = str(database_url).strip()
            if not _is_postgres_url(cand):
                raise ValueError("database_url phải có định dạng postgresql://... hoặc postgres://...")
            raw_pg_url = cand
        elif db_path is not None and str(db_path).strip():
            cand = str(db_path).strip()
            if _is_postgres_url(cand):
                raw_pg_url = cand
            else:
                raw_sqlite_path = cand
        else:
            env_url = str(settings.DATABASE_URL or "").strip()
            if env_url:
                if not _is_postgres_url(env_url):
                    raise ValueError("DATABASE_URL phải có định dạng postgresql://... hoặc postgres://...")
                raw_pg_url = env_url
            elif settings.REQUIRE_POSTGRES:
                raise RuntimeError("REQUIRE_POSTGRES=true nhưng chưa cấu hình DATABASE_URL (postgresql://...).")
            elif is_prod and not bool(getattr(settings, "ALLOW_SQLITE_IN_PROD", False)):
                raise RuntimeError(
                    "ENVIRONMENT=production yêu cầu cấu hình DATABASE_URL PostgreSQL "
                    "(hoặc đặt ALLOW_SQLITE_IN_PROD=true nếu cố ý dùng SQLite)."
                )
            else:
                if env_lower in ("staging", "production", "prod"):
                    logger.warning(
                        "SQLite fallback đang chạy ở môi trường %s; khuyến nghị cấu hình DATABASE_URL PostgreSQL.",
                        settings.ENVIRONMENT,
                    )
                raw_sqlite_path = settings.DB_PATH

        if raw_pg_url:
            if (
                is_prod
                and not is_db_encryption_enabled()
                and not bool(getattr(settings, "ALLOW_PLAINTEXT_SECRETS_IN_PROD", False))
            ):
                raise RuntimeError(
                    "ENVIRONMENT=production với PostgreSQL yêu cầu cấu hình EDUMARK_DB_ENCRYPTION_KEY "
                    "để mã hóa bí mật lưu trữ (hoặc đặt ALLOW_PLAINTEXT_SECRETS_IN_PROD=true)."
                )
            if env_lower == "staging" and not is_db_encryption_enabled():
                logger.warning(
                    "PostgreSQL đang chạy ở môi trường staging mà chưa cấu hình EDUMARK_DB_ENCRYPTION_KEY; "
                    "khuyến nghị bật mã hóa bí mật lưu trữ."
                )
            if ConnectionPool is None or psycopg is None:
                raise RuntimeError("Chưa cài đặt psycopg[binary] và psycopg-pool để kết nối PostgreSQL.")
            norm_url = _normalize_postgres_url(
                raw_pg_url,
                ssl_mode=settings.DB_SSL_MODE,
                environment=settings.ENVIRONMENT,
            )
            pool_min, pool_max, pool_kwargs = _build_pg_pool_config(norm_url)
            self.backend = "postgresql"
            self.is_postgres = True
            self.database_url = norm_url
            self.db_path = ""
            self._pool = ConnectionPool(
                conninfo=norm_url,
                min_size=pool_min,
                max_size=pool_max,
                timeout=10.0,
                max_idle=180.0,
                max_lifetime=1800.0,
                reconnect_timeout=15.0,
                check=ConnectionPool.check_connection,
                open=True,
                kwargs=pool_kwargs,
            )
            return

        self.backend = "sqlite"
        self.is_postgres = False
        self.database_url = ""
        self.db_path = raw_sqlite_path or settings.DB_PATH
        if self.db_path != ":memory:":
            parent = os.path.dirname(os.path.abspath(self.db_path))
            os.makedirs(parent, exist_ok=True)

    def close(self) -> None:
        if self._pool is not None:
            try:
                self._pool.close()
            except Exception:
                pass
            self._pool = None
        if self._memory_conn is not None:
            try:
                self._memory_conn.close()
            except Exception:
                pass
            self._memory_conn = None

    def reconfigure(
        self,
        database_url: str | None = None,
        db_path: str | None = None,
        seed_from_env: bool | None = None,
    ) -> None:
        self.close()
        if seed_from_env is not None:
            self._seed_from_env = bool(seed_from_env)
        self._configure_target(db_path=db_path, database_url=database_url)
        self._init_schema(seed_from_env=self._seed_from_env)

    @contextmanager
    def _connect(self):
        if self.is_postgres:
            if self._pool is None:
                raise RuntimeError("PostgreSQL connection pool chưa sẵn sàng.")
            with self._pool.connection() as conn:
                with conn.transaction():
                    yield _PgConnectionAdapter(conn)
            return

        if self.db_path == ":memory:":
            if self._memory_conn is None:
                self._memory_conn = sqlite3.connect(":memory:", timeout=15.0, check_same_thread=False)
                self._memory_conn.row_factory = sqlite3.Row
            with self._memory_conn:
                yield self._memory_conn
            return
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self, seed_from_env: bool = True) -> None:
        id_col = "BIGSERIAL PRIMARY KEY" if self.is_postgres else "INTEGER PRIMARY KEY AUTOINCREMENT"
        ddl_statements = [
            """
            CREATE TABLE IF NOT EXISTS exams (
                exam_id TEXT PRIMARY KEY,
                payload_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS submissions (
                submission_id TEXT PRIMARY KEY,
                exam_id TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_submissions_exam_id ON submissions(exam_id)",
            "CREATE INDEX IF NOT EXISTS idx_submissions_created_at ON submissions(created_at DESC)",
            """
            CREATE TABLE IF NOT EXISTS batch_jobs (
                job_id TEXT PRIMARY KEY,
                exam_id TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS gradebooks (
                gradebook_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                exam_id TEXT NOT NULL,
                file_path TEXT NOT NULL,
                config_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS provider_accounts (
                account_id TEXT PRIMARY KEY,
                provider TEXT NOT NULL,
                auth_type TEXT NOT NULL,
                label TEXT NOT NULL,
                account_email TEXT DEFAULT '',
                base_url TEXT DEFAULT '',
                vision_model TEXT DEFAULT '',
                reasoning_model TEXT DEFAULT '',
                secret_json TEXT NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'connected',
                last_tested_at TEXT DEFAULT '',
                last_error TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_provider_accounts_active ON provider_accounts(is_active DESC, updated_at DESC)",
            f"""
            CREATE TABLE IF NOT EXISTS provider_auth_logs (
                log_id {id_col},
                account_id TEXT DEFAULT '',
                provider TEXT NOT NULL,
                event_type TEXT NOT NULL,
                status TEXT NOT NULL,
                detail TEXT NOT NULL,
                client_ip TEXT DEFAULT '',
                created_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_provider_auth_logs_created ON provider_auth_logs(created_at DESC, log_id DESC)",
            """
            CREATE TABLE IF NOT EXISTS oauth_states (
                state TEXT PRIMARY KEY,
                provider TEXT NOT NULL,
                code_verifier TEXT NOT NULL,
                redirect_uri TEXT NOT NULL,
                label TEXT DEFAULT '',
                vision_model TEXT DEFAULT '',
                reasoning_model TEXT DEFAULT '',
                extra_json TEXT DEFAULT '{}',
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS security_settings (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                ip_check_mode TEXT NOT NULL DEFAULT 'blacklist',
                allow_loopback_bypass INTEGER NOT NULL DEFAULT 1,
                device_limit_enabled INTEGER NOT NULL DEFAULT 0,
                global_max_devices INTEGER NOT NULL DEFAULT 5,
                require_access_key INTEGER NOT NULL DEFAULT 0,
                require_device_approval INTEGER NOT NULL DEFAULT 0,
                public_apk_url TEXT DEFAULT '',
                updated_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS ip_rules (
                rule_id TEXT PRIMARY KEY,
                ip_or_cidr TEXT NOT NULL,
                rule_type TEXT NOT NULL,
                label TEXT DEFAULT '',
                is_active INTEGER NOT NULL DEFAULT 1,
                expires_at TEXT DEFAULT '',
                hit_count INTEGER NOT NULL DEFAULT 0,
                last_hit_at TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_ip_rules_active ON ip_rules(is_active, rule_type)",
            """
            CREATE TABLE IF NOT EXISTS access_keys (
                key_id TEXT PRIMARY KEY,
                code TEXT NOT NULL UNIQUE,
                owner_name TEXT NOT NULL,
                max_devices INTEGER NOT NULL DEFAULT 2,
                allowed_cidr TEXT DEFAULT '',
                is_active INTEGER NOT NULL DEFAULT 1,
                expires_at TEXT DEFAULT '',
                note TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_access_keys_code ON access_keys(code)",
            """
            CREATE TABLE IF NOT EXISTS registered_devices (
                device_id TEXT PRIMARY KEY,
                access_key_id TEXT DEFAULT '',
                device_name TEXT NOT NULL DEFAULT 'Thiết bị chưa đặt tên',
                platform TEXT DEFAULT 'unknown',
                user_agent TEXT DEFAULT '',
                first_ip TEXT DEFAULT '',
                last_ip TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'active',
                request_count INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_devices_status_key ON registered_devices(status, access_key_id)",
            f"""
            CREATE TABLE IF NOT EXISTS access_audit_logs (
                log_id {id_col},
                client_ip TEXT NOT NULL,
                device_id TEXT DEFAULT '',
                access_key_code TEXT DEFAULT '',
                path TEXT NOT NULL,
                action TEXT NOT NULL,
                reason TEXT DEFAULT '',
                created_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_access_audit_created ON access_audit_logs(created_at DESC, log_id DESC)",
        ]
        with self._connect() as conn:
            if not self.is_postgres:
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute("PRAGMA synchronous=NORMAL;")
            for stmt in ddl_statements:
                conn.execute(stmt)
            had_security_row = (
                conn.execute("SELECT 1 FROM security_settings WHERE id = 1").fetchone() is not None
            )
            now_iso = datetime.now(timezone.utc).isoformat()
            conn.execute(
                """
                INSERT INTO security_settings (
                    id, ip_check_mode, allow_loopback_bypass, device_limit_enabled,
                    global_max_devices, require_access_key, require_device_approval,
                    public_apk_url, updated_at
                ) VALUES (1, 'blacklist', 1, 0, 5, 0, 0, '', ?)
                ON CONFLICT(id) DO NOTHING
                """,
                (now_iso,),
            )
        if seed_from_env:
            self._seed_access_control_from_env(fresh_security_settings=not had_security_row)

    def _seed_access_control_from_env(self, fresh_security_settings: bool = False) -> None:
        with self._connect() as conn:
            sec_exists = conn.execute("SELECT 1 FROM security_settings WHERE id = 1").fetchone() is not None
            ip_rules_empty = int(conn.execute("SELECT COUNT(*) AS c FROM ip_rules").fetchone()["c"]) == 0
            access_keys_empty = int(conn.execute("SELECT COUNT(*) AS c FROM access_keys").fetchone()["c"]) == 0

        if not sec_exists:
            fresh_security_settings = True

        if fresh_security_settings:
            sec_updates: dict[str, object] = {}
            raw_mode = str(settings.DEFAULT_IP_CHECK_MODE or "").strip().lower()
            if raw_mode in ("off", "blacklist", "whitelist"):
                sec_updates["ip_check_mode"] = raw_mode

            raw_dev_limit = str(settings.DEFAULT_DEVICE_LIMIT_ENABLED or "").strip()
            if raw_dev_limit:
                sec_updates["device_limit_enabled"] = _to_bool(raw_dev_limit, False)

            raw_max_dev = str(settings.DEFAULT_GLOBAL_MAX_DEVICES or "").strip()
            if raw_max_dev:
                try:
                    parsed_max = int(raw_max_dev)
                    if parsed_max >= 1:
                        sec_updates["global_max_devices"] = parsed_max
                except ValueError:
                    pass

            raw_req_key = str(settings.DEFAULT_REQUIRE_ACCESS_KEY or "").strip()
            if raw_req_key:
                sec_updates["require_access_key"] = _to_bool(raw_req_key, False)

            if sec_updates:
                try:
                    self.save_security_settings(sec_updates)
                except ValueError:
                    pass

        if ip_rules_empty:
            raw_wl = str(settings.DEFAULT_IP_WHITELIST or "").strip()
            if raw_wl:
                for token in raw_wl.split(","):
                    cidr = token.strip()
                    if not cidr:
                        continue
                    try:
                        self.save_ip_rule(
                            {
                                "ip_or_cidr": cidr,
                                "rule_type": "allow",
                                "label": "Env Seed Whitelist",
                                "is_active": True,
                            }
                        )
                    except ValueError:
                        pass

            raw_bl = str(settings.DEFAULT_IP_BLACKLIST or "").strip()
            if raw_bl:
                for token in raw_bl.split(","):
                    cidr = token.strip()
                    if not cidr:
                        continue
                    try:
                        self.save_ip_rule(
                            {
                                "ip_or_cidr": cidr,
                                "rule_type": "block",
                                "label": "Env Seed Blacklist",
                                "is_active": True,
                            }
                        )
                    except ValueError:
                        pass

        if access_keys_empty:
            raw_keys = str(settings.DEFAULT_ACCESS_KEYS or "").strip()
            if raw_keys:
                for entry in raw_keys.split(";"):
                    item = entry.strip()
                    if not item:
                        continue
                    parts = [p.strip() for p in item.split(":", 2)]
                    code = parts[0].upper() if parts else ""
                    if not code:
                        continue
                    owner_name = parts[1] if len(parts) >= 2 and parts[1] else f"Giáo viên ({code})"
                    max_devices = 2
                    if len(parts) >= 3 and parts[2]:
                        try:
                            max_devices = max(1, int(parts[2]))
                        except ValueError:
                            max_devices = 2
                    try:
                        self.save_access_key(
                            {
                                "code": code,
                                "owner_name": owner_name,
                                "max_devices": max_devices,
                                "is_active": True,
                                "note": "Env Seed",
                            }
                        )
                    except ValueError:
                        pass

    def ping(self) -> bool:
        try:
            with self._connect() as conn:
                conn.execute("SELECT 1").fetchone()
            return True
        except Exception:
            return False

    # --- Exams ---
    def save_exam(self, rubric: ExamRubric) -> ExamRubric:
        now = datetime.now(timezone.utc).isoformat()
        payload = rubric.model_dump_json()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO exams (exam_id, payload_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(exam_id) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    updated_at = excluded.updated_at
                """,
                (rubric.exam_id, payload, now),
            )
        return rubric

    def get_exam(self, exam_id: str) -> ExamRubric | None:
        with self._connect() as conn:
            row = conn.execute("SELECT payload_json FROM exams WHERE exam_id = ?", (exam_id,)).fetchone()
        if not row:
            return None
        return ExamRubric.model_validate_json(row["payload_json"])

    def list_exams(self) -> list[ExamRubric]:
        with self._connect() as conn:
            rows = conn.execute("SELECT payload_json FROM exams ORDER BY updated_at ASC").fetchall()
        return [ExamRubric.model_validate_json(r["payload_json"]) for r in rows]

    def delete_exam(self, exam_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM exams WHERE exam_id = ?", (exam_id,))
        return cur.rowcount > 0

    # --- Submissions ---
    def save_submission(self, record: SubmissionGradingRecord) -> SubmissionGradingRecord:
        created = record.created_at or datetime.now(timezone.utc).isoformat()
        if not record.created_at:
            record.created_at = created
        payload = record.model_dump_json()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO submissions (submission_id, exam_id, status, created_at, payload_json)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(submission_id) DO UPDATE SET
                    exam_id = excluded.exam_id,
                    status = excluded.status,
                    payload_json = excluded.payload_json
                """,
                (record.submission_id, record.exam_id, record.status.value, created, payload),
            )
        return record

    def get_submission(self, submission_id: str) -> SubmissionGradingRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM submissions WHERE submission_id = ?",
                (submission_id,),
            ).fetchone()
        if not row:
            return None
        return SubmissionGradingRecord.model_validate_json(row["payload_json"])

    def list_submissions(
        self,
        exam_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> list[SubmissionGradingRecord]:
        clauses: list[str] = []
        params: list = []
        if exam_id:
            clauses.append("exam_id = ?")
            params.append(exam_id)
        if status:
            clauses.append("status = ?")
            params.append(status)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(limit, 500)))
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT payload_json FROM submissions {where_sql} ORDER BY created_at DESC LIMIT ?",
                params,
            ).fetchall()
        return [SubmissionGradingRecord.model_validate_json(r["payload_json"]) for r in rows]

    def list_submissions_by_prefix(self, prefix: str, limit: int = 200) -> list[SubmissionGradingRecord]:
        """Lấy toàn bộ bài nộp thuộc một lô (vd `class_03b17874_hs%`) theo thứ tự submission_id."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM submissions WHERE submission_id LIKE ? ORDER BY submission_id ASC LIMIT ?",
                (f"{prefix}%", max(1, min(limit, 500))),
            ).fetchall()
        return [SubmissionGradingRecord.model_validate_json(r["payload_json"]) for r in rows]

    def delete_submission(self, submission_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM submissions WHERE submission_id = ?", (submission_id,))
        return cur.rowcount > 0

    def delete_submissions_bulk(self, submission_ids: list[str]) -> int:
        ids = list(dict.fromkeys(str(s).strip() for s in (submission_ids or []) if str(s).strip()))
        if not ids:
            return 0
        placeholders = ",".join("?" for _ in ids)
        with self._connect() as conn:
            cur = conn.execute(f"DELETE FROM submissions WHERE submission_id IN ({placeholders})", ids)
        return cur.rowcount

    # --- Batch Jobs ---
    def save_batch_job(self, job_dict: dict) -> None:
        payload = json.dumps(job_dict, ensure_ascii=False)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO batch_jobs (job_id, exam_id, status, created_at, payload_json)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    status = excluded.status,
                    payload_json = excluded.payload_json
                """,
                (
                    job_dict["job_id"],
                    job_dict["exam_id"],
                    job_dict["status"],
                    job_dict.get("created_at", datetime.now(timezone.utc).isoformat()),
                    payload,
                ),
            )

    def get_batch_job(self, job_id: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute("SELECT payload_json FROM batch_jobs WHERE job_id = ?", (job_id,)).fetchone()
        if not row:
            return None
        return json.loads(row["payload_json"])

    # --- Gradebooks ---
    def save_gradebook(self, meta: dict) -> dict:
        now = datetime.now(timezone.utc).isoformat()
        meta["updated_at"] = now
        config_json = json.dumps(meta, ensure_ascii=False)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO gradebooks (gradebook_id, name, exam_id, file_path, config_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(gradebook_id) DO UPDATE SET
                    name = excluded.name,
                    exam_id = excluded.exam_id,
                    file_path = excluded.file_path,
                    config_json = excluded.config_json,
                    updated_at = excluded.updated_at
                """,
                (
                    meta["gradebook_id"],
                    meta.get("name", "Bảng điểm"),
                    meta.get("exam_id", "AUTO"),
                    meta.get("file_path", ""),
                    config_json,
                    now,
                ),
            )
        return meta

    def get_gradebook(self, gradebook_id: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute("SELECT config_json FROM gradebooks WHERE gradebook_id = ?", (gradebook_id,)).fetchone()
        if not row:
            return None
        return json.loads(row["config_json"])

    def list_gradebooks(self) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute("SELECT config_json FROM gradebooks ORDER BY updated_at DESC").fetchall()
        return [json.loads(r["config_json"]) for r in rows]

    def delete_gradebook(self, gradebook_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM gradebooks WHERE gradebook_id = ?", (gradebook_id,))
        return cur.rowcount > 0

    # --- Provider Accounts, Auth Logs & OAuth States (v0.8.0) ---
    @staticmethod
    def _row_to_provider_account(row: sqlite3.Row | dict) -> dict:
        d = dict(row)
        d["is_active"] = bool(d.get("is_active", 0))
        d["secret_json"] = decrypt_secret_text(str(d.get("secret_json") or "{}"))
        return d

    def save_provider_account(self, account: dict) -> dict:
        now = datetime.now(timezone.utc).isoformat()
        created_at = account.get("created_at") or now
        updated_at = now
        secret_val = account.get("secret_json")
        if not isinstance(secret_val, str):
            secret_val = json.dumps(account.get("secret") or {}, ensure_ascii=False)
        secret_val = encrypt_secret_text(secret_val)
        is_active_int = 1 if account.get("is_active") else 0
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO provider_accounts (
                    account_id, provider, auth_type, label, account_email,
                    base_url, vision_model, reasoning_model, secret_json,
                    is_active, status, last_tested_at, last_error, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(account_id) DO UPDATE SET
                    provider = excluded.provider,
                    auth_type = excluded.auth_type,
                    label = excluded.label,
                    account_email = excluded.account_email,
                    base_url = excluded.base_url,
                    vision_model = excluded.vision_model,
                    reasoning_model = excluded.reasoning_model,
                    secret_json = excluded.secret_json,
                    is_active = excluded.is_active,
                    status = excluded.status,
                    last_tested_at = excluded.last_tested_at,
                    last_error = excluded.last_error,
                    updated_at = excluded.updated_at
                """,
                (
                    account["account_id"],
                    account["provider"],
                    account["auth_type"],
                    account.get("label", account["provider"]),
                    account.get("account_email", ""),
                    account.get("base_url", ""),
                    account.get("vision_model", ""),
                    account.get("reasoning_model", ""),
                    secret_val,
                    is_active_int,
                    account.get("status", "connected"),
                    account.get("last_tested_at", ""),
                    account.get("last_error", ""),
                    created_at,
                    updated_at,
                ),
            )
            if is_active_int:
                conn.execute(
                    "UPDATE provider_accounts SET is_active = CASE WHEN account_id = ? THEN 1 ELSE 0 END",
                    (account["account_id"],),
                )
            row = conn.execute(
                "SELECT * FROM provider_accounts WHERE account_id = ?",
                (account["account_id"],),
            ).fetchone()
        return self._row_to_provider_account(row)

    def get_provider_account(self, account_id: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM provider_accounts WHERE account_id = ?",
                (account_id,),
            ).fetchone()
        return self._row_to_provider_account(row) if row else None

    def list_provider_accounts(self) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM provider_accounts ORDER BY is_active DESC, updated_at DESC"
            ).fetchall()
        return [self._row_to_provider_account(r) for r in rows]

    def get_active_provider_account(self) -> dict | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM provider_accounts WHERE is_active = 1 ORDER BY updated_at DESC LIMIT 1"
            ).fetchone()
        return self._row_to_provider_account(row) if row else None

    def set_active_provider_account(self, account_id: str) -> dict | None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT account_id FROM provider_accounts WHERE account_id = ?",
                (account_id,),
            ).fetchone()
            if not row:
                return None
            conn.execute(
                """
                UPDATE provider_accounts
                SET is_active = CASE WHEN account_id = ? THEN 1 ELSE 0 END,
                    updated_at = CASE WHEN account_id = ? THEN ? ELSE updated_at END
                """,
                (account_id, account_id, now),
            )
            updated = conn.execute(
                "SELECT * FROM provider_accounts WHERE account_id = ?",
                (account_id,),
            ).fetchone()
        return self._row_to_provider_account(updated) if updated else None

    def deactivate_all_provider_accounts(self) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE provider_accounts SET is_active = 0")

    def delete_provider_account(self, account_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM provider_accounts WHERE account_id = ?", (account_id,))
        return cur.rowcount > 0

    def log_provider_auth_event(
        self,
        provider: str,
        event_type: str,
        status: str,
        detail: str,
        account_id: str = "",
        client_ip: str = "",
    ) -> dict:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            row = conn.execute(
                """
                INSERT INTO provider_auth_logs (
                    account_id, provider, event_type, status, detail, client_ip, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                RETURNING *
                """,
                (account_id or "", provider, event_type, status, detail, client_ip or "", now),
            ).fetchone()
        return dict(row)

    def list_provider_auth_logs(self, limit: int = 50, provider: str | None = None) -> list[dict]:
        lim = max(1, min(limit, 500))
        with self._connect() as conn:
            if provider:
                rows = conn.execute(
                    "SELECT * FROM provider_auth_logs WHERE provider = ? ORDER BY log_id DESC LIMIT ?",
                    (provider, lim),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM provider_auth_logs ORDER BY log_id DESC LIMIT ?",
                    (lim,),
                ).fetchall()
        return [dict(r) for r in rows]

    def save_oauth_state(self, state_row: dict) -> None:
        now = datetime.now(timezone.utc).isoformat()
        extra_json = state_row.get("extra_json")
        if not isinstance(extra_json, str):
            extra_json = json.dumps(state_row.get("extra") or {}, ensure_ascii=False)
        code_verifier_enc = encrypt_secret_text(str(state_row["code_verifier"] or ""))
        extra_json_enc = encrypt_secret_text(extra_json)
        with self._connect() as conn:
            conn.execute("DELETE FROM oauth_states WHERE expires_at < ?", (now,))
            conn.execute(
                """
                INSERT INTO oauth_states (
                    state, provider, code_verifier, redirect_uri, label,
                    vision_model, reasoning_model, extra_json, created_at, expires_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(state) DO UPDATE SET
                    provider = excluded.provider,
                    code_verifier = excluded.code_verifier,
                    redirect_uri = excluded.redirect_uri,
                    label = excluded.label,
                    vision_model = excluded.vision_model,
                    reasoning_model = excluded.reasoning_model,
                    extra_json = excluded.extra_json,
                    created_at = excluded.created_at,
                    expires_at = excluded.expires_at
                """,
                (
                    state_row["state"],
                    state_row["provider"],
                    code_verifier_enc,
                    state_row["redirect_uri"],
                    state_row.get("label", ""),
                    state_row.get("vision_model", ""),
                    state_row.get("reasoning_model", ""),
                    extra_json_enc,
                    state_row.get("created_at") or now,
                    state_row["expires_at"],
                ),
            )

    def pop_oauth_state(self, state: str) -> dict | None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute("DELETE FROM oauth_states WHERE expires_at < ?", (now,))
            row = conn.execute(
                "DELETE FROM oauth_states WHERE state = ? RETURNING *",
                (state,),
            ).fetchone()
        if not row:
            return None
        d = dict(row)
        d["code_verifier"] = decrypt_secret_text(str(d.get("code_verifier") or ""), default="")
        d["extra_json"] = decrypt_secret_text(str(d.get("extra_json") or "{}"), default="{}")
        return d

    # --- Access Control, IP Guard, Device Limit & Entity Stats (v0.9.0) ---
    @staticmethod
    def _row_to_security_settings(row: sqlite3.Row | dict) -> dict:
        d = dict(row)
        return {
            "id": 1,
            "ip_check_mode": str(d.get("ip_check_mode") or "blacklist"),
            "allow_loopback_bypass": bool(d.get("allow_loopback_bypass", 1)),
            "device_limit_enabled": bool(d.get("device_limit_enabled", 0)),
            "global_max_devices": int(d.get("global_max_devices", 5)),
            "require_access_key": bool(d.get("require_access_key", 0)),
            "require_device_approval": bool(d.get("require_device_approval", 0)),
            "public_apk_url": str(d.get("public_apk_url") or ""),
            "updated_at": str(d.get("updated_at") or ""),
        }

    def get_security_settings(self) -> dict:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM security_settings WHERE id = 1").fetchone()
            if not row:
                conn.execute(
                    """
                    INSERT INTO security_settings (
                        id, ip_check_mode, allow_loopback_bypass, device_limit_enabled,
                        global_max_devices, require_access_key, require_device_approval,
                        public_apk_url, updated_at
                    ) VALUES (1, 'blacklist', 1, 0, 5, 0, 0, '', ?)
                    """,
                    (now,),
                )
                row = conn.execute("SELECT * FROM security_settings WHERE id = 1").fetchone()
        return self._row_to_security_settings(row)

    def save_security_settings(self, updates: dict) -> dict:
        current = self.get_security_settings()
        merged = dict(current)
        for k in (
            "ip_check_mode",
            "allow_loopback_bypass",
            "device_limit_enabled",
            "global_max_devices",
            "require_access_key",
            "require_device_approval",
            "public_apk_url",
        ):
            if k in updates and updates[k] is not None:
                merged[k] = updates[k]

        mode = str(merged.get("ip_check_mode") or "blacklist").strip().lower()
        if mode not in ("off", "blacklist", "whitelist"):
            raise ValueError("Chế độ kiểm tra IP không hợp lệ (chỉ chấp nhận off, blacklist, whitelist).")

        try:
            max_dev = int(merged.get("global_max_devices", 5))
        except (TypeError, ValueError) as exc:
            raise ValueError("global_max_devices phải là số nguyên >= 1.") from exc
        if max_dev < 1:
            raise ValueError("global_max_devices phải >= 1.")

        raw_pub_apk = str(merged.get("public_apk_url") or "")
        if "\r" in raw_pub_apk or "\n" in raw_pub_apk:
            raise ValueError("public_apk_url phải bắt đầu bằng http:// hoặc https:// hợp lệ.")
        pub_apk = raw_pub_apk.strip()
        if pub_apk:
            parsed_apk = urlparse(pub_apk)
            if parsed_apk.scheme not in ("http", "https") or not parsed_apk.netloc:
                raise ValueError("public_apk_url phải bắt đầu bằng http:// hoặc https:// hợp lệ.")

        now = datetime.now(timezone.utc).isoformat()
        allow_loopback = 1 if _to_bool(merged.get("allow_loopback_bypass"), True) else 0
        dev_limit = 1 if _to_bool(merged.get("device_limit_enabled"), False) else 0
        req_key = 1 if _to_bool(merged.get("require_access_key"), False) else 0
        req_approval = 1 if _to_bool(merged.get("require_device_approval"), False) else 0

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO security_settings (
                    id, ip_check_mode, allow_loopback_bypass, device_limit_enabled,
                    global_max_devices, require_access_key, require_device_approval,
                    public_apk_url, updated_at
                )
                VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    ip_check_mode = excluded.ip_check_mode,
                    allow_loopback_bypass = excluded.allow_loopback_bypass,
                    device_limit_enabled = excluded.device_limit_enabled,
                    global_max_devices = excluded.global_max_devices,
                    require_access_key = excluded.require_access_key,
                    require_device_approval = excluded.require_device_approval,
                    public_apk_url = excluded.public_apk_url,
                    updated_at = excluded.updated_at
                """,
                (mode, allow_loopback, dev_limit, max_dev, req_key, req_approval, pub_apk, now),
            )
            row = conn.execute("SELECT * FROM security_settings WHERE id = 1").fetchone()
        return self._row_to_security_settings(row)

    def reset_access_control_for_test(self) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute("DELETE FROM ip_rules")
            conn.execute("DELETE FROM access_keys")
            conn.execute("DELETE FROM registered_devices")
            conn.execute("DELETE FROM access_audit_logs")
            conn.execute(
                """
                INSERT INTO security_settings (
                    id, ip_check_mode, allow_loopback_bypass, device_limit_enabled,
                    global_max_devices, require_access_key, require_device_approval,
                    public_apk_url, updated_at
                )
                VALUES (1, 'blacklist', 1, 0, 5, 0, 0, '', ?)
                ON CONFLICT(id) DO UPDATE SET
                    ip_check_mode = 'blacklist',
                    allow_loopback_bypass = 1,
                    device_limit_enabled = 0,
                    global_max_devices = 5,
                    require_access_key = 0,
                    require_device_approval = 0,
                    public_apk_url = '',
                    updated_at = excluded.updated_at
                """,
                (now,),
            )
        try:
            from backend.app.services.access_control import clear_auth_rate_limits

            clear_auth_rate_limits()
        except ImportError:
            pass

    # --- IP Rules ---
    @staticmethod
    def _row_to_ip_rule(row: sqlite3.Row | dict) -> dict:
        d = dict(row)
        d["is_active"] = bool(d.get("is_active", 1))
        d["hit_count"] = int(d.get("hit_count", 0))
        return d

    def save_ip_rule(self, rule: dict) -> dict:
        now = datetime.now(timezone.utc).isoformat()
        rule_id = str(rule.get("rule_id") or "").strip() or f"ipr_{uuid.uuid4().hex[:8]}"
        with self._connect() as conn:
            existing = conn.execute("SELECT * FROM ip_rules WHERE rule_id = ?", (rule_id,)).fetchone()
            raw_cidr = rule["ip_or_cidr"] if "ip_or_cidr" in rule and rule["ip_or_cidr"] is not None else (existing["ip_or_cidr"] if existing else "")
            ip_or_cidr = _normalize_ip_or_cidr_db(str(raw_cidr))

            raw_type = rule["rule_type"] if "rule_type" in rule and rule["rule_type"] is not None else (existing["rule_type"] if existing else "block")
            rule_type = str(raw_type).strip().lower()
            if rule_type not in ("allow", "block"):
                raise ValueError("rule_type phải là 'allow' hoặc 'block'.")

            label = str(rule["label"] if "label" in rule and rule["label"] is not None else (existing["label"] if existing else "")).strip()
            default_active = bool(existing["is_active"]) if existing else True
            is_active_int = 1 if _to_bool(rule.get("is_active", default_active), default_active) else 0
            expires_at = str(rule["expires_at"] if "expires_at" in rule and rule["expires_at"] is not None else (existing["expires_at"] if existing else "")).strip()
            hit_count = int(rule["hit_count"] if "hit_count" in rule and rule["hit_count"] is not None else (existing["hit_count"] if existing else 0))
            last_hit_at = str(rule["last_hit_at"] if "last_hit_at" in rule and rule["last_hit_at"] is not None else (existing["last_hit_at"] if existing else ""))
            created_at = str(rule.get("created_at") or (existing["created_at"] if existing else now))

            conn.execute(
                """
                INSERT INTO ip_rules (
                    rule_id, ip_or_cidr, rule_type, label, is_active,
                    expires_at, hit_count, last_hit_at, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(rule_id) DO UPDATE SET
                    ip_or_cidr = excluded.ip_or_cidr,
                    rule_type = excluded.rule_type,
                    label = excluded.label,
                    is_active = excluded.is_active,
                    expires_at = excluded.expires_at,
                    hit_count = excluded.hit_count,
                    last_hit_at = excluded.last_hit_at,
                    updated_at = excluded.updated_at
                """,
                (rule_id, ip_or_cidr, rule_type, label, is_active_int, expires_at, hit_count, last_hit_at, created_at, now),
            )
            saved = conn.execute("SELECT * FROM ip_rules WHERE rule_id = ?", (rule_id,)).fetchone()
        return self._row_to_ip_rule(saved)

    def get_ip_rule(self, rule_id: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM ip_rules WHERE rule_id = ?", (rule_id,)).fetchone()
        return self._row_to_ip_rule(row) if row else None

    def list_ip_rules(self, rule_type: str | None = None) -> list[dict]:
        with self._connect() as conn:
            if rule_type:
                rows = conn.execute(
                    "SELECT * FROM ip_rules WHERE rule_type = ? ORDER BY created_at DESC, rule_id DESC",
                    (rule_type.strip().lower(),),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM ip_rules ORDER BY created_at DESC, rule_id DESC"
                ).fetchall()
        return [self._row_to_ip_rule(r) for r in rows]

    def increment_ip_rule_hit(self, rule_id: str) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                "UPDATE ip_rules SET hit_count = hit_count + 1, last_hit_at = ? WHERE rule_id = ?",
                (now, rule_id),
            )

    def delete_ip_rule(self, rule_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM ip_rules WHERE rule_id = ?", (rule_id,))
        return cur.rowcount > 0

    # --- Access Keys ---
    @staticmethod
    def _row_to_access_key(row: sqlite3.Row | dict) -> dict:
        d = dict(row)
        d["is_active"] = bool(d.get("is_active", 1))
        d["max_devices"] = int(d.get("max_devices", 2))
        d["active_device_count"] = int(d.get("active_device_count", 0))
        return d

    def save_access_key(self, key_obj: dict) -> dict:
        now = datetime.now(timezone.utc).isoformat()
        key_id = str(key_obj.get("key_id") or "").strip() or f"ak_{uuid.uuid4().hex[:8]}"
        with self._connect() as conn:
            existing = conn.execute("SELECT * FROM access_keys WHERE key_id = ?", (key_id,)).fetchone()

            if "code" in key_obj and key_obj["code"] is not None and str(key_obj["code"]).strip():
                code = str(key_obj["code"]).strip().upper()
            elif existing:
                code = str(existing["code"]).strip().upper()
            else:
                code = f"EM-{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}"

            raw_owner = key_obj["owner_name"] if "owner_name" in key_obj and key_obj["owner_name"] is not None else (existing["owner_name"] if existing else "")
            owner_name = str(raw_owner).strip()
            if not owner_name:
                raise ValueError("owner_name không được để trống.")

            raw_max = key_obj["max_devices"] if "max_devices" in key_obj and key_obj["max_devices"] is not None else (existing["max_devices"] if existing else 2)
            try:
                max_devices = int(raw_max)
            except (TypeError, ValueError) as exc:
                raise ValueError("max_devices phải là số nguyên >= 1.") from exc
            if max_devices < 1:
                raise ValueError("max_devices phải >= 1.")

            raw_cidr = key_obj["allowed_cidr"] if "allowed_cidr" in key_obj and key_obj["allowed_cidr"] is not None else (existing["allowed_cidr"] if existing else "")
            allowed_cidr = str(raw_cidr).strip()
            if allowed_cidr:
                allowed_cidr = _normalize_ip_or_cidr_db(allowed_cidr)

            default_active = bool(existing["is_active"]) if existing else True
            is_active_int = 1 if _to_bool(key_obj.get("is_active", default_active), default_active) else 0
            expires_at = str(key_obj["expires_at"] if "expires_at" in key_obj and key_obj["expires_at"] is not None else (existing["expires_at"] if existing else "")).strip()
            note = str(key_obj["note"] if "note" in key_obj and key_obj["note"] is not None else (existing["note"] if existing else "")).strip()
            created_at = str(key_obj.get("created_at") or (existing["created_at"] if existing else now))

            try:
                conn.execute(
                    """
                    INSERT INTO access_keys (
                        key_id, code, owner_name, max_devices, allowed_cidr,
                        is_active, expires_at, note, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(key_id) DO UPDATE SET
                        code = excluded.code,
                        owner_name = excluded.owner_name,
                        max_devices = excluded.max_devices,
                        allowed_cidr = excluded.allowed_cidr,
                        is_active = excluded.is_active,
                        expires_at = excluded.expires_at,
                        note = excluded.note,
                        updated_at = excluded.updated_at
                    """,
                    (key_id, code, owner_name, max_devices, allowed_cidr, is_active_int, expires_at, note, created_at, now),
                )
            except (sqlite3.IntegrityError, *_PG_INTEGRITY_ERROR) as exc:
                raise ValueError(f"Mã truy cập '{code}' đã tồn tại.") from exc

            saved = conn.execute(
                """
                SELECT ak.*,
                       (SELECT COUNT(*) FROM registered_devices d
                        WHERE d.access_key_id = ak.key_id AND d.status = 'active') AS active_device_count
                FROM access_keys ak
                WHERE ak.key_id = ?
                """,
                (key_id,),
            ).fetchone()
        return self._row_to_access_key(saved)

    def get_access_key(self, key_id: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT ak.*,
                       (SELECT COUNT(*) FROM registered_devices d
                        WHERE d.access_key_id = ak.key_id AND d.status = 'active') AS active_device_count
                FROM access_keys ak
                WHERE ak.key_id = ?
                """,
                (key_id,),
            ).fetchone()
        return self._row_to_access_key(row) if row else None

    def get_access_key_by_code(self, code: str) -> dict | None:
        norm = (code or "").strip().upper()
        if not norm:
            return None
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT ak.*,
                       (SELECT COUNT(*) FROM registered_devices d
                        WHERE d.access_key_id = ak.key_id AND d.status = 'active') AS active_device_count
                FROM access_keys ak
                WHERE ak.code = ?
                """,
                (norm,),
            ).fetchone()
        return self._row_to_access_key(row) if row else None

    def list_access_keys(self) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT ak.*,
                       (SELECT COUNT(*) FROM registered_devices d
                        WHERE d.access_key_id = ak.key_id AND d.status = 'active') AS active_device_count
                FROM access_keys ak
                ORDER BY ak.created_at DESC, ak.key_id DESC
                """
            ).fetchall()
        return [self._row_to_access_key(r) for r in rows]

    def delete_access_key(self, key_id: str, revoke_devices: bool = False) -> bool:
        with self._connect() as conn:
            if revoke_devices:
                conn.execute("DELETE FROM registered_devices WHERE access_key_id = ?", (key_id,))
            else:
                conn.execute("UPDATE registered_devices SET access_key_id = '' WHERE access_key_id = ?", (key_id,))
            cur = conn.execute("DELETE FROM access_keys WHERE key_id = ?", (key_id,))
        return cur.rowcount > 0

    # --- Registered Devices ---
    @staticmethod
    def _row_to_device(row: sqlite3.Row | dict) -> dict:
        d = dict(row)
        d["request_count"] = int(d.get("request_count", 0))
        d["access_key_code"] = str(d.get("access_key_code") or "")
        d["owner_name"] = str(d.get("owner_name") or "")
        return d

    def save_device(self, dev: dict) -> dict:
        now = datetime.now(timezone.utc).isoformat()
        device_id = str(dev.get("device_id") or "").strip()
        if not device_id:
            raise ValueError("device_id không được để trống.")

        with self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM registered_devices WHERE device_id = ?",
                (device_id,),
            ).fetchone()

            access_key_id = str(dev["access_key_id"] if "access_key_id" in dev and dev["access_key_id"] is not None else (existing["access_key_id"] if existing else "")).strip()
            raw_name = dev["device_name"] if "device_name" in dev and dev["device_name"] is not None else (existing["device_name"] if existing else "")
            device_name = str(raw_name).strip() or "Thiết bị chưa đặt tên"
            platform = str(dev["platform"] if "platform" in dev and dev["platform"] is not None else (existing["platform"] if existing else "unknown")).strip().lower() or "unknown"
            user_agent = str(dev["user_agent"] if "user_agent" in dev and dev["user_agent"] is not None else (existing["user_agent"] if existing else ""))
            first_ip = str(dev["first_ip"] if "first_ip" in dev and dev["first_ip"] is not None else (existing["first_ip"] if existing else ""))
            last_ip = str(dev["last_ip"] if "last_ip" in dev and dev["last_ip"] is not None else (existing["last_ip"] if existing else first_ip))
            status = str(dev["status"] if "status" in dev and dev["status"] is not None else (existing["status"] if existing else "active")).strip().lower()
            if status not in ("active", "blocked", "pending"):
                raise ValueError("status thiết bị phải là 'active', 'blocked' hoặc 'pending'.")
            request_count = int(dev["request_count"] if "request_count" in dev and dev["request_count"] is not None else (existing["request_count"] if existing else 0))
            created_at = str(dev.get("created_at") or (existing["created_at"] if existing else now))
            last_seen_at = str(dev.get("last_seen_at") or now)

            conn.execute(
                """
                INSERT INTO registered_devices (
                    device_id, access_key_id, device_name, platform, user_agent,
                    first_ip, last_ip, status, request_count, created_at, last_seen_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(device_id) DO UPDATE SET
                    access_key_id = excluded.access_key_id,
                    device_name = excluded.device_name,
                    platform = excluded.platform,
                    user_agent = excluded.user_agent,
                    first_ip = excluded.first_ip,
                    last_ip = excluded.last_ip,
                    status = excluded.status,
                    request_count = excluded.request_count,
                    last_seen_at = excluded.last_seen_at
                """,
                (
                    device_id,
                    access_key_id,
                    device_name,
                    platform,
                    user_agent,
                    first_ip,
                    last_ip,
                    status,
                    request_count,
                    created_at,
                    last_seen_at,
                ),
            )
            saved = conn.execute(
                """
                SELECT d.*,
                       COALESCE(ak.code, '') AS access_key_code,
                       COALESCE(ak.owner_name, '') AS owner_name
                FROM registered_devices d
                LEFT JOIN access_keys ak ON d.access_key_id = ak.key_id
                WHERE d.device_id = ?
                """,
                (device_id,),
            ).fetchone()
        return self._row_to_device(saved)

    def get_device(self, device_id: str) -> dict | None:
        if not device_id:
            return None
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT d.*,
                       COALESCE(ak.code, '') AS access_key_code,
                       COALESCE(ak.owner_name, '') AS owner_name
                FROM registered_devices d
                LEFT JOIN access_keys ak ON d.access_key_id = ak.key_id
                WHERE d.device_id = ?
                """,
                (device_id,),
            ).fetchone()
        return self._row_to_device(row) if row else None

    def list_devices(
        self,
        status: str | None = None,
        access_key_id: str | None = None,
    ) -> list[dict]:
        clauses: list[str] = []
        params: list = []
        if status:
            clauses.append("d.status = ?")
            params.append(status.strip().lower())
        if access_key_id:
            clauses.append("d.access_key_id = ?")
            params.append(access_key_id.strip())
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT d.*,
                       COALESCE(ak.code, '') AS access_key_code,
                       COALESCE(ak.owner_name, '') AS owner_name
                FROM registered_devices d
                LEFT JOIN access_keys ak ON d.access_key_id = ak.key_id
                {where_sql}
                ORDER BY d.last_seen_at DESC, d.created_at DESC
                """,
                params,
            ).fetchall()
        return [self._row_to_device(r) for r in rows]

    def count_active_devices(self, access_key_id: str | None = None) -> int:
        with self._connect() as conn:
            if access_key_id:
                row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM registered_devices WHERE status = 'active' AND access_key_id = ?",
                    (access_key_id,),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM registered_devices WHERE status = 'active'"
                ).fetchone()
        return int(row["cnt"]) if row else 0

    def touch_device(
        self,
        device_id: str,
        client_ip: str,
        device_name: str = "",
        platform: str = "",
        user_agent: str = "",
    ) -> dict | None:
        if not device_id:
            return None
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM registered_devices WHERE device_id = ?",
                (device_id,),
            ).fetchone()
            if not existing:
                return None

            cur_name = str(existing["device_name"] or "")
            new_name = cur_name
            if device_name.strip() and cur_name in ("", "Thiết bị chưa đặt tên", "Thiết bị ẩn danh"):
                new_name = device_name.strip()[:80]

            cur_plat = str(existing["platform"] or "unknown")
            new_plat = platform.strip().lower() if (platform.strip() and platform.strip().lower() != "unknown") else cur_plat
            new_ua = user_agent if user_agent else str(existing["user_agent"] or "")
            first_ip = str(existing["first_ip"] or "") or client_ip
            last_ip = client_ip or str(existing["last_ip"] or "")

            conn.execute(
                """
                UPDATE registered_devices
                SET device_name = ?,
                    platform = ?,
                    user_agent = ?,
                    first_ip = ?,
                    last_ip = ?,
                    request_count = request_count + 1,
                    last_seen_at = ?
                WHERE device_id = ?
                """,
                (new_name, new_plat, new_ua, first_ip, last_ip, now, device_id),
            )
            updated = conn.execute(
                """
                SELECT d.*,
                       COALESCE(ak.code, '') AS access_key_code,
                       COALESCE(ak.owner_name, '') AS owner_name
                FROM registered_devices d
                LEFT JOIN access_keys ak ON d.access_key_id = ak.key_id
                WHERE d.device_id = ?
                """,
                (device_id,),
            ).fetchone()
        return self._row_to_device(updated) if updated else None

    def delete_device(self, device_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM registered_devices WHERE device_id = ?", (device_id,))
        return cur.rowcount > 0

    def delete_all_devices(self, access_key_id: str | None = None) -> int:
        with self._connect() as conn:
            if access_key_id:
                cur = conn.execute("DELETE FROM registered_devices WHERE access_key_id = ?", (access_key_id,))
            else:
                cur = conn.execute("DELETE FROM registered_devices")
        return cur.rowcount

    # --- Access Audit Logs ---
    def log_access_audit(
        self,
        client_ip: str,
        path: str,
        action: str,
        reason: str = "",
        device_id: str = "",
        access_key_code: str = "",
    ) -> dict:
        now = datetime.now(timezone.utc).isoformat()
        masked_code = mask_secret_code(access_key_code)
        with self._connect() as conn:
            inserted = conn.execute(
                """
                INSERT INTO access_audit_logs (
                    client_ip, device_id, access_key_code, path, action, reason, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                RETURNING *
                """,
                (
                    client_ip or "",
                    device_id or "",
                    masked_code,
                    path or "",
                    action or "allowed",
                    reason or "",
                    now,
                ),
            ).fetchone()
            inserted_id = int(inserted["log_id"]) if inserted and inserted["log_id"] is not None else 0
            if inserted_id > 1000 and (inserted_id % 25 == 0):
                if self.is_postgres:
                    conn.execute(
                        """
                        DELETE FROM access_audit_logs
                        WHERE log_id IN (
                            SELECT log_id FROM access_audit_logs
                            ORDER BY log_id DESC
                            OFFSET 1000
                            FOR UPDATE SKIP LOCKED
                        )
                        """
                    )
                else:
                    conn.execute(
                        """
                        DELETE FROM access_audit_logs
                        WHERE log_id <= COALESCE(
                            (SELECT log_id FROM access_audit_logs ORDER BY log_id DESC LIMIT 1 OFFSET 1000),
                            -1
                        )
                        """
                    )
        return dict(inserted)

    def list_access_audit_logs(
        self,
        limit: int = 100,
        action: str | None = None,
    ) -> list[dict]:
        lim = max(1, min(int(limit or 100), 1000))
        with self._connect() as conn:
            if action:
                rows = conn.execute(
                    "SELECT * FROM access_audit_logs WHERE action = ? ORDER BY log_id DESC LIMIT ?",
                    (action.strip(), lim),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM access_audit_logs ORDER BY log_id DESC LIMIT ?",
                    (lim,),
                ).fetchall()
        return [dict(r) for r in rows]

    def clear_access_audit_logs(self) -> int:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM access_audit_logs")
        return cur.rowcount

    def count_entities(self) -> dict:
        with self._connect() as conn:
            exams_cnt = conn.execute("SELECT COUNT(*) AS c FROM exams").fetchone()["c"]
            subs_cnt = conn.execute("SELECT COUNT(*) AS c FROM submissions").fetchone()["c"]
            gb_cnt = conn.execute("SELECT COUNT(*) AS c FROM gradebooks").fetchone()["c"]
            ip_cnt = conn.execute("SELECT COUNT(*) AS c FROM ip_rules").fetchone()["c"]
            ak_cnt = conn.execute("SELECT COUNT(*) AS c FROM access_keys").fetchone()["c"]
            act_dev_cnt = conn.execute(
                "SELECT COUNT(*) AS c FROM registered_devices WHERE status = 'active'"
            ).fetchone()["c"]
            tot_dev_cnt = conn.execute("SELECT COUNT(*) AS c FROM registered_devices").fetchone()["c"]
        return {
            "exams": int(exams_cnt),
            "submissions": int(subs_cnt),
            "gradebooks": int(gb_cnt),
            "ip_rules": int(ip_cnt),
            "access_keys": int(ak_cnt),
            "active_devices": int(act_dev_cnt),
            "total_devices": int(tot_dev_cnt),
        }


db = EduMarkDatabase()
