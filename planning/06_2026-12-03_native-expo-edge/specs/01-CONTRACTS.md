# 01-CONTRACTS — D1 Schema, On-Device SQLite & Edge Gateway JSON API (v1.0.0)

> **Tier:** 🔴 | **Hợp đồng bất biến giữa `edge-gateway/` (`WP1`) và `expo-app/` (`WP2`, `WP3`)**

---

## 1. Hợp Đồng Header Xác Thực Từ Mobile App Lên `edge-gateway`
| Header | Bắt buộc | Quy ước |
| :--- | :---: | :--- |
| `X-Device-Id` | Có | Sinh 1 lần duy nhất (`dev_<32-hex>`), lưu bền vững trong `expo-secure-store` (`edumark_device_id`) |
| `X-Device-Name` | Tùy chọn | Tên máy URL-encoded (VD `iPhone%2015%20(iOS)` hoặc `Samsung%20SM-S918B%20(Android)`) |
| `X-Device-Platform` | Tùy chọn | `'ios'` \| `'android'` \| `'unknown'` |
| `X-Access-Key` | Khi bật Key | Mã truy cập do Admin cấp (VD `GV-TOAN-01`, chuẩn hóa `.trim().toUpperCase()`) |
| `X-Admin-Token` | Cho `/v1/admin/*` | Mã bí mật của Chủ dự án (so sánh hằng thời gian chống timing attack) |

---

## 2. Schema Cloudflare D1 SQLite (`edge-gateway/schema.sql`)

```sql
CREATE TABLE IF NOT EXISTS security_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    ip_check_mode TEXT NOT NULL DEFAULT 'blacklist',      -- 'off' | 'blacklist' | 'whitelist'
    device_limit_enabled INTEGER NOT NULL DEFAULT 1,      -- Mặc định bật trên App Gateway!
    global_max_devices INTEGER NOT NULL DEFAULT 10,
    require_access_key INTEGER NOT NULL DEFAULT 0,
    require_device_approval INTEGER NOT NULL DEFAULT 0,
    ai_provider TEXT NOT NULL DEFAULT 'gemini',           -- 'gemini' | 'openai' | 'openrouter'
    ai_api_key_override TEXT DEFAULT '',                  -- Cho phép Admin đổi API Key ngay từ trong App!
    vision_model TEXT NOT NULL DEFAULT 'gemini-3-flash-preview',
    reasoning_model TEXT NOT NULL DEFAULT 'gemini-3-flash-preview',
    apk_download_url TEXT DEFAULT 'https://github.com/haikunn11/edumark/releases/download/latest-apk/EduMarkAI-Standalone.apk',
    expo_project_url TEXT DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ip_rules (
    rule_id TEXT PRIMARY KEY,
    ip_or_cidr TEXT NOT NULL,
    rule_type TEXT NOT NULL,                              -- 'allow' | 'block'
    label TEXT DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1,
    expires_at TEXT DEFAULT '',
    hit_count INTEGER NOT NULL DEFAULT 0,
    last_hit_at TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS access_keys (
    key_id TEXT PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    owner_name TEXT NOT NULL,
    max_devices INTEGER NOT NULL DEFAULT 2,
    allowed_cidr TEXT DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1,
    expires_at TEXT DEFAULT '',
    note TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS registered_devices (
    device_id TEXT PRIMARY KEY,
    access_key_id TEXT DEFAULT '',
    device_name TEXT NOT NULL DEFAULT 'Thiết bị di động',
    platform TEXT DEFAULT 'unknown',
    first_ip TEXT DEFAULT '',
    last_ip TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',                -- 'active' | 'blocked' | 'pending'
    request_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS access_audit_logs (
    log_id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_ip TEXT NOT NULL,
    device_id TEXT DEFAULT '',
    access_key_code TEXT DEFAULT '',
    path TEXT NOT NULL,
    action TEXT NOT NULL,
    reason TEXT DEFAULT '',
    created_at TEXT NOT NULL
);
```

---

## 3. Hợp Đồng REST JSON Của `edge-gateway`

### 3.1. Endpoints Công Khai & Kiểm Tra Cấp Phép
- `GET /health` → `{ status: "ok", service: "EduMark AI Edge Gateway", version: "1.0.0", ai_configured: boolean }`
- `GET /v1/access/check?register=false|true` → `200 OK`:
  ```json
  {
    "allowed": true,
    "ip_allowed": true,
    "device_allowed": true,
    "client_ip": "203.113.148.10",
    "ip_check_mode": "blacklist",
    "device_id": "dev_...",
    "device_status": "active",
    "active_devices": 1,
    "max_devices": 10,
    "device_limit_enabled": true,
    "require_access_key": false,
    "access_key_valid": true,
    "apk_download_url": "https://...",
    "expo_project_url": "",
    "error_code": "",
    "message": "Thiết bị hợp lệ."
  }
  ```
- `POST /v1/access/activate` (body `{ device_id, device_name, platform, access_key }`) → `200` nếu hợp lệ, `403` (`E009` IP bị chặn / `E010` quá số thiết bị, thiết bị bị khóa hoặc sai mã) hoặc `429` (`E010` thử sai quá 15 lần/phút).

### 3.2. Endpoints AI Chấm Bài Độc Lập (Đã đi qua Middleware Check IP + Limit Device)
- `POST /v1/ai/grade-submission`:
  - Body JSON:
    ```json
    {
      "pages": [{ "page_no": 1, "mime_type": "image/jpeg", "base64": "..." }],
      "rubric": null,
      "student_name_hint": ""
    }
    ```
    *(Nếu `rubric` là `null` hoặc `exam_id == "AUTO"`, tự chạy chế độ Auto-Rubric đa câu; nếu truyền `rubric` chuẩn `ExamRubric`, chấm bám sát từng tiêu chí của `rubric`)*.
  - Response `200` (`GradingPayload`):
    ```json
    {
      "detected_student_name": "Nguyễn Văn An",
      "extracted_questions": [
        {
          "question_id": "Câu 1",
          "question_text": "...",
          "confidence": 0.95,
          "lines": [
            { "line_no": 1, "page_no": 1, "raw_text": "2x + 4 = 10", "latex": "2x + 4 = 10", "line_type": "equation", "is_strikethrough": false, "confidence": 0.96 }
          ]
        }
      ],
      "math_verification": {
        "equations_checked": 2,
        "valid_transitions": 2,
        "invalid_transitions": 0,
        "issues": [],
        "summary": "..."
      },
      "question_results": [
        {
          "question_id": "Câu 1",
          "suggested_score": 2.0,
          "max_score": 2.0,
          "confidence_badge": "green",
          "needs_review": false,
          "review_reasons": [],
          "teacher_summary_comment": "...",
          "criteria_evaluations": [
            { "criterion_id": "C1", "name": "...", "earned_points": 2.0, "max_points": 2.0, "status": "passed", "feedback": "..." }
          ]
        }
      ],
      "ai_total_score": 2.0,
      "total_points": 2.0,
      "needs_teacher_review": false,
      "telemetry": { "ocr_ms": 1200, "grading_ms": 1500, "total_tokens": 2100, "model": "gemini-3-flash-preview" }
    }
    ```
- `POST /v1/ai/regrade-question`:
  - Body `{ question_id, lines, question_rubric? }` → Chạy lại Math Verifier + Agent 2 + `fitResultToMax` cho riêng 1 câu sau khi giáo viên sửa chữ OCR ngay trên App!
- `POST /v1/ai/extract-rubric`:
  - Body `{ exam_text?: string, pages?: [{ mime_type, base64 }], title?: string, grade?: number, total_points?: number }` → Trả về `ExamRubric` chuẩn để App lưu vào SQLite nội bộ điện thoại!

### 3.3. Endpoints Admin CRUD Từ Xa (`/v1/admin/*` — Bắt buộc `X-Admin-Token`)
- `GET /v1/admin/overview` → `{ caller_ip, counts, settings, ai_key_masked, recent_logs }`
- `GET /v1/admin/settings` & `PUT /v1/admin/settings` (cập nhật chính sách IP, Limit Device, đổi `ai_api_key_override`, `vision_model`, `apk_download_url`, `expo_project_url`; tự whitelist `caller_ip` khi bật `whitelist`)
- `GET /v1/admin/ip-rules`, `POST /v1/admin/ip-rules`, `PATCH /v1/admin/ip-rules/:ruleId`, `DELETE /v1/admin/ip-rules/:ruleId`
- `GET /v1/admin/access-keys`, `POST /v1/admin/access-keys`, `PATCH /v1/admin/access-keys/:keyId`, `DELETE /v1/admin/access-keys/:keyId`
- `GET /v1/admin/devices`, `POST /v1/admin/devices`, `PATCH /v1/admin/devices/:deviceId`, `DELETE /v1/admin/devices/:deviceId`, `POST /v1/admin/devices/revoke-all`
- `GET /v1/admin/audit-logs` & `DELETE /v1/admin/audit-logs`

---

## 4. Schema SQLite Nội Bộ Trên Điện Thoại (`expo-app/src/core/localDb.ts`)
Lưu trực tiếp trong bộ nhớ trong của iPhone / Samsung qua `expo-sqlite`:
- `local_exams` (`exam_id PRIMARY KEY`, `title`, `grade`, `total_points`, `questions_json`, `updated_at`) — tự seed `AUTO` và `TOAN9_01`.
- `local_submissions` (`submission_id PRIMARY KEY`, `exam_id`, `exam_title`, `student_name`, `status`, `ai_total_score`, `final_score`, `total_points`, `needs_teacher_review`, `teacher_note`, `page_uris_json`, `payload_json`, `created_at`, `updated_at`).

---

## 5. Bảng Mã Lỗi Chuẩn Hóa
| HTTP | `error_code` | Ý nghĩa | Hành vi bắt buộc của App (`expo-app`) |
| :---: | :---: | :--- | :--- |
| `400` | `E001` | Dữ liệu đầu vào không hợp lệ (IP/CIDR sai, ảnh rỗng, điểm ngoài khoảng `[0, max]`) | Hiện hộp thoại / banner thông báo rõ lỗi tiếng Việt |
| `404` | `E002` | Không tìm thấy bản ghi cần sửa/xóa | Làm mới danh sách trên màn hình |
| `403` | `E007` | Sai hoặc thiếu `X-Admin-Token` | Bật ô yêu cầu nhập lại `Admin Token` trên tab Quản trị |
| `403` | `E009` | Địa chỉ IP hiện tại bị chặn (`Blacklist` hoặc ngoài `Whitelist`) | Mở màn hình khóa truy cập hiện rõ `client_ip` + nút mở khóa cho Admin |
| `403` / `429` | `E010` | Quá giới hạn thiết bị (`max_devices`), thiết bị bị khóa, sai `Access Key`, hoặc thử sai quá nhiều lần | Mở màn hình nhập **Mã truy cập (`Access Key`)** kèm hiển thị `Device ID` để gửi cho Admin cấp quyền |
| `503` | `E008` | Chưa cấu hình `GEMINI_API_KEY` trên Gateway hoặc lỗi kết nối AI | Nhắc Admin cấu hình API Key trong tab Quản trị (hoặc bật chế độ Key cá nhân trên máy) |
