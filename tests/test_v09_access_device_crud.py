"""v0.9.0 — Kiểm soát IP, Giới hạn Thiết bị 2 tầng, CRUD Manage & Cổng Cài App $0 (TESTING-ACCEPTANCE.md V9-01..V9-10)."""
from __future__ import annotations

import io
import os
import plistlib
import re
import shutil
import subprocess
import zipfile

from fastapi.testclient import TestClient
from PIL import Image
import pytest

from backend.app.api import routes
from backend.app.core import config as core_config
from backend.app.core.config import settings
from backend.app.core.database import db
from backend.app.main import app
from backend.app.models.schemas import SubmissionGradingRecord, SubmissionStatus
from backend.app.services import app_distributor

client = TestClient(app)

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


@pytest.fixture(autouse=True)
def isolate_access_control_state():
    """Khôi phục security_settings và dọn sạch ip_rules/access_keys/devices/audit_logs trước & sau mỗi test."""
    db.reset_access_control_for_test()
    client.cookies.clear()
    try:
        yield
    finally:
        client.cookies.clear()
        db.reset_access_control_for_test()


def _err_detail(res) -> dict:
    """Trích xuất khối detail chuẩn hóa từ phản hồi lỗi 4xx."""
    body = res.json()
    if isinstance(body, dict) and isinstance(body.get("detail"), dict):
        return body["detail"]
    return body if isinstance(body, dict) else {}


def _unwrap_list(payload, keys: tuple[str, ...]) -> list[dict]:
    """Đọc danh sách linh hoạt dù endpoint trả list trực tiếp hay bọc trong dict key."""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for k in keys:
            val = payload.get(k)
            if isinstance(val, list):
                return val
    raise AssertionError(f"Không tìm thấy danh sách hợp lệ trong payload: {payload!r}")


def _unwrap_item(payload, keys: tuple[str, ...]) -> dict:
    """Đọc đối tượng đơn linh hoạt dù endpoint trả dict trực tiếp hay bọc trong key con."""
    if isinstance(payload, dict):
        for k in keys:
            val = payload.get(k)
            if isinstance(val, dict):
                return val
        return payload
    raise AssertionError(f"Không tìm thấy object dict hợp lệ trong payload: {payload!r}")


def _make_mini_apk_bytes() -> bytes:
    """Tạo gói APK (ZIP chuẩn có AndroidManifest.xml) gọn nhẹ trong bộ nhớ để test upload/download."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("AndroidManifest.xml", "<manifest package='vn.edumark.ai' versionCode='900'/>")
        zf.writestr("assets/www/index.html", "<!doctype html><title>EduMark AI APK Test</title>")
    return buf.getvalue()


def _build_submission_record(submission_id: str, student_name: str, score: float = 7.5) -> SubmissionGradingRecord:
    return SubmissionGradingRecord(
        submission_id=submission_id,
        exam_id="TOAN9_01",
        exam_title="Kiểm tra 15p: Giải phương trình chứa ẩn ở mẫu",
        student_name=student_name,
        status=SubmissionStatus.GRADED_DRAFT,
        ai_total_score=score,
        total_points=10.0,
        final_score=score,
        teacher_note="Bản nháp kiểm thử CRUD",
    )


# ==============================================================================
# V9-01: Check IP — Blacklist (IP đơn & dải CIDR) + hit_count + nhánh cho phép
# ==============================================================================
def test_v9_01_ip_blacklist_single_and_cidr():
    r_single = client.post(
        "/api/v1/admin/ip-rules",
        json={"ip_or_cidr": "203.113.10.5", "rule_type": "block", "label": "Chặn IP lẻ"},
    )
    assert r_single.status_code in (200, 201), r_single.text
    rule_single = _unwrap_item(r_single.json(), ("rule", "ip_rule", "item"))
    assert rule_single["ip_or_cidr"] == "203.113.10.5"

    r_cidr = client.post(
        "/api/v1/admin/ip-rules",
        json={"ip_or_cidr": "10.20.0.0/16", "rule_type": "block", "label": "Chặn dải CIDR"},
    )
    assert r_cidr.status_code in (200, 201), r_cidr.text
    rule_cidr = _unwrap_item(r_cidr.json(), ("rule", "ip_rule", "item"))
    assert rule_cidr["ip_or_cidr"] == "10.20.0.0/16"

    # Nhánh chặn: IP lẻ 203.113.10.5 -> 403 E009
    blocked_single = client.get("/api/v1/exams", headers={"X-Forwarded-For": "203.113.10.5"})
    assert blocked_single.status_code == 403
    assert _err_detail(blocked_single).get("error_code") == "E009"

    # Nhánh chặn: IP thuộc CIDR 10.20.99.1 -> 403 E009
    blocked_cidr = client.get("/api/v1/exams", headers={"X-Forwarded-For": "10.20.99.1"})
    assert blocked_cidr.status_code == 403
    assert _err_detail(blocked_cidr).get("error_code") == "E009"

    # Kiểm chứng hit_count tăng trên cả 2 rule
    rules_res = client.get("/api/v1/admin/ip-rules")
    assert rules_res.status_code == 200
    rules_by_id = {r["rule_id"]: r for r in _unwrap_list(rules_res.json(), ("ip_rules", "rules", "items"))}
    assert rules_by_id[rule_single["rule_id"]]["hit_count"] >= 1
    assert rules_by_id[rule_cidr["rule_id"]]["hit_count"] >= 1

    # Nhánh cho phép: IP sạch 8.8.8.8 -> 200 OK
    allowed = client.get("/api/v1/exams", headers={"X-Forwarded-For": "8.8.8.8"})
    assert allowed.status_code == 200


# ==============================================================================
# V9-02: Check IP — Whitelist tự whitelist caller_ip + CIDR allow + Anti-Lockout
# ==============================================================================
def test_v9_02_ip_whitelist_auto_caller_and_admin_bypass(monkeypatch):
    admin_ip = "203.0.113.50"

    # Bật whitelist khi chưa có rule allow nào -> tự động whitelist caller_ip
    put_res = client.put(
        "/api/v1/admin/security/settings",
        json={"ip_check_mode": "whitelist"},
        headers={"X-Forwarded-For": admin_ip},
    )
    assert put_res.status_code == 200, put_res.text
    sec = _unwrap_item(put_res.json(), ("security_settings", "settings"))
    assert sec["ip_check_mode"] == "whitelist"

    allow_rules = _unwrap_list(
        client.get("/api/v1/admin/ip-rules?rule_type=allow").json(),
        ("ip_rules", "rules", "items"),
    )
    assert any(r["ip_or_cidr"] == admin_ip and r["rule_type"] == "allow" and r["is_active"] for r in allow_rules)

    # Caller IP của Admin vào bình thường 200 OK
    assert client.get("/api/v1/exams", headers={"X-Forwarded-For": admin_ip}).status_code == 200

    # Thêm dải CIDR allow -> IP nằm trong CIDR được phép 200 OK
    add_cidr = client.post(
        "/api/v1/admin/ip-rules",
        json={"ip_or_cidr": "192.0.2.0/24", "rule_type": "allow", "label": "Trường THCS"},
    )
    assert add_cidr.status_code in (200, 201)
    assert client.get("/api/v1/exams", headers={"X-Forwarded-For": "192.0.2.88"}).status_code == 200

    # IP lạ ngoài whitelist bị chặn 403 E009
    stranger = client.get("/api/v1/exams", headers={"X-Forwarded-For": "198.51.100.7"})
    assert stranger.status_code == 403
    assert _err_detail(stranger).get("error_code") == "E009"

    # Anti-Lockout (Bất biến B2): IP lạ gửi kèm X-Admin-Token hợp lệ vượt chặn 200 OK
    monkeypatch.setattr(settings, "ADMIN_API_TOKEN", "adm_secret")

    still_blocked = client.get(
        "/api/v1/exams",
        headers={"X-Forwarded-For": "198.51.100.7", "X-Admin-Token": "wrong_secret"},
    )
    assert still_blocked.status_code == 403
    assert _err_detail(still_blocked).get("error_code") == "E009"

    bypass_ok = client.get(
        "/api/v1/exams",
        headers={"X-Forwarded-For": "198.51.100.7", "X-Admin-Token": "adm_secret"},
    )
    assert bypass_ok.status_code == 200


# ==============================================================================
# V9-03: Chống giả mạo X-Forwarded-For (lấy rightmost hop cuối chuỗi)
# ==============================================================================
def test_v9_03_xff_spoofing_uses_rightmost_hop():
    res = client.post(
        "/api/v1/admin/ip-rules",
        json={"ip_or_cidr": "203.113.10.5", "rule_type": "block", "label": "Attacker Real IP"},
    )
    assert res.status_code in (200, 201)

    # Kẻ tấn công chèn giả 1.1.1.1 ở đầu nhưng proxy nối IP thật 203.113.10.5 ở cuối -> phải bị chặn 403 E009
    spoofed = client.get(
        "/api/v1/exams",
        headers={"X-Forwarded-For": "1.1.1.1, 203.113.10.5"},
    )
    assert spoofed.status_code == 403
    detail = _err_detail(spoofed)
    assert detail.get("error_code") == "E009"
    if "client_ip" in detail:
        assert detail["client_ip"] == "203.113.10.5"

    # Ngược lại nếu hop cuối cùng là IP hợp lệ 8.8.4.4 thì không bị chặn nhầm bởi hop đầu
    legit_proxy = client.get(
        "/api/v1/exams",
        headers={"X-Forwarded-For": "203.113.10.5, 8.8.4.4"},
    )
    assert legit_proxy.status_code == 200


# ==============================================================================
# V9-04: Limit Device toàn cục + chống lách bỏ trống X-Device-Id + thu hồi slot
# ==============================================================================
def test_v9_04_global_device_limit_and_headerless_fallback():
    put_res = client.put(
        "/api/v1/admin/security/settings",
        json={"device_limit_enabled": True, "global_max_devices": 2},
    )
    assert put_res.status_code == 200

    # 2 thiết bị đầu tiên chiếm đủ 2 slot -> 200 OK
    r1 = client.get(
        "/api/v1/exams",
        headers={"X-Device-Id": "dev_alpha01", "X-Forwarded-For": "203.0.113.11"},
    )
    r2 = client.get(
        "/api/v1/exams",
        headers={"X-Device-Id": "dev_beta02", "X-Forwarded-For": "203.0.113.12"},
    )
    assert r1.status_code == 200
    assert r2.status_code == 200

    # Thiết bị thứ 3 vượt ngưỡng -> 403 E010
    r3 = client.get(
        "/api/v1/exams",
        headers={"X-Device-Id": "dev_gamma03", "X-Forwarded-For": "203.0.113.13"},
    )
    assert r3.status_code == 403
    assert _err_detail(r3).get("error_code") == "E010"

    # Cố tình không gửi X-Device-Id lẫn cookie từ IP/UA mới -> tự suy diễn anon_<hash> và chặn 403 E010
    client.cookies.clear()
    r_anon = client.get(
        "/api/v1/exams",
        headers={"X-Forwarded-For": "203.0.113.99", "User-Agent": "HeaderlessBypassClient/1.0"},
    )
    assert r_anon.status_code == 403
    anon_detail = _err_detail(r_anon)
    assert anon_detail.get("error_code") == "E010"
    if "device_id" in anon_detail:
        assert str(anon_detail["device_id"]).startswith("anon_")

    # Admin thu hồi dev_alpha01 -> giải phóng slot -> dev_gamma03 vào được 200 OK
    del_res = client.delete("/api/v1/admin/devices/dev_alpha01")
    assert del_res.status_code == 200

    r3_retry = client.get(
        "/api/v1/exams",
        headers={"X-Device-Id": "dev_gamma03", "X-Forwarded-For": "203.0.113.13"},
    )
    assert r3_retry.status_code == 200


# ==============================================================================
# V9-05: Limit Device theo Access Key (GV-LAN=2, GV-MINH=1) + khóa thiết bị
# ==============================================================================
def test_v9_05_access_key_device_limit_and_blocked_device():
    put_res = client.put(
        "/api/v1/admin/security/settings",
        json={"device_limit_enabled": True, "require_access_key": True},
    )
    assert put_res.status_code == 200

    k_lan = client.post(
        "/api/v1/admin/access-keys",
        json={"code": "GV-LAN", "owner_name": "Cô Lan Toán", "max_devices": 2},
    )
    k_minh = client.post(
        "/api/v1/admin/access-keys",
        json={"code": "GV-MINH", "owner_name": "Thầy Minh Toán", "max_devices": 1},
    )
    assert k_lan.status_code in (200, 201)
    assert k_minh.status_code in (200, 201)

    # Thiếu mã truy cập -> 403 E010
    no_key = client.get("/api/v1/exams", headers={"X-Device-Id": "dev_nokey01"})
    assert no_key.status_code == 403
    assert _err_detail(no_key).get("error_code") == "E010"

    # 2 thiết bị của GV-LAN -> 200 OK
    assert client.get(
        "/api/v1/exams",
        headers={"X-Device-Id": "dev_lan_01", "X-Access-Key": "GV-LAN"},
    ).status_code == 200
    assert client.get(
        "/api/v1/exams",
        headers={"X-Device-Id": "dev_lan_02", "X-Access-Key": "GV-LAN"},
    ).status_code == 200

    # Thiết bị thứ 3 dùng GV-LAN -> 403 E010
    lan_3 = client.get(
        "/api/v1/exams",
        headers={"X-Device-Id": "dev_lan_03", "X-Access-Key": "GV-LAN"},
    )
    assert lan_3.status_code == 403
    assert _err_detail(lan_3).get("error_code") == "E010"

    # Trong khi đó thiết bị thứ 1 của GV-MINH vẫn vào độc lập -> 200 OK
    minh_1 = client.get(
        "/api/v1/exams",
        headers={"X-Device-Id": "dev_minh_01", "X-Access-Key": "GV-MINH"},
    )
    assert minh_1.status_code == 200

    # Admin khóa trực tiếp dev_lan_01 -> status="blocked" -> bị chặn 403 E010
    patch_blk = client.patch(
        "/api/v1/admin/devices/dev_lan_01",
        json={"status": "blocked"},
    )
    assert patch_blk.status_code == 200

    blocked_call = client.get(
        "/api/v1/exams",
        headers={"X-Device-Id": "dev_lan_01", "X-Access-Key": "GV-LAN"},
    )
    assert blocked_call.status_code == 403
    assert _err_detail(blocked_call).get("error_code") == "E010"


# ==============================================================================
# V9-06: Bảo vệ Admin Guard (403 E007) trên toàn bộ CRUD nhạy cảm
# ==============================================================================
def test_v9_06_admin_guard_protects_crud_endpoints(monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_API_TOKEN", "top_secret")

    # Gọi không có token (hoặc sai token) -> 403 E007
    protected_calls = [
        lambda hdrs: client.get("/api/v1/admin/overview", headers=hdrs),
        lambda hdrs: client.get("/api/v1/admin/ip-rules", headers=hdrs),
        lambda hdrs: client.delete("/api/v1/submissions/nonexistent", headers=hdrs),
        lambda hdrs: client.delete("/api/v1/gradebooks/nonexistent", headers=hdrs),
        lambda hdrs: client.post(
            "/api/v1/submissions/bulk-delete",
            json={"submission_ids": ["nonexistent"]},
            headers=hdrs,
        ),
    ]
    for call_fn in protected_calls:
        res_missing = call_fn({})
        assert res_missing.status_code == 403
        assert _err_detail(res_missing).get("error_code") == "E007"

        res_wrong = call_fn({"X-Admin-Token": "wrong_token"})
        assert res_wrong.status_code == 403
        assert _err_detail(res_wrong).get("error_code") == "E007"

    # Gọi kèm đúng X-Admin-Token -> vượt qua Admin Guard
    valid_hdrs = {"X-Admin-Token": "top_secret"}
    assert client.get("/api/v1/admin/overview", headers=valid_hdrs).status_code == 200
    assert client.get("/api/v1/admin/ip-rules", headers=valid_hdrs).status_code == 200

    del_sub = client.delete("/api/v1/submissions/nonexistent", headers=valid_hdrs)
    assert del_sub.status_code == 404
    assert _err_detail(del_sub).get("error_code") == "E002"

    del_gb = client.delete("/api/v1/gradebooks/nonexistent", headers=valid_hdrs)
    assert del_gb.status_code == 404
    assert _err_detail(del_gb).get("error_code") == "E002"


# ==============================================================================
# V9-07: Vòng đời CRUD trọn vẹn (IP Rules, Keys, Devices, Submissions, Gradebooks)
# ==============================================================================
def test_v9_07_full_crud_lifecycle_ip_keys_devices_submissions_gradebooks():
    sub_ids = ["sub_v9_crud_01", "sub_v9_crud_02", "sub_v9_crud_03"]
    gb_id = ""
    gb_file_path = ""
    try:
        # 1) CRUD ip-rules: Create -> List -> Patch -> Delete
        c_ip = client.post(
            "/api/v1/admin/ip-rules",
            json={"ip_or_cidr": "198.51.100.0/24", "rule_type": "block", "label": "Dải thử nghiệm"},
        )
        assert c_ip.status_code in (200, 201)
        ip_obj = _unwrap_item(c_ip.json(), ("rule", "ip_rule", "item"))
        rule_id = ip_obj["rule_id"]

        ip_list = _unwrap_list(client.get("/api/v1/admin/ip-rules").json(), ("ip_rules", "rules", "items"))
        assert any(r["rule_id"] == rule_id for r in ip_list)

        p_ip = client.patch(
            f"/api/v1/admin/ip-rules/{rule_id}",
            json={"label": "Dải đã cập nhật", "is_active": False},
        )
        assert p_ip.status_code == 200
        ip_patched = _unwrap_item(p_ip.json(), ("rule", "ip_rule", "item"))
        assert ip_patched["label"] == "Dải đã cập nhật"
        assert ip_patched["is_active"] is False

        d_ip = client.delete(f"/api/v1/admin/ip-rules/{rule_id}")
        assert d_ip.status_code == 200
        ip_after = _unwrap_list(client.get("/api/v1/admin/ip-rules").json(), ("ip_rules", "rules", "items"))
        assert all(r["rule_id"] != rule_id for r in ip_after)

        # 2) CRUD access-keys: Create (auto code EM-...) -> List -> Patch -> Delete
        c_ak = client.post(
            "/api/v1/admin/access-keys",
            json={"owner_name": "Thầy Hùng Tổ Toán", "max_devices": 2, "note": "Khối 9"},
        )
        assert c_ak.status_code in (200, 201)
        ak_obj = _unwrap_item(c_ak.json(), ("access_key", "key", "item"))
        key_id = ak_obj["key_id"]
        assert ak_obj["code"].startswith("EM-")

        ak_list = _unwrap_list(client.get("/api/v1/admin/access-keys").json(), ("access_keys", "keys", "items"))
        assert any(k["key_id"] == key_id for k in ak_list)

        p_ak = client.patch(
            f"/api/v1/admin/access-keys/{key_id}",
            json={"owner_name": "Thầy Hùng Tổ Trưởng", "max_devices": 4, "is_active": False},
        )
        assert p_ak.status_code == 200
        ak_patched = _unwrap_item(p_ak.json(), ("access_key", "key", "item"))
        assert ak_patched["owner_name"] == "Thầy Hùng Tổ Trưởng"
        assert ak_patched["max_devices"] == 4
        assert ak_patched["is_active"] is False

        d_ak = client.delete(f"/api/v1/admin/access-keys/{key_id}")
        assert d_ak.status_code == 200
        ak_after = _unwrap_list(client.get("/api/v1/admin/access-keys").json(), ("access_keys", "keys", "items"))
        assert all(k["key_id"] != key_id for k in ak_after)

        # 3) CRUD devices: Create (pre-approve) -> List -> Patch -> Delete
        c_dev = client.post(
            "/api/v1/admin/devices",
            json={
                "device_id": "dev_crud_ipad01",
                "device_name": "iPad Cô Mai",
                "platform": "ios",
                "status": "active",
            },
        )
        assert c_dev.status_code in (200, 201)

        dev_list = _unwrap_list(client.get("/api/v1/admin/devices").json(), ("devices", "items"))
        assert any(d["device_id"] == "dev_crud_ipad01" for d in dev_list)

        p_dev = client.patch(
            "/api/v1/admin/devices/dev_crud_ipad01",
            json={"device_name": "iPad Pro Cô Mai", "status": "blocked"},
        )
        assert p_dev.status_code == 200
        dev_patched = _unwrap_item(p_dev.json(), ("device", "item"))
        assert dev_patched["device_name"] == "iPad Pro Cô Mai"
        assert dev_patched["status"] == "blocked"

        d_dev = client.delete("/api/v1/admin/devices/dev_crud_ipad01")
        assert d_dev.status_code == 200
        dev_after = _unwrap_list(client.get("/api/v1/admin/devices").json(), ("devices", "items"))
        assert all(d["device_id"] != "dev_crud_ipad01" for d in dev_after)

        # 4) CRUD submissions: Tạo bản ghi qua db.save_submission -> List -> PATCH -> DELETE -> bulk-delete
        for idx, sid in enumerate(sub_ids, start=1):
            rec = _build_submission_record(sid, f"Học sinh CRUD {idx}", score=6.0 + idx * 0.5)
            db.save_submission(rec)
            routes.SUBMISSION_DB[sid] = rec

        sub_list_res = client.get("/api/v1/submissions?limit=50")
        assert sub_list_res.status_code == 200
        sub_list = _unwrap_list(sub_list_res.json(), ("submissions", "items"))
        assert any(s["submission_id"] == sub_ids[0] for s in sub_list)

        p_sub = client.patch(
            f"/api/v1/submissions/{sub_ids[0]}",
            json={
                "student_name": "Nguyễn Thị Minh Châu",
                "final_score": 9.25,
                "teacher_note": "Đã phúc khảo tăng điểm",
                "status": "APPROVED",
            },
        )
        assert p_sub.status_code == 200, p_sub.text
        updated_sub = db.get_submission(sub_ids[0])
        assert updated_sub is not None
        assert updated_sub.student_name == "Nguyễn Thị Minh Châu"
        assert updated_sub.final_score == 9.25
        assert updated_sub.teacher_note == "Đã phúc khảo tăng điểm"
        assert updated_sub.status == SubmissionStatus.APPROVED

        # Xóa lẻ bài nộp đầu tiên
        d_sub = client.delete(f"/api/v1/submissions/{sub_ids[0]}")
        assert d_sub.status_code == 200
        assert db.get_submission(sub_ids[0]) is None
        assert sub_ids[0] not in routes.SUBMISSION_DB

        # Xóa hàng loạt 2 bài nộp còn lại
        bulk_res = client.post(
            "/api/v1/submissions/bulk-delete",
            json={"submission_ids": sub_ids[1:], "delete_files": False},
        )
        assert bulk_res.status_code == 200
        assert bulk_res.json().get("deleted_count") == 2
        assert db.get_submission(sub_ids[1]) is None
        assert db.get_submission(sub_ids[2]) is None

        # 5) CRUD gradebooks: Create -> List -> Patch -> Delete
        c_gb = client.post(
            "/api/v1/gradebooks/create",
            json={
                "name": "Sổ điểm 9A1 Thử nghiệm",
                "exam_id": "TOAN9_01",
                "student_names": ["Lê Văn Tám", "Phạm Thu Hà"],
            },
        )
        assert c_gb.status_code == 200
        gb_id = c_gb.json()["gradebook_id"]
        gb_meta = db.get_gradebook(gb_id)
        assert gb_meta is not None
        gb_file_path = gb_meta.get("file_path", "")
        assert gb_file_path and os.path.isfile(gb_file_path)

        gb_list = _unwrap_list(client.get("/api/v1/gradebooks").json(), ("gradebooks", "items"))
        assert any(g["gradebook_id"] == gb_id for g in gb_list)

        p_gb = client.patch(
            f"/api/v1/gradebooks/{gb_id}",
            json={"name": "Sổ điểm 9A1 Chính thức", "exam_id": "AUTO"},
        )
        assert p_gb.status_code == 200, p_gb.text
        gb_after_patch = db.get_gradebook(gb_id)
        assert gb_after_patch is not None
        assert gb_after_patch["name"] == "Sổ điểm 9A1 Chính thức"
        assert gb_after_patch["exam_id"] == "AUTO"

        d_gb = client.delete(f"/api/v1/gradebooks/{gb_id}")
        assert d_gb.status_code == 200
        assert db.get_gradebook(gb_id) is None
        assert not os.path.exists(gb_file_path)
    finally:
        db.delete_submissions_bulk(sub_ids)
        for sid in sub_ids:
            routes.SUBMISSION_DB.pop(sid, None)
        if gb_id:
            db.delete_gradebook(gb_id)
        if gb_file_path and os.path.exists(gb_file_path):
            try:
                os.remove(gb_file_path)
            except OSError:
                pass


# ==============================================================================
# V9-08: Cài App $0 cho iPhone (.mobileconfig XML plist + bộ icon PNG chuẩn)
# ==============================================================================
def test_v9_08_ios_zero_cost_mobileconfig_and_png_icons():
    res = client.get("/api/v1/app/ios-profile.mobileconfig")
    assert res.status_code == 200
    assert "application/x-apple-aspen-config" in res.headers.get("content-type", "").lower()

    profile = plistlib.loads(res.content)
    assert profile["PayloadType"] == "Configuration"
    assert isinstance(profile.get("PayloadContent"), list) and len(profile["PayloadContent"]) >= 1

    webclip = profile["PayloadContent"][0]
    assert webclip["FullScreen"] is True
    assert "/app?from=ios_profile" in webclip["URL"]
    assert isinstance(webclip["Icon"], (bytes, bytearray))
    assert bytes(webclip["Icon"]).startswith(PNG_MAGIC)

    for sz in (180, 192, 512):
        ico_res = client.get(f"/static/icons/icon-{sz}.png")
        assert ico_res.status_code == 200
        assert "image/png" in ico_res.headers.get("content-type", "").lower()
        assert ico_res.content.startswith(PNG_MAGIC)
        with Image.open(io.BytesIO(ico_res.content)) as im:
            assert im.format == "PNG"
            assert im.size == (sz, sz)


# ==============================================================================
# V9-09: Cổng /install Samsung/Android + install-info + tải/upload APK cô lập
# ==============================================================================
def test_v9_09_samsung_android_install_portal_and_apk_download(tmp_path, monkeypatch):
    # 1) Cổng /install chuẩn theme v0.7 + hướng dẫn Samsung Auto Blocker & Zalo
    res_html = client.get("/install")
    assert res_html.status_code == 200
    html = res_html.text
    tw_pos = html.index("https://cdn.tailwindcss.com")
    th_pos = html.index("/static/theme.js")
    assert tw_pos < th_pos, "theme.js bắt buộc nạp ngay sau Tailwind CDN"
    assert "tailwind.config" not in html, "Cấm đặt tailwind.config inline trong install.html"
    assert "Auto Blocker" in html
    assert "Zalo" in html

    # 2) Metadata /api/v1/app/install-info
    info_res = client.get("/api/v1/app/install-info")
    assert info_res.status_code == 200
    info = info_res.json()
    for field in (
        "version",
        "app_name",
        "app_url",
        "install_url",
        "ios_profile_url",
        "apk_download_url",
        "local_apk_ready",
        "local_apk_size_bytes",
        "external_apk_url",
    ):
        assert field in info

    # 3) Tải APK ở trạng thái mặc định (200 nếu có dist/EduMarkAI.apk, ngược lại 302)
    dl_default = client.get("/api/v1/app/download/apk", follow_redirects=False)
    assert dl_default.status_code in (200, 302)

    # 4) Cô lập hoàn toàn thư mục data & project_root sang tmp_path để kiểm chứng cả 302 lẫn upload APK 200
    real_data_apk = os.path.join(core_config._DATA_DIR, "EduMarkAI.apk")
    existed_before = os.path.exists(real_data_apk)

    fake_data_dir = str(tmp_path / "isolated_data")
    fake_proj_root = str(tmp_path / "isolated_project")
    fake_upload_dir = os.path.join(fake_data_dir, "uploads")
    os.makedirs(fake_upload_dir, exist_ok=True)
    os.makedirs(fake_proj_root, exist_ok=True)

    monkeypatch.setattr(core_config, "_DATA_DIR", fake_data_dir)
    monkeypatch.setattr(core_config, "_PROJECT_ROOT", fake_proj_root)
    monkeypatch.setattr(app_distributor, "_DATA_DIR", fake_data_dir)
    monkeypatch.setattr(app_distributor, "_PROJECT_ROOT", fake_proj_root)
    monkeypatch.setattr(settings, "UPLOAD_DIR", fake_upload_dir)
    monkeypatch.setattr(settings, "DB_PATH", os.path.join(fake_data_dir, "edumark.db"))

    try:
        from backend.app.api import manage_routes  # type: ignore

        for attr in ("_DATA_DIR", "DATA_DIR"):
            if hasattr(manage_routes, attr):
                monkeypatch.setattr(manage_routes, attr, fake_data_dir)
        for attr in ("_PROJECT_ROOT", "PROJECT_ROOT"):
            if hasattr(manage_routes, attr):
                monkeypatch.setattr(manage_routes, attr, fake_proj_root)
        for attr in ("APK_UPLOAD_PATH", "_APK_UPLOAD_PATH", "LOCAL_APK_PATH"):
            if hasattr(manage_routes, attr):
                monkeypatch.setattr(manage_routes, attr, os.path.join(fake_data_dir, "EduMarkAI.apk"))
    except ImportError:
        pass

    try:
        # Khi chưa có file APK local trên tmp_path -> trả 302 redirect tới link dự phòng
        dl_redirect = client.get("/api/v1/app/download/apk", follow_redirects=False)
        assert dl_redirect.status_code == 302
        assert "EduMarkAI.apk" in dl_redirect.headers.get("location", "")

        # Upload file APK vào thư mục tạm qua endpoint quản trị
        apk_bytes = _make_mini_apk_bytes()
        up_res = client.post(
            "/api/v1/admin/app/upload-apk",
            files={"file": ("EduMarkAI.apk", apk_bytes, "application/vnd.android.package-archive")},
        )
        assert up_res.status_code == 200, up_res.text

        # Sau khi upload -> install-info báo local_apk_ready=True và download/apk trả 200 đúng nội dung
        info_after = client.get("/api/v1/app/install-info").json()
        assert info_after["local_apk_ready"] is True
        assert info_after["local_apk_size_bytes"] == len(apk_bytes)

        dl_local = client.get("/api/v1/app/download/apk", follow_redirects=False)
        assert dl_local.status_code == 200
        assert dl_local.content == apk_bytes
    finally:
        if not existed_before and os.path.exists(real_data_apk):
            try:
                os.remove(real_data_apk)
            except OSError:
                pass


# ==============================================================================
# V9-10: Bảo toàn giao diện CRUD Hub, Access Gate Modal & device-client.js
# ==============================================================================
def test_v9_10_ui_crud_hub_and_device_client_assets():
    dc_res = client.get("/static/device-client.js")
    assert dc_res.status_code == 200
    assert "EduMarkAccess" in dc_res.text
    assert "X-Device-Id" in dc_res.text
    assert "X-Access-Key" in dc_res.text

    idx_res = client.get("/")
    assert idx_res.status_code == 200
    idx_html = idx_res.text
    for dom_id in (
        "btn-open-crud-manage",
        "crud-manage-modal",
        "access-gate-modal",
        "crud-tab-policy",
        "crud-tab-ip",
        "crud-tab-devices",
        "crud-tab-data",
        "crud-tab-install",
    ):
        assert f'id="{dom_id}"' in idx_html, f"index.html thiếu phần tử #{dom_id}"

    mob_res = client.get("/app")
    assert mob_res.status_code == 200
    mob_html = mob_res.text
    for dom_id in ("mob-install-btn", "mob-access-gate-modal"):
        assert f'id="{dom_id}"' in mob_html, f"mobile.html thiếu phần tử #{dom_id}"

    if shutil.which("node") is not None:
        js_path = os.path.join(app_distributor.DEFAULT_STATIC_DIR, "device-client.js")
        proc = subprocess.run(
            ["node", "--check", js_path],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
        )
        assert proc.returncode == 0, proc.stderr


# ==============================================================================
# V9-11: Thăm dò GET /access/check (không chiếm slot) & POST /access/register-device
# ==============================================================================
def test_v9_11_access_check_probe_and_register_device_flow():
    assert client.put(
        "/api/v1/admin/security/settings",
        json={"device_limit_enabled": True, "global_max_devices": 1},
    ).status_code == 200

    # Thăm dò không chiếm slot thiết bị
    probe = client.get(
        "/api/v1/access/check?register=false",
        headers={"X-Device-Id": "dev_probe_only01", "X-Forwarded-For": "203.0.113.41"},
    )
    assert probe.status_code == 200
    probe_data = probe.json()
    assert probe_data["allowed"] is True
    assert probe_data["active_devices"] == 0

    # Đăng ký chính thức thiết bị số 1 -> 200 OK, chiếm 1/1 slot
    reg_1 = client.post(
        "/api/v1/access/register-device",
        json={"device_id": "dev_samsung_s24", "device_name": "Samsung S24 Giáo viên", "platform": "android"},
        headers={"X-Forwarded-For": "203.0.113.42"},
    )
    assert reg_1.status_code == 200
    assert reg_1.json()["allowed"] is True
    assert reg_1.json()["active_devices"] == 1

    # Thiết bị số 2 đăng ký khi hết slot -> 403 E010
    reg_2 = client.post(
        "/api/v1/access/register-device",
        json={"device_id": "dev_iphone_15", "device_name": "iPhone 15 Giáo viên", "platform": "ios"},
        headers={"X-Forwarded-For": "203.0.113.43"},
    )
    assert reg_2.status_code == 403
    assert _err_detail(reg_2).get("error_code") == "E010"

    # Admin thu hồi toàn bộ thiết bị -> thiết bị số 2 đăng ký thành công 200 OK
    rev_all = client.post("/api/v1/admin/devices/revoke-all", json={})
    assert rev_all.status_code == 200

    reg_2_ok = client.post(
        "/api/v1/access/register-device",
        json={"device_id": "dev_iphone_15", "device_name": "iPhone 15 Giáo viên", "platform": "ios"},
        headers={"X-Forwarded-For": "203.0.113.43"},
    )
    assert reg_2_ok.status_code == 200
    assert reg_2_ok.json()["allowed"] is True


# ==============================================================================
# V9-12: Khóa Access Key theo allowed_cidr (E009) & phê duyệt thiết bị thủ công
# ==============================================================================
def test_v9_12_access_key_allowed_cidr_and_manual_device_approval():
    # Phần A: Access Key ràng buộc allowed_cidr
    assert client.put(
        "/api/v1/admin/security/settings",
        json={"device_limit_enabled": True, "require_access_key": True},
    ).status_code == 200

    ck = client.post(
        "/api/v1/admin/access-keys",
        json={
            "code": "GV-PHONGMAY",
            "owner_name": "Tổ Tin Học",
            "max_devices": 3,
            "allowed_cidr": "172.16.10.0/24",
        },
    )
    assert ck.status_code in (200, 201)

    # Đúng dải IP của mã -> 200 OK
    ok_cidr = client.get(
        "/api/v1/exams",
        headers={
            "X-Device-Id": "dev_lab_pc01",
            "X-Access-Key": "GV-PHONGMAY",
            "X-Forwarded-For": "172.16.10.25",
        },
    )
    assert ok_cidr.status_code == 200

    # Mang mã sang mạng khác -> chặn 403 E009
    bad_cidr = client.get(
        "/api/v1/exams",
        headers={
            "X-Device-Id": "dev_home_pc02",
            "X-Access-Key": "GV-PHONGMAY",
            "X-Forwarded-For": "203.0.113.77",
        },
    )
    assert bad_cidr.status_code == 403
    assert _err_detail(bad_cidr).get("error_code") == "E009"

    # Phần B: Duyệt thiết bị mới thủ công (require_device_approval=True)
    db.reset_access_control_for_test()
    assert client.put(
        "/api/v1/admin/security/settings",
        json={
            "device_limit_enabled": True,
            "global_max_devices": 5,
            "require_access_key": False,
            "require_device_approval": True,
        },
    ).status_code == 200

    pending_call = client.get(
        "/api/v1/exams",
        headers={"X-Device-Id": "dev_pending_teacher", "X-Forwarded-For": "203.0.113.88"},
    )
    assert pending_call.status_code == 403
    assert _err_detail(pending_call).get("error_code") == "E010"
    saved_dev = db.get_device("dev_pending_teacher")
    assert saved_dev is not None and saved_dev["status"] == "pending"

    # Admin phê duyệt sang active -> thiết bị vào được ngay 200 OK
    assert client.patch(
        "/api/v1/admin/devices/dev_pending_teacher",
        json={"status": "active"},
    ).status_code == 200

    approved_call = client.get(
        "/api/v1/exams",
        headers={"X-Device-Id": "dev_pending_teacher", "X-Forwarded-For": "203.0.113.88"},
    )
    assert approved_call.status_code == 200


# ==============================================================================
# V9-13: Chống xóa barem AUTO (400 E001) & CRUD nhật ký truy cập (audit-logs)
# ==============================================================================
def test_v9_13_auto_exam_protection_and_audit_logs_crud():
    # Cấm xóa đề hệ thống AUTO
    del_auto = client.delete("/api/v1/exams/AUTO")
    assert del_auto.status_code == 400
    assert _err_detail(del_auto).get("error_code") == "E001"
    assert db.get_exam("AUTO") is not None

    # Sinh log chặn IP thực tế rồi kiểm tra GET/DELETE /api/v1/admin/audit-logs
    assert client.post(
        "/api/v1/admin/ip-rules",
        json={"ip_or_cidr": "198.51.100.200", "rule_type": "block", "label": "Audit Probe"},
    ).status_code in (200, 201)

    blocked = client.get("/api/v1/exams", headers={"X-Forwarded-For": "198.51.100.200"})
    assert blocked.status_code == 403
    reg_blocked = client.post(
        "/api/v1/access/register-device",
        json={"device_id": "dev_audit_probe"},
        headers={"X-Forwarded-For": "198.51.100.200"},
    )
    assert reg_blocked.status_code == 403

    logs_res = client.get("/api/v1/admin/audit-logs?limit=20")
    assert logs_res.status_code == 200
    logs = _unwrap_list(logs_res.json(), ("logs", "audit_logs", "items"))
    assert any(lg.get("client_ip") == "198.51.100.200" and lg.get("action") == "ip_blocked" for lg in logs)

    clr_res = client.delete("/api/v1/admin/audit-logs")
    assert clr_res.status_code == 200
    logs_after = _unwrap_list(client.get("/api/v1/admin/audit-logs").json(), ("logs", "audit_logs", "items"))
    assert logs_after == []


# ==============================================================================
# V9-14: Kiểm tra cú pháp JS bằng node --check trên toàn bộ trang HTML & asset
# ==============================================================================
@pytest.mark.skipif(shutil.which("node") is None, reason="Cần Node.js để kiểm tra cú pháp JS")
def test_v9_14_inline_and_external_js_syntax_valid_with_node(tmp_path):
    static_dir = app_distributor.DEFAULT_STATIC_DIR

    # Kiểm tra file JS rời
    for js_file in ("device-client.js", "theme.js", "sw.js"):
        full_js = os.path.join(static_dir, js_file)
        proc = subprocess.run(
            ["node", "--check", full_js],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
        )
        assert proc.returncode == 0, f"Lỗi cú pháp trong {js_file}: {proc.stderr}"

    # Kiểm tra toàn bộ khối <script> inline trong index.html, mobile.html, install.html
    script_re = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", re.S | re.I)
    for html_name in ("index.html", "mobile.html", "install.html"):
        html_path = os.path.join(static_dir, html_name)
        with open(html_path, "r", encoding="utf-8") as f:
            blocks = script_re.findall(f.read())
        assert len(blocks) >= 1, f"Không tìm thấy inline script trong {html_name}"
        for idx, code in enumerate(blocks):
            snippet_path = tmp_path / f"{html_name}.{idx}.js"
            snippet_path.write_text(code, encoding="utf-8")
            proc = subprocess.run(
                ["node", "--check", str(snippet_path)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=20,
            )
            assert proc.returncode == 0, f"Lỗi cú pháp JS ở {html_name} block #{idx}: {proc.stderr}"


# ==============================================================================
# V9-15: Adversarial Red-Team Regressions (WP5-FixA)
# ==============================================================================
def test_v9_15_adversarial_redteam_regressions(tmp_path, monkeypatch):
    from backend.app.api import manage_routes
    from backend.app.models.schemas import ExamRubric

    # (a) Chặn public_apk_url độc hại (javascript:, data:, file:, CRLF) -> 400 E001
    for bad_url in (
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "file:///etc/passwd",
        "https://example.com/EduMarkAI.apk\r\nX-Injected: 1",
    ):
        r_bad_apk = client.put(
            "/api/v1/admin/security/settings",
            json={"public_apk_url": bad_url},
        )
        assert r_bad_apk.status_code == 400, f"URL độc hại không bị chặn: {bad_url}"
        assert _err_detail(r_bad_apk).get("error_code") == "E001"

    # (b) Cloud Run gửi X-Forwarded-Proto: https (không có X-Forwarded-Host) -> .mobileconfig sinh https://
    monkeypatch.setattr(settings, "PUBLIC_BASE_URL", "")
    monkeypatch.setattr(settings, "TRUST_PROXY_HEADERS", True)
    mc_res = client.get(
        "/api/v1/app/ios-profile.mobileconfig",
        headers={"X-Forwarded-Proto": "https"},
    )
    assert mc_res.status_code == 200
    mc_plist = plistlib.loads(mc_res.content)
    assert str(mc_plist["PayloadContent"][0]["URL"]).startswith("https://")

    # Khi TRUST_PROXY_HEADERS=False -> bỏ qua X-Forwarded-Proto / X-Forwarded-Host giả mạo
    monkeypatch.setattr(settings, "TRUST_PROXY_HEADERS", False)
    mc_untrusted = client.get(
        "/api/v1/app/ios-profile.mobileconfig",
        headers={"X-Forwarded-Proto": "https", "X-Forwarded-Host": "evil.example.com"},
    )
    assert mc_untrusted.status_code == 200
    untrusted_url = str(plistlib.loads(mc_untrusted.content)["PayloadContent"][0]["URL"])
    assert "evil.example.com" not in untrusted_url
    assert untrusted_url.startswith("http://")
    monkeypatch.setattr(settings, "TRUST_PROXY_HEADERS", True)

    # (c) Khi tắt device_limit & require_access_key -> không tạo thiết bị rác; dev..immortal01 không bao giờ lọt '..'
    r_idle = client.get(
        "/api/v1/exams",
        headers={"X-Device-Id": "dev_clean_untracked", "X-Forwarded-For": "203.0.113.60"},
    )
    assert r_idle.status_code == 200
    assert db.get_device("dev_clean_untracked") is None

    assert client.put(
        "/api/v1/admin/security/settings",
        json={"device_limit_enabled": True, "global_max_devices": 3},
    ).status_code == 200

    r_dotdot = client.get(
        "/api/v1/exams",
        headers={"X-Device-Id": "dev..immortal01", "X-Forwarded-For": "203.0.113.61"},
    )
    assert r_dotdot.status_code == 200
    assert db.get_device("dev..immortal01") is None
    all_devs = db.list_devices()
    assert all(".." not in d["device_id"] for d in all_devs)

    # Hạ global_max_devices từ 3 xuống 1 -> chỉ thiết bị đầu tiên được phép, thiết bị thứ 2 & 3 bị chặn 403 E010
    assert client.get(
        "/api/v1/exams",
        headers={"X-Device-Id": "dev_rank_02", "X-Forwarded-For": "203.0.113.62"},
    ).status_code == 200
    assert client.get(
        "/api/v1/exams",
        headers={"X-Device-Id": "dev_rank_03", "X-Forwarded-For": "203.0.113.63"},
    ).status_code == 200
    assert client.put(
        "/api/v1/admin/security/settings",
        json={"device_limit_enabled": True, "global_max_devices": 1},
    ).status_code == 200
    assert client.get(
        "/api/v1/exams",
        headers={"X-Device-Id": "dev_rank_02", "X-Forwarded-For": "203.0.113.62"},
    ).status_code == 403
    assert client.get(
        "/api/v1/exams",
        headers={"X-Device-Id": "dev_rank_03", "X-Forwarded-For": "203.0.113.63"},
    ).status_code == 403

    # XFF IPv4-mapped IPv6 kèm port + rác 'unknown' + CIDR IPv4-mapped + chống loopback qua XFF
    db.reset_access_control_for_test()
    assert client.post(
        "/api/v1/admin/ip-rules",
        json={"ip_or_cidr": "::ffff:203.113.20.0/120", "rule_type": "block", "label": "Mapped CIDR"},
    ).status_code in (200, 201)
    r_mapped = client.get(
        "/api/v1/exams",
        headers={"X-Forwarded-For": "1.1.1.1, ::ffff:203.113.20.55:54321, unknown"},
    )
    assert r_mapped.status_code == 403
    assert _err_detail(r_mapped).get("error_code") == "E009"

    # Auto-whitelist caller ngay cả khi đã có rule allow của dải khác + chặn XFF localhost/127.0.0.1
    assert client.post(
        "/api/v1/admin/ip-rules",
        json={"ip_or_cidr": "192.0.2.0/24", "rule_type": "allow", "label": "Mạng trường"},
    ).status_code in (200, 201)
    wl_res = client.put(
        "/api/v1/admin/security/settings",
        json={"ip_check_mode": "whitelist"},
        headers={"X-Forwarded-For": "198.51.100.25"},
    )
    assert wl_res.status_code == 200
    assert wl_res.json().get("auto_whitelisted_ip") == "198.51.100.25"
    for spoof_loopback in ("localhost", "127.0.0.1", "::1"):
        r_lb = client.get("/api/v1/exams", headers={"X-Forwarded-For": spoof_loopback})
        assert r_lb.status_code == 403, f"XFF={spoof_loopback} không được vượt Whitelist"
        assert _err_detail(r_lb).get("error_code") == "E009"

    # (d) Gỡ header X-Access-Key sau khi khóa key vẫn phải bị chặn 403 E010
    db.reset_access_control_for_test()
    assert client.put(
        "/api/v1/admin/security/settings",
        json={"device_limit_enabled": True, "global_max_devices": 5, "require_access_key": False},
    ).status_code == 200
    ck_res = client.post(
        "/api/v1/admin/access-keys",
        json={"code": "GV-REDTEAM", "owner_name": "RedTeam Key", "max_devices": 2},
    )
    assert ck_res.status_code in (200, 201)
    rt_key_id = _unwrap_item(ck_res.json(), ("access_key", "key", "item"))["key_id"]

    assert client.get(
        "/api/v1/exams",
        headers={"X-Device-Id": "dev_bound_01", "X-Access-Key": "GV-REDTEAM"},
    ).status_code == 200

    assert client.patch(
        f"/api/v1/admin/access-keys/{rt_key_id}",
        json={"is_active": False},
    ).status_code == 200

    stripped_hdr = client.get(
        "/api/v1/exams",
        headers={"X-Device-Id": "dev_bound_01"},
    )
    assert stripped_hdr.status_code == 403
    assert _err_detail(stripped_hdr).get("error_code") == "E010"

    # Kể cả khi tắt cả device_limit_enabled -> thiết bị gắn key bị khóa vẫn bị chặn 403 E010
    assert client.put(
        "/api/v1/admin/security/settings",
        json={"device_limit_enabled": False, "require_access_key": False},
    ).status_code == 200
    stripped_hdr_off = client.get(
        "/api/v1/exams",
        headers={"X-Device-Id": "dev_bound_01"},
    )
    assert stripped_hdr_off.status_code == 403
    assert _err_detail(stripped_hdr_off).get("error_code") == "E010"

    # (e) PATCH /submissions/{id}, PATCH /gradebooks/{id}, DELETE /exams/{id} đòi X-Admin-Token (403 E007)
    db.reset_access_control_for_test()
    rt_sub_id = "sub_v9_redteam_01"
    rt_exam_id = "EXAM_REDTEAM_01"
    rt_gb_id = ""
    rt_gb_file = ""
    try:
        rec = _build_submission_record(rt_sub_id, "Học sinh RedTeam", score=8.0)
        db.save_submission(rec)
        routes.SUBMISSION_DB[rt_sub_id] = rec

        exam_obj = ExamRubric(exam_id=rt_exam_id, title="Đề RedTeam", exam_title="Đề RedTeam", total_points=10.0, questions=[])
        db.save_exam(exam_obj)
        routes.EXAM_DB[rt_exam_id] = exam_obj

        c_gb = client.post(
            "/api/v1/gradebooks/create",
            json={"name": "Sổ RedTeam", "exam_id": "TOAN9_01", "student_names": ["HS A"]},
        )
        assert c_gb.status_code == 200
        rt_gb_id = c_gb.json()["gradebook_id"]
        rt_gb_file = (db.get_gradebook(rt_gb_id) or {}).get("file_path", "")

        monkeypatch.setattr(settings, "ADMIN_API_TOKEN", "rt_admin_tok_2026")

        for bad_hdrs in ({}, {"X-Admin-Token": "wrong_tok"}):
            p_sub_bad = client.patch(
                f"/api/v1/submissions/{rt_sub_id}",
                json={"student_name": "Bị sửa trái phép"},
                headers=bad_hdrs,
            )
            assert p_sub_bad.status_code == 403
            assert _err_detail(p_sub_bad).get("error_code") == "E007"

            p_gb_bad = client.patch(
                f"/api/v1/gradebooks/{rt_gb_id}",
                json={"name": "Sổ bị sửa trái phép"},
                headers=bad_hdrs,
            )
            assert p_gb_bad.status_code == 403
            assert _err_detail(p_gb_bad).get("error_code") == "E007"

            d_ex_bad = client.delete(f"/api/v1/exams/{rt_exam_id}", headers=bad_hdrs)
            assert d_ex_bad.status_code == 403
            assert _err_detail(d_ex_bad).get("error_code") == "E007"

        ok_hdrs = {"X-Admin-Token": "rt_admin_tok_2026"}
        assert client.patch(
            f"/api/v1/submissions/{rt_sub_id}",
            json={"student_name": "Hợp lệ Admin"},
            headers=ok_hdrs,
        ).status_code == 200
        assert client.patch(
            f"/api/v1/gradebooks/{rt_gb_id}",
            json={"name": "Sổ Hợp lệ Admin"},
            headers=ok_hdrs,
        ).status_code == 200
        assert client.delete(f"/api/v1/exams/{rt_exam_id}", headers=ok_hdrs).status_code == 200
    finally:
        db.delete_submission(rt_sub_id)
        routes.SUBMISSION_DB.pop(rt_sub_id, None)
        db.delete_exam(rt_exam_id)
        routes.EXAM_DB.pop(rt_exam_id, None)
        if rt_gb_id:
            db.delete_gradebook(rt_gb_id)
        if rt_gb_file and os.path.exists(rt_gb_file):
            try:
                os.remove(rt_gb_file)
            except OSError:
                pass

    # (f) Upload .apk rác (không phải gói ZIP hợp lệ) bị từ chối 400 E001 & không lưu ra đĩa
    fake_data_dir = str(tmp_path / "rt_apk_data")
    fake_proj_root = str(tmp_path / "rt_apk_proj")
    os.makedirs(fake_data_dir, exist_ok=True)
    os.makedirs(fake_proj_root, exist_ok=True)
    monkeypatch.setattr(core_config, "_DATA_DIR", fake_data_dir)
    monkeypatch.setattr(core_config, "_PROJECT_ROOT", fake_proj_root)
    monkeypatch.setattr(app_distributor, "_DATA_DIR", fake_data_dir)
    monkeypatch.setattr(app_distributor, "_PROJECT_ROOT", fake_proj_root)
    monkeypatch.setattr(manage_routes, "_DATA_DIR", fake_data_dir)

    bad_apk_up = client.post(
        "/api/v1/admin/app/upload-apk",
        files={"file": ("EduMarkAI.apk", b"NOT_A_VALID_ZIP_BINARY_DATA", "application/vnd.android.package-archive")},
        headers={"X-Admin-Token": "rt_admin_tok_2026"},
    )
    assert bad_apk_up.status_code == 400
    assert _err_detail(bad_apk_up).get("error_code") == "E001"
    assert not os.path.exists(os.path.join(fake_data_dir, "EduMarkAI.apk"))
    assert os.listdir(fake_data_dir) == []

    # Kiểm chứng download_android_apk chặn scheme phi-http(s) -> 404 E002
    monkeypatch.setattr(settings, "PUBLIC_APK_DOWNLOAD_URL", "javascript:alert(1)")
    dl_bad = client.get("/api/v1/app/download/apk", follow_redirects=False)
    assert dl_bad.status_code == 404
    assert _err_detail(dl_bad).get("error_code") == "E002"


# ==============================================================================
# V9-16: Debate Round-2 Consensus (Root /sw.js, iOS did/akey, Orphan Key, Scoped Download, Rate-Limit & Env-Seed)
# ==============================================================================
def test_v9_16_debate_round2_consensus(tmp_path, monkeypatch):
    from backend.app.core.database import EduMarkDatabase

    # (a) Root /sw.js trả 200 + Service-Worker-Allowed == "/" (vẫn giữ /static/sw.js)
    sw_root = client.get("/sw.js")
    assert sw_root.status_code == 200
    assert sw_root.headers.get("service-worker-allowed") == "/"
    assert "no-cache" in sw_root.headers.get("cache-control", "").lower()
    assert client.get("/static/sw.js").status_code == 200

    # (b) .mobileconfig?did=...&akey=... nhúng đúng did & akey vào URL nhưng giữ nguyên PayloadUUID cố định theo origin
    mc_plain = client.get("/api/v1/app/ios-profile.mobileconfig")
    assert mc_plain.status_code == 200
    assert mc_plain.headers.get("content-disposition", "").startswith("inline;")
    assert "no-store" in mc_plain.headers.get("cache-control", "").lower()
    plain_clip = plistlib.loads(mc_plain.content)["PayloadContent"][0]

    mc_seeded = client.get("/api/v1/app/ios-profile.mobileconfig?did=dev_ios12345&akey=gv-lan")
    assert mc_seeded.status_code == 200
    seeded_clip = plistlib.loads(mc_seeded.content)["PayloadContent"][0]
    assert "did=dev_ios12345" in seeded_clip["URL"]
    assert "akey=GV-LAN" in seeded_clip["URL"]
    assert seeded_clip["PayloadUUID"] == plain_clip["PayloadUUID"]

    mc_evil = client.get("/api/v1/app/ios-profile.mobileconfig?did=../../evil&akey=bad<script>")
    evil_clip = plistlib.loads(mc_evil.content)["PayloadContent"][0]
    assert "evil" not in evil_clip["URL"]
    assert "script" not in evil_clip["URL"]

    # (c) Mã mồ côi khi require_access_key=False không khóa oan giáo viên trên /api/v1/exams,
    #     nhưng mã bị khóa is_active=False vẫn chặn 403 E010
    db.reset_access_control_for_test()
    orphan_exam = client.get(
        "/api/v1/exams",
        headers={"X-Device-Id": "dev_old_teacher01", "X-Access-Key": "GV-ORPHAN-RESET"},
    )
    assert orphan_exam.status_code == 200

    orphan_check = client.get(
        "/api/v1/access/check",
        headers={"X-Device-Id": "dev_old_teacher01", "X-Access-Key": "GV-ORPHAN-RESET"},
    )
    assert orphan_check.status_code == 200
    assert orphan_check.json()["allowed"] is True
    assert orphan_check.json()["access_key_valid"] is False

    orphan_reg = client.post(
        "/api/v1/access/register-device",
        json={"device_id": "dev_old_teacher01", "access_key": "GV-ORPHAN-RESET"},
    )
    assert orphan_reg.status_code == 403
    assert _err_detail(orphan_reg).get("error_code") == "E010"

    locked_key = client.post(
        "/api/v1/admin/access-keys",
        json={"code": "GV-LOCKED-V916", "owner_name": "Giáo viên Khóa", "max_devices": 2, "is_active": False},
    )
    assert locked_key.status_code in (200, 201)
    locked_exam = client.get(
        "/api/v1/exams",
        headers={"X-Device-Id": "dev_old_teacher01", "X-Access-Key": "GV-LOCKED-V916"},
    )
    assert locked_exam.status_code == 403
    assert _err_detail(locked_exam).get("error_code") == "E010"

    # Cookie em_adm cho phép Admin Bypass qua evaluate_access khi thiếu header X-Admin-Token (không ảnh hưởng _require_admin_guard)
    monkeypatch.setattr(settings, "ADMIN_API_TOKEN", "adm_cookie_v916")
    assert client.post(
        "/api/v1/admin/ip-rules",
        json={"ip_or_cidr": "198.51.100.160", "rule_type": "block", "label": "Cookie Admin Test"},
        headers={"X-Admin-Token": "adm_cookie_v916"},
    ).status_code in (200, 201)
    assert client.get("/api/v1/exams", headers={"X-Forwarded-For": "198.51.100.160"}).status_code == 403
    client.cookies.set("em_adm", "adm_cookie_v916")
    assert client.get(
        "/api/v1/exams",
        headers={"X-Forwarded-For": "198.51.100.160"},
    ).status_code == 200
    assert client.get("/api/v1/admin/overview").status_code == 403
    client.cookies.clear()
    monkeypatch.setattr(settings, "ADMIN_API_TOKEN", "")

    # (d) Query ?did=...&akey=... hoạt động trên GET /api/v1/exports/excel/TOAN9_01 (nhưng không mở cho API thường)
    db.reset_access_control_for_test()
    dl_sub_id = "sub_v9_16_export_01"
    try:
        rec = _build_submission_record(dl_sub_id, "Nguyễn Văn Tải APK", score=8.5)
        db.save_submission(rec)
        routes.SUBMISSION_DB[dl_sub_id] = rec

        assert client.put(
            "/api/v1/admin/security/settings",
            json={"device_limit_enabled": True, "require_access_key": True},
        ).status_code == 200
        assert client.post(
            "/api/v1/admin/access-keys",
            json={"code": "GV-APK-DL", "owner_name": "Cô Lan APK", "max_devices": 2},
        ).status_code in (200, 201)

        dl_no_auth = client.get("/api/v1/exports/excel/TOAN9_01")
        assert dl_no_auth.status_code == 403
        assert _err_detail(dl_no_auth).get("error_code") == "E010"

        dl_query_ok = client.get("/api/v1/exports/excel/TOAN9_01?did=dev_apk_dl01&akey=GV-APK-DL")
        assert dl_query_ok.status_code == 200
        assert dl_query_ok.content.startswith(b"PK")

        # Endpoint không thuộc danh sách tải file không nhận query ?did=&akey=
        non_dl_query = client.get("/api/v1/exams?did=dev_apk_dl01&akey=GV-APK-DL")
        assert non_dl_query.status_code == 403
        assert _err_detail(non_dl_query).get("error_code") == "E010"
    finally:
        db.delete_submission(dl_sub_id)
        routes.SUBMISSION_DB.pop(dl_sub_id, None)

    # (e) Sliding-window Rate-Limit chặn 429 sau 15 lần thử sai mã liên tiếp & ghi tối đa 1 log rate_limited
    db.reset_access_control_for_test()
    assert client.put(
        "/api/v1/admin/security/settings",
        json={"require_access_key": True},
    ).status_code == 200

    attacker_ip = "203.0.113.250"
    for idx in range(14):
        r_wrong = client.get(
            "/api/v1/exams",
            headers={"X-Forwarded-For": attacker_ip, "X-Device-Id": "dev_bf_01", "X-Access-Key": f"WRONG-{idx}"},
        )
        assert r_wrong.status_code == 403

    r_15 = client.get(
        "/api/v1/exams",
        headers={"X-Forwarded-For": attacker_ip, "X-Device-Id": "dev_bf_01", "X-Access-Key": "WRONG-14"},
    )
    assert r_15.status_code == 429
    assert _err_detail(r_15).get("error_code") == "E010"

    r_16 = client.get(
        "/api/v1/exams",
        headers={"X-Forwarded-For": attacker_ip, "X-Device-Id": "dev_bf_01", "X-Access-Key": "WRONG-15"},
    )
    assert r_16.status_code == 429
    assert client.get(
        "/api/v1/access/check",
        headers={"X-Forwarded-For": attacker_ip, "X-Access-Key": "WRONG-16"},
    ).status_code == 429

    # IP khác không bị ảnh hưởng bởi rate-limit của attacker_ip
    assert client.post(
        "/api/v1/admin/access-keys",
        json={"code": "GV-CLEAN-IP", "owner_name": "Thầy Bình", "max_devices": 2},
    ).status_code in (200, 201)
    assert client.get(
        "/api/v1/exams",
        headers={"X-Forwarded-For": "203.0.113.251", "X-Device-Id": "dev_clean_ip", "X-Access-Key": "GV-CLEAN-IP"},
    ).status_code == 200

    rl_logs = _unwrap_list(
        client.get("/api/v1/admin/audit-logs?action=rate_limited").json(),
        ("logs", "audit_logs", "items"),
    )
    attacker_rl_logs = [lg for lg in rl_logs if lg.get("client_ip") == attacker_ip]
    assert len(attacker_rl_logs) == 1

    # (f) Env-Seed khởi tạo tự động cho Cloud Run Ephemeral SQLite
    monkeypatch.setattr(settings, "DEFAULT_IP_CHECK_MODE", "whitelist")
    monkeypatch.setattr(settings, "DEFAULT_IP_WHITELIST", "10.88.0.0/16, 203.0.113.9")
    monkeypatch.setattr(settings, "DEFAULT_IP_BLACKLIST", "198.51.100.99")
    monkeypatch.setattr(settings, "DEFAULT_DEVICE_LIMIT_ENABLED", "true")
    monkeypatch.setattr(settings, "DEFAULT_GLOBAL_MAX_DEVICES", "8")
    monkeypatch.setattr(settings, "DEFAULT_REQUIRE_ACCESS_KEY", "true")
    monkeypatch.setattr(settings, "DEFAULT_ACCESS_KEYS", "SEED-LAN:Cô Lan:3;SEED-MINH:Thầy Minh:2")

    ephemeral_db = EduMarkDatabase(str(tmp_path / "cloudrun_seed.db"))
    seeded_sec = ephemeral_db.get_security_settings()
    assert seeded_sec["ip_check_mode"] == "whitelist"
    assert seeded_sec["device_limit_enabled"] is True
    assert seeded_sec["global_max_devices"] == 8
    assert seeded_sec["require_access_key"] is True
    assert len(ephemeral_db.list_ip_rules(rule_type="allow")) == 2
    assert len(ephemeral_db.list_ip_rules(rule_type="block")) == 1
    seeded_lan = ephemeral_db.get_access_key_by_code("SEED-LAN")
    assert seeded_lan is not None and seeded_lan["owner_name"] == "Cô Lan" and seeded_lan["max_devices"] == 3
