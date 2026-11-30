from __future__ import annotations

from datetime import datetime, timedelta, timezone
import sqlite3
import uuid
from typing import Any

from backend.app.core.config import settings
from backend.app.core.database import db
from backend.app.core.security import (
    AuthHTTPException,
    IPAddress,
    dummy_verify_password,
    generate_secret_token,
    hash_password,
    is_ip_allowed,
    normalize_cidr_list,
    normalize_email,
    record_audit_event,
    sanitize_device_label,
    sha256_hex,
    validate_device_uuid,
    validate_password_policy,
    verify_password,
)

_RATE_LIMIT_MAX_FAILURES = 5
_RATE_LIMIT_WINDOW = timedelta(minutes=15)
_LAST_SEEN_THROTTLE = timedelta(minutes=5)


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso(ts: str) -> datetime:
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _db_unavailable(exc: Exception) -> AuthHTTPException:
    return AuthHTTPException(
        503,
        "AUTH_STORE_UNAVAILABLE",
        f"Dịch vụ xác thực tạm thời không khả dụng: {type(exc).__name__}",
    )


def _user_summary_from_row(row: sqlite3.Row, active_devices: int) -> dict[str, Any]:
    return {
        "user_id": row["user_id"],
        "email": row["email_normalized"],
        "display_name": row["display_name"],
        "role": row["role"],
        "status": row["status"],
        "must_change_password": bool(row["must_change_password"]),
        "max_devices": int(row["max_devices"]),
        "active_devices": int(active_devices),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _active_device_count(conn: sqlite3.Connection, user_id: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) AS cnt FROM user_devices WHERE user_id = ? AND revoked_at IS NULL",
        (user_id,),
    ).fetchone()
    return int(row["cnt"]) if row else 0


def _active_admin_count(conn: sqlite3.Connection) -> int:
    row = conn.execute(
        "SELECT COUNT(*) AS cnt FROM users WHERE role = 'admin' AND status = 'active'",
    ).fetchone()
    return int(row["cnt"]) if row else 0


def _get_allowed_cidrs(conn: sqlite3.Connection, user_id: str) -> list[str]:
    rows = conn.execute(
        "SELECT cidr FROM user_ip_allow_rules WHERE user_id = ? ORDER BY created_at ASC",
        (user_id,),
    ).fetchall()
    return [r["cidr"] for r in rows]


def enforce_ip_policy(user_id: str, client_ip: IPAddress | None) -> None:
    try:
        with db._connect() as conn:
            cidrs = _get_allowed_cidrs(conn, user_id)
    except sqlite3.Error as exc:
        raise _db_unavailable(exc) from exc
    if not is_ip_allowed(client_ip, cidrs):
        raise AuthHTTPException(
            403,
            "IP_NOT_ALLOWED",
            "Địa chỉ IP hiện tại không nằm trong danh sách cho phép của tài khoản.",
        )


def ensure_bootstrap_admin() -> None:
    """Tạo đúng một tài khoản bootstrap admin khi DB chưa có active admin nào."""
    db.run_migrations()
    with db.begin_immediate() as conn:
        if _active_admin_count(conn) > 0:
            return
        email_raw = (settings.BOOTSTRAP_ADMIN_EMAIL or "").strip()
        pass_raw = settings.BOOTSTRAP_ADMIN_PASSWORD or ""
        if not email_raw or not pass_raw:
            if settings.ENVIRONMENT == "production":
                raise RuntimeError(
                    "Production startup requires an active admin or BOOTSTRAP_ADMIN_EMAIL/BOOTSTRAP_ADMIN_PASSWORD"
                )
            return
        email_norm = normalize_email(email_raw)
        now_iso = _now_utc().isoformat()
        user_id = f"usr_{uuid.uuid4().hex}"
        conn.execute(
            """
            INSERT INTO users (
                user_id, email_normalized, display_name, password_hash,
                role, status, must_change_password, max_devices, is_bootstrap_admin,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, 'admin', 'active', 0, 3, 1, ?, ?)
            """,
            (user_id, email_norm, "Administrator", hash_password(pass_raw), now_iso, now_iso),
        )
        record_audit_event(
            conn,
            actor_user_id=None,
            subject_user_id=user_id,
            action="bootstrap_admin",
            outcome="success",
            client_ip=None,
            details={"email": email_norm},
        )


def _check_rate_limit(conn: sqlite3.Connection, key_hash: str, now: datetime) -> None:
    row = conn.execute(
        "SELECT window_started_at, failure_count, blocked_until FROM auth_rate_limits WHERE key_hash = ?",
        (key_hash,),
    ).fetchone()
    if not row:
        return
    if row["blocked_until"]:
        blocked_until = _parse_iso(row["blocked_until"])
        if now < blocked_until:
            retry_after = max(1, int((blocked_until - now).total_seconds()))
            raise AuthHTTPException(
                429,
                "LOGIN_RATE_LIMITED",
                "Đăng nhập sai quá nhiều lần. Vui lòng thử lại sau.",
                headers={"Retry-After": str(retry_after)},
            )


def _record_login_failure(conn: sqlite3.Connection, key_hash: str, now: datetime) -> None:
    row = conn.execute(
        "SELECT window_started_at, failure_count FROM auth_rate_limits WHERE key_hash = ?",
        (key_hash,),
    ).fetchone()
    now_iso = now.isoformat()
    if not row or (now - _parse_iso(row["window_started_at"])) > _RATE_LIMIT_WINDOW:
        conn.execute(
            """
            INSERT INTO auth_rate_limits (key_hash, window_started_at, failure_count, blocked_until)
            VALUES (?, ?, 1, NULL)
            ON CONFLICT(key_hash) DO UPDATE SET
                window_started_at = excluded.window_started_at,
                failure_count = 1,
                blocked_until = NULL
            """,
            (key_hash, now_iso),
        )
        return
    new_count = int(row["failure_count"]) + 1
    blocked_until = (now + _RATE_LIMIT_WINDOW).isoformat() if new_count >= _RATE_LIMIT_MAX_FAILURES else None
    conn.execute(
        "UPDATE auth_rate_limits SET failure_count = ?, blocked_until = ? WHERE key_hash = ?",
        (new_count, blocked_until, key_hash),
    )


def login_user(
    *,
    email: str,
    password: str,
    device_id: str,
    device_label: str,
    client_ip: IPAddress | None,
) -> dict[str, Any]:
    email_norm = normalize_email(email)
    valid_device_id = validate_device_uuid(device_id)
    clean_label = sanitize_device_label(device_label)
    ip_str = str(client_ip) if client_ip is not None else "unknown"
    rate_key = sha256_hex(f"{email_norm}|{ip_str}")
    now = _now_utc()
    now_iso = now.isoformat()

    try:
        with db._connect() as conn:
            _check_rate_limit(conn, rate_key, now)
            user_row = conn.execute(
                "SELECT * FROM users WHERE email_normalized = ?",
                (email_norm,),
            ).fetchone()
    except AuthHTTPException:
        raise
    except sqlite3.Error as exc:
        raise _db_unavailable(exc) from exc

    if not user_row or user_row["status"] != "active":
        dummy_verify_password(password)
        with db.begin_immediate() as conn:
            _record_login_failure(conn, rate_key, now)
            record_audit_event(
                conn,
                actor_user_id=None,
                subject_user_id=user_row["user_id"] if user_row else None,
                action="login",
                outcome="failed",
                client_ip=ip_str if client_ip else None,
                details={"reason": "invalid_or_disabled"},
            )
        raise AuthHTTPException(401, "LOGIN_FAILED", "Thông tin đăng nhập không hợp lệ.")

    if not verify_password(user_row["password_hash"], password):
        with db.begin_immediate() as conn:
            _record_login_failure(conn, rate_key, now)
            record_audit_event(
                conn,
                actor_user_id=user_row["user_id"],
                subject_user_id=user_row["user_id"],
                action="login",
                outcome="failed",
                client_ip=ip_str if client_ip else None,
                details={"reason": "bad_password"},
            )
        raise AuthHTTPException(401, "LOGIN_FAILED", "Thông tin đăng nhập không hợp lệ.")

    # Kiểm tra IP policy trước khi cấp session/device slot
    try:
        with db._connect() as conn:
            cidrs = _get_allowed_cidrs(conn, user_row["user_id"])
    except sqlite3.Error as exc:
        raise _db_unavailable(exc) from exc

    if not is_ip_allowed(client_ip, cidrs):
        with db.begin_immediate() as conn:
            _record_login_failure(conn, rate_key, now)
            record_audit_event(
                conn,
                actor_user_id=user_row["user_id"],
                subject_user_id=user_row["user_id"],
                action="login",
                outcome="ip_denied",
                client_ip=ip_str if client_ip else None,
            )
        raise AuthHTTPException(401, "LOGIN_FAILED", "Thông tin đăng nhập không hợp lệ.")

    session_secret = generate_secret_token()
    csrf_token = generate_secret_token()
    session_id = f"ses_{uuid.uuid4().hex}"
    expires_at = (now + timedelta(days=settings.SESSION_ABSOLUTE_DAYS)).isoformat()

    try:
        with db.begin_immediate() as conn:
            fresh_user = conn.execute(
                "SELECT * FROM users WHERE user_id = ? AND status = 'active'",
                (user_row["user_id"],),
            ).fetchone()
            if not fresh_user:
                raise AuthHTTPException(401, "LOGIN_FAILED", "Thông tin đăng nhập không hợp lệ.")

            existing_dev = conn.execute(
                "SELECT * FROM user_devices WHERE user_id = ? AND device_id = ?",
                (fresh_user["user_id"], valid_device_id),
            ).fetchone()

            if existing_dev and existing_dev["revoked_at"] is None:
                conn.execute(
                    "UPDATE user_devices SET label = ?, last_seen_at = ? WHERE user_id = ? AND device_id = ?",
                    (clean_label, now_iso, fresh_user["user_id"], valid_device_id),
                )
            else:
                active_cnt = _active_device_count(conn, fresh_user["user_id"])
                if active_cnt >= int(fresh_user["max_devices"]):
                    record_audit_event(
                        conn,
                        actor_user_id=fresh_user["user_id"],
                        subject_user_id=fresh_user["user_id"],
                        action="device_enroll",
                        outcome="limit_reached",
                        client_ip=ip_str if client_ip else None,
                        details={"device_id": valid_device_id},
                    )
                    raise AuthHTTPException(
                        409,
                        "DEVICE_LIMIT_REACHED",
                        "Tài khoản đã đạt giới hạn số thiết bị hoạt động. Hãy thu hồi bớt thiết bị hoặc liên hệ quản trị viên.",
                    )
                conn.execute(
                    """
                    INSERT INTO user_devices (device_id, user_id, label, first_seen_at, last_seen_at, revoked_at)
                    VALUES (?, ?, ?, ?, ?, NULL)
                    ON CONFLICT(user_id, device_id) DO UPDATE SET
                        label = excluded.label,
                        first_seen_at = excluded.first_seen_at,
                        last_seen_at = excluded.last_seen_at,
                        revoked_at = NULL
                    """,
                    (valid_device_id, fresh_user["user_id"], clean_label, now_iso, now_iso),
                )

            conn.execute(
                """
                INSERT INTO user_sessions (
                    session_id, secret_hash, user_id, device_id, csrf_hash,
                    created_at, last_seen_at, expires_at, revoked_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL)
                """,
                (
                    session_id,
                    sha256_hex(session_secret),
                    fresh_user["user_id"],
                    valid_device_id,
                    sha256_hex(csrf_token),
                    now_iso,
                    now_iso,
                    expires_at,
                ),
            )
            conn.execute("DELETE FROM auth_rate_limits WHERE key_hash = ?", (rate_key,))
            record_audit_event(
                conn,
                actor_user_id=fresh_user["user_id"],
                subject_user_id=fresh_user["user_id"],
                action="login",
                outcome="success",
                client_ip=ip_str if client_ip else None,
                details={"device_id": valid_device_id},
            )
    except AuthHTTPException:
        raise
    except sqlite3.Error as exc:
        raise _db_unavailable(exc) from exc

    return {
        "session_secret": session_secret,
        "csrf_token": csrf_token,
        "session_expires_at": expires_at,
        "user": {
            "user_id": fresh_user["user_id"],
            "email": fresh_user["email_normalized"],
            "display_name": fresh_user["display_name"],
            "role": fresh_user["role"],
            "must_change_password": bool(fresh_user["must_change_password"]),
        },
    }


def validate_session_cookie(cookie_secret: str | None, client_ip: IPAddress | None) -> dict[str, Any]:
    if not cookie_secret:
        raise AuthHTTPException(401, "AUTH_REQUIRED", "Yêu cầu đăng nhập để tiếp tục.")
    now = _now_utc()
    try:
        with db._connect() as conn:
            row = conn.execute(
                """
                SELECT
                    s.session_id, s.user_id, s.device_id, s.csrf_hash, s.last_seen_at,
                    s.expires_at, s.revoked_at AS session_revoked_at,
                    u.email_normalized, u.display_name, u.role, u.status,
                    u.must_change_password, u.max_devices, u.is_bootstrap_admin,
                    d.revoked_at AS device_revoked_at
                FROM user_sessions s
                JOIN users u ON u.user_id = s.user_id
                LEFT JOIN user_devices d ON d.user_id = s.user_id AND d.device_id = s.device_id
                WHERE s.secret_hash = ?
                """,
                (sha256_hex(cookie_secret),),
            ).fetchone()
    except sqlite3.Error as exc:
        raise _db_unavailable(exc) from exc

    if not row:
        raise AuthHTTPException(401, "SESSION_INVALID", "Phiên đăng nhập không hợp lệ.", clear_session_cookie=True)
    if row["session_revoked_at"] is not None or row["device_revoked_at"] is not None or row["status"] != "active":
        raise AuthHTTPException(401, "SESSION_INVALID", "Phiên đăng nhập đã bị thu hồi hoặc tài khoản bị khóa.", clear_session_cookie=True)

    expires_at = _parse_iso(row["expires_at"])
    last_seen = _parse_iso(row["last_seen_at"])
    idle_limit = timedelta(minutes=settings.SESSION_IDLE_MINUTES)
    if now > expires_at or (now - last_seen) > idle_limit:
        raise AuthHTTPException(401, "SESSION_INVALID", "Phiên đăng nhập đã hết hạn.", clear_session_cookie=True)

    enforce_ip_policy(row["user_id"], client_ip)

    # Cập nhật last_seen_at tối đa 1 lần / 5 phút
    if (now - last_seen) >= _LAST_SEEN_THROTTLE:
        now_iso = now.isoformat()
        try:
            with db._connect() as conn:
                conn.execute("UPDATE user_sessions SET last_seen_at = ? WHERE session_id = ?", (now_iso, row["session_id"]))
                conn.execute(
                    "UPDATE user_devices SET last_seen_at = ? WHERE user_id = ? AND device_id = ? AND revoked_at IS NULL",
                    (now_iso, row["user_id"], row["device_id"]),
                )
        except sqlite3.Error:
            pass

    return {
        "session_id": row["session_id"],
        "user_id": row["user_id"],
        "email": row["email_normalized"],
        "display_name": row["display_name"],
        "role": row["role"],
        "must_change_password": bool(row["must_change_password"]),
        "max_devices": int(row["max_devices"]),
        "is_bootstrap_admin": bool(row["is_bootstrap_admin"]),
        "device_id": row["device_id"],
        "csrf_hash": row["csrf_hash"],
        "session_expires_at": row["expires_at"],
    }


def logout_session(session_id: str, user_id: str, client_ip: IPAddress | None) -> None:
    now_iso = _now_utc().isoformat()
    ip_str = str(client_ip) if client_ip else None
    with db.begin_immediate() as conn:
        conn.execute(
            "UPDATE user_sessions SET revoked_at = ? WHERE session_id = ? AND revoked_at IS NULL",
            (now_iso, session_id),
        )
        record_audit_event(
            conn,
            actor_user_id=user_id,
            subject_user_id=user_id,
            action="logout",
            outcome="success",
            client_ip=ip_str,
        )


def change_own_password(
    *,
    user_id: str,
    email_normalized: str,
    current_session_id: str,
    current_password: str,
    new_password: str,
    client_ip: IPAddress | None,
) -> None:
    validate_password_policy(new_password, email_normalized)
    now_iso = _now_utc().isoformat()
    ip_str = str(client_ip) if client_ip else None
    with db.begin_immediate() as conn:
        row = conn.execute("SELECT password_hash FROM users WHERE user_id = ?", (user_id,)).fetchone()
        if not row or not verify_password(row["password_hash"], current_password):
            record_audit_event(
                conn,
                actor_user_id=user_id,
                subject_user_id=user_id,
                action="password_change",
                outcome="failed",
                client_ip=ip_str,
            )
            raise AuthHTTPException(401, "LOGIN_FAILED", "Mật khẩu hiện tại không đúng.")
        conn.execute(
            """
            UPDATE users
            SET password_hash = ?, must_change_password = 0, updated_at = ?
            WHERE user_id = ?
            """,
            (hash_password(new_password), now_iso, user_id),
        )
        conn.execute(
            "UPDATE user_sessions SET revoked_at = ? WHERE user_id = ? AND session_id != ? AND revoked_at IS NULL",
            (now_iso, user_id, current_session_id),
        )
        record_audit_event(
            conn,
            actor_user_id=user_id,
            subject_user_id=user_id,
            action="password_change",
            outcome="success",
            client_ip=ip_str,
        )


def list_own_devices(user_id: str, current_device_id: str, max_devices: int) -> dict[str, Any]:
    with db._connect() as conn:
        rows = conn.execute(
            """
            SELECT device_id, label, first_seen_at, last_seen_at
            FROM user_devices
            WHERE user_id = ? AND revoked_at IS NULL
            ORDER BY last_seen_at DESC
            """,
            (user_id,),
        ).fetchall()
    devices = [
        {
            "device_id": r["device_id"],
            "label": r["label"],
            "first_seen_at": r["first_seen_at"],
            "last_seen_at": r["last_seen_at"],
            "current": r["device_id"] == current_device_id,
        }
        for r in rows
    ]
    return {"devices": devices, "max_devices": max_devices, "active_count": len(devices)}


def revoke_device(
    *,
    actor_user_id: str,
    target_user_id: str,
    device_id: str,
    client_ip: IPAddress | None,
) -> None:
    now_iso = _now_utc().isoformat()
    ip_str = str(client_ip) if client_ip else None
    with db.begin_immediate() as conn:
        row = conn.execute(
            "SELECT 1 FROM user_devices WHERE user_id = ? AND device_id = ? AND revoked_at IS NULL",
            (target_user_id, device_id),
        ).fetchone()
        if not row:
            raise AuthHTTPException(404, "USER_NOT_FOUND", "Không tìm thấy thiết bị.")
        conn.execute(
            "UPDATE user_devices SET revoked_at = ? WHERE user_id = ? AND device_id = ?",
            (now_iso, target_user_id, device_id),
        )
        conn.execute(
            "UPDATE user_sessions SET revoked_at = ? WHERE user_id = ? AND device_id = ? AND revoked_at IS NULL",
            (now_iso, target_user_id, device_id),
        )
        record_audit_event(
            conn,
            actor_user_id=actor_user_id,
            subject_user_id=target_user_id,
            action="device_revoke",
            outcome="success",
            client_ip=ip_str,
            details={"device_id": device_id},
        )


# --- Admin CRUD ---
def admin_list_users(limit: int = 50, cursor: str | None = None) -> dict[str, Any]:
    lim = max(1, min(int(limit), 100))
    offset = 0
    if cursor:
        try:
            offset = max(0, int(cursor))
        except ValueError:
            raise AuthHTTPException(400, "AUTH_INVALID_INPUT", "Cursor không hợp lệ.")
    with db._connect() as conn:
        rows = conn.execute(
            """
            SELECT u.*, COALESCE(d.cnt, 0) AS active_devices
            FROM users u
            LEFT JOIN (
                SELECT user_id, COUNT(*) AS cnt FROM user_devices WHERE revoked_at IS NULL GROUP BY user_id
            ) d ON d.user_id = u.user_id
            ORDER BY u.created_at ASC, u.user_id ASC
            LIMIT ? OFFSET ?
            """,
            (lim + 1, offset),
        ).fetchall()
    has_more = len(rows) > lim
    page_rows = rows[:lim]
    users = [_user_summary_from_row(r, r["active_devices"]) for r in page_rows]
    next_cursor = str(offset + lim) if has_more else None
    return {"users": users, "next_cursor": next_cursor}


def admin_create_user(
    *,
    actor: dict[str, Any],
    email: str,
    display_name: str,
    role: str,
    temporary_password: str,
    max_devices: int,
    client_ip: IPAddress | None,
) -> dict[str, Any]:
    if role not in ("admin", "teacher"):
        raise AuthHTTPException(400, "AUTH_INVALID_INPUT", "Role phải là admin hoặc teacher.")
    if role == "admin" and not actor.get("is_bootstrap_admin"):
        raise AuthHTTPException(403, "ROLE_FORBIDDEN", "Chỉ bootstrap admin mới được tạo tài khoản admin.")
    if not (1 <= int(max_devices) <= 20):
        raise AuthHTTPException(400, "AUTH_INVALID_INPUT", "max_devices phải trong khoảng 1..20.")
    clean_name = (display_name or "").strip()
    if not clean_name or len(clean_name) > 100:
        raise AuthHTTPException(400, "AUTH_INVALID_INPUT", "Tên hiển thị không hợp lệ.")
    email_norm = normalize_email(email)
    validate_password_policy(temporary_password, email_norm)

    now_iso = _now_utc().isoformat()
    user_id = f"usr_{uuid.uuid4().hex}"
    ip_str = str(client_ip) if client_ip else None
    with db.begin_immediate() as conn:
        exists = conn.execute("SELECT 1 FROM users WHERE email_normalized = ?", (email_norm,)).fetchone()
        if exists:
            raise AuthHTTPException(409, "USER_EXISTS", "Email đã tồn tại trong hệ thống.")
        conn.execute(
            """
            INSERT INTO users (
                user_id, email_normalized, display_name, password_hash,
                role, status, must_change_password, max_devices, is_bootstrap_admin,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 'active', 1, ?, 0, ?, ?)
            """,
            (user_id, email_norm, clean_name, hash_password(temporary_password), role, int(max_devices), now_iso, now_iso),
        )
        record_audit_event(
            conn,
            actor_user_id=actor["user_id"],
            subject_user_id=user_id,
            action="user_create",
            outcome="success",
            client_ip=ip_str,
            details={"email": email_norm, "role": role, "max_devices": int(max_devices)},
        )
        row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
    return _user_summary_from_row(row, 0)


def admin_get_user_detail(user_id: str) -> dict[str, Any]:
    with db._connect() as conn:
        row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
        if not row:
            raise AuthHTTPException(404, "USER_NOT_FOUND", "Không tìm thấy tài khoản.")
        cidrs = _get_allowed_cidrs(conn, user_id)
        devs = conn.execute(
            """
            SELECT device_id, label, first_seen_at, last_seen_at
            FROM user_devices WHERE user_id = ? AND revoked_at IS NULL
            ORDER BY last_seen_at DESC
            """,
            (user_id,),
        ).fetchall()
    summary = _user_summary_from_row(row, len(devs))
    summary["allowed_cidrs"] = cidrs
    summary["devices"] = [
        {
            "device_id": d["device_id"],
            "label": d["label"],
            "first_seen_at": d["first_seen_at"],
            "last_seen_at": d["last_seen_at"],
        }
        for d in devs
    ]
    return summary


def admin_patch_user(
    *,
    actor: dict[str, Any],
    user_id: str,
    patch: dict[str, Any],
    client_ip: IPAddress | None,
) -> dict[str, Any]:
    allowed_fields = {"display_name", "role", "status", "max_devices"}
    updates = {k: v for k, v in patch.items() if k in allowed_fields and v is not None}
    if not updates:
        raise AuthHTTPException(400, "AUTH_INVALID_INPUT", "Yêu cầu cập nhật không được để trống.")

    now_iso = _now_utc().isoformat()
    ip_str = str(client_ip) if client_ip else None
    with db.begin_immediate() as conn:
        target = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
        if not target:
            raise AuthHTTPException(404, "USER_NOT_FOUND", "Không tìm thấy tài khoản.")

        new_name = target["display_name"]
        new_role = target["role"]
        new_status = target["status"]
        new_max = int(target["max_devices"])

        if "display_name" in updates:
            dn = str(updates["display_name"]).strip()
            if not dn or len(dn) > 100:
                raise AuthHTTPException(400, "AUTH_INVALID_INPUT", "Tên hiển thị không hợp lệ.")
            new_name = dn

        if "role" in updates:
            r = updates["role"]
            if r not in ("admin", "teacher"):
                raise AuthHTTPException(400, "AUTH_INVALID_INPUT", "Role không hợp lệ.")
            if r == "admin" and target["role"] != "admin" and not actor.get("is_bootstrap_admin"):
                raise AuthHTTPException(403, "ROLE_FORBIDDEN", "Chỉ bootstrap admin mới được nâng quyền admin.")
            new_role = r

        if "status" in updates:
            s = updates["status"]
            if s not in ("active", "disabled"):
                raise AuthHTTPException(400, "AUTH_INVALID_INPUT", "Trạng thái không hợp lệ.")
            if s == "disabled" and user_id == actor["user_id"]:
                raise AuthHTTPException(409, "IP_POLICY_WOULD_LOCKOUT", "Không thể tự vô hiệu hóa chính mình.")
            new_status = s

        # Bảo vệ last active admin
        was_active_admin = target["role"] == "admin" and target["status"] == "active"
        will_be_active_admin = new_role == "admin" and new_status == "active"
        if was_active_admin and not will_be_active_admin and _active_admin_count(conn) <= 1:
            raise AuthHTTPException(409, "AUTH_INVALID_INPUT", "Không thể vô hiệu hóa hoặc hạ quyền admin hoạt động cuối cùng.")

        active_dev_cnt = _active_device_count(conn, user_id)
        if "max_devices" in updates:
            md = int(updates["max_devices"])
            if not (1 <= md <= 20):
                raise AuthHTTPException(400, "AUTH_INVALID_INPUT", "max_devices phải trong khoảng 1..20.")
            if md < active_dev_cnt:
                raise AuthHTTPException(
                    409,
                    "DEVICE_LIMIT_IN_USE",
                    "Số thiết bị đang hoạt động vượt quá giới hạn mới. Hãy thu hồi thiết bị trước.",
                )
            new_max = md

        conn.execute(
            """
            UPDATE users
            SET display_name = ?, role = ?, status = ?, max_devices = ?, updated_at = ?
            WHERE user_id = ?
            """,
            (new_name, new_role, new_status, new_max, now_iso, user_id),
        )
        if new_role != target["role"] or new_status != target["status"]:
            conn.execute(
                "UPDATE user_sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                (now_iso, user_id),
            )
        record_audit_event(
            conn,
            actor_user_id=actor["user_id"],
            subject_user_id=user_id,
            action="user_update",
            outcome="success",
            client_ip=ip_str,
            details=updates,
        )
        updated_row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
    return _user_summary_from_row(updated_row, active_dev_cnt)


def admin_disable_user(*, actor: dict[str, Any], user_id: str, client_ip: IPAddress | None) -> None:
    if user_id == actor["user_id"]:
        raise AuthHTTPException(409, "AUTH_INVALID_INPUT", "Không thể tự vô hiệu hóa chính mình.")
    now_iso = _now_utc().isoformat()
    ip_str = str(client_ip) if client_ip else None
    with db.begin_immediate() as conn:
        target = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
        if not target:
            raise AuthHTTPException(404, "USER_NOT_FOUND", "Không tìm thấy tài khoản.")
        if target["role"] == "admin" and target["status"] == "active" and _active_admin_count(conn) <= 1:
            raise AuthHTTPException(409, "AUTH_INVALID_INPUT", "Không thể vô hiệu hóa admin hoạt động cuối cùng.")
        conn.execute(
            "UPDATE users SET status = 'disabled', updated_at = ? WHERE user_id = ?",
            (now_iso, user_id),
        )
        conn.execute(
            "UPDATE user_sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
            (now_iso, user_id),
        )
        record_audit_event(
            conn,
            actor_user_id=actor["user_id"],
            subject_user_id=user_id,
            action="user_disable",
            outcome="success",
            client_ip=ip_str,
        )


def admin_replace_ip_policy(
    *,
    actor: dict[str, Any],
    user_id: str,
    allowed_cidrs: list[str],
    client_ip: IPAddress | None,
) -> dict[str, Any]:
    normalized = normalize_cidr_list(allowed_cidrs)
    now_iso = _now_utc().isoformat()
    ip_str = str(client_ip) if client_ip else None
    with db.begin_immediate() as conn:
        target = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
        if not target:
            raise AuthHTTPException(404, "USER_NOT_FOUND", "Không tìm thấy tài khoản.")
        if (
            user_id == actor["user_id"]
            and normalized
            and not is_ip_allowed(client_ip, normalized)
            and _active_admin_count(conn) <= 1
        ):
            raise AuthHTTPException(
                409,
                "IP_POLICY_WOULD_LOCKOUT",
                "Dải IP mới sẽ khóa chính quản trị viên cuối cùng.",
            )
        conn.execute("DELETE FROM user_ip_allow_rules WHERE user_id = ?", (user_id,))
        for cidr in normalized:
            conn.execute(
                "INSERT INTO user_ip_allow_rules (rule_id, user_id, cidr, created_at) VALUES (?, ?, ?, ?)",
                (f"ipr_{uuid.uuid4().hex}", user_id, cidr, now_iso),
            )
        record_audit_event(
            conn,
            actor_user_id=actor["user_id"],
            subject_user_id=user_id,
            action="ip_policy_update",
            outcome="success",
            client_ip=ip_str,
            details={"allowed_cidrs": normalized},
        )
    return {"user_id": user_id, "allowed_cidrs": normalized}


def admin_list_user_devices(user_id: str) -> dict[str, Any]:
    with db._connect() as conn:
        user = conn.execute("SELECT max_devices FROM users WHERE user_id = ?", (user_id,)).fetchone()
        if not user:
            raise AuthHTTPException(404, "USER_NOT_FOUND", "Không tìm thấy tài khoản.")
        rows = conn.execute(
            """
            SELECT device_id, label, first_seen_at, last_seen_at
            FROM user_devices WHERE user_id = ? AND revoked_at IS NULL
            ORDER BY last_seen_at DESC
            """,
            (user_id,),
        ).fetchall()
    return {
        "user_id": user_id,
        "max_devices": int(user["max_devices"]),
        "active_count": len(rows),
        "devices": [dict(r) for r in rows],
    }
