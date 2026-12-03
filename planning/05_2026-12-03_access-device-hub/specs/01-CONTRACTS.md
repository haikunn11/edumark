# 01-CONTRACTS — Data Schema, REST API & UI Contracts (v0.9.0)

> **Tier:** 🔴 | **Hợp đồng bất biến giữa Backend (`WP1`, `WP3`), Frontend/App (`WP2`, `WP4`) và Test (`WP5`)**

---

## 1. Cấu Hình Môi Trường (`backend/app/core/config.py`)
- `VERSION: str = "0.9.0"`
- `PUBLIC_APK_DOWNLOAD_URL: str = os.getenv("PUBLIC_APK_DOWNLOAD_URL", "https://github.com/haikunn11/edumark/releases/download/latest-apk/EduMarkAI.apk")`
- `TRUST_PROXY_HEADERS: bool = os.getenv("TRUST_PROXY_HEADERS", "true").lower() in ("1", "true", "yes")`

---

## 2. Schema SQLite Mới (`backend/app/core/database.py`)

```sql
CREATE TABLE IF NOT EXISTS security_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    ip_check_mode TEXT NOT NULL DEFAULT 'blacklist',       -- 'off' | 'blacklist' | 'whitelist'
    allow_loopback_bypass INTEGER NOT NULL DEFAULT 1,      -- 1: miễn trừ 127.0.0.1, ::1, testclient
    device_limit_enabled INTEGER NOT NULL DEFAULT 0,       -- 0 | 1
    global_max_devices INTEGER NOT NULL DEFAULT 5,         -- >= 1 khi bật
    require_access_key INTEGER NOT NULL DEFAULT 0,         -- 0 | 1
    require_device_approval INTEGER NOT NULL DEFAULT 0,    -- 0: active ngay | 1: pending chờ duyệt
    public_apk_url TEXT DEFAULT '',                        -- URL tùy chỉnh tải APK (nếu có)
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ip_rules (
    rule_id TEXT PRIMARY KEY,                              -- vd 'ipr_a1b2c3d4'
    ip_or_cidr TEXT NOT NULL,                              -- IPv4/IPv6 hoặc CIDR chuẩn hóa (vd '203.113.148.0/24')
    rule_type TEXT NOT NULL,                               -- 'allow' | 'block'
    label TEXT DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1,
    expires_at TEXT DEFAULT '',                            -- ISO-8601 UTC hoặc '' (vĩnh viễn)
    hit_count INTEGER NOT NULL DEFAULT 0,
    last_hit_at TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ip_rules_active ON ip_rules(is_active, rule_type);

CREATE TABLE IF NOT EXISTS access_keys (
    key_id TEXT PRIMARY KEY,                               -- vd 'ak_1234abcd'
    code TEXT NOT NULL UNIQUE,                             -- Mã nhập trên máy (vd 'GV-TOAN-01', chuẩn hóa UPPERCASE trim)
    owner_name TEXT NOT NULL,                              -- Tên người dùng / giáo viên
    max_devices INTEGER NOT NULL DEFAULT 2,                -- Giới hạn thiết bị riêng cho mã này (>= 1)
    allowed_cidr TEXT DEFAULT '',                          -- Tùy chọn khóa mã này chỉ dùng ở 1 IP/CIDR
    is_active INTEGER NOT NULL DEFAULT 1,
    expires_at TEXT DEFAULT '',
    note TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_access_keys_code ON access_keys(code);

CREATE TABLE IF NOT EXISTS registered_devices (
    device_id TEXT PRIMARY KEY,                            -- vd 'dev_...' hoặc 'anon_...'
    access_key_id TEXT DEFAULT '',                         -- FK logic -> access_keys.key_id (hoặc '')
    device_name TEXT NOT NULL DEFAULT 'Thiết bị chưa đặt tên',
    platform TEXT DEFAULT 'unknown',                       -- 'ios' | 'android' | 'desktop' | 'unknown'
    user_agent TEXT DEFAULT '',
    first_ip TEXT DEFAULT '',
    last_ip TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',                 -- 'active' | 'blocked' | 'pending'
    request_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_devices_status_key ON registered_devices(status, access_key_id);

CREATE TABLE IF NOT EXISTS access_audit_logs (
    log_id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_ip TEXT NOT NULL,
    device_id TEXT DEFAULT '',
    access_key_code TEXT DEFAULT '',
    path TEXT NOT NULL,
    action TEXT NOT NULL,                                  -- 'allowed' | 'ip_blocked' | 'device_limit' | 'device_blocked' | 'key_invalid'
    reason TEXT DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_access_audit_created ON access_audit_logs(created_at DESC, log_id DESC);
```

### Phương thức mới bắt buộc trên `EduMarkDatabase` (`database.py`)
- **Security Settings:** `get_security_settings() -> dict`, `save_security_settings(updates: dict) -> dict`, `reset_access_control_for_test() -> None`
- **IP Rules:** `save_ip_rule(rule: dict) -> dict`, `get_ip_rule(rule_id: str) -> dict | None`, `list_ip_rules(rule_type: str | None = None) -> list[dict]`, `increment_ip_rule_hit(rule_id: str) -> None`, `delete_ip_rule(rule_id: str) -> bool`
- **Access Keys:** `save_access_key(key_obj: dict) -> dict`, `get_access_key(key_id: str) -> dict | None`, `get_access_key_by_code(code: str) -> dict | None`, `list_access_keys() -> list[dict]` (kèm trường tính sẵn `active_device_count`), `delete_access_key(key_id: str) -> bool`
- **Devices:** `save_device(dev: dict) -> dict`, `get_device(device_id: str) -> dict | None`, `list_devices(status: str | None = None, access_key_id: str | None = None) -> list[dict]`, `count_active_devices(access_key_id: str | None = None) -> int`, `touch_device(device_id: str, client_ip: str, device_name: str = "", platform: str = "", user_agent: str = "") -> dict | None`, `delete_device(device_id: str) -> bool`, `delete_all_devices(access_key_id: str | None = None) -> int`
- **Audit Logs:** `log_access_audit(client_ip: str, path: str, action: str, reason: str = "", device_id: str = "", access_key_code: str = "") -> dict` (tự cắt giữ tối đa 1.000 dòng mới nhất), `list_access_audit_logs(limit: int = 100, action: str | None = None) -> list[dict]`, `clear_access_audit_logs() -> int`
- **Submissions & Data CRUD mở rộng:** `delete_submission(submission_id: str) -> bool`, `delete_submissions_bulk(submission_ids: list[str]) -> int`, `count_entities() -> dict` (trả số lượng `exams`, `submissions`, `gradebooks`, `ip_rules`, `access_keys`, `active_devices`, `total_devices`).

---

## 3. Hợp Đồng Header & Cookie Định Danh Client
| Kênh truyền | Tên | Mô tả |
| :--- | :--- | :--- |
| Header | `X-Device-Id` | Mã thiết bị `^[A-Za-z0-9._-]{6,80}$` (ưu tiên đọc trước cookie) |
| Cookie | `em_did` | Bản sao `device_id` để các thẻ `<img>` và link tải file tự gửi kèm |
| Header | `X-Device-Name` | Tên hiển thị thiết bị (URL-encoded hoặc ASCII/UTF-8 ngắn ≤ 80 ký tự) |
| Header | `X-Access-Key` | Mã truy cập do Admin cấp (vd `GV-TOAN-01`) |
| Cookie | `em_akey` | Bản sao `access_key` cho request tải trang/ảnh |
| Header | `X-Admin-Token` | Token quản trị viên (miễn trừ chặn IP/Device khi hợp lệ) |

---

## 4. Hợp Đồng REST API Mới (`backend/app/api/manage_routes.py` & `main.py`)

### 4.1. Cổng Tải App & Kiểm Tra Truy Cập Công Khai (Không cần `X-Admin-Token`)
| Method & Path | Response `200` chính | Ghi chú |
| :--- | :--- | :--- |
| `GET /install` | HTML `static/install.html` | Cổng tải & cài App `$0` cho iPhone, Samsung/Android, QR PC |
| `GET /static/icons/icon-{size}.png` | `image/png` (`180`, `192`, `512`) | Icon PNG thật cho iOS Home Screen, Android PWA & `.mobileconfig` |
| `GET /api/v1/access/check` | `{allowed, ip_allowed, device_allowed, client_ip, ip_check_mode, device_id, device_status, active_devices, max_devices, require_access_key, access_key_valid, error_code, message}` | Kiểm tra trạng thái IP + Thiết bị hiện tại (không tự động chiếm slot nếu `register=false`) |
| `POST /api/v1/access/register-device` | Body `{device_id, device_name?, platform?, access_key?}` → trả cùng cấu trúc `AccessCheckResponse` (`200` nếu được phép, `403` `E009`/`E010` nếu bị từ chối) | Đăng ký/kích hoạt thiết bị & gắn Mã truy cập |
| `GET /api/v1/app/install-info` | `{version, app_name, app_url, install_url, ios_profile_url, apk_download_url, local_apk_ready, local_apk_size_bytes, external_apk_url}` | Metadata cho trang `/install` và modal chia sẻ App |
| `GET /api/v1/app/ios-profile.mobileconfig` | `application/x-apple-aspen-config` (XML plist WebClip) | Cài App 1-chạm lên màn hình chính iPhone/iPad |
| `GET /api/v1/app/download/apk` | `FileResponse` (`application/vnd.android.package-archive`) nếu có APK trên đĩa, ngược lại `RedirectResponse(302)` tới `external_apk_url` (hoặc `404 E002` nếu cả hai đều trống) | Tải trực tiếp `EduMarkAI.apk` cho Samsung/Android |

### 4.2. API Quản Trị Bảo Mật, IP, Thiết Bị & CRUD Dữ Liệu (Bảo vệ bởi `_require_admin_guard`)
| Method & Path | Chức năng CRUD |
| :--- | :--- |
| `GET /api/v1/admin/overview` | Thống kê nhanh số lượng thực thể + `security_settings` + `caller_ip` + 10 log chặn gần nhất |
| `GET /api/v1/admin/security/settings` | Đọc cấu hình Check IP & Limit Device hiện hành |
| `PUT /api/v1/admin/security/settings` | Cập nhật `ip_check_mode`, `allow_loopback_bypass`, `device_limit_enabled`, `global_max_devices`, `require_access_key`, `require_device_approval`, `public_apk_url` (tự whitelist `caller_ip` nếu bật `whitelist` khi chưa có rule `allow`) |
| `GET /api/v1/admin/ip-rules` | Danh sách quy tắc IP/CIDR (`?rule_type=allow|block`) |
| `POST /api/v1/admin/ip-rules` | Tạo quy tắc IP/CIDR mới (`{ip_or_cidr, rule_type, label?, is_active?, expires_at?}`) — kiểm tra hợp lệ bằng `ipaddress` |
| `PATCH /api/v1/admin/ip-rules/{rule_id}` | Sửa `ip_or_cidr`, `rule_type`, `label`, `is_active`, `expires_at` |
| `DELETE /api/v1/admin/ip-rules/{rule_id}` | Xóa quy tắc IP |
| `GET /api/v1/admin/access-keys` | Danh sách Mã truy cập kèm `active_device_count` / `max_devices` |
| `POST /api/v1/admin/access-keys` | Tạo Mã truy cập mới (`{code?, owner_name, max_devices, allowed_cidr?, is_active?, expires_at?, note?}`; để trống `code` tự sinh `EM-XXXX-XXXX`) |
| `PATCH /api/v1/admin/access-keys/{key_id}` | Cập nhật `owner_name`, `max_devices`, `allowed_cidr`, `is_active`, `expires_at`, `note` |
| `DELETE /api/v1/admin/access-keys/{key_id}` | Xóa Mã truy cập (tùy chọn `revoke_devices=true` gỡ luôn thiết bị gắn mã đó) |
| `GET /api/v1/admin/devices` | Danh sách thiết bị (`?status=...&access_key_id=...`) |
| `POST /api/v1/admin/devices` | Thêm trước (pre-approve) thiết bị (`{device_id, device_name, platform?, status?, access_key_id?}`) |
| `PATCH /api/v1/admin/devices/{device_id}` | Sửa `device_name`, `status` (`active`/`blocked`/`pending`), `access_key_id` |
| `DELETE /api/v1/admin/devices/{device_id}` | Xóa/thu hồi thiết bị khỏi danh sách để giải phóng slot |
| `POST /api/v1/admin/devices/revoke-all` | Thu hồi toàn bộ thiết bị (hoặc theo `access_key_id`) |
| `GET /api/v1/admin/audit-logs` | Xem nhật ký kiểm tra IP / Device (`?limit=100&action=...`) |
| `DELETE /api/v1/admin/audit-logs` | Xóa sạch nhật ký truy cập |
| `POST /api/v1/admin/app/upload-apk` | Upload file `.apk` trực tiếp lên `backend/data/EduMarkAI.apk` để server tự phục vụ tải về |
| `PATCH /api/v1/submissions/{submission_id}` | CRUD Sửa bài nộp (`{student_name?, exam_id?, final_score?, teacher_note?, status?}`) |
| `DELETE /api/v1/submissions/{submission_id}` | CRUD Xóa 1 bài nộp khỏi SQLite + `SUBMISSION_DB` (`?delete_files=false|true`) |
| `POST /api/v1/submissions/bulk-delete` | CRUD Xóa hàng loạt bài nộp theo `{submission_ids: [...]}` |
| `PATCH /api/v1/gradebooks/{gradebook_id}` | CRUD Đổi tên / mã đề của sổ điểm Excel (`{name?, exam_id?}`) |
| `DELETE /api/v1/gradebooks/{gradebook_id}` | CRUD Xóa sổ điểm khỏi SQLite và xóa file `.xlsx` tương ứng |

---

## 5. Bảng Phân Loại Mã Lỗi & Hành Vi Caller

| HTTP | `error_code` | Tình huống | Hành vi bắt buộc của Caller (`index.html`, `mobile.html`, APK) |
| :---: | :---: | :--- | :--- |
| `400` | `E001` | IP/CIDR sai cú pháp, `max_devices < 1`, xóa đề `AUTO`, dữ liệu rỗng | Hiển thị thông báo lỗi màu đỏ ngay trên form đang thao tác |
| `404` | `E002` | Không tìm thấy `rule_id`, `device_id`, `key_id`, `submission_id`, `gradebook_id` | Làm mới danh sách bảng CRUD và báo mục không còn tồn tại |
| `403` | `E007` | Thiếu hoặc sai `X-Admin-Token` trên endpoint quản trị | Hiển thị ô nhập `Admin Token` và lưu vào `sessionStorage['edumark_admin_token']` |
| `403` | `E009` | Địa chỉ IP bị chặn bởi Blacklist hoặc không nằm trong Whitelist | Mở `#access-gate-modal` hiển thị rõ `client_ip` của máy + ô mở khóa Admin Token |
| `403` | `E010` | Vượt quá giới hạn thiết bị (`max_devices`), thiết bị bị `blocked`/`pending`, hoặc thiếu/sai `Access Key` | Mở `#access-gate-modal` hiển thị `device_id`, số lượng slot, ô nhập **Mã truy cập (`Access Key`)** và ô Admin Token |

---

## 6. DOM IDs Mới & Bất Biến
- **Bất biến:** Giữ nguyên toàn bộ `V06_IDS_INDEX` (104 IDs) và `V06_IDS_MOBILE` (41 IDs) trong `tests/test_v07_ui_theme.py`.
- **ID mới bắt buộc trên `index.html`:**
  - `btn-open-crud-manage`: Nút mở Trung tâm Quản trị trên Header
  - `crud-manage-modal`: Modal Trung tâm Quản trị CRUD 5 tab (`crud-tab-policy`, `crud-tab-ip`, `crud-tab-devices`, `crud-tab-data`, `crud-tab-install`)
  - `access-gate-modal`: Modal thông báo chặn IP / Giới hạn thiết bị & nhập Mã truy cập
- **ID mới bắt buộc trên `mobile.html`:**
  - `mob-install-btn`: Nút mở hướng dẫn/cài App trên Header Mobile
  - `mob-access-gate-modal`: Modal nhập Mã truy cập / báo chặn IP hoặc quá số thiết bị trên Mobile
