from __future__ import annotations

import secrets
from typing import Any
from urllib.parse import urlparse

from fastapi import Depends, Request

from backend.app.core.config import settings
from backend.app.core.security import AuthHTTPException, IPAddress, resolve_client_ip, sha256_hex
from backend.app.services import auth_service


def get_client_ip(request: Request) -> IPAddress | None:
    return resolve_client_ip(request, settings.trusted_proxy_networks)


def _is_local_bypass_allowed() -> bool:
    return settings.ENVIRONMENT == "local" and settings.AUTH_DISABLED_LOCAL


def _validate_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    if not origin:
        return
    parsed = urlparse(origin)
    origin_host = parsed.netloc.lower()
    req_host = (request.headers.get("host") or request.url.netloc or "").lower()
    allowed_origins = {
        o.strip().lower()
        for o in settings.CORS_ORIGINS.split(",")
        if o.strip() and o.strip() != "*"
    }
    if origin.lower() in allowed_origins:
        return
    if origin_host and req_host and origin_host == req_host:
        return
    raise AuthHTTPException(403, "CSRF_INVALID", "Origin không hợp lệ.")


def verify_csrf_and_origin(request: Request, session: dict[str, Any]) -> None:
    if session.get("local_bypass"):
        return
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        _validate_origin(request)
        csrf_header = request.headers.get("x-csrf-token", "")
        if not csrf_header or not secrets.compare_digest(sha256_hex(csrf_header), session["csrf_hash"]):
            raise AuthHTTPException(403, "CSRF_INVALID", "Thiếu hoặc sai CSRF token.")


def require_session_allow_pwd_change(request: Request) -> dict[str, Any]:
    cookie_secret = request.cookies.get(settings.SESSION_COOKIE_NAME)
    client_ip = get_client_ip(request)
    return auth_service.validate_session_cookie(cookie_secret, client_ip)


def require_session_mutation_allow_pwd_change(
    request: Request,
    session: dict[str, Any] = Depends(require_session_allow_pwd_change),
) -> dict[str, Any]:
    verify_csrf_and_origin(request, session)
    return session


def require_teacher_or_admin(request: Request) -> dict[str, Any]:
    if _is_local_bypass_allowed():
        return {
            "user_id": "local_dev",
            "email": "local@edumark.local",
            "display_name": "Local Dev",
            "role": "teacher",
            "must_change_password": False,
            "local_bypass": True,
        }
    session = require_session_allow_pwd_change(request)
    if session.get("must_change_password"):
        raise AuthHTTPException(
            403,
            "ROLE_FORBIDDEN",
            "Bạn phải đổi mật khẩu tạm thời trước khi sử dụng hệ thống.",
        )
    return session


def require_teacher_or_admin_for_request(
    request: Request,
    session: dict[str, Any] = Depends(require_teacher_or_admin),
) -> dict[str, Any]:
    """Dùng cho router-level dependency: tự kiểm tra CSRF/Origin với mọi mutation."""
    verify_csrf_and_origin(request, session)
    return session


def require_admin(request: Request) -> dict[str, Any]:
    session = require_session_allow_pwd_change(request)
    if session.get("must_change_password"):
        raise AuthHTTPException(
            403,
            "ROLE_FORBIDDEN",
            "Bạn phải đổi mật khẩu tạm thời trước khi thực hiện thao tác quản trị.",
        )
    if session.get("role") != "admin":
        raise AuthHTTPException(403, "ROLE_FORBIDDEN", "Chỉ quản trị viên mới có quyền thực hiện thao tác này.")
    return session


def require_admin_for_request(
    request: Request,
    session: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    verify_csrf_and_origin(request, session)
    return session
