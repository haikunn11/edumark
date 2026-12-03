# OPERATIONS — Triển Khai, Biến Môi Trường & Khôi Phục Khẩn Cấp (v0.9.0)

> **Tier:** 🟢

---

## 1. Biến Môi Trường Mới (`.env.example`)
```ini
# URL tải file APK dự phòng khi chạy trên Cloud Container không đính kèm dist/
PUBLIC_APK_DOWNLOAD_URL=https://github.com/haikunn11/edumark/releases/download/latest-apk/EduMarkAI.apk

# Tin tưởng header X-Forwarded-For / X-Real-IP từ Cloud Run / Reverse Proxy (true | false)
TRUST_PROXY_HEADERS=true
```

---

## 2. Thứ Tự Triển Khai (`Deployment Order`)
1. Chạy kiểm thử toàn diện local: `python -m pytest tests/ -v` (đảm bảo 100% pass, 0 skip).
2. Khởi động server local kiểm tra `/`, `/app`, `/install` và Trung tâm Quản trị `#crud-manage-modal`.
3. Khi cần phát hành bản APK mới lên GitHub Release miễn phí: push thay đổi lên GitHub hoặc bấm **Run workflow** `Build EduMark AI Android APK` → tự động cập nhật tag `latest-apk`.
4. Khi deploy lên Google Cloud Run: giữ nguyên biến `ADMIN_API_TOKEN` để khóa toàn bộ `/api/v1/admin/*`; có thể tải file `EduMarkAI.apk` trực tiếp lên qua tab **Cài App $0** của Trung tâm Quản trị hoặc dùng link GitHub Release.

---

## 3. Runbook Chống Tự Khóa (`Anti-Lockout Recovery`)
- **Tình huống:** Admin bật `ip_check_mode = "whitelist"` hoặc `device_limit_enabled = true` rồi đổi mạng Wi-Fi/4G khiến IP mới bị chặn (`403 E009` / `E010`).
- **Cách mở khóa ngay trên giao diện (không cần SSH/CLI):**
  1. Trên hộp thông báo chặn `#access-gate-modal` (ở `/` hoặc `/app`), bấm **"Mở khóa bằng Admin Token"**.
  2. Nhập `ADMIN_API_TOKEN` → trình duyệt lưu vào `sessionStorage` và tự động vượt qua lớp chặn nhờ bất biến `B2`.
  3. Mở **Quản trị CRUD → Chính sách** và bấm **"+ Whitelist IP của tôi"** hoặc tăng `global_max_devices`.

---

## 4. Kế Hoạch Rollback
- Schema SQLite chỉ **THÊM BẢNG MỚI** (`CREATE TABLE IF NOT EXISTS`), không sửa cột bảng cũ (`exams`, `submissions`, `gradebooks`, `provider_accounts`), nên rollback code về `v0.8.2` (`cc8de5c`) hoàn toàn tương thích 100% với file `edumark.db` hiện có mà không cần migrate ngược.
