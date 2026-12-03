# Plan: EduMark AI v0.9.0 — Kiểm Soát IP, Giới Hạn Thiết Bị, Trung Tâm CRUD & Cổng Cài App $0

| Metadata | Giá trị |
| :--- | :--- |
| **Plan ID** | `05_2026-12-03_access-device-hub` |
| **SemVer** | `v0.8.2` → `v0.9.0` |
| **Phân loại** | `MINOR` (thêm tính năng bảo mật truy cập, quản trị CRUD và cổng phân phối App đa nền tảng; giữ tương thích ngược 100% với 109 test hiện hành) |
| **Tạo lúc** | `2026-12-03T12:03:00+07:00` |
| **Tác giả** | Super Orchestrator + Chủ dự án |
| **Trạng thái** | ✅ ĐÃ HOÀN THÀNH LOCAL (`2026-12-03T13:18:00+07:00` — `124/124 pytest PASSED`, `21/21 Red-Team Security Gates PASSED`) |

---

## 📑 Bảng Trỏ Hồ Sơ SPEC (`specs/`)

| Thứ tự đọc | File SPEC | Phạm vi hợp đồng | Tier |
| :---: | :--- | :--- | :---: |
| 1 | [`specs/00-ARCHITECTURE.md`](specs/00-ARCHITECTURE.md) | Mục tiêu `G1`–`G4`, Non-goals, Bất biến `B1`–`B6`, Vùng cấm | 🔴 |
| 2 | [`specs/01-CONTRACTS.md`](specs/01-CONTRACTS.md) | DDL SQLite, Pydantic & REST API contracts, Mã lỗi `E009`–`E010`, DOM IDs | 🔴 |
| 3 | [`specs/SPEC-P01-ip-device-guard.md`](specs/SPEC-P01-ip-device-guard.md) | Luồng Check IP (CIDR/Blacklist/Whitelist) + Limit Device 2 tầng + Middleware | 🟠 |
| 4 | [`specs/SPEC-P02-crud-manage.md`](specs/SPEC-P02-crud-manage.md) | REST CRUD & Giao diện Trung tâm Quản trị 5 tab (`#crud-manage-modal`) | 🟠 |
| 5 | [`specs/SPEC-P03-app-distribution.md`](specs/SPEC-P03-app-distribution.md) | Phân phối App `$0` cho iPhone + Samsung/Android (`/install`, `.mobileconfig`, APK, PWA) | 🟠 |
| 6 | [`specs/OPERATIONS.md`](specs/OPERATIONS.md) | Biến môi trường, CI GitHub Release APK, quy trình Anti-Lockout & Rollback | 🟢 |
| 7 | [`specs/TESTING-ACCEPTANCE.md`](specs/TESTING-ACCEPTANCE.md) | Ma trận kiểm thử tự động, cô lập fixture và Exit Gates `G9-01` → `G9-08` | 🔴 |

---

## 📊 Nhật Ký Quyết Định Có Mốc Thời Gian

### Quyết định đang hiệu lực
| # | Thời điểm | Quyết định | Lý do |
| :---: | :--- | :--- | :--- |
| 1 | `2026-12-03T12:03` | Lưu cấu hình Check IP, Device Limit, Access Keys và Audit Logs trong SQLite WAL hiện hữu | Đồng bộ 100% kiến trúc đơn tệp `edumark.db`, đổi chính sách tức thì trên UI không cần restart server |
| 2 | `2026-12-03T12:03` | Mặc định khởi tạo `ip_check_mode = "blacklist"` (rỗng) và `device_limit_enabled = false` | Đảm bảo tương thích ngược tuyệt đối với 109 pytest cũ và luồng dev local; Admin bật qua UI/API khi chia sẻ ra ngoài |
| 3 | `2026-12-03T12:03` | Hỗ trợ Limit Device 2 tầng: Toàn cục (`global_max_devices`) và Theo Mã truy cập (`access_keys.max_devices`) + fallback fingerprint khi thiếu header | Vừa giới hạn tổng máy dùng chung server, vừa cấp mã riêng cho từng giáo viên (VD 2 máy/người: 1 điện thoại + 1 PC), chống lách bằng cách gỡ header |
| 4 | `2026-12-03T12:03` | Bất biến Anti-Lockout: Request có `X-Admin-Token` hợp lệ luôn vượt qua khóa IP/Device; bật Whitelist khi danh sách rỗng tự động thêm IP hiện tại của Admin | Ngăn Admin tự nhốt mình khỏi bảng điều khiển trên Cloud Run |
| 5 | `2026-12-03T12:03` | Tách router mới sang `backend/app/api/manage_routes.py` thay vì nối thêm vào `routes.py` (1.792 dòng) | Giữ code module hóa, cô lập phạm vi worker song song, tránh xung đột merge |
| 6 | `2026-12-03T12:03` | Giải bài toán cài App `$0` bằng Cổng `/install` đa phương thức: iPhone dùng `.mobileconfig` WebClip + PNG PWA Safari; Samsung/Android dùng PWA 1-chạm + tải thẳng `EduMarkAI.apk` (kèm hướng dẫn Samsung Auto Blocker & cảnh báo Zalo WebView) | Không mất `$99/năm` Apple Developer hay `$25` + 14 ngày chờ 20 tester của Google Play, không bị hết hạn 7 ngày như sideload `.ipa` |

### Quyết định bị thay thế
| # | Thời điểm | Quyết định cũ | Thay bằng | Lý do |
| :---: | :--- | :--- | :--- | :--- |
| 1 | `v0.2.0`–`v0.8.2` | `manifest.json` chỉ dùng icon SVG data URI; chưa có trang `/install` riêng | Sinh bộ PNG thật (`180`, `192`, `512`) + hồ sơ `.mobileconfig` + trang `/install` | iOS Safari bỏ qua SVG data URI khi tạo icon màn hình chính |
| 2 | `v0.2.0`–`v0.8.2` | `submissions` và `gradebooks` chỉ có tạo/đọc trên API & UI, thiếu xóa/sửa tổng quát | Bổ sung đầy đủ `PATCH`/`DELETE`/`bulk-delete` và UI Quản trị CRUD tập trung | Giáo viên/Admin cần dọn bài nháp, sửa thông tin và quản lý sổ điểm trực tiếp |

---

## 👷 Phân Công Work Packages & Model Tier

| WP | Phạm vi công việc | File sở hữu (cô lập không chồng lấn) | Tier | Phụ thuộc |
| :--- | :--- | :--- | :---: | :---: |
| **WP1** | Schema SQLite v0.9 + Engine Check IP / Limit Device + Bộ sinh Icon PNG & iOS `.mobileconfig` | `backend/app/core/config.py`, `backend/app/core/database.py`, `backend/app/services/access_control.py`, `backend/app/services/app_distributor.py` | 🟠 | SPEC |
| **WP2** | Cổng cài App `/install` ($0 iOS + Samsung), nâng cấp PWA `manifest.json`/`sw.js`, APK launcher & GitHub Release CI | `backend/app/static/install.html`, `backend/app/static/manifest.json`, `backend/app/static/sw.js`, `mobile-app/www/index.html`, `.github/workflows/build-apk.yml` | 🟠 | SPEC |
| **WP3** | Middleware Check IP/Device + Router REST CRUD (`manage_routes.py` + `main.py`) | `backend/app/api/manage_routes.py`, `backend/app/main.py` | 🟠 | WP1 |
| **WP4** | Giao diện Trung tâm Quản trị CRUD 5 tab + Access Gate & Device Client trên Desktop/Mobile | `backend/app/static/device-client.js`, `backend/app/static/index.html`, `backend/app/static/mobile.html` | 🟠 | WP1, WP2 |
| **WP5** | Bộ kiểm thử tự động `tests/test_v09_access_device_crud.py` + Thẩm định toàn diện pytest | `tests/test_v09_access_device_crud.py` | 🔴 | WP3, WP4 |
| **WP6** | Đồng bộ Ma trận 6 Điểm `brain4agent/` & Sign-off `v0.9.0` | `brain4agent/*`, `README.md`, `mobile-app/package.json` | 🟢 | WP5 |

---

## ✅ Checklist Thực Thi

- [x] **WP1:** Hoàn thành Schema SQLite v0.9, `access_control.py` và `app_distributor.py`
- [x] **WP2:** Hoàn thành trang `/install`, PWA assets (`manifest.json`, `sw.js`), APK launcher và workflow Release APK
- [x] **WP3:** Hoàn thành `AccessGuardMiddleware`, `manage_routes.py` và gắn kết vào `main.py`
- [x] **WP4:** Hoàn thành `device-client.js`, `#crud-manage-modal` (5 tab) và Access Gate trên `index.html` & `mobile.html`
- [x] **WP5:** Viết & chạy toàn bộ `pytest` (cũ + mới `test_v09_access_device_crud.py`) đạt 100% XANH, 0 skip (`124/124 PASSED` + `21/21 Red-Team PASSED`)
- [x] **WP6:** Đồng bộ `brain4agent/` (Ma trận 6 điểm) & cập nhật SemVer `0.9.0`
