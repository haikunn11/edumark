from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import hashlib
import hmac
import ipaddress
import re
import threading
import time
from typing import TYPE_CHECKING
from urllib.parse import unquote

from backend.app.core.config import settings
from backend.app.core.database import EduMarkDatabase, db as _default_db

if TYPE_CHECKING:
    from fastapi import Request

_DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{6,80}$")
_SCOPED_DOWNLOAD_PATH_TOKENS: tuple[str, ...] = (
    "/exports/",
    "/export-excel",
    "/export-zip",
    "/export-sorted-folder",
    "/gradebooks/",
    "/pages/",
)
_RATE_LIMIT_WINDOW_SECONDS = 60.0
_RATE_LIMIT_MAX_FAILURES = 15
_RATE_LIMIT_MESSAGE = "Quá nhiều lần thử mã không hợp lệ. Vui lòng thử lại sau 60 giây."
_RATE_LIMIT_LOCK = threading.Lock()
_AUTH_FAILURES: dict[str, deque[float]] = {}
_RATE_LIMIT_LOGGED_IPS: set[str] = set()


def clear_auth_rate_limits() -> None:
    """Xóa bộ nhớ sliding-window rate-limit (phục vụ pytest isolation & reset)."""
    with _RATE_LIMIT_LOCK:
        _AUTH_FAILURES.clear()
        _RATE_LIMIT_LOGGED_IPS.clear()


def _check_rate_limited(client_ip: str, now_mono: float | None = None) -> tuple[bool, bool]:
    now_ts = time.monotonic() if now_mono is None else now_mono
    cutoff = now_ts - _RATE_LIMIT_WINDOW_SECONDS
    with _RATE_LIMIT_LOCK:
        dq = _AUTH_FAILURES.get(client_ip)
        if not dq:
            _RATE_LIMIT_LOGGED_IPS.discard(client_ip)
            return False, False
        while dq and dq[0] <= cutoff:
            dq.popleft()
        if not dq:
            _AUTH_FAILURES.pop(client_ip, None)
            _RATE_LIMIT_LOGGED_IPS.discard(client_ip)
            return False, False
        if len(dq) < _RATE_LIMIT_MAX_FAILURES:
            _RATE_LIMIT_LOGGED_IPS.discard(client_ip)
            return False, False
        should_log = client_ip not in _RATE_LIMIT_LOGGED_IPS
        if should_log:
            _RATE_LIMIT_LOGGED_IPS.add(client_ip)
        return True, should_log


def _record_auth_failure(client_ip: str, now_mono: float | None = None) -> tuple[bool, bool]:
    now_ts = time.monotonic() if now_mono is None else now_mono
    cutoff = now_ts - _RATE_LIMIT_WINDOW_SECONDS
    with _RATE_LIMIT_LOCK:
        if len(_AUTH_FAILURES) > 4096 and client_ip not in _AUTH_FAILURES:
            stale_ips = [ip for ip, q in _AUTH_FAILURES.items() if not q or q[-1] <= cutoff]
            for ip in stale_ips:
                _AUTH_FAILURES.pop(ip, None)
                _RATE_LIMIT_LOGGED_IPS.discard(ip)
        dq = _AUTH_FAILURES.get(client_ip)
        if dq is None:
            dq = deque()
            _AUTH_FAILURES[client_ip] = dq
        while dq and dq[0] <= cutoff:
            dq.popleft()
        dq.append(now_ts)
        if len(dq) >= _RATE_LIMIT_MAX_FAILURES:
            should_log = client_ip not in _RATE_LIMIT_LOGGED_IPS
            if should_log:
                _RATE_LIMIT_LOGGED_IPS.add(client_ip)
            return True, should_log
        _RATE_LIMIT_LOGGED_IPS.discard(client_ip)
        return False, False


def _try_parse_ip(raw_ip: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    token = (raw_ip or "").strip()
    if not token:
        return None
    if token.startswith("[") and "]" in token:
        rest = token[token.index("]") + 1 :]
        if rest and not (rest.startswith(":") and rest[1:].isdigit() and 0 <= int(rest[1:]) <= 65535):
            return None
        token = token[1 : token.index("]")]
    try:
        addr = ipaddress.ip_address(token)
    except ValueError:
        if "." in token and ":" in token:
            host_part, port_part = token.rsplit(":", 1)
            if port_part.isdigit() and 0 <= int(port_part) <= 65535:
                try:
                    addr = ipaddress.ip_address(host_part)
                except ValueError:
                    return None
            else:
                return None
        else:
            return None
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return addr.ipv4_mapped
    return addr


def _normalize_ip_token(raw_ip: str) -> str:
    token = (raw_ip or "").strip()
    if not token:
        return "127.0.0.1"
    parsed = _try_parse_ip(token)
    if parsed is not None:
        return str(parsed)
    if token.startswith("[") and "]" in token:
        token = token[1 : token.index("]")]
    elif token.count(":") == 1:
        host_part, port_part = token.rsplit(":", 1)
        if port_part.isdigit():
            token = host_part
    return token


def _extract_client_ip_with_source(request: Request) -> tuple[str, bool]:
    """Trích xuất (client_ip, from_proxy_header); duyệt ngược XFF từ phải sang trái chọn IP hợp lệ đầu tiên."""
    xff_raw = ""
    xri_raw = ""
    if settings.TRUST_PROXY_HEADERS:
        xff_raw = (request.headers.get("x-forwarded-for") or "").strip()
        if xff_raw:
            parts = [p.strip() for p in xff_raw.split(",") if p.strip()]
            for candidate in reversed(parts):
                parsed = _try_parse_ip(candidate)
                if parsed is not None:
                    return str(parsed), True
        xri_raw = (request.headers.get("x-real-ip") or "").strip()
        if xri_raw:
            parsed_xri = _try_parse_ip(xri_raw)
            if parsed_xri is not None:
                return str(parsed_xri), True

    client_obj = getattr(request, "client", None)
    host = getattr(client_obj, "host", "") if client_obj else ""
    has_proxy_header = bool(settings.TRUST_PROXY_HEADERS and (xff_raw or xri_raw))
    return _normalize_ip_token(host or "127.0.0.1"), has_proxy_header


def extract_client_ip(request: Request) -> str:
    """Trích xuất IP thực của client, ưu tiên phần tử IP hợp lệ cuối cùng (rightmost hop) của X-Forwarded-For."""
    return _extract_client_ip_with_source(request)[0]


def validate_ip_or_cidr(raw: str) -> str:
    """Chuẩn hóa IP đơn hoặc dải CIDR (IPv4/IPv6). Sai cú pháp ném ValueError."""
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


def match_ip_or_cidr(client_ip: str, rule_ip_or_cidr: str) -> bool:
    """Đối chiếu địa chỉ IP của client với IP đơn hoặc dải CIDR."""
    cip = (client_ip or "").strip()
    rip = (rule_ip_or_cidr or "").strip()
    if not cip or not rip:
        return False
    if cip.lower() == rip.lower():
        return True
    try:
        addr = ipaddress.ip_address(_normalize_ip_token(cip))
        net = ipaddress.ip_network(rip, strict=False)
        if isinstance(net, ipaddress.IPv6Network) and net.network_address.ipv4_mapped is not None and net.prefixlen >= 96:
            net = ipaddress.IPv4Network((net.network_address.ipv4_mapped, net.prefixlen - 96), strict=False)
        if addr.version != net.version:
            return False
        return addr in net
    except ValueError:
        return False


def is_loopback_ip(ip_str: str, from_proxy_header: bool = False) -> bool:
    """Trả True cho kết nối trực tiếp từ 'testclient', 'localhost', hoặc địa chỉ loopback (127.0.0.1, ::1)."""
    if from_proxy_header:
        return False
    s = (ip_str or "").strip().lower()
    if not s:
        return False
    if s in ("testclient", "localhost"):
        return True
    try:
        addr = ipaddress.ip_address(_normalize_ip_token(s))
        return bool(addr.is_loopback)
    except ValueError:
        return False


def sanitize_device_id(raw_id: str | None) -> str:
    val = (raw_id or "").strip()
    if ".." in val:
        return ""
    if val and _DEVICE_ID_RE.fullmatch(val):
        return val
    return ""


def _is_raw_ip_literal(val: str) -> bool:
    s = (val or "").strip()
    if not s:
        return False
    try:
        ipaddress.ip_address(s)
        return True
    except ValueError:
        return False


def derive_device_id(
    request_or_device_id: Request | str | None = None,
    cookie_or_client_ip: str | None = None,
    client_ip: str = "",
    user_agent: str = "",
    fallback_anon: bool = True,
) -> str:
    """
    Lấy device_id từ X-Device-Id, fallback cookie em_did; nếu cả hai trống và fallback_anon=True
    thì sinh định danh tất định anon_<sha256(f"{client_ip}|{user_agent}")[:16]>.
    Hỗ trợ truyền trực tiếp Request hoặc các chuỗi thành phần.
    """
    if request_or_device_id is not None and hasattr(request_or_device_id, "headers"):
        req = request_or_device_id
        header_did = sanitize_device_id(req.headers.get("x-device-id"))
        raw_ck_did = req.cookies.get("em_did") if hasattr(req, "cookies") else ""
        cookie_did = sanitize_device_id(unquote(raw_ck_did or ""))
        eff_ip = (cookie_or_client_ip or client_ip or extract_client_ip(req)).strip()
        eff_ua = user_agent or (req.headers.get("user-agent") or "")
    else:
        first_str = str(request_or_device_id or "").strip()
        second_str = str(cookie_or_client_ip or "").strip()
        if first_str and _is_raw_ip_literal(first_str) and not client_ip:
            header_did = ""
            cookie_did = ""
            eff_ip = first_str
            eff_ua = second_str or user_agent
        else:
            header_did = sanitize_device_id(first_str)
            cookie_did = sanitize_device_id(second_str)
            eff_ip = client_ip.strip()
            eff_ua = user_agent

    chosen = header_did or cookie_did
    if chosen:
        return chosen
    if not fallback_anon:
        return ""
    digest = hashlib.sha256(f"{eff_ip}|{eff_ua}".encode("utf-8")).hexdigest()[:16]
    return f"anon_{digest}"


def is_valid_admin_token(token_or_request: str | Request | None) -> bool:
    """Kiểm tra X-Admin-Token (hoặc cookie em_adm khi thiếu header) khớp settings.ADMIN_API_TOKEN."""
    expected = (settings.ADMIN_API_TOKEN or "").strip()
    if not expected:
        return False
    if token_or_request is not None and hasattr(token_or_request, "headers"):
        provided = (token_or_request.headers.get("x-admin-token") or "").strip()
        if not provided and hasattr(token_or_request, "cookies"):
            provided = unquote(token_or_request.cookies.get("em_adm") or "").strip()
    else:
        provided = str(token_or_request or "").strip()
    if not provided:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


def detect_platform_from_ua(platform: str = "", user_agent: str = "") -> str:
    p = (platform or "").strip().lower()
    if p in ("ios", "android", "desktop"):
        return p
    ua = (user_agent or "").lower()
    if any(k in ua for k in ("iphone", "ipad", "ipod", "ios")):
        return "ios"
    if "android" in ua:
        return "android"
    if any(k in ua for k in ("windows", "macintosh", "mac os x", "linux", "x11")):
        return "desktop"
    return p if p in ("ios", "android", "desktop", "unknown") else "unknown"


def _is_expired(expires_at: str) -> bool:
    exp = (expires_at or "").strip()
    if not exp:
        return False
    now_utc = datetime.now(timezone.utc)
    try:
        parsed = datetime.fromisoformat(exp.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed < now_utc
    except ValueError:
        return exp < now_utc.isoformat()


def _clean_device_name(raw_name: str) -> str:
    if not raw_name:
        return ""
    try:
        decoded = unquote(raw_name)
    except Exception:
        decoded = raw_name
    return decoded.strip()[:80]


def _build_decision(
    *,
    allowed: bool,
    ip_allowed: bool,
    device_allowed: bool,
    client_ip: str,
    ip_check_mode: str,
    device_id: str,
    device_status: str,
    active_devices: int,
    max_devices: int,
    device_limit_enabled: bool,
    require_access_key: bool,
    access_key_valid: bool,
    error_code: str = "",
    message: str = "",
    http_status: int = 200,
) -> dict:
    return {
        "allowed": bool(allowed),
        "ip_allowed": bool(ip_allowed),
        "device_allowed": bool(device_allowed),
        "client_ip": str(client_ip),
        "ip_check_mode": str(ip_check_mode),
        "device_id": str(device_id),
        "device_status": str(device_status),
        "active_devices": int(active_devices),
        "max_devices": int(max_devices),
        "device_limit_enabled": bool(device_limit_enabled),
        "require_access_key": bool(require_access_key),
        "access_key_valid": bool(access_key_valid),
        "error_code": str(error_code),
        "message": str(message),
        "http_status": int(http_status),
    }


def evaluate_access(
    client_ip: str = "",
    device_id: str = "",
    access_key_code: str = "",
    device_name: str = "",
    platform: str = "",
    user_agent: str = "",
    is_admin_bypass: bool = False,
    register_if_allowed: bool = True,
    *,
    request: Request | None = None,
    cookie_device_id: str = "",
    cookie_access_key: str = "",
    admin_token: str | None = None,
    path: str = "",
    log_audit: bool = False,
    from_proxy_header: bool = False,
    strict_unknown_key: bool = False,
    db: EduMarkDatabase | None = None,
) -> dict:
    """
    Xét duyệt truy cập tất định theo SPEC-P01 §3 (Admin Bypass -> Rate-Limit -> Check IP -> Access Key & Device Limit).
    Trả về đầy đủ 15 trường chuẩn theo 01-CONTRACTS.md §4.1.
    """
    store = db or _default_db
    sec = store.get_security_settings()
    ip_check_mode = str(sec.get("ip_check_mode") or "blacklist")
    allow_loopback_bypass = bool(sec.get("allow_loopback_bypass", True))
    device_limit_enabled = bool(sec.get("device_limit_enabled", False))
    global_max_devices = int(sec.get("global_max_devices", 5))
    require_access_key = bool(sec.get("require_access_key", False))
    require_device_approval = bool(sec.get("require_device_approval", False))

    raw_admin_tok = ""
    if request is not None:
        if not path and hasattr(request, "url"):
            path = request.url.path
        if not client_ip:
            client_ip, from_proxy_header = _extract_client_ip_with_source(request)
        if not user_agent:
            user_agent = (request.headers.get("user-agent") or "").strip()
        if not device_name:
            device_name = request.headers.get("x-device-name") or ""
        if not cookie_device_id and hasattr(request, "cookies"):
            cookie_device_id = unquote(request.cookies.get("em_did") or "")
        if not device_id:
            device_id = request.headers.get("x-device-id") or ""
        if not cookie_access_key and hasattr(request, "cookies"):
            cookie_access_key = unquote(request.cookies.get("em_akey") or "")
        if not access_key_code:
            access_key_code = request.headers.get("x-access-key") or ""

        req_method = str(getattr(request, "method", "") or "").upper()
        if (
            req_method == "GET"
            and path
            and any(tok in path for tok in _SCOPED_DOWNLOAD_PATH_TOKENS)
            and hasattr(request, "query_params")
        ):
            if not sanitize_device_id(device_id) and not sanitize_device_id(cookie_device_id):
                q_did = (request.query_params.get("did") or "").strip()
                if q_did:
                    device_id = q_did
            if not (access_key_code or "").strip() and not (cookie_access_key or "").strip():
                q_akey = (
                    request.query_params.get("akey")
                    or request.query_params.get("key")
                    or ""
                ).strip()
                if q_akey:
                    access_key_code = q_akey

        if admin_token is not None:
            raw_admin_tok = str(admin_token or "").strip()
        else:
            hdr_adm = (request.headers.get("x-admin-token") or "").strip()
            if hdr_adm:
                raw_admin_tok = hdr_adm
            elif hasattr(request, "cookies"):
                raw_admin_tok = unquote(request.cookies.get("em_adm") or "").strip()

        if not is_admin_bypass:
            is_admin_bypass = is_valid_admin_token(admin_token if admin_token is not None else request)
    elif admin_token is not None:
        raw_admin_tok = str(admin_token or "").strip()
        if not is_admin_bypass:
            is_admin_bypass = is_valid_admin_token(admin_token)

    norm_ip = _normalize_ip_token(client_ip or "127.0.0.1")
    norm_key_code = (access_key_code or cookie_access_key or "").strip().upper()
    norm_name = _clean_device_name(device_name)
    norm_platform = detect_platform_from_ua(platform, user_agent)

    need_anon_fallback = bool(device_limit_enabled or require_access_key or norm_key_code)
    norm_device_id = derive_device_id(
        device_id,
        cookie_device_id,
        client_ip=norm_ip,
        user_agent=user_agent,
        fallback_anon=need_anon_fallback,
    )

    global_active = store.count_active_devices(None)

    def _finish(result: dict, audit_action: str) -> dict:
        if log_audit:
            store.log_access_audit(
                client_ip=norm_ip,
                path=path or "/",
                action=audit_action,
                reason=result["message"],
                device_id=result["device_id"],
                access_key_code=norm_key_code,
            )
        return result

    def _rate_limited_response(should_log_once: bool) -> dict:
        rl_decision = _build_decision(
            allowed=False,
            ip_allowed=True,
            device_allowed=False,
            client_ip=norm_ip,
            ip_check_mode=ip_check_mode,
            device_id=norm_device_id,
            device_status="unregistered",
            active_devices=global_active,
            max_devices=global_max_devices,
            device_limit_enabled=device_limit_enabled,
            require_access_key=require_access_key,
            access_key_valid=False,
            error_code="E010",
            message=_RATE_LIMIT_MESSAGE,
            http_status=429,
        )
        if should_log_once:
            store.log_access_audit(
                client_ip=norm_ip,
                path=path or "/",
                action="rate_limited",
                reason=_RATE_LIMIT_MESSAGE,
                device_id=norm_device_id,
                access_key_code=norm_key_code,
            )
        return rl_decision

    auth_failure_recorded = False

    def _note_auth_failure_and_check_limit() -> dict | None:
        nonlocal auth_failure_recorded
        if auth_failure_recorded:
            is_lim, should_log = _check_rate_limited(norm_ip)
        else:
            auth_failure_recorded = True
            is_lim, should_log = _record_auth_failure(norm_ip)
        if is_lim:
            return _rate_limited_response(should_log)
        return None

    # 1. Admin Bypass (Bất biến B2)
    if is_admin_bypass:
        return _finish(
            _build_decision(
                allowed=True,
                ip_allowed=True,
                device_allowed=True,
                client_ip=norm_ip,
                ip_check_mode=ip_check_mode,
                device_id=norm_device_id,
                device_status="bypass",
                active_devices=global_active,
                max_devices=global_max_devices,
                device_limit_enabled=device_limit_enabled,
                require_access_key=require_access_key,
                access_key_valid=True,
                error_code="",
                message="Miễn trừ kiểm tra cho Quản trị viên (Admin Bypass).",
                http_status=200,
            ),
            "allowed",
        )

    # 1b. Sliding-Window Rate Limit chống Brute-Force (15 lần sai / 60s theo client_ip)
    already_limited, should_log_rl = _check_rate_limited(norm_ip)
    if already_limited:
        return _rate_limited_response(should_log_rl)

    if raw_admin_tok and not is_admin_bypass:
        rl_hit = _note_auth_failure_and_check_limit()
        if rl_hit is not None:
            return rl_hit

    # 2. Bước A — Check IP (ip_check_mode)
    if ip_check_mode != "off":
        active_rules = [
            r
            for r in store.list_ip_rules()
            if r.get("is_active") and not _is_expired(str(r.get("expires_at") or ""))
        ]
        block_rules = [r for r in active_rules if r.get("rule_type") == "block"]
        allow_rules = [r for r in active_rules if r.get("rule_type") == "allow"]

        matched_block = next(
            (r for r in block_rules if match_ip_or_cidr(norm_ip, str(r.get("ip_or_cidr") or ""))),
            None,
        )

        if allow_loopback_bypass and is_loopback_ip(norm_ip, from_proxy_header=from_proxy_header):
            # Trừ khi có rule block khớp đích danh loopback / testclient
            if matched_block is not None:
                store.increment_ip_rule_hit(matched_block["rule_id"])
                return _finish(
                    _build_decision(
                        allowed=False,
                        ip_allowed=False,
                        device_allowed=True,
                        client_ip=norm_ip,
                        ip_check_mode=ip_check_mode,
                        device_id=norm_device_id,
                        device_status="unregistered",
                        active_devices=global_active,
                        max_devices=global_max_devices,
                        device_limit_enabled=device_limit_enabled,
                        require_access_key=require_access_key,
                        access_key_valid=not require_access_key,
                        error_code="E009",
                        message=f"Địa chỉ IP {norm_ip} đã bị chặn bởi quy tắc bảo mật.",
                        http_status=403,
                    ),
                    "ip_blocked",
                )
        else:
            if matched_block is not None:
                store.increment_ip_rule_hit(matched_block["rule_id"])
                return _finish(
                    _build_decision(
                        allowed=False,
                        ip_allowed=False,
                        device_allowed=True,
                        client_ip=norm_ip,
                        ip_check_mode=ip_check_mode,
                        device_id=norm_device_id,
                        device_status="unregistered",
                        active_devices=global_active,
                        max_devices=global_max_devices,
                        device_limit_enabled=device_limit_enabled,
                        require_access_key=require_access_key,
                        access_key_valid=not require_access_key,
                        error_code="E009",
                        message=f"Địa chỉ IP {norm_ip} đã bị chặn bởi danh sách đen (Blacklist).",
                        http_status=403,
                    ),
                    "ip_blocked",
                )

            if ip_check_mode == "whitelist":
                matched_allow = next(
                    (r for r in allow_rules if match_ip_or_cidr(norm_ip, str(r.get("ip_or_cidr") or ""))),
                    None,
                )
                if matched_allow is not None:
                    store.increment_ip_rule_hit(matched_allow["rule_id"])
                else:
                    return _finish(
                        _build_decision(
                            allowed=False,
                            ip_allowed=False,
                            device_allowed=True,
                            client_ip=norm_ip,
                            ip_check_mode=ip_check_mode,
                            device_id=norm_device_id,
                            device_status="unregistered",
                            active_devices=global_active,
                            max_devices=global_max_devices,
                            device_limit_enabled=device_limit_enabled,
                            require_access_key=require_access_key,
                            access_key_valid=not require_access_key,
                            error_code="E009",
                            message=f"Địa chỉ IP {norm_ip} không nằm trong danh sách cho phép (Whitelist).",
                            http_status=403,
                        ),
                        "ip_blocked",
                    )

    # 3. Bước B — Kiểm Tra Mã Truy Cập & Giới Hạn Thiết Bị
    key_row: dict | None = None
    key_valid = not require_access_key

    if require_access_key:
        if not norm_key_code:
            return _finish(
                _build_decision(
                    allowed=False,
                    ip_allowed=True,
                    device_allowed=False,
                    client_ip=norm_ip,
                    ip_check_mode=ip_check_mode,
                    device_id=norm_device_id,
                    device_status="unregistered",
                    active_devices=global_active,
                    max_devices=global_max_devices,
                    device_limit_enabled=device_limit_enabled,
                    require_access_key=require_access_key,
                    access_key_valid=False,
                    error_code="E010",
                    message="Hệ thống yêu cầu nhập Mã truy cập (Access Key) để sử dụng.",
                    http_status=403,
                ),
                "key_invalid",
            )

        key_row = store.get_access_key_by_code(norm_key_code)
        if not key_row or not key_row.get("is_active") or _is_expired(str(key_row.get("expires_at") or "")):
            rl_hit = _note_auth_failure_and_check_limit()
            if rl_hit is not None:
                return rl_hit
            return _finish(
                _build_decision(
                    allowed=False,
                    ip_allowed=True,
                    device_allowed=False,
                    client_ip=norm_ip,
                    ip_check_mode=ip_check_mode,
                    device_id=norm_device_id,
                    device_status="unregistered",
                    active_devices=global_active,
                    max_devices=global_max_devices,
                    device_limit_enabled=device_limit_enabled,
                    require_access_key=require_access_key,
                    access_key_valid=False,
                    error_code="E010",
                    message="Mã truy cập không tồn tại, đã bị khóa hoặc đã hết hạn.",
                    http_status=403,
                ),
                "key_invalid",
            )
        key_valid = True
    elif norm_key_code:
        key_row = store.get_access_key_by_code(norm_key_code)
        if key_row is not None:
            if not key_row.get("is_active") or _is_expired(str(key_row.get("expires_at") or "")):
                rl_hit = _note_auth_failure_and_check_limit()
                if rl_hit is not None:
                    return rl_hit
                return _finish(
                    _build_decision(
                        allowed=False,
                        ip_allowed=True,
                        device_allowed=False,
                        client_ip=norm_ip,
                        ip_check_mode=ip_check_mode,
                        device_id=norm_device_id,
                        device_status="unregistered",
                        active_devices=global_active,
                        max_devices=global_max_devices,
                        device_limit_enabled=device_limit_enabled,
                        require_access_key=require_access_key,
                        access_key_valid=False,
                        error_code="E010",
                        message="Mã truy cập không tồn tại, đã bị khóa hoặc đã hết hạn.",
                        http_status=403,
                    ),
                    "key_invalid",
                )
            key_valid = True
        else:
            rl_hit = _note_auth_failure_and_check_limit()
            if rl_hit is not None:
                return rl_hit
            if strict_unknown_key:
                return _finish(
                    _build_decision(
                        allowed=False,
                        ip_allowed=True,
                        device_allowed=False,
                        client_ip=norm_ip,
                        ip_check_mode=ip_check_mode,
                        device_id=norm_device_id,
                        device_status="unregistered",
                        active_devices=global_active,
                        max_devices=global_max_devices,
                        device_limit_enabled=device_limit_enabled,
                        require_access_key=require_access_key,
                        access_key_valid=False,
                        error_code="E010",
                        message="Mã truy cập không tồn tại, đã bị khóa hoặc đã hết hạn.",
                        http_status=403,
                    ),
                    "key_invalid",
                )
            key_valid = False

    if key_row is not None:
        allowed_cidr = str(key_row.get("allowed_cidr") or "").strip()
        if allowed_cidr and not match_ip_or_cidr(norm_ip, allowed_cidr):
            return _finish(
                _build_decision(
                    allowed=False,
                    ip_allowed=False,
                    device_allowed=False,
                    client_ip=norm_ip,
                    ip_check_mode=ip_check_mode,
                    device_id=norm_device_id,
                    device_status="unregistered",
                    active_devices=store.count_active_devices(key_row["key_id"]),
                    max_devices=int(key_row["max_devices"]),
                    device_limit_enabled=device_limit_enabled,
                    require_access_key=require_access_key,
                    access_key_valid=True,
                    error_code="E009",
                    message="Mã truy cập này chỉ được phép sử dụng tại dải IP đã đăng ký.",
                    http_status=403,
                ),
                "ip_blocked",
            )

    if not device_limit_enabled and not require_access_key and key_row is None:
        dev_status = "unregistered"
        if norm_device_id:
            existing_dev = store.get_device(norm_device_id)
            if existing_dev is not None:
                if existing_dev.get("status") == "blocked":
                    return _finish(
                        _build_decision(
                            allowed=False,
                            ip_allowed=True,
                            device_allowed=False,
                            client_ip=norm_ip,
                            ip_check_mode=ip_check_mode,
                            device_id=norm_device_id,
                            device_status="blocked",
                            active_devices=global_active,
                            max_devices=global_max_devices,
                            device_limit_enabled=device_limit_enabled,
                            require_access_key=require_access_key,
                            access_key_valid=key_valid,
                            error_code="E010",
                            message="Thiết bị này đã bị Quản trị viên khóa.",
                            http_status=403,
                        ),
                        "device_blocked",
                    )
                bound_key_id = str(existing_dev.get("access_key_id") or "").strip()
                if bound_key_id:
                    bound_key = store.get_access_key(bound_key_id)
                    if not bound_key or not bound_key.get("is_active") or _is_expired(str(bound_key.get("expires_at") or "")):
                        return _finish(
                            _build_decision(
                                allowed=False,
                                ip_allowed=True,
                                device_allowed=False,
                                client_ip=norm_ip,
                                ip_check_mode=ip_check_mode,
                                device_id=norm_device_id,
                                device_status=str(existing_dev.get("status") or "active"),
                                active_devices=global_active,
                                max_devices=global_max_devices,
                                device_limit_enabled=device_limit_enabled,
                                require_access_key=require_access_key,
                                access_key_valid=False,
                                error_code="E010",
                                message="Mã truy cập gắn với thiết bị này đã bị khóa hoặc hết hạn.",
                                http_status=403,
                            ),
                            "key_invalid",
                        )
                    bound_cidr = str(bound_key.get("allowed_cidr") or "").strip()
                    if bound_cidr and not match_ip_or_cidr(norm_ip, bound_cidr):
                        return _finish(
                            _build_decision(
                                allowed=False,
                                ip_allowed=False,
                                device_allowed=False,
                                client_ip=norm_ip,
                                ip_check_mode=ip_check_mode,
                                device_id=norm_device_id,
                                device_status=str(existing_dev.get("status") or "active"),
                                active_devices=global_active,
                                max_devices=global_max_devices,
                                device_limit_enabled=device_limit_enabled,
                                require_access_key=require_access_key,
                                access_key_valid=True,
                                error_code="E009",
                                message="Mã truy cập này chỉ được phép sử dụng tại dải IP đã đăng ký.",
                                http_status=403,
                            ),
                            "ip_blocked",
                        )
                if register_if_allowed:
                    store.touch_device(
                        norm_device_id,
                        norm_ip,
                        device_name=norm_name,
                        platform=norm_platform,
                        user_agent=user_agent,
                    )
                dev_status = str(existing_dev.get("status") or "active")

        return _finish(
            _build_decision(
                allowed=True,
                ip_allowed=True,
                device_allowed=True,
                client_ip=norm_ip,
                ip_check_mode=ip_check_mode,
                device_id=norm_device_id,
                device_status=dev_status,
                active_devices=global_active,
                max_devices=global_max_devices,
                device_limit_enabled=device_limit_enabled,
                require_access_key=require_access_key,
                access_key_valid=key_valid,
                error_code="",
                message="Truy cập hợp lệ.",
                http_status=200,
            ),
            "allowed",
        )

    # Xác định hạn mức & phạm vi đếm thiết bị (Global vs Access Key)
    if key_row is not None:
        effective_max = int(key_row["max_devices"])
        scope_key_id: str | None = str(key_row["key_id"])
    else:
        effective_max = global_max_devices
        scope_key_id = None

    if not norm_device_id:
        norm_device_id = derive_device_id("", "", client_ip=norm_ip, user_agent=user_agent, fallback_anon=True)

    existing_dev = store.get_device(norm_device_id)
    if existing_dev is not None:
        cur_status = str(existing_dev.get("status") or "active")
        if cur_status == "blocked":
            active_count = store.count_active_devices(scope_key_id)
            return _finish(
                _build_decision(
                    allowed=False,
                    ip_allowed=True,
                    device_allowed=False,
                    client_ip=norm_ip,
                    ip_check_mode=ip_check_mode,
                    device_id=norm_device_id,
                    device_status="blocked",
                    active_devices=active_count,
                    max_devices=effective_max,
                    device_limit_enabled=device_limit_enabled,
                    require_access_key=require_access_key,
                    access_key_valid=key_valid,
                    error_code="E010",
                    message="Thiết bị này đã bị Quản trị viên khóa.",
                    http_status=403,
                ),
                "device_blocked",
            )

        if cur_status == "pending":
            active_count = store.count_active_devices(scope_key_id)
            return _finish(
                _build_decision(
                    allowed=False,
                    ip_allowed=True,
                    device_allowed=False,
                    client_ip=norm_ip,
                    ip_check_mode=ip_check_mode,
                    device_id=norm_device_id,
                    device_status="pending",
                    active_devices=active_count,
                    max_devices=effective_max,
                    device_limit_enabled=device_limit_enabled,
                    require_access_key=require_access_key,
                    access_key_valid=key_valid,
                    error_code="E010",
                    message="Thiết bị đang chờ Quản trị viên phê duyệt.",
                    http_status=403,
                ),
                "device_blocked",
            )

        bound_key_id = str(existing_dev.get("access_key_id") or "").strip()
        if key_row is None and bound_key_id:
            bound_key = store.get_access_key(bound_key_id)
            if not bound_key or not bound_key.get("is_active") or _is_expired(str(bound_key.get("expires_at") or "")):
                active_count = store.count_active_devices(scope_key_id)
                return _finish(
                    _build_decision(
                        allowed=False,
                        ip_allowed=True,
                        device_allowed=False,
                        client_ip=norm_ip,
                        ip_check_mode=ip_check_mode,
                        device_id=norm_device_id,
                        device_status=cur_status,
                        active_devices=active_count,
                        max_devices=effective_max,
                        device_limit_enabled=device_limit_enabled,
                        require_access_key=require_access_key,
                        access_key_valid=False,
                        error_code="E010",
                        message="Mã truy cập gắn với thiết bị này đã bị khóa hoặc hết hạn.",
                        http_status=403,
                    ),
                    "key_invalid",
                )
            bound_cidr = str(bound_key.get("allowed_cidr") or "").strip()
            if bound_cidr and not match_ip_or_cidr(norm_ip, bound_cidr):
                active_count = store.count_active_devices(bound_key_id)
                return _finish(
                    _build_decision(
                        allowed=False,
                        ip_allowed=False,
                        device_allowed=False,
                        client_ip=norm_ip,
                        ip_check_mode=ip_check_mode,
                        device_id=norm_device_id,
                        device_status=cur_status,
                        active_devices=active_count,
                        max_devices=int(bound_key["max_devices"]),
                        device_limit_enabled=device_limit_enabled,
                        require_access_key=require_access_key,
                        access_key_valid=True,
                        error_code="E009",
                        message="Mã truy cập này chỉ được phép sử dụng tại dải IP đã đăng ký.",
                        http_status=403,
                    ),
                    "ip_blocked",
                )

        # Kiểm tra nếu đổi sang Access Key mới hợp lệ
        if scope_key_id is not None and str(existing_dev.get("access_key_id") or "") != scope_key_id:
            new_key_active = store.count_active_devices(scope_key_id)
            if new_key_active >= effective_max:
                return _finish(
                    _build_decision(
                        allowed=False,
                        ip_allowed=True,
                        device_allowed=False,
                        client_ip=norm_ip,
                        ip_check_mode=ip_check_mode,
                        device_id=norm_device_id,
                        device_status=cur_status,
                        active_devices=new_key_active,
                        max_devices=effective_max,
                        device_limit_enabled=device_limit_enabled,
                        require_access_key=require_access_key,
                        access_key_valid=key_valid,
                        error_code="E010",
                        message=f"Mã truy cập đã đạt giới hạn thiết bị tối đa ({new_key_active}/{effective_max}).",
                        http_status=403,
                    ),
                    "device_limit",
                )
            if register_if_allowed:
                store.save_device(
                    {
                        "device_id": norm_device_id,
                        "access_key_id": scope_key_id,
                        "device_name": norm_name or str(existing_dev.get("device_name") or "Thiết bị chưa đặt tên"),
                        "platform": norm_platform if norm_platform != "unknown" else str(existing_dev.get("platform") or "unknown"),
                        "user_agent": user_agent or str(existing_dev.get("user_agent") or ""),
                        "first_ip": str(existing_dev.get("first_ip") or "") or norm_ip,
                        "last_ip": norm_ip,
                        "status": "active",
                        "request_count": int(existing_dev.get("request_count") or 0) + 1,
                    }
                )
        else:
            if (device_limit_enabled or scope_key_id is not None) and cur_status == "active":
                active_in_scope = store.list_devices(status="active", access_key_id=scope_key_id)
                active_in_scope.sort(key=lambda d: (str(d.get("created_at") or ""), str(d.get("device_id") or "")))
                allowed_ids = {str(d.get("device_id") or "") for d in active_in_scope[:effective_max]}
                if norm_device_id not in allowed_ids:
                    active_count = len(active_in_scope)
                    return _finish(
                        _build_decision(
                            allowed=False,
                            ip_allowed=True,
                            device_allowed=False,
                            client_ip=norm_ip,
                            ip_check_mode=ip_check_mode,
                            device_id=norm_device_id,
                            device_status=cur_status,
                            active_devices=active_count,
                            max_devices=effective_max,
                            device_limit_enabled=device_limit_enabled,
                            require_access_key=require_access_key,
                            access_key_valid=key_valid,
                            error_code="E010",
                            message=f"Đã vượt quá giới hạn thiết bị hoạt động ({active_count}/{effective_max}).",
                            http_status=403,
                        ),
                        "device_limit",
                    )
            if register_if_allowed:
                store.touch_device(
                    norm_device_id,
                    norm_ip,
                    device_name=norm_name,
                    platform=norm_platform,
                    user_agent=user_agent,
                )

        active_count = store.count_active_devices(scope_key_id)
        return _finish(
            _build_decision(
                allowed=True,
                ip_allowed=True,
                device_allowed=True,
                client_ip=norm_ip,
                ip_check_mode=ip_check_mode,
                device_id=norm_device_id,
                device_status="active",
                active_devices=active_count,
                max_devices=effective_max,
                device_limit_enabled=device_limit_enabled,
                require_access_key=require_access_key,
                access_key_valid=key_valid,
                error_code="",
                message="Truy cập hợp lệ.",
                http_status=200,
            ),
            "allowed",
        )

    # Thiết bị chưa tồn tại trong DB
    active_count = store.count_active_devices(scope_key_id)
    if active_count >= effective_max:
        return _finish(
            _build_decision(
                allowed=False,
                ip_allowed=True,
                device_allowed=False,
                client_ip=norm_ip,
                ip_check_mode=ip_check_mode,
                device_id=norm_device_id,
                device_status="unregistered",
                active_devices=active_count,
                max_devices=effective_max,
                device_limit_enabled=device_limit_enabled,
                require_access_key=require_access_key,
                access_key_valid=key_valid,
                error_code="E010",
                message=f"Đã vượt quá giới hạn thiết bị hoạt động ({active_count}/{effective_max}).",
                http_status=403,
            ),
            "device_limit",
        )

    if register_if_allowed:
        default_label = (
            "Thiết bị ẩn danh"
            if norm_device_id.startswith("anon_") and not norm_name
            else (norm_name or "Thiết bị chưa đặt tên")
        )
        if require_device_approval:
            store.save_device(
                {
                    "device_id": norm_device_id,
                    "access_key_id": scope_key_id or "",
                    "device_name": default_label,
                    "platform": norm_platform,
                    "user_agent": user_agent,
                    "first_ip": norm_ip,
                    "last_ip": norm_ip,
                    "status": "pending",
                    "request_count": 1,
                }
            )
            return _finish(
                _build_decision(
                    allowed=False,
                    ip_allowed=True,
                    device_allowed=False,
                    client_ip=norm_ip,
                    ip_check_mode=ip_check_mode,
                    device_id=norm_device_id,
                    device_status="pending",
                    active_devices=active_count,
                    max_devices=effective_max,
                    device_limit_enabled=device_limit_enabled,
                    require_access_key=require_access_key,
                    access_key_valid=key_valid,
                    error_code="E010",
                    message="Thiết bị mới đã được ghi nhận và đang chờ Quản trị viên phê duyệt.",
                    http_status=403,
                ),
                "device_blocked",
            )

        store.save_device(
            {
                "device_id": norm_device_id,
                "access_key_id": scope_key_id or "",
                "device_name": default_label,
                "platform": norm_platform,
                "user_agent": user_agent,
                "first_ip": norm_ip,
                "last_ip": norm_ip,
                "status": "active",
                "request_count": 1,
            }
        )
        active_count = store.count_active_devices(scope_key_id)
        return _finish(
            _build_decision(
                allowed=True,
                ip_allowed=True,
                device_allowed=True,
                client_ip=norm_ip,
                ip_check_mode=ip_check_mode,
                device_id=norm_device_id,
                device_status="active",
                active_devices=active_count,
                max_devices=effective_max,
                device_limit_enabled=device_limit_enabled,
                require_access_key=require_access_key,
                access_key_valid=key_valid,
                error_code="",
                message="Đăng ký thiết bị và truy cập hợp lệ.",
                http_status=200,
            ),
            "allowed",
        )

    # Thăm dò không đăng ký (register_if_allowed == False)
    if require_device_approval:
        return _finish(
            _build_decision(
                allowed=False,
                ip_allowed=True,
                device_allowed=False,
                client_ip=norm_ip,
                ip_check_mode=ip_check_mode,
                device_id=norm_device_id,
                device_status="unregistered",
                active_devices=active_count,
                max_devices=effective_max,
                device_limit_enabled=device_limit_enabled,
                require_access_key=require_access_key,
                access_key_valid=key_valid,
                error_code="E010",
                message="Thiết bị mới cần Quản trị viên phê duyệt trước khi sử dụng.",
                http_status=403,
            ),
            "device_blocked",
        )

    return _finish(
        _build_decision(
            allowed=True,
            ip_allowed=True,
            device_allowed=True,
            client_ip=norm_ip,
            ip_check_mode=ip_check_mode,
            device_id=norm_device_id,
            device_status="unregistered",
            active_devices=active_count,
            max_devices=effective_max,
            device_limit_enabled=device_limit_enabled,
            require_access_key=require_access_key,
            access_key_valid=key_valid,
            error_code="",
            message="Thiết bị đủ điều kiện đăng ký sử dụng.",
            http_status=200,
        ),
        "allowed",
    )
