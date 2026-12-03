# 00-ARCHITECTURE — Kiểm Soát IP, Giới Hạn Thiết Bị, CRUD Manage & Phân Phối App $0 (v0.9.0)

> **Tier:** 🔴 | **Nguồn chân lý kiến trúc cho gói `05_2026-12-03_access-device-hub`**

---

## 1. Thứ Tự Đọc Bắt Buộc (Router)
1. `00-ARCHITECTURE.md` (file này — nắm mục tiêu, bất biến và vùng cấm)
2. `01-CONTRACTS.md` (schema SQLite, chữ ký REST API, mã lỗi `E009`/`E010`, DOM ID bất biến)
3. `SPEC-P01-ip-device-guard.md` (cho worker làm Backend Security & Middleware)
4. `SPEC-P02-crud-manage.md` (cho worker làm Backend CRUD & Giao diện Quản trị)
5. `SPEC-P03-app-distribution.md` (cho worker làm Cổng cài App `/install`, iOS `.mobileconfig`, Android APK/PWA)
6. `OPERATIONS.md` & `TESTING-ACCEPTANCE.md` (cho kiểm thử nghiệm thu & triển khai)

---

## 2. Mục Tiêu Nghiệp Vụ & Kỹ Thuật (`Goals`)
- **G1 — Luồng Check IP (`IP Guard`):** Kiểm tra IP thực của client (hỗ trợ IP đơn và dải CIDR IPv4/IPv6 qua proxy Cloud Run/Tailscale), cho phép bật linh hoạt `off` / `blacklist` / `whitelist`, chặn sớm ở tầng Middleware với mã lỗi `E009` và ghi nhật ký truy cập.
- **G2 — Giới Hạn Thiết Bị (`Device Limit`):** Định danh thiết bị bền vững (`X-Device-Id` + cookie `em_did` + fallback fingerprint), giới hạn số lượng thiết bị hoạt động đồng thời theo 2 tầng: **Toàn hệ thống (`global_max_devices`)** và **Theo từng Mã truy cập (`access_keys.max_devices`)**, chặn vượt ngưỡng với mã lỗi `E010`, cho phép Admin khóa/mở/thu hồi slot thiết bị tức thì.
- **G3 — Quản Trị Toàn Diện (`CRUD Manage`):** Cung cấp trọn bộ REST API CRUD và giao diện Trung tâm Quản trị tập trung (`#crud-manage-modal`) cho:
  1. Quy tắc IP (`ip_rules`)
  2. Thiết bị đăng ký (`registered_devices`)
  3. Mã truy cập / Quota thiết bị (`access_keys`)
  4. Dữ liệu nghiệp vụ cốt lõi: Bài đã chấm (`submissions` — đọc/lọc/sửa/xóa lẻ/xóa hàng loạt), Đề thi & Barem (`exams` — xem/sửa/xóa), Sổ điểm Excel (`gradebooks` — đổi tên/xóa).
- **G4 — Tải & Cài App Miễn Phí `$0` Cho iPhone + Samsung/Android (`Zero-Cost Distribution`):** Người dùng cuối cài được App lên màn hình chính điện thoại iPhone và Samsung/Android với chi phí `$0` (không mua Apple Developer `$99/năm`, không mất `$25` + 14 ngày chờ 20 tester của Google Play), thông qua cổng `/install` tự nhận diện thiết bị, hỗ trợ **iOS `.mobileconfig` WebClip + Safari PWA icon PNG chuẩn** và **Samsung/Android PWA 1-chạm + tải trực tiếp `EduMarkAI.apk`**.

---

## 3. Non-Goals (Không Thuộc Phạm Vi Đợt Này)
- Không xây dựng hệ thống đăng ký tài khoản mật khẩu phức tạp (Email/Password/OTP) cho học sinh — EduMark AI phục vụ giáo viên chấm bài nên dùng mô hình **Mã truy cập gọn nhẹ (`Access Key`) + Giới hạn thiết bị** là tối ưu nhất.
- Không tích hợp dịch vụ trả phí MaxMind GeoIP bên thứ ba (mọi kiểm tra IP/CIDR chạy 100% offline bằng thư viện chuẩn `ipaddress` của Python).
- Không đóng gói file `.ipa` sideload qua AltStore/TestFlight vì yêu cầu gia hạn 7 ngày hoặc phí `$99/năm` của Apple.

---

## 4. Các Bất Biến Kiến Trúc (`Architectural Invariants`)
- **B1 — Tương thích ngược 100% (`Zero Regression`):** Toàn bộ **109 bài test `pytest`** từ `v0.1.0` → `v0.8.2` phải tiếp tục XANH mà không cần sửa test cũ. Ở trạng thái mặc định (`ip_check_mode="blacklist"` không có rule chặn, `device_limit_enabled=False`, `require_access_key=False`), mọi API hoạt động không cản trở.
- **B2 — Bất biến Anti-Lockout cho Admin:** Mọi request mang `X-Admin-Token` khớp `settings.ADMIN_API_TOKEN` (hoặc gọi `/api/v1/admin/*` khi `ENVIRONMENT == "local"` và `ADMIN_API_TOKEN == ""`) **LUÔN ĐƯỢC MIỄN TRỪ** khỏi chặn IP và chặn giới hạn thiết bị để Admin luôn vào mở khóa được. Các đường dẫn công khai cứu hộ (`/health`, `/api/v1/health`, `/install`, `/static/*`, `/api/v1/access/check`, `/api/v1/app/*`) không bị chặn bởi Device Limit.
- **B3 — Bảo toàn DOM ID & Theme v0.7 (`Floating Cards`):** Giữ nguyên 100% danh sách `V06_IDS_INDEX`, `V06_IDS_MOBILE`, chuỗi `"v0.7"` trong comment tương thích và cấu trúc nạp `theme.js` ngay sau Tailwind CDN; tuyệt đối không chèn `tailwind.config` inline trong bất kỳ file `.html` nào; giữ `'edumark-pwa-v0.7.0'` trong mảng dọn cache cũ của `sw.js`.
- **B4 — Kết nối SQLite an toàn trên Windows:** Mọi truy vấn bảng mới trong `database.py` bắt buộc đi qua `with self._connect() as conn:` để tự động `conn.close()`, tránh lỗi `WinError 32`.
- **B5 — Bảo vệ toàn bộ Endpoint Quản trị:** Tất cả endpoint `/api/v1/admin/*` và thao tác xóa dữ liệu nhạy cảm phải đi qua `_require_admin_guard(x_admin_token)`.
- **B6 — Chống lách Device Limit khi bỏ Header:** Khi `device_limit_enabled == True`, nếu client cố tình không gửi `X-Device-Id` lẫn cookie `em_did`, server tự suy diễn mã định danh tất định `anon_<sha256(ip|ua)[:16]>` để vẫn tính vào hạn mức thiết bị, không cho phép vượt rào bằng cách xóa header.

---

## 5. Vùng Cấm (`Forbidden Zones`)
1. **CẤM dùng thư viện ngoài chưa có trong `requirements.txt` cho IP/Profile:** Python đã có sẵn `ipaddress`, `plistlib`, `hashlib`, `uuid` và `Pillow` (`PIL`). Thêm dependency mới sẽ làm chậm build Docker Cloud Run không cần thiết.
2. **CẤM sửa hoặc xóa barem hệ thống `AUTO`:** Khi xóa đề thi qua CRUD (`DELETE /api/v1/exams/{exam_id}`), luôn chặn xóa mã `AUTO` (giữ hành vi `400 E001`).
3. **CẤM tin mù quáng phần tử đầu của `X-Forwarded-For`:** Kẻ tấn công có thể tự chèn header `X-Forwarded-For: 1.2.3.4` giả mạo; phải lấy phần tử **cuối cùng** (rightmost hop do Google Cloud Run / Reverse Proxy nối vào) nhất quán với `_client_ip()` của `v0.8.2`.
4. **CẤM làm bẩn SQLite chung giữa các bài test:** `tests/conftest.py` dùng fixture DB `scope="session"`, nên mọi test bật Whitelist IP hoặc Device Limit trong `test_v09_*.py` bắt buộc khôi phục về mặc định trong `teardown`/`autouse fixture`.
