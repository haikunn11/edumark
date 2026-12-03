# SPEC-P02 — Trung Tâm Quản Trị CRUD (`manage_routes.py` + UI `#crud-manage-modal`)

> **Tier:** 🟠 | **Áp dụng cho:** `WP3` (`backend/app/api/manage_routes.py`) & `WP4` (`index.html`, `mobile.html`, `device-client.js`)

---

## 1. Backend CRUD Endpoints (`backend/app/api/manage_routes.py`)

### 1.1. Bảo vệ Quyền Quản Trị
- Dùng chung hàm `_require_admin_guard(x_admin_token)` từ `backend.app.api.routes`:
  - Khi `settings.ADMIN_API_TOKEN` có giá trị hoặc `settings.ENVIRONMENT != "local"`: bắt buộc header `X-Admin-Token` khớp 100%, sai trả `403 E007`.
  - Khi `ENVIRONMENT == "local"` và `ADMIN_API_TOKEN == ""`: cho phép thao tác trực tiếp để dev/chủ máy dùng ngay trên máy cá nhân.

### 1.2. Bảo Vệ Chống Tự Nhốt (`Auto-Whitelist Caller`)
- Tại `PUT /api/v1/admin/security/settings`:
  - Khi `ip_check_mode` được cập nhật thành `"whitelist"`, nếu tổng số rule `allow` đang active trong `ip_rules` bằng `0` (và `auto_whitelist_caller` mặc định là `True`), tự động tạo 1 `ip_rule` (`rule_type="allow"`, `ip_or_cidr=caller_ip`, `label="IP Quản trị viên (Tự động)"`) và trả kèm thông báo đã tự động thêm IP hiện tại.

### 1.3. Hoàn Thiện CRUD Nghiệp Vụ (`Submissions`, `Exams`, `Gradebooks`)
1. **`PATCH /api/v1/submissions/{submission_id}`:**
   - Cho phép sửa `student_name`, `exam_id`, `final_score` (kiểm tra `0 <= final_score <= total_points`), `teacher_note`, `status` (`approved` / `graded_draft` / `flagged_review`).
   - Đồng bộ cả SQLite `db.save_submission(record)` lẫn dict `SUBMISSION_DB[submission_id]`.
2. **`DELETE /api/v1/submissions/{submission_id}` (`?delete_files=false`):**
   - Bảo vệ bằng `_require_admin_guard`.
   - Nếu `delete_files=true`, xóa các file ảnh trang thuộc `submission_id` trong `settings.UPLOAD_DIR` một cách an toàn (chỉ trong thư mục `UPLOAD_DIR`).
   - Xóa khỏi SQLite và `SUBMISSION_DB.pop(submission_id, None)`.
3. **`POST /api/v1/submissions/bulk-delete`:**
   - Body `{ "submission_ids": ["sub_1", "sub_2"], "delete_files": false }`, bảo vệ bằng `_require_admin_guard`.
   - Trả `{ "status": "ok", "deleted_count": N }`.
4. **`PATCH /api/v1/gradebooks/{gradebook_id}` & `DELETE /api/v1/gradebooks/{gradebook_id}`:**
   - `PATCH`: đổi `name` và/hoặc `exam_id` trong `config_json` qua `db.save_gradebook(meta)`.
   - `DELETE` (bảo vệ bằng `_require_admin_guard`): xóa bản ghi SQLite và xóa file `.xlsx` tại `meta["file_path"]` nếu nằm trong thư mục dữ liệu của ứng dụng.

---

## 2. Module Client Định Danh & Access Gate (`backend/app/static/device-client.js`)
- Tự động khởi tạo & lưu bền vững:
  - `localStorage['edumark_device_id']` (dạng `dev_<random-hex-16>`), đồng bộ sang cookie `em_did`.
  - Phát hiện nền tảng (`detectPlatformSummary()`): phân biệt rõ `iPhone / iPad (iOS)`, `Samsung Android`, `Android`, `Windows PC`, `Mac`.
  - Đồng bộ `localStorage['edumark_access_key']` sang cookie `em_akey`.
- Bọc `window.fetch` cho mọi URL cùng origin bắt đầu bằng `/api/`:
  - Tự đính kèm `X-Device-Id`, `X-Device-Name`, `X-Access-Key` (nếu có), và `X-Admin-Token` (nếu `sessionStorage['edumark_admin_token']` đã nhập và header chưa đặt).
  - Nếu phản hồi trả về `403` với `detail.error_code` là `"E009"` hoặc `"E010"`: tự động mở modal `#access-gate-modal` (Desktop) hoặc `#mob-access-gate-modal` (Mobile) hiển thị nguyên nhân, IP máy, Mã thiết bị và ô nhập **Mã truy cập (`Access Key`)** / **Admin Token**.
- Hàm công khai trên `window.EduMarkAccess`:
  - `getDeviceId()`, `getAccessKey()`, `setAccessKey(code)`, `registerCurrentDevice()`, `openAccessGateModal(detail)`.

---

## 3. Giao Diện Trung Tâm Quản Trị CRUD (`#crud-manage-modal` trên `index.html`)
- Thiết kế chuẩn **Floating Cards** (tương thích cả chế độ Sáng và Tối, dùng bảng biến CSS `--tw-*` hiện có, không thêm `tailwind.config`).
- Gồm **1 thanh Admin Token chung ở trên cùng** (nếu server bật `requires_admin_token`) + **5 Tab chức năng**:
  1. **Chính sách (`crud-tab-policy`):**
     - Thẻ thống kê nhanh (Số đề thi, Bài đã chấm, Sổ điểm, Thiết bị đang hoạt động, Quy tắc IP).
     - Chuyển chế độ Check IP (`Tắt` / `Chặn theo Blacklist` / `Chỉ cho phép Whitelist`), hiển thị IP hiện tại của máy + nút 1-chạm **"+ Whitelist IP của tôi"**.
     - Công tắc bật **Giới hạn Thiết bị** + ô số lượng tối đa toàn hệ thống (`global_max_devices`) + công tắc **Bắt buộc Mã truy cập (`Access Key`)** + công tắc **Duyệt thiết bị mới thủ công**.
  2. **Quản lý IP (`crud-tab-ip`):**
     - Form thêm nhanh IP đơn hoặc CIDR (`Allow` / `Block`, Nhãn gợi nhớ, Hạn dùng tùy chọn).
     - Bảng danh sách quy tắc IP: sửa nhãn/loại, bật/tắt nhanh, xem số lần khớp (`hit_count`), xóa, kèm danh sách 15 dòng nhật ký truy cập mới nhất.
  3. **Thiết bị & Mã truy cập (`crud-tab-devices`):**
     - Khối trên: **CRUD Mã truy cập (`Access Keys`)** — Tạo mã cho giáo viên (Tên người dùng, Mã code tự sinh hoặc tự nhập, Giới hạn `N` máy, IP cố định tùy chọn), sửa giới hạn máy, khóa/mở, xóa mã.
     - Khối dưới: **CRUD Thiết bị (`Registered Devices`)** — Hiển thị tên máy, nền tảng (iPhone/Samsung/PC), IP cuối, số request, trạng thái (`Active` / `Pending` / `Blocked`), nút **Duyệt / Khóa / Đổi tên / Xóa thu hồi slot** và nút **Thu hồi toàn bộ**.
  4. **Dữ liệu (`crud-tab-data`):**
     - Sub-tab hoặc 3 bảng gọn cho **Bài đã chấm (`Submissions`)**, **Đề & Barem (`Exams`)**, **Sổ điểm (`Gradebooks`)**:
     - Tìm kiếm theo tên HS / mã đề, tick chọn nhiều bài nộp để **Xóa hàng loạt**, sửa nhanh Tên HS / Điểm chốt / Trạng thái duyệt, xóa đề cũ (trừ `AUTO`), đổi tên hoặc xóa sổ điểm `.xlsx`.
  5. **Cài App $0 (`crud-tab-install`):**
     - Mã QR trỏ thẳng tới `/install`, nút Copy link gửi qua Zalo, trạng thái file `EduMarkAI.apk` (kèm ô Upload file `.apk` mới hoặc dán link tải APK ngoài), nút tải thử `.mobileconfig` (iOS) và `.apk` (Samsung/Android).
