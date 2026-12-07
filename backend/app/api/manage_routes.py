from __future__ import annotations

import os
from urllib.parse import unquote, urlparse
import uuid
import zipfile
from fastapi import APIRouter, Body, File, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse, Response
from pydantic import BaseModel

from backend.app.api.routes import (
    SUBMISSION_DB,
    _discover_submission_page_files,
    _require_admin_guard,
    _resolve_public_origin,
    _validate_safe_id,
)
from backend.app.core.config import _DATA_DIR, settings
from backend.app.core.crypto import is_db_encryption_enabled
from backend.app.core.database import db
from backend.app.models.schemas import SubmissionGradingRecord, SubmissionStatus
from backend.app.services.access_control import (
    _is_expired,
    evaluate_access,
    extract_client_ip,
    match_ip_or_cidr,
)
from backend.app.services.agent1_ocr import vision_agent
from backend.app.services.app_distributor import (
    build_install_info,
    generate_ios_mobileconfig,
    resolve_apk_status,
)

manage_router = APIRouter()

_MAX_APK_SIZE_BYTES = 150 * 1024 * 1024  # 150 MB


# --- Request Schemas ---
class RegisterDeviceRequest(BaseModel):
    device_id: str = ""
    device_name: str = ""
    platform: str = ""
    access_key: str = ""


class SecuritySettingsUpdateRequest(BaseModel):
    ip_check_mode: str | None = None
    allow_loopback_bypass: bool | None = None
    device_limit_enabled: bool | None = None
    global_max_devices: int | None = None
    require_access_key: bool | None = None
    require_device_approval: bool | None = None
    public_apk_url: str | None = None
    auto_whitelist_caller: bool = True


class IpRuleCreateRequest(BaseModel):
    ip_or_cidr: str = ""
    rule_type: str = "block"
    label: str = ""
    is_active: bool = True
    expires_at: str = ""


class IpRuleUpdateRequest(BaseModel):
    ip_or_cidr: str | None = None
    rule_type: str | None = None
    label: str | None = None
    is_active: bool | None = None
    expires_at: str | None = None


class AccessKeyCreateRequest(BaseModel):
    code: str = ""
    owner_name: str = ""
    max_devices: int = 2
    allowed_cidr: str = ""
    is_active: bool = True
    expires_at: str = ""
    note: str = ""


class AccessKeyUpdateRequest(BaseModel):
    code: str | None = None
    owner_name: str | None = None
    max_devices: int | None = None
    allowed_cidr: str | None = None
    is_active: bool | None = None
    expires_at: str | None = None
    note: str | None = None


class DeviceCreateRequest(BaseModel):
    device_id: str = ""
    device_name: str = "Thiết bị chưa đặt tên"
    platform: str = "unknown"
    status: str = "active"
    access_key_id: str = ""


class DeviceUpdateRequest(BaseModel):
    device_name: str | None = None
    platform: str | None = None
    status: str | None = None
    access_key_id: str | None = None


class RevokeAllDevicesRequest(BaseModel):
    access_key_id: str = ""


class SubmissionPatchRequest(BaseModel):
    student_name: str | None = None
    exam_id: str | None = None
    final_score: float | None = None
    teacher_note: str | None = None
    status: str | None = None


class BulkDeleteSubmissionsRequest(BaseModel):
    submission_ids: list[str] = []
    delete_files: bool = False


class GradebookPatchRequest(BaseModel):
    name: str | None = None
    exam_id: str | None = None


# --- Internal Helpers ---
def _is_subpath(target_path: str, root_dir: str) -> bool:
    """Kiểm tra an toàn target_path nằm bên trong root_dir (chống symlink escape & lỗi khác ổ đĩa trên Windows)."""
    if not target_path or not root_dir:
        return False
    try:
        real_target = os.path.realpath(target_path)
        real_root = os.path.realpath(root_dir)
        return real_target != real_root and os.path.commonpath([real_root, real_target]) == real_root
    except (ValueError, OSError):
        return False


def _safe_delete_submission_files(record: SubmissionGradingRecord) -> int:
    """Xóa các file ảnh trang thuộc submission nằm trong settings.UPLOAD_DIR."""
    upload_root = os.path.abspath(settings.UPLOAD_DIR)
    removed = 0
    for _, _, full_path in _discover_submission_page_files(record):
        if _is_subpath(full_path, upload_root) and os.path.isfile(full_path):
            try:
                os.remove(full_path)
                removed += 1
            except OSError:
                pass
    return removed


# ==============================================================================
# 4.1. Public Access & Zero-Cost App Distribution Endpoints
# ==============================================================================
@manage_router.get("/access/check")
def check_access_status(
    request: Request,
    register: bool = Query(default=False),
) -> dict:
    """Kiểm tra trạng thái IP + Thiết bị hiện tại (trả 200 kèm 15 trường cũ + trường mở rộng v1.3, hoặc 429 khi rate-limit)."""
    decision = evaluate_access(
        request=request,
        register_if_allowed=register,
        log_audit=False,
        strict_unknown_key=False,
        db=db,
    )
    if int(decision.get("http_status") or 200) == 429:
        raise HTTPException(status_code=429, detail=decision)

    # Làm giàu thêm các trường additive cho Mobile UX (chỉ đọc, 0 ghi SQLite)
    raw_key = (
        (request.headers.get("x-access-key") or "").strip()
        or unquote(request.cookies.get("em_akey") or "").strip()
    ).upper()
    key_row = db.get_access_key_by_code(raw_key) if raw_key else None
    bound_key_present = False
    if key_row is None:
        dev_id = str(decision.get("device_id") or "").strip()
        if dev_id:
            dev_row = db.get_device(dev_id)
            bound_kid = str((dev_row or {}).get("access_key_id") or "").strip()
            if bound_kid:
                bound_key_present = True
                key_row = db.get_access_key(bound_kid)

    key_owner = ""
    if key_row and key_row.get("is_active") and not _is_expired(str(key_row.get("expires_at") or "")):
        key_owner = str(key_row.get("owner_name") or "")

    decision["access_key_present"] = bool(raw_key or bound_key_present)
    decision["access_key_owner"] = key_owner
    decision["server_ai_configured"] = bool(vision_agent.is_live)
    decision["stateless_mode_supported"] = True
    return decision


@manage_router.post("/access/register-device")
def register_client_device(
    request: Request,
    req: RegisterDeviceRequest = Body(default_factory=RegisterDeviceRequest),
) -> dict:
    """Đăng ký/kích hoạt thiết bị và gắn Mã truy cập (Access Key)."""
    decision = evaluate_access(
        device_id=req.device_id,
        access_key_code=req.access_key,
        device_name=req.device_name,
        platform=req.platform,
        register_if_allowed=True,
        request=request,
        log_audit=True,
        strict_unknown_key=bool((req.access_key or "").strip()),
        db=db,
    )
    if not decision["allowed"]:
        raise HTTPException(status_code=decision["http_status"], detail=decision)
    return decision


@manage_router.get("/app/install-info")
def get_app_install_info(request: Request) -> dict:
    """Metadata phục vụ cổng tải & cài App $0 (/install)."""
    origin = _resolve_public_origin(request)
    return build_install_info(origin, db=db)


@manage_router.get("/app/ios-profile.mobileconfig")
def download_ios_mobileconfig(
    request: Request,
    did: str = Query(default=""),
    akey: str = Query(default=""),
) -> Response:
    """Tải hồ sơ cấu hình Apple WebClip (.mobileconfig) cài App 1-chạm lên iPhone/iPad."""
    origin = _resolve_public_origin(request)
    eff_did = (did or "").strip() or unquote(request.cookies.get("em_did") or "")
    eff_akey = (akey or "").strip() or unquote(request.cookies.get("em_akey") or "")
    xml_bytes = generate_ios_mobileconfig(
        origin,
        device_id=eff_did,
        access_key=eff_akey,
    )
    return Response(
        content=xml_bytes,
        media_type="application/x-apple-aspen-config",
        headers={
            "Content-Disposition": 'inline; filename="EduMarkAI-iOS.mobileconfig"',
            "Cache-Control": "no-store, private",
        },
    )


@manage_router.get("/app/download/apk")
def download_android_apk(request: Request):
    """Phục vụ trực tiếp file EduMarkAI.apk trên đĩa hoặc chuyển hướng 302 tới link dự phòng."""
    origin = _resolve_public_origin(request)
    apk_status = resolve_apk_status(origin, db=db)
    if apk_status["local_apk_ready"] and apk_status["local_apk_path"]:
        return FileResponse(
            apk_status["local_apk_path"],
            media_type="application/vnd.android.package-archive",
            filename="EduMarkAI.apk",
        )
    ext_url = str(apk_status.get("external_apk_url") or "").strip()
    if ext_url and "\r" not in ext_url and "\n" not in ext_url:
        parsed = urlparse(ext_url)
        if parsed.scheme in ("http", "https") and bool(parsed.netloc):
            return RedirectResponse(url=ext_url, status_code=302)
    raise HTTPException(
        status_code=404,
        detail={
            "error_code": "E002",
            "message": "Chưa có file EduMarkAI.apk trên máy chủ và chưa cấu hình đường dẫn tải dự phòng.",
        },
    )


# ==============================================================================
# 4.2. Admin Security, IP Rules, Access Keys, Devices & Audit CRUD
# ==============================================================================
@manage_router.get("/admin/overview")
def get_admin_overview(
    request: Request,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    _require_admin_guard(x_admin_token)
    sec = db.get_security_settings()
    raw_logs = db.list_access_audit_logs(limit=200)
    blocked_logs = [lg for lg in raw_logs if lg.get("action") != "allowed"][:15]
    recent_logs = blocked_logs if blocked_logs else raw_logs[:10]
    return {
        "caller_ip": extract_client_ip(request),
        "counts": db.count_entities(),
        "settings": sec,
        "security_settings": sec,
        "recent_logs": recent_logs,
        "db_backend": db.backend,
        "secrets_encrypted_at_rest": is_db_encryption_enabled(),
    }


@manage_router.get("/admin/security/settings")
def get_admin_security_settings(
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    _require_admin_guard(x_admin_token)
    return db.get_security_settings()


@manage_router.put("/admin/security/settings")
def update_admin_security_settings(
    req: SecuritySettingsUpdateRequest,
    request: Request,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    _require_admin_guard(x_admin_token)
    updates = req.model_dump(exclude_none=True, exclude={"auto_whitelist_caller"})
    try:
        saved = db.save_security_settings(updates)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"error_code": "E001", "message": str(exc)},
        ) from exc

    auto_ip = ""
    if saved["ip_check_mode"] == "whitelist" and req.auto_whitelist_caller:
        active_allows = [
            r
            for r in db.list_ip_rules(rule_type="allow")
            if r.get("is_active") and not _is_expired(str(r.get("expires_at") or ""))
        ]
        caller_ip = extract_client_ip(request)
        already_covered = any(
            match_ip_or_cidr(caller_ip, str(r.get("ip_or_cidr") or ""))
            for r in active_allows
        )
        if not already_covered:
            try:
                created_rule = db.save_ip_rule(
                    {
                        "ip_or_cidr": caller_ip,
                        "rule_type": "allow",
                        "label": "IP Quản trị viên (Tự động)",
                        "is_active": True,
                    }
                )
                auto_ip = created_rule["ip_or_cidr"]
            except ValueError:
                pass

    msg = (
        f"Đã lưu cấu hình bảo mật và tự động thêm IP quản trị ({auto_ip}) vào Whitelist."
        if auto_ip
        else "Đã lưu cấu hình bảo mật hệ thống."
    )
    return {
        **saved,
        "status": "ok",
        "settings": saved,
        "security_settings": saved,
        "auto_whitelisted_ip": auto_ip,
        "message": msg,
    }


# --- IP Rules CRUD ---
@manage_router.get("/admin/ip-rules")
def admin_list_ip_rules(
    rule_type: str | None = Query(default=None),
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> list[dict]:
    _require_admin_guard(x_admin_token)
    rt = (rule_type or "").strip().lower() or None
    if rt and rt not in ("allow", "block"):
        raise HTTPException(
            status_code=400,
            detail={"error_code": "E001", "message": "rule_type chỉ chấp nhận 'allow' hoặc 'block'."},
        )
    return db.list_ip_rules(rule_type=rt)


@manage_router.post("/admin/ip-rules")
def admin_create_ip_rule(
    req: IpRuleCreateRequest,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    _require_admin_guard(x_admin_token)
    try:
        return db.save_ip_rule(
            {
                "ip_or_cidr": req.ip_or_cidr,
                "rule_type": req.rule_type,
                "label": req.label,
                "is_active": req.is_active,
                "expires_at": req.expires_at,
            }
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"error_code": "E001", "message": str(exc)},
        ) from exc


@manage_router.patch("/admin/ip-rules/{rule_id}")
def admin_update_ip_rule(
    rule_id: str,
    req: IpRuleUpdateRequest,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    _require_admin_guard(x_admin_token)
    safe_id = _validate_safe_id(rule_id, "Mã quy tắc IP")
    if not db.get_ip_rule(safe_id):
        raise HTTPException(
            status_code=404,
            detail={"error_code": "E002", "message": f"Không tìm thấy quy tắc IP '{safe_id}'."},
        )
    payload = {"rule_id": safe_id, **req.model_dump(exclude_none=True)}
    try:
        return db.save_ip_rule(payload)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"error_code": "E001", "message": str(exc)},
        ) from exc


@manage_router.delete("/admin/ip-rules/{rule_id}")
def admin_delete_ip_rule(
    rule_id: str,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    _require_admin_guard(x_admin_token)
    safe_id = _validate_safe_id(rule_id, "Mã quy tắc IP")
    if not db.delete_ip_rule(safe_id):
        raise HTTPException(
            status_code=404,
            detail={"error_code": "E002", "message": f"Không tìm thấy quy tắc IP '{safe_id}'."},
        )
    return {"status": "ok", "deleted": True, "rule_id": safe_id}


# --- Access Keys CRUD ---
@manage_router.get("/admin/access-keys")
def admin_list_access_keys(
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> list[dict]:
    _require_admin_guard(x_admin_token)
    return db.list_access_keys()


@manage_router.post("/admin/access-keys")
def admin_create_access_key(
    req: AccessKeyCreateRequest,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    _require_admin_guard(x_admin_token)
    try:
        return db.save_access_key(
            {
                "code": req.code,
                "owner_name": req.owner_name,
                "max_devices": req.max_devices,
                "allowed_cidr": req.allowed_cidr,
                "is_active": req.is_active,
                "expires_at": req.expires_at,
                "note": req.note,
            }
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"error_code": "E001", "message": str(exc)},
        ) from exc


@manage_router.patch("/admin/access-keys/{key_id}")
def admin_update_access_key(
    key_id: str,
    req: AccessKeyUpdateRequest,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    _require_admin_guard(x_admin_token)
    safe_id = _validate_safe_id(key_id, "Mã truy cập")
    if not db.get_access_key(safe_id):
        raise HTTPException(
            status_code=404,
            detail={"error_code": "E002", "message": f"Không tìm thấy Mã truy cập '{safe_id}'."},
        )
    payload = {"key_id": safe_id, **req.model_dump(exclude_none=True)}
    try:
        return db.save_access_key(payload)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"error_code": "E001", "message": str(exc)},
        ) from exc


@manage_router.delete("/admin/access-keys/{key_id}")
def admin_delete_access_key(
    key_id: str,
    revoke_devices: bool = Query(default=False),
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    _require_admin_guard(x_admin_token)
    safe_id = _validate_safe_id(key_id, "Mã truy cập")
    if not db.delete_access_key(safe_id, revoke_devices=revoke_devices):
        raise HTTPException(
            status_code=404,
            detail={"error_code": "E002", "message": f"Không tìm thấy Mã truy cập '{safe_id}'."},
        )
    return {"status": "ok", "deleted": True, "key_id": safe_id, "revoke_devices": revoke_devices}


# --- Registered Devices CRUD ---
@manage_router.get("/admin/devices")
def admin_list_devices(
    status: str | None = Query(default=None),
    access_key_id: str | None = Query(default=None),
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> list[dict]:
    _require_admin_guard(x_admin_token)
    st = (status or "").strip().lower() or None
    if st and st not in ("active", "blocked", "pending"):
        raise HTTPException(
            status_code=400,
            detail={"error_code": "E001", "message": "status chỉ chấp nhận 'active', 'blocked' hoặc 'pending'."},
        )
    ak_id = (access_key_id or "").strip() or None
    return db.list_devices(status=st, access_key_id=ak_id)


@manage_router.post("/admin/devices")
def admin_create_device(
    req: DeviceCreateRequest,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    _require_admin_guard(x_admin_token)
    safe_did = _validate_safe_id(req.device_id, "Mã thiết bị")
    try:
        return db.save_device(
            {
                "device_id": safe_did,
                "device_name": req.device_name,
                "platform": req.platform,
                "status": req.status,
                "access_key_id": req.access_key_id,
            }
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"error_code": "E001", "message": str(exc)},
        ) from exc


@manage_router.post("/admin/devices/revoke-all")
def admin_revoke_all_devices(
    req: RevokeAllDevicesRequest = Body(default_factory=RevokeAllDevicesRequest),
    access_key_id: str | None = Query(default=None),
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    _require_admin_guard(x_admin_token)
    eff_key_id = (req.access_key_id or access_key_id or "").strip() or None
    revoked_count = db.delete_all_devices(access_key_id=eff_key_id)
    return {
        "status": "ok",
        "revoked_count": revoked_count,
        "deleted_count": revoked_count,
    }


@manage_router.patch("/admin/devices/{device_id}")
def admin_update_device(
    device_id: str,
    req: DeviceUpdateRequest,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    _require_admin_guard(x_admin_token)
    safe_did = _validate_safe_id(device_id, "Mã thiết bị")
    if not db.get_device(safe_did):
        raise HTTPException(
            status_code=404,
            detail={"error_code": "E002", "message": f"Không tìm thấy thiết bị '{safe_did}'."},
        )
    payload = {"device_id": safe_did, **req.model_dump(exclude_none=True)}
    try:
        return db.save_device(payload)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"error_code": "E001", "message": str(exc)},
        ) from exc


@manage_router.delete("/admin/devices/{device_id}")
def admin_delete_device(
    device_id: str,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    _require_admin_guard(x_admin_token)
    safe_did = _validate_safe_id(device_id, "Mã thiết bị")
    if not db.delete_device(safe_did):
        raise HTTPException(
            status_code=404,
            detail={"error_code": "E002", "message": f"Không tìm thấy thiết bị '{safe_did}'."},
        )
    return {"status": "ok", "deleted": True, "device_id": safe_did}


# --- Audit Logs & APK Upload ---
@manage_router.get("/admin/audit-logs")
def admin_list_audit_logs(
    limit: int = Query(default=100, ge=1, le=1000),
    action: str | None = Query(default=None),
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> list[dict]:
    _require_admin_guard(x_admin_token)
    act = (action or "").strip() or None
    return db.list_access_audit_logs(limit=limit, action=act)


@manage_router.delete("/admin/audit-logs")
def admin_clear_audit_logs(
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    _require_admin_guard(x_admin_token)
    cleared = db.clear_access_audit_logs()
    return {"status": "ok", "deleted_count": cleared, "cleared_count": cleared}


@manage_router.post("/admin/app/upload-apk")
async def admin_upload_apk(
    request: Request,
    file: UploadFile = File(...),
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    """Upload file .apk trực tiếp và lưu nguyên tử vào backend/data/EduMarkAI.apk."""
    _require_admin_guard(x_admin_token)
    filename = (file.filename or "").strip()
    if not filename.lower().endswith(".apk"):
        raise HTTPException(
            status_code=400,
            detail={"error_code": "E001", "message": "Chỉ hỗ trợ tải lên file cài đặt định dạng .apk."},
        )

    os.makedirs(_DATA_DIR, exist_ok=True)
    target_path = os.path.join(_DATA_DIR, "EduMarkAI.apk")
    tmp_path = os.path.join(_DATA_DIR, f".EduMarkAI.apk.{uuid.uuid4().hex}.tmp")

    total_bytes = 0
    try:
        with open(tmp_path, "wb") as out_f:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > _MAX_APK_SIZE_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail={"error_code": "E003", "message": "Dung lượng file APK vượt quá giới hạn 150MB."},
                    )
                out_f.write(chunk)

        if total_bytes == 0:
            raise HTTPException(
                status_code=400,
                detail={"error_code": "E001", "message": "File APK tải lên bị rỗng (0 bytes)."},
            )

        if not zipfile.is_zipfile(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
            raise HTTPException(
                status_code=400,
                detail={"error_code": "E001", "message": "File tải lên không phải gói cài đặt APK (ZIP) hợp lệ."},
            )

        os.replace(tmp_path, target_path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass

    origin = _resolve_public_origin(request)
    apk_meta = resolve_apk_status(origin, db=db)
    return {
        "status": "ok",
        "filename": "EduMarkAI.apk",
        "size_bytes": total_bytes,
        **apk_meta,
        "message": f"Đã tải lên EduMarkAI.apk ({total_bytes / (1024 * 1024):.2f} MB) thành công.",
    }


# ==============================================================================
# 4.3. Extended Data CRUD (Submissions & Gradebooks)
# ==============================================================================
@manage_router.post("/submissions/bulk-delete")
def crud_bulk_delete_submissions(
    req: BulkDeleteSubmissionsRequest,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    _require_admin_guard(x_admin_token)
    clean_ids: list[str] = []
    for raw_sid in req.submission_ids or []:
        if str(raw_sid).strip():
            clean_ids.append(_validate_safe_id(str(raw_sid), "Mã bài nộp"))
    clean_ids = list(dict.fromkeys(clean_ids))
    if not clean_ids:
        return {"status": "ok", "deleted_count": 0}

    if req.delete_files:
        for sid in clean_ids:
            rec = db.get_submission(sid) or SUBMISSION_DB.get(sid)
            if rec is not None:
                _safe_delete_submission_files(rec)

    mem_only_ids = [sid for sid in clean_ids if sid in SUBMISSION_DB and db.get_submission(sid) is None]
    deleted_db_count = db.delete_submissions_bulk(clean_ids)
    for sid in clean_ids:
        SUBMISSION_DB.pop(sid, None)

    return {
        "status": "ok",
        "deleted_count": deleted_db_count + len(mem_only_ids),
    }


@manage_router.patch("/submissions/{submission_id}", response_model=SubmissionGradingRecord)
def crud_patch_submission(
    submission_id: str,
    req: SubmissionPatchRequest,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> SubmissionGradingRecord:
    _require_admin_guard(x_admin_token)
    safe_sid = _validate_safe_id(submission_id, "Mã bài nộp")
    record = db.get_submission(safe_sid) or SUBMISSION_DB.get(safe_sid)
    if not record:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "E002", "message": f"Không tìm thấy bài nộp '{safe_sid}'."},
        )

    if req.student_name is not None:
        new_name = req.student_name.strip()
        if not new_name:
            raise HTTPException(
                status_code=400,
                detail={"error_code": "E001", "message": "Tên học sinh không được để trống."},
            )
        record.student_name = new_name
        record.detected_student_name = new_name
        if record.folder_reassembly:
            record.folder_reassembly.cluster_label = new_name

    if req.exam_id is not None:
        new_exam_id = _validate_safe_id(req.exam_id, "Mã đề thi")
        record.exam_id = new_exam_id
        exam_obj = db.get_exam(new_exam_id)
        if exam_obj and (exam_obj.title or exam_obj.exam_title):
            record.exam_title = exam_obj.title or exam_obj.exam_title

    if req.final_score is not None:
        max_pts = float(record.total_points if record.total_points and record.total_points > 0 else 10.0)
        score_val = float(req.final_score)
        if score_val < 0.0 or score_val > max_pts:
            raise HTTPException(
                status_code=400,
                detail={
                    "error_code": "E001",
                    "message": f"Điểm số {score_val} phải nằm trong khoảng [0, {max_pts}].",
                },
            )
        record.final_score = round(score_val, 2)

    if req.teacher_note is not None:
        record.teacher_note = req.teacher_note

    if req.status is not None:
        raw_status = req.status.strip().upper()
        try:
            next_status = SubmissionStatus(raw_status)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail={"error_code": "E001", "message": f"Trạng thái bài nộp '{req.status}' không hợp lệ."},
            ) from exc
        record.status = next_status
        if next_status == SubmissionStatus.APPROVED:
            record.needs_teacher_review = False
        elif next_status == SubmissionStatus.FLAGGED_REVIEW:
            record.needs_teacher_review = True

    db.save_submission(record)
    SUBMISSION_DB[safe_sid] = record
    return record


@manage_router.delete("/submissions/{submission_id}")
def crud_delete_submission(
    submission_id: str,
    delete_files: bool = Query(default=False),
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    _require_admin_guard(x_admin_token)
    safe_sid = _validate_safe_id(submission_id, "Mã bài nộp")
    record = db.get_submission(safe_sid) or SUBMISSION_DB.get(safe_sid)

    removed_files = 0
    if delete_files and record is not None:
        removed_files = _safe_delete_submission_files(record)

    deleted_db = db.delete_submission(safe_sid)
    popped_mem = SUBMISSION_DB.pop(safe_sid, None)
    if not deleted_db and popped_mem is None:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "E002", "message": f"Không tìm thấy bài nộp '{safe_sid}'."},
        )
    return {
        "status": "ok",
        "deleted": True,
        "submission_id": safe_sid,
        "deleted_files": removed_files,
    }


@manage_router.patch("/gradebooks/{gradebook_id}")
def crud_patch_gradebook(
    gradebook_id: str,
    req: GradebookPatchRequest,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    _require_admin_guard(x_admin_token)
    safe_gid = _validate_safe_id(gradebook_id, "Mã sổ điểm")
    meta = db.get_gradebook(safe_gid)
    if not meta:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "E002", "message": f"Không tìm thấy sổ điểm '{safe_gid}'."},
        )

    if req.name is not None:
        new_name = req.name.strip()
        if not new_name:
            raise HTTPException(
                status_code=400,
                detail={"error_code": "E001", "message": "Tên sổ điểm không được để trống."},
            )
        meta["name"] = new_name

    if req.exam_id is not None:
        new_exam = req.exam_id.strip() or "AUTO"
        meta["exam_id"] = _validate_safe_id(new_exam, "Mã đề thi")

    return db.save_gradebook(meta)


@manage_router.delete("/gradebooks/{gradebook_id}")
def crud_delete_gradebook(
    gradebook_id: str,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    _require_admin_guard(x_admin_token)
    safe_gid = _validate_safe_id(gradebook_id, "Mã sổ điểm")
    meta = db.get_gradebook(safe_gid)
    if not meta:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "E002", "message": f"Không tìm thấy sổ điểm '{safe_gid}'."},
        )

    file_path = str(meta.get("file_path") or "").strip()
    removed_file = False
    if file_path and file_path.lower().endswith(".xlsx") and os.path.isfile(file_path):
        allowed_roots = [
            os.path.abspath(_DATA_DIR),
            os.path.abspath(settings.DATA_DIR),
            os.path.dirname(os.path.abspath(settings.UPLOAD_DIR)),
        ]
        if not db.is_postgres and db.db_path != ":memory:":
            allowed_roots.append(os.path.dirname(os.path.abspath(db.db_path)))
        if any(_is_subpath(file_path, root) for root in allowed_roots):
            try:
                os.remove(file_path)
                removed_file = True
            except OSError:
                pass

    db.delete_gradebook(safe_gid)
    return {
        "status": "ok",
        "deleted": True,
        "gradebook_id": safe_gid,
        "deleted_file": removed_file,
    }
