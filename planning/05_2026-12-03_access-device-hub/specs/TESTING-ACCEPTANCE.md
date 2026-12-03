# TESTING-ACCEPTANCE — Ma Trận Kiểm Thử & Cổng Nghiệm Thu (v0.9.0)

> **Tier:** 🔴 | **File kiểm thử mới:** `tests/test_v09_access_device_crud.py`

---

## 1. Quy Tắc Cô Lập Test Bắt Buộc
- Mọi bài test trong `tests/test_v09_access_device_crud.py` phải có `autouse=True` fixture gọi `db.reset_access_control_for_test()` trước và sau mỗi hàm test để khôi phục `security_settings` về mặc định và xóa sạch `ip_rules`, `access_keys`, `registered_devices`, `access_audit_logs` trong DB test dùng chung phiên.

---

## 2. Ma Trận Các Ca Kiểm Thử Tự Động (`V9-01` → `V9-10`)

| Mã Test | Hạng mục | Kịch bản kiểm chứng (Phải chứng minh cả nhánh Chặn `403` lẫn nhánh Cho phép `200`) |
| :---: | :--- | :--- |
| **V9-01** | Check IP — Blacklist (IP đơn & CIDR) | Thêm rule `block` cho `203.113.10.5` và dải `10.20.0.0/16`; gửi request qua `X-Forwarded-For` từ `203.113.10.5` và `10.20.99.1` vào `/api/v1/exams` → nhận `403 E009` + tăng `hit_count`; gửi từ `8.8.8.8` → `200 OK`. |
| **V9-02** | Check IP — Whitelist & Auto-Whitelist Admin | Bật `whitelist` qua `PUT /api/v1/admin/security/settings` khi danh sách rỗng → tự tạo rule `allow` cho IP của Admin; IP lạ `198.51.100.7` bị chặn `403 E009`; IP trong CIDR `allow` được qua `200 OK`; Admin có `X-Admin-Token` hợp lệ luôn vượt chặn `200 OK` (Anti-Lockout). |
| **V9-03** | Chống giả mạo `X-Forwarded-For` | Gửi `X-Forwarded-For: 1.1.1.1, 203.113.10.5` (client giả mạo `1.1.1.1` ở đầu nhưng IP thật cuối chuỗi bị block) → hệ thống lấy đúng `203.113.10.5` và chặn `403 E009`. |
| **V9-04** | Limit Device Toàn Cục & Chống lách Header | Bật `device_limit_enabled=True, global_max_devices=2`: thiết bị `dev_01` và `dev_02` gọi API → `200 OK`; thiết bị `dev_03` gọi → `403 E010`; request cố tình bỏ trống `X-Device-Id` từ IP/UA mới cũng bị tính `anon_...` và chặn `403 E010`; Admin xóa `dev_01` → `dev_03` vào lại được `200 OK`! |
| **V9-05** | Limit Device Theo Mã Truy Cập (`Access Key`) | Bật `require_access_key=True`, tạo mã `GV-LAN` (`max_devices=2`) và `GV-MINH` (`max_devices=1`): không gửi mã → `403 E010`; gửi `GV-LAN` cho 2 máy → `200 OK`, máy thứ 3 của `GV-LAN` → `403 E010`, trong khi máy 1 của `GV-MINH` vẫn vào `200 OK`; khóa thiết bị (`status="blocked"`) → `403 E010`. |
| **V9-06** | Bảo vệ Admin Guard trên CRUD Endpoints | Khi đặt `ADMIN_API_TOKEN="secret123"`, gọi `/api/v1/admin/*`, `DELETE /api/v1/submissions/*`, `DELETE /api/v1/gradebooks/*` không có token → `403 E007`; có token đúng → `200 OK`. |
| **V9-07** | CRUD Đầy Đủ (IP Rules, Keys, Devices, Submissions, Gradebooks) | Kiểm tra trọn vòng đời `Create -> Read -> Update/Patch -> Delete` cho `ip_rules`, `access_keys`, `devices`, `PATCH/DELETE/bulk-delete submissions` và `PATCH/DELETE gradebooks`. |
| **V9-08** | Cài App `$0` cho iPhone (`.mobileconfig` & PNG Icons) | `GET /api/v1/app/ios-profile.mobileconfig` trả `200`, `Content-Type: application/x-apple-aspen-config`, parse bằng `plistlib.loads()` ra đúng `PayloadContent[0]["URL"]` kết thúc bằng `/app?from=ios_profile`, `FullScreen == True`, `Icon` là ảnh PNG hợp lệ; `/static/icons/icon-180.png`, `192`, `512` đều trả `200` magic bytes PNG `\x89PNG`. |
| **V9-09** | Cài App `$0` cho Samsung/Android (`/install` & APK) | `GET /install` trả `200` (nạp `theme.js` sau Tailwind CDN, không có `tailwind.config` inline, có hướng dẫn Samsung Auto Blocker + Zalo WebView); `GET /api/v1/app/download/apk` trả file APK thật (`200` nếu có `dist/EduMarkAI.apk`) hoặc `302` redirect chuẩn khi chạy ở chế độ không có file local. |
| **V9-10** | Bảo toàn Giao diện & Tương thích v0.7/v0.8 | `index.html` có `#crud-manage-modal`, `#access-gate-modal`; `mobile.html` có `#mob-install-btn`, `#mob-access-gate-modal`; `device-client.js` trả `200 OK`; toàn bộ 109 test cũ + test mới đều PASS, 0 skip. |

---

## 3. Cổng Nghiệm Thu (`Exit Gates`)
- **G9-01 (`✅ local / ⬜ server`):** `node "$HOME/.agents/skills/.xay-dung-nao-bo/scripts/init_brain.js" --check` → exit `0`.
- **G9-02 (`✅ local / ⬜ server`):** Luồng Check IP (Blacklist, Whitelist, CIDR IPv4/IPv6, rightmost XFF chống giả mạo, Anti-lockout Admin) hoạt động chuẩn xác (`V9-01`..`V9-03`, `V9-15`).
- **G9-03 (`✅ local / ⬜ server`):** Luồng Limit Device 2 tầng (Global & Access Key) + chống lách gỡ header + khóa/mở/thu hồi slot hoạt động chuẩn xác (`V9-04`..`V9-05`, `V9-11`..`V9-12`, `V9-15`).
- **G9-04 (`✅ local / ⬜ server`):** Trọn bộ REST CRUD & Giao diện `#crud-manage-modal` 5 tab hoạt động không lỗi JS (`V9-06`..`V9-07`, `V9-10`, `V9-13`..`V9-15`).
- **G9-05 (`✅ local / ⬜ server`):** Cổng `/install` + `.mobileconfig` iOS (`https://` proxy-aware) + PNG PWA + tải APK/PWA Samsung hoạt động đầy đủ (`V9-08`..`V9-09`, `V9-15`).
- **G9-06 (`✅ local / ⬜ server`):** Toàn bộ suite `python -m pytest tests/ -n 4` đạt **`124/124 PASSED` (`14.84s`), `0 failed`, `0 skipped`** + Thẩm định đối kháng cô lập **`21/21 PASS`**.
- **G9-07 (`✅ local / ⬜ server`):** Cú pháp JS trong `device-client.js`, `index.html`, `mobile.html`, `install.html`, `sw.js` kiểm tra bằng `node --check` exit `0`.
- **G9-08 (`✅ local / ⬜ server`):** Đồng bộ Ma trận 6 Điểm `brain4agent/` và SemVer `0.9.0`.
