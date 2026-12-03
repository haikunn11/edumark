from __future__ import annotations

import os
import plistlib
import re
import uuid
from PIL import Image, ImageDraw, ImageFont

from backend.app.core.config import _BACKEND_DIR, _DATA_DIR, _PROJECT_ROOT, settings
from backend.app.core.database import EduMarkDatabase, db as _default_db
from backend.app.services.access_control import sanitize_device_id

_ACCESS_KEY_PARAM_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

ICON_SIZES: tuple[int, ...] = (180, 192, 512)
DEFAULT_STATIC_DIR: str = os.path.join(_BACKEND_DIR, "app", "static")

_BG_BLUE = (51, 130, 191, 255)       # #3382BF
_BG_HIGHLIGHT = (79, 156, 214, 255)  # Viền sáng tinh tế
_FG_WHITE = (255, 255, 255, 255)     # Chữ E trắng đậm
_SPARK_AMBER = (246, 175, 47, 255)   # #F6AF2F tia sáng cam đặc trưng


def _render_edumark_icon(size: int) -> Image.Image:
    """Vẽ icon EduMark AI sắc nét bằng supersampling 2x (nền #3382BF bo góc, chữ E trắng đậm, tia sáng #F6AF2F)."""
    scale = 2
    w = size * scale
    h = size * scale
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    _ = ImageFont  # Đảm bảo tương thích PIL.ImageFont không phụ thuộc font hệ thống

    radius = int(round(w * 0.225))
    draw.rounded_rectangle([0, 0, w - 1, h - 1], radius=radius, fill=_BG_BLUE)
    inset = max(2, int(round(w * 0.02)))
    draw.rounded_rectangle(
        [inset, inset, w - 1 - inset, h - 1 - inset],
        radius=max(4, radius - inset),
        outline=_BG_HIGHLIGHT,
        width=max(2, int(round(w * 0.012))),
    )

    # Vẽ chữ E trắng đậm cân đối hình học
    left = int(round(w * 0.24))
    top = int(round(h * 0.22))
    bottom = int(round(h * 0.78))
    right_full = int(round(w * 0.68))
    right_mid = int(round(w * 0.60))
    stroke = int(round(w * 0.115))
    bar_radius = max(3, int(round(stroke * 0.28)))

    # Trục dọc chữ E
    draw.rounded_rectangle([left, top, left + stroke, bottom], radius=bar_radius, fill=_FG_WHITE)
    # Thanh ngang trên
    draw.rounded_rectangle([left, top, right_full, top + stroke], radius=bar_radius, fill=_FG_WHITE)
    # Thanh ngang giữa
    mid_y = int(round((top + bottom - stroke) / 2))
    draw.rounded_rectangle([left, mid_y, right_mid, mid_y + stroke], radius=bar_radius, fill=_FG_WHITE)
    # Thanh ngang dưới
    draw.rounded_rectangle([left, bottom - stroke, right_full, bottom], radius=bar_radius, fill=_FG_WHITE)

    # Tia sáng 4 cánh + tia phụ #F6AF2F góc trên phải
    cx = int(round(w * 0.76))
    cy = int(round(h * 0.27))
    outer = int(round(w * 0.135))
    inner = int(round(outer * 0.30))
    spark_pts = [
        (cx, cy - outer),
        (cx + inner, cy - inner),
        (cx + outer, cy),
        (cx + inner, cy + inner),
        (cx, cy + outer),
        (cx - inner, cy + inner),
        (cx - outer, cy),
        (cx - inner, cy - inner),
    ]
    draw.polygon(spark_pts, fill=_SPARK_AMBER)

    # Điểm nhấn tia nhỏ phía dưới tia chính
    scx = int(round(w * 0.83))
    scy = int(round(h * 0.44))
    s_outer = int(round(w * 0.05))
    s_inner = max(2, int(round(s_outer * 0.34)))
    sub_spark = [
        (scx, scy - s_outer),
        (scx + s_inner, scy - s_inner),
        (scx + s_outer, scy),
        (scx + s_inner, scy + s_inner),
        (scx, scy + s_outer),
        (scx - s_inner, scy + s_inner),
        (scx - s_outer, scy),
        (scx - s_inner, scy - s_inner),
    ]
    draw.polygon(sub_spark, fill=_SPARK_AMBER)

    return img.resize((size, size), resample=Image.Resampling.LANCZOS)


def ensure_pwa_icons(static_dir: str | None = None) -> dict[int, str]:
    """Đảm bảo tồn tại bộ 3 file icon PNG (180, 192, 512) trong <static_dir>/icons/."""
    eff_static = static_dir or DEFAULT_STATIC_DIR
    icons_dir = os.path.join(eff_static, "icons")
    os.makedirs(icons_dir, exist_ok=True)

    paths: dict[int, str] = {}
    for sz in ICON_SIZES:
        out_path = os.path.join(icons_dir, f"icon-{sz}.png")
        if not (os.path.isfile(out_path) and os.path.getsize(out_path) > 64):
            icon_img = _render_edumark_icon(sz)
            icon_img.save(out_path, format="PNG", optimize=True)
        paths[sz] = out_path
    return paths


def _sanitize_access_key_param(raw_key: str | None) -> str:
    val = (raw_key or "").strip().upper()
    if val and _ACCESS_KEY_PARAM_RE.fullmatch(val):
        return val
    return ""


def generate_ios_mobileconfig(
    base_origin: str,
    app_title: str = "EduMark AI",
    static_dir: str | None = None,
    device_id: str = "",
    access_key: str = "",
) -> bytes:
    """Sinh cấu hình Apple Configuration Profile (.mobileconfig XML plist) cài WebClip toàn màn hình trên iOS."""
    origin = (base_origin or "http://localhost:8000").strip().rstrip("/")
    title = (app_title or "EduMark AI").strip() or "EduMark AI"
    base_app_url = f"{origin}/app?from=ios_profile"

    clean_did = sanitize_device_id(device_id)
    clean_akey = _sanitize_access_key_param(access_key)
    target_url = base_app_url
    if clean_did:
        target_url = f"{target_url}&did={clean_did}"
    if clean_akey:
        target_url = f"{target_url}&akey={clean_akey}"

    icon_paths = ensure_pwa_icons(static_dir)
    with open(icon_paths[180], "rb") as f:
        icon_bytes = f.read()

    profile_uuid = str(uuid.uuid5(uuid.NAMESPACE_URL, origin))
    webclip_uuid = str(uuid.uuid5(uuid.NAMESPACE_URL, base_app_url))

    webclip_item = {
        "PayloadType": "com.apple.webClip.managed",
        "PayloadVersion": 1,
        "PayloadIdentifier": "vn.edumark.ai.webclip.item",
        "PayloadUUID": webclip_uuid,
        "PayloadDisplayName": title,
        "URL": target_url,
        "Label": title,
        "Icon": icon_bytes,
        "FullScreen": True,
        "IsRemovable": True,
        "Precomposed": True,
    }

    profile = {
        "PayloadType": "Configuration",
        "PayloadVersion": 1,
        "PayloadIdentifier": "vn.edumark.ai.webclip.profile",
        "PayloadUUID": profile_uuid,
        "PayloadDisplayName": "EduMark AI — Ứng dụng Chấm Bài",
        "PayloadDescription": (
            "Cài đặt biểu tượng ứng dụng EduMark AI toàn màn hình lên iPhone/iPad "
            "(Miễn phí, an toàn, có thể gỡ bất kỳ lúc nào)."
        ),
        "PayloadOrganization": "EduMark AI",
        "PayloadRemovalDisallowed": False,
        "PayloadContent": [webclip_item],
    }

    return plistlib.dumps(profile, fmt=plistlib.FMT_XML)


def resolve_apk_status(
    base_origin: str,
    data_dir: str | None = None,
    project_root: str | None = None,
    db: EduMarkDatabase | None = None,
) -> dict:
    """Kiểm tra file EduMarkAI.apk trên đĩa (backend/data -> dist) và trả metadata tải APK."""
    origin = (base_origin or "").strip().rstrip("/")
    eff_data_dir = data_dir or _DATA_DIR
    eff_project_root = project_root or _PROJECT_ROOT

    candidates = (
        os.path.join(eff_data_dir, "EduMarkAI.apk"),
        os.path.join(eff_project_root, "dist", "EduMarkAI.apk"),
    )

    local_apk_ready = False
    local_apk_path = ""
    local_apk_size_bytes = 0
    for cand in candidates:
        if os.path.isfile(cand):
            sz = os.path.getsize(cand)
            if sz > 0:
                local_apk_ready = True
                local_apk_path = cand
                local_apk_size_bytes = int(sz)
                break

    custom_apk_url = ""
    try:
        store = db or _default_db
        sec = store.get_security_settings()
        custom_apk_url = str(sec.get("public_apk_url") or "").strip()
    except Exception:
        custom_apk_url = ""

    external_apk_url = custom_apk_url or str(settings.PUBLIC_APK_DOWNLOAD_URL or "").strip()
    apk_download_url = f"{origin}/api/v1/app/download/apk" if origin else "/api/v1/app/download/apk"

    return {
        "local_apk_ready": local_apk_ready,
        "local_apk_path": local_apk_path,
        "local_apk_size_bytes": local_apk_size_bytes,
        "external_apk_url": external_apk_url,
        "apk_download_url": apk_download_url,
    }


def build_install_info(base_origin: str, db: EduMarkDatabase | None = None) -> dict:
    """Tổng hợp metadata cho GET /api/v1/app/install-info."""
    origin = (base_origin or "").strip().rstrip("/")
    apk_meta = resolve_apk_status(origin, db=db)
    return {
        "version": settings.VERSION,
        "app_name": "EduMark AI",
        "app_url": f"{origin}/app" if origin else "/app",
        "install_url": f"{origin}/install" if origin else "/install",
        "ios_profile_url": f"{origin}/api/v1/app/ios-profile.mobileconfig" if origin else "/api/v1/app/ios-profile.mobileconfig",
        "apk_download_url": apk_meta["apk_download_url"],
        "local_apk_ready": apk_meta["local_apk_ready"],
        "local_apk_size_bytes": apk_meta["local_apk_size_bytes"],
        "external_apk_url": apk_meta["external_apk_url"],
    }
