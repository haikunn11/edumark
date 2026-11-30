from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import re
import secrets
import uuid
from typing import Any

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, VerificationError, InvalidHashError
from fastapi import HTTPException, Request

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

_password_hasher = PasswordHasher()
# Dummy hash dùng để giữ đường xử lý tương đồng khi user không tồn tại (chống account enumeration)
_DUMMY_ARGON2_HASH = _password_hasher.hash("Dummy!Password#ForTiming123")

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_SENSITIVE_AUDIT_KEYS = (
    "password",
    "secret",
    "token",
    "cookie",
    "csrf",
    "api_key",
    "authorization",
)


class AuthHTTPException(HTTPException):
    """Chuẩn hóa lỗi auth/admin theo 01-CONTRACTS.md."""

    def __init__(
        self,
        status_code: int,
        error_code: str,
        message: str,
        headers: dict[str, str] | None = None,
        clear_session_cookie: bool = False,
    ) -> None:
        super().__init__(
            status_code=status_code,
            detail={"error_code": error_code, "message": message},
            headers=headers,
        )
        self.clear_session_cookie = clear_session_cookie


def sha256_hex(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def generate_secret_token() -> str:
    """Sinh secret ngẫu nhiên tối thiểu 256 bit (32 bytes = 256 bits)."""
    return secrets.token_urlsafe(32)


def hash_password(password: str) -> str:
    return _password_hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return bool(_password_hasher.verify(password_hash, password))
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def dummy_verify_password(password: str) -> None:
    try:
        _password_hasher.verify(_DUMMY_ARGON2_HASH, password)
    except Exception:
        pass


def normalize_email(email: str) -> str:
    if not isinstance(email, str):
        raise AuthHTTPException(400, "AUTH_INVALID_INPUT", "Email không hợp lệ.")
    cleaned = email.strip().lower()
    if not cleaned or len(cleaned) > 254 or not _EMAIL_RE.match(cleaned):
        raise AuthHTTPException(400, "AUTH_INVALID_INPUT", "Email không hợp lệ.")
    return cleaned


def validate_password_policy(password: str, email_normalized: str) -> None:
    if not isinstance(password, str):
        raise AuthHTTPException(400, "AUTH_INVALID_INPUT", "Mật khẩu không hợp lệ.")
    length = len(password)
    if length < 12 or length > 128:
        raise AuthHTTPException(
            400,
            "AUTH_INVALID_INPUT",
            "Mật khẩu phải dài từ 12 đến 128 ký tự.",
        )
    has_lower = any(ch.islower() for ch in password)
    has_upper = any(ch.isupper() for ch in password)
    has_digit = any(ch.isdigit() for ch in password)
    has_symbol = any(not ch.isalnum() for ch in password)
    if not (has_lower and has_upper and has_digit and has_symbol):
        raise AuthHTTPException(
            400,
            "AUTH_INVALID_INPUT",
            "Mật khẩu phải gồm chữ thường, chữ hoa, chữ số và ký tự đặc biệt.",
        )
    local_part = email_normalized.split("@", 1)[0]
    if local_part and local_part in password.lower():
        raise AuthHTTPException(
            400,
            "AUTH_INVALID_INPUT",
            "Mật khẩu không được chứa tên tài khoản email.",
        )


def sanitize_device_label(label: str) -> str:
    if not isinstance(label, str):
        return "Trình duyệt"
    cleaned = "".join(ch for ch in label if ord(ch) >= 32 and ord(ch) != 127).strip()
    if not cleaned:
        return "Trình duyệt"
    return cleaned[:80]


def validate_device_uuid(device_id: str) -> str:
    try:
        parsed = uuid.UUID(str(device_id))
        if parsed.version != 4:
            raise ValueError("not uuidv4")
        return str(parsed)
    except Exception:
        raise AuthHTTPException(400, "AUTH_INVALID_INPUT", "device_id phải là UUIDv4 hợp lệ.")


def _parse_ip(raw: str | None) -> IPAddress | None:
    if not raw:
        return None
    token = raw.strip()
    if not token:
        return None
    # Bỏ zone id nếu có (vd fe80::1%eth0)
    if "%" in token:
        token = token.split("%", 1)[0]
    try:
        return ipaddress.ip_address(token)
    except ValueError:
        return None


def _is_in_networks(ip_obj: IPAddress, networks: list[IPNetwork]) -> bool:
    return any(ip_obj in net for net in networks)


def resolve_client_ip(
    request: Request,
    trusted_proxy_networks: list[IPNetwork],
) -> IPAddress | None:
    """Giải mã IP client chuẩn SPEC-P01: chỉ đọc X-Forwarded-For khi peer trực tiếp nằm trong trusted_proxy_networks."""
    peer_host = request.client.host if request.client else None
    peer_ip = _parse_ip(peer_host)
    if peer_ip is None:
        return None
    if not trusted_proxy_networks or not _is_in_networks(peer_ip, trusted_proxy_networks):
        return peer_ip

    xff_raw = request.headers.get("x-forwarded-for", "")
    if not xff_raw.strip():
        return peer_ip

    parts = [p.strip() for p in xff_raw.split(",")]
    if not parts or any(not p for p in parts):
        return None

    parsed_chain: list[IPAddress] = []
    for p in parts:
        ip_obj = _parse_ip(p)
        if ip_obj is None:
            return None
        parsed_chain.append(ip_obj)

    for ip_obj in reversed(parsed_chain):
        if not _is_in_networks(ip_obj, trusted_proxy_networks):
            return ip_obj

    # Toàn bộ chain đều là trusted proxy -> trả về địa chỉ ngoài cùng bên trái
    return parsed_chain[0]


def normalize_cidr_list(cidrs: list[str]) -> list[str]:
    if not isinstance(cidrs, list):
        raise AuthHTTPException(400, "AUTH_INVALID_INPUT", "Danh sách CIDR không hợp lệ.")
    if len(cidrs) > 32:
        raise AuthHTTPException(400, "AUTH_INVALID_INPUT", "Tối đa 32 dải CIDR cho mỗi tài khoản.")
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in cidrs:
        if not isinstance(raw, str) or not raw.strip():
            raise AuthHTTPException(400, "AUTH_INVALID_INPUT", f"CIDR không hợp lệ: {raw!r}")
        try:
            net = ipaddress.ip_network(raw.strip(), strict=False)
        except ValueError:
            raise AuthHTTPException(400, "AUTH_INVALID_INPUT", f"CIDR không hợp lệ: {raw}")
        canonical = str(net)
        if canonical not in seen:
            seen.add(canonical)
            normalized.append(canonical)
    return normalized


def is_ip_allowed(client_ip: IPAddress | None, allowed_cidrs: list[str]) -> bool:
    if not allowed_cidrs:
        return True
    if client_ip is None:
        return False
    for cidr in allowed_cidrs:
        try:
            net = ipaddress.ip_network(cidr, strict=False)
            if client_ip in net:
                return True
        except ValueError:
            continue
    return False


def redact_audit_details(details: dict[str, Any] | None) -> str:
    if not details:
        return "{}"
    sanitized: dict[str, Any] = {}
    for k, v in details.items():
        kl = str(k).lower()
        if any(s in kl for s in _SENSITIVE_AUDIT_KEYS):
            sanitized[k] = "[REDACTED]"
        elif isinstance(v, dict):
            sanitized[k] = json.loads(redact_audit_details(v))
        else:
            sanitized[k] = v
    return json.dumps(sanitized, ensure_ascii=False)


def record_audit_event(
    conn: Any,
    *,
    actor_user_id: str | None,
    subject_user_id: str | None,
    action: str,
    outcome: str,
    client_ip: str | None,
    details: dict[str, Any] | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO security_audit_events (
            event_id, actor_user_id, subject_user_id, action, outcome, client_ip, created_at, details_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            f"evt_{uuid.uuid4().hex}",
            actor_user_id,
            subject_user_id,
            action,
            outcome,
            client_ip,
            datetime.now(timezone.utc).isoformat(),
            redact_audit_details(details),
        ),
    )
