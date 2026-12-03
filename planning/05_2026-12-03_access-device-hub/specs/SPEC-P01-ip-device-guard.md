# SPEC-P01 — Luồng Check IP & Giới Hạn Thiết Bị (`access_control.py` + Middleware)

> **Tier:** 🟠 | **Áp dụng cho:** `WP1` (`backend/app/services/access_control.py`) & `WP3` (`backend/app/main.py`)

---

## 1. Trích Xuất Địa Chỉ IP Chuẩn Xác (`extract_client_ip`)
```python
def extract_client_ip(request: Request) -> str:
```
1. Nếu `settings.TRUST_PROXY_HEADERS` là `True`:
   - Đọc `X-Forwarded-For`: tách theo dấu `,`, lọc bỏ chuỗi rỗng, lấy **phần tử cuối cùng** (`parts[-1]`) — đây là IP do Cloud Run / Reverse Proxy gắn, chống client tự bịa phần tử đầu.
   - Nếu không có `X-Forwarded-For`, thử `X-Real-IP` (strip).
2. Fallback sang `request.client.host` (nếu có) hoặc `"127.0.0.1"`.
3. Chuẩn hóa IPv4-mapped IPv6 (ví dụ `::ffff:192.168.1.10` → `192.168.1.10`).

---

## 2. Chuẩn Hóa & Đối Chiếu IP / CIDR (`validate_ip_or_cidr`, `match_ip_or_cidr`)
- Dùng `ipaddress.ip_network(raw.strip(), strict=False)`:
  - Nếu người dùng nhập IP đơn `203.113.148.5` → chuẩn hóa lưu gọn `'203.113.148.5'` (hoặc `/32`, `/128` tương đương).
  - Nếu người dùng nhập CIDR `192.168.1.0/24` → lưu chuẩn `'192.168.1.0/24'`.
  - Nếu sai cú pháp → ném `ValueError("Địa chỉ IP hoặc dải CIDR không hợp lệ")`.
- Hàm `is_loopback_ip(ip_str: str) -> bool`: trả `True` cho `"testclient"`, `"localhost"`, hoặc `ip_address(ip_str).is_loopback` (`127.0.0.1`, `::1`).
- Quy tắc có `expires_at` nhỏ hơn `datetime.now(timezone.utc).isoformat()` được coi là **hết hiệu lực** (bỏ qua khi xét duyệt).

---

## 3. Thuật Toán Xét Duyệt Truy Cập (`evaluate_access`)

Đầu vào:
- `client_ip: str`
- `device_id: str` (lấy từ `X-Device-Id`, fallback cookie `em_did`; nếu cả hai trống và `device_limit_enabled=True` thì sinh `anon_<sha256(f"{client_ip}|{user_agent}")[:16]>`)
- `access_key_code: str` (lấy từ `X-Access-Key`, fallback cookie `em_akey`, chuẩn hóa `.strip().upper()`)
- `device_name: str`, `platform: str`, `user_agent: str`
- `is_admin_bypass: bool` (True khi `X-Admin-Token` khớp `settings.ADMIN_API_TOKEN` và token không rỗng)
- `register_if_allowed: bool` (True trong Middleware và `POST /access/register-device`; False trong `GET /access/check` khi chỉ thăm dò)

Thứ tự xét duyệt tất định:
1. **Admin Bypass:** Nếu `is_admin_bypass == True` → trả ngay `allowed=True` (vẫn trả kèm `client_ip`, `device_id` để hiển thị).
2. **Bước A — Check IP (`ip_check_mode`):**
   - Nếu `allow_loopback_bypass == True` và `is_loopback_ip(client_ip)` → `ip_allowed = True` (TRỪ KHI trong `ip_rules` có rule `block` khớp đích danh `127.0.0.1` / `testclient` để phục vụ unit test kiểm chứng chặn IP ngay trên `TestClient`!).
   - Nếu `ip_check_mode == "off"` → `ip_allowed = True`.
   - Nếu `ip_check_mode == "blacklist"`:
     - Duyệt các rule `is_active=1` và chưa hết hạn có `rule_type == "block"`. Nếu khớp `client_ip` → tăng `hit_count`, trả `allowed=False, error_code="E009", http_status=403`.
   - Nếu `ip_check_mode == "whitelist"`:
     - Nếu khớp bất kỳ rule `block` đang bật → chặn `403 E009` trước (Block ưu tiên hơn Allow).
     - Ngược lại phải khớp ít nhất 1 rule `allow` đang bật; nếu không khớp → trả `allowed=False, error_code="E009", http_status=403`.
3. **Bước B — Kiểm Tra Mã Truy Cập & Giới Hạn Thiết Bị:**
   - Nếu `device_limit_enabled == False` VÀ `require_access_key == False`:
     - Nếu client có gửi `device_id` thật (`dev_...`) và `register_if_allowed=True`: nếu thiết bị đã tồn tại trong DB với `status == "blocked"` thì vẫn chặn `403 E010` ("Thiết bị này đã bị Quản trị viên khóa"); nếu không bị khóa thì nhẹ nhàng cập nhật `last_seen_at`/`last_ip` (telemetry thiết bị) và cho qua `allowed=True`.
   - Khi `require_access_key == True` HOẶC client chủ động gửi `access_key_code`:
     - Tra `db.get_access_key_by_code(access_key_code)`:
       - Nếu `require_access_key == True` mà thiếu mã hoặc mã không tồn tại / `is_active == 0` / hết hạn → chặn `403 E010` (`reason="key_invalid"`, message tiếng Việt rõ ràng).
       - Nếu mã có `allowed_cidr` không rỗng mà `client_ip` không khớp `allowed_cidr` → chặn `403 E009` ("Mã truy cập này chỉ được phép sử dụng tại dải IP đã đăng ký").
   - Khi `device_limit_enabled == True` (hoặc đang dùng `access_key` hợp lệ):
     - Xác định hạn mức áp dụng:
       - Nếu có `access_key` hợp lệ → `effective_max = access_key["max_devices"]`, phạm vi đếm `scope_key_id = access_key["key_id"]`.
       - Ngược lại → `effective_max = settings_row["global_max_devices"]`, phạm vi đếm toàn cục `scope_key_id = None`.
     - Kiểm tra `existing_dev = db.get_device(device_id)`:
       - Nếu `existing_dev` tồn tại:
         - `status == "blocked"` → chặn `403 E010` (`device_blocked`).
         - `status == "pending"` → chặn `403 E010` (`device_pending`: "Thiết bị đang chờ Quản trị viên phê duyệt").
         - Nếu `access_key` đổi sang mã mới hợp lệ và `existing_dev["access_key_id"] != scope_key_id`: kiểm tra số thiết bị active của mã mới `< effective_max` trước khi chuyển mã; nếu đầy → chặn `403 E010`.
         - Hợp lệ → `touch_device(...)` và cho qua `allowed=True`.
       - Nếu `existing_dev` chưa tồn tại:
         - Đếm `active_count = db.count_active_devices(scope_key_id)`.
         - Nếu `active_count >= effective_max` → chặn `403 E010` (`device_limit`, message nêu rõ `active_count/effective_max`).
         - Nếu còn chỗ và `register_if_allowed == True`:
           - Nếu `require_device_approval == True`: tạo thiết bị với `status = "pending"` rồi trả `403 E010` báo chờ duyệt.
           - Nếu `require_device_approval == False`: tạo thiết bị với `status = "active"` và trả `allowed=True`.

---

## 4. Tích Hợp Middleware (`AccessGuardMiddleware` trong `main.py`)
- Đường dẫn **LUÔN BỎ QUA** (Exempt Paths) để tải giao diện, icon, cài App và tự kiểm tra:
  - `/health`, `/api/v1/health`
  - `/install`, `/favicon.ico`
  - `/static/*`
  - `/api/v1/access/check`, `/api/v1/access/register-device`
  - `/api/v1/app/*` (để người dùng tải App / `.mobileconfig` / `.apk` trước rồi vào App mới kiểm tra quyền dùng)
  - `/api/v1/admin/*` (vì các route này đã tự bảo vệ bằng `_require_admin_guard` — đảm bảo Admin luôn gọi được API quản trị để cứu hộ kể cả khi IP/Device đang bị khóa!).
- Đường dẫn HTML (`/`, `/app`, `/mobile`):
  - **Kiểm tra IP** ở tầng Middleware nếu IP bị chặn rõ ràng? Lưu ý: để trải nghiệm người dùng thân thiện nhất (không hiện trang JSON thô trên trình duyệt điện thoại), cho phép tải vỏ HTML `/`, `/app`, `/mobile` rồi script `device-client.js` gọi ngay `/api/v1/access/register-device` để hiển thị `#access-gate-modal` đẹp mắt tiếng Việt; trong khi **MỌI API nghiệp vụ `/api/v1/*`** (chấm bài, đọc đề, tải danh sách, xuất Excel...) đều bị `AccessGuardMiddleware` chặn cứng ở Backend với JSON `403` (`E009` / `E010`)! Không ai có thể gọi API tốn tiền AI hoặc lấy dữ liệu khi bị chặn IP / quá số thiết bị.
