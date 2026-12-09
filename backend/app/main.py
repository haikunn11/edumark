from __future__ import annotations

from contextlib import asynccontextmanager
import os
import traceback
from urllib.parse import unquote
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse
from backend.app.core.config import settings
from backend.app.core.database import db
from backend.app.api.manage_routes import manage_router
from backend.app.api.routes import router as api_router
from backend.app.services.access_control import (
    _RATE_LIMIT_MESSAGE,
    _check_rate_limited,
    _record_auth_failure,
    evaluate_access,
    extract_client_ip,
    is_valid_admin_token,
)
from backend.app.services.app_distributor import ICON_SIZES, ensure_pwa_icons
from backend.app.services.provider_auth import _redact_secret, sync_active_provider_to_runtime


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    try:
        yield
    finally:
        db.close()


app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    description="Backbone API phục vụ Hệ thống Chấm bài Tự luận Viết tay Thông minh EduMark AI",
    lifespan=_lifespan,
)

static_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
os.makedirs(static_dir, exist_ok=True)

try:
    ensure_pwa_icons(static_dir)
except Exception as _icon_exc:
    print(f"[EduMark PWA Icon Warning] {_icon_exc}")

try:
    sync_active_provider_to_runtime()
except Exception as _sync_exc:
    print(f"[EduMark Auth Sync Warning] {_sync_exc}")


_EXACT_EXEMPT_API_SUBPATHS = frozenset(
    {
        "/health",
        "/access/check",
        "/access/register-device",
        "/auth/providers/openrouter/callback",
        "/auth/providers/gemini/callback",
    }
)


def _should_check_access_guard(path: str, method: str) -> bool:
    if method.upper() == "OPTIONS":
        return False
    api_prefix = settings.API_V1_STR.rstrip("/")
    if not (path == api_prefix or path.startswith(f"{api_prefix}/")):
        return False
    sub_path = path[len(api_prefix) :]
    norm_sub = sub_path.rstrip("/") or "/"
    if norm_sub in _EXACT_EXEMPT_API_SUBPATHS:
        return False
    if sub_path == "/app" or sub_path.startswith("/app/"):
        return False
    if sub_path == "/admin" or sub_path.startswith("/admin/"):
        return False
    return True


def _is_admin_api_path(path: str, method: str) -> bool:
    if method.upper() == "OPTIONS":
        return False
    api_prefix = settings.API_V1_STR.rstrip("/")
    if not (path == api_prefix or path.startswith(f"{api_prefix}/")):
        return False
    sub_path = path[len(api_prefix) :]
    return sub_path == "/admin" or sub_path.startswith("/admin/")


@app.exception_handler(Exception)
async def global_json_exception_handler(request: Request, exc: Exception):
    traceback.print_exc()
    raw_user_key = request.headers.get("x-user-ai-key") or ""
    msg = (
        _redact_secret(f"Lỗi xử lý nội bộ ({type(exc).__name__}): {exc}", raw_user_key)
        if settings.ENVIRONMENT == "local"
        else "Lỗi xử lý nội bộ. Vui lòng thử lại sau."
    )
    return JSONResponse(
        status_code=500,
        content={
            "detail": {
                "error_code": "E500",
                "message": msg,
            }
        },
    )


@app.middleware("http")
async def access_guard_middleware(request: Request, call_next):
    path = request.url.path
    if _is_admin_api_path(path, request.method):
        admin_required = bool((settings.ADMIN_API_TOKEN or "").strip() or settings.ENVIRONMENT != "local")
        if admin_required and not is_valid_admin_token(request):
            client_ip = extract_client_ip(request)
            is_limited, should_log = _check_rate_limited(client_ip)
            if is_limited:
                if should_log:
                    db.log_access_audit(
                        client_ip=client_ip,
                        path=path,
                        action="rate_limited",
                        reason=_RATE_LIMIT_MESSAGE,
                        device_id="",
                        access_key_code="",
                    )
                return JSONResponse(
                    status_code=429,
                    content={
                        "detail": {
                            "error_code": "E010",
                            "message": _RATE_LIMIT_MESSAGE,
                            "http_status": 429,
                        }
                    },
                )
            response = await call_next(request)
            if response.status_code == 403:
                became_limited, should_log_now = _record_auth_failure(client_ip)
                if became_limited and should_log_now:
                    db.log_access_audit(
                        client_ip=client_ip,
                        path=path,
                        action="rate_limited",
                        reason=_RATE_LIMIT_MESSAGE,
                        device_id="",
                        access_key_code="",
                    )
            return response
        return await call_next(request)
    if _should_check_access_guard(path, request.method):
        decision = evaluate_access(
            request=request,
            register_if_allowed=True,
            log_audit=False,
            strict_unknown_key=False,
            db=db,
        )
        if not decision["allowed"]:
            status_code = int(decision.get("http_status") or 403)
            if status_code != 429:
                if decision.get("error_code") == "E009":
                    audit_action = "ip_blocked"
                elif decision.get("device_status") in ("blocked", "pending"):
                    audit_action = "device_blocked"
                elif not decision.get("access_key_valid", True):
                    audit_action = "key_invalid"
                else:
                    audit_action = "device_limit"

                raw_key = (
                    request.headers.get("x-access-key")
                    or (unquote(request.cookies.get("em_akey") or "") if hasattr(request, "cookies") else "")
                    or (
                        (request.query_params.get("akey") or request.query_params.get("key") or "")
                        if request.method.upper() == "GET"
                        else ""
                    )
                    or ""
                ).strip().upper()
                db.log_access_audit(
                    client_ip=decision["client_ip"],
                    path=path,
                    action=audit_action,
                    reason=decision["message"],
                    device_id=decision["device_id"],
                    access_key_code=raw_key,
                )
            return JSONResponse(
                status_code=status_code,
                content={"detail": decision},
            )
    return await call_next(request)


origins = [o.strip() for o in settings.CORS_ORIGINS.split(",") if o.strip()] or ["*"]
if "*" not in origins:
    for _cap_origin in ("https://localhost", "capacitor://localhost"):
        if _cap_origin not in origins:
            origins.append(_cap_origin)
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=(origins != ["*"]),
    allow_methods=["*"],
    allow_headers=["*"],
)

# Đăng ký Router API v1 (manage_router trước api_router)
app.include_router(manage_router, prefix=settings.API_V1_STR)
app.include_router(api_router, prefix=settings.API_V1_STR)


# Fallback sinh icon PNG tự động nếu thư mục icons bị xóa lúc runtime
@app.get("/static/icons/icon-{size}.png")
def serve_pwa_icon_fallback(size: int) -> FileResponse:
    if size not in ICON_SIZES:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "E002", "message": f"Kích thước icon {size}px không được hỗ trợ."},
        )
    paths = ensure_pwa_icons(static_dir)
    return FileResponse(paths[size], media_type="image/png")


# Cấu hình Static Files cho Giao diện Web & Mobile PWA
app.mount("/static", StaticFiles(directory=static_dir), name="static")


@app.get("/sw.js")
def serve_root_service_worker() -> FileResponse:
    sw_file = os.path.join(static_dir, "sw.js")
    if not os.path.isfile(sw_file):
        raise HTTPException(
            status_code=404,
            detail={"error_code": "E002", "message": "Không tìm thấy Service Worker (sw.js)."},
        )
    return FileResponse(
        sw_file,
        media_type="application/javascript",
        headers={
            "Service-Worker-Allowed": "/",
            "Cache-Control": "no-cache",
        },
    )


@app.get("/health")
def root_health():
    db_ok = db.ping()
    return JSONResponse(
        status_code=200 if db_ok else 503,
        content={
            "status": "ok" if db_ok else "degraded",
            "service": "EduMark AI",
            "version": settings.VERSION,
            "db_ok": db_ok,
        },
    )


@app.get("/")
def serve_index() -> FileResponse:
    index_file = os.path.join(static_dir, "index.html")
    if os.path.exists(index_file):
        return FileResponse(index_file)
    return FileResponse(__file__)


@app.get("/install")
def serve_install_page() -> FileResponse:
    install_file = os.path.join(static_dir, "install.html")
    if os.path.exists(install_file):
        return FileResponse(install_file)
    return serve_index()


@app.get("/app")
@app.get("/mobile")
def serve_mobile_app() -> FileResponse:
    mobile_file = os.path.join(static_dir, "mobile.html")
    if os.path.exists(mobile_file):
        return FileResponse(
            mobile_file,
            headers={"Cache-Control": "no-cache, must-revalidate"},
        )
    return serve_index()


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("backend.app.main:app", host="127.0.0.1", port=8000, reload=True)
