# SPEC-P01 — Serverless Edge Gateway (`edge-gateway/` — Cloudflare Worker + D1 `$0`)

> **Tier:** 🟠 | **Áp dụng cho:** `WP1` (`edge-gateway/**`)

---

## 1. Cấu Trúc Thư Mục `edge-gateway/`
```text
edge-gateway/
├── package.json              # Scripts: typecheck, test (node --test), deploy (wrangler deploy), d1:init
├── tsconfig.json
├── wrangler.toml             # Cấu hình Cloudflare Worker + binding DB (D1)
├── schema.sql                # DDL khởi tạo 5 bảng D1 SQLite
├── src/
│   ├── index.ts              # Fetch handler chính, CORS, Router, Global Error JSON Handler
│   ├── types.ts              # Env bindings (DB, ADMIN_API_TOKEN, GEMINI_API_KEY, OPENAI_API_KEY) & DTOs
│   ├── ip.ts                 # extractClientIp (CF-Connecting-IP > rightmost XFF), validateIpOrCidr, matchIpOrCidr (IPv4/IPv6 + mapped IPv6)
│   ├── access.ts             # evaluateAccess (Admin Bypass -> Rate-Limit -> IP Guard -> 2-Tier Device Limit + Bound Key Check)
│   ├── mathVerifier.ts       # Kiểm chứng tất định phương trình đại số / nghiệm / phép tính số học & fitResultToMax
│   ├── aiAgents.ts           # Swarm 2-Agent trên Fetch chuẩn: Agent 1 Vision OCR + Agent 2 Step/Auto Grader + Rubric Extractor (Gemini fallback chain & OpenAI/OpenRouter)
│   └── crud.ts               # Handlers cho toàn bộ /v1/admin/* (Settings, IP Rules, Access Keys, Devices, Audit Logs)
└── tests/
    └── gateway.test.mjs      # Bộ test tự động chạy bằng `node --test` trên SQLite D1 adapter giả lập trong RAM
```

---

## 2. Quy Tắc Kỹ Thuật Bắt Buộc Trên `edge-gateway`
1. **Không dùng thư viện Node ngoài khi chạy runtime:** Toàn bộ `src/*.ts` chỉ dùng Web Standard APIs (`fetch`, `Request`, `Response`, `URL`, `crypto.subtle`, `TextEncoder`) để chạy mượt 100% trên cả Cloudflare Workers lẫn Node.js `v24`!
2. **Trích xuất IP Chuẩn Biên Mạng (`src/ip.ts`):**
   - Ưu tiên số 1: `request.headers.get("CF-Connecting-IP")` (header do chính Cloudflare gán tại biên, client tuyệt đối không thể giả mạo!).
   - Dự phòng (khi chạy local dev `wrangler dev` hoặc test): duyệt ngược từ phải sang trái `X-Forwarded-For` chọn phần tử IP hợp lệ đầu tiên.
   - Hỗ trợ đầy đủ IPv4, IPv6, CIDR (`/24`, `/64`, `0.0.0.0/0`) và IPv4-mapped IPv6 (`::ffff:a.b.c.d`).
3. **Giới Hạn Thiết Bị 2 Tầng & Chống Lách (`src/access.ts`):**
   - Sanitize `device_id` (`^[A-Za-z0-9._-]{6,80}$` và cấm `".."`); nếu thiếu header tự suy diễn `anon_<sha256(ip|ua)[:16]>`.
   - Kiểm tra `bound_key`: nếu thiết bị đã gắn với một `access_key_id` mà mã đó bị khóa (`is_active=0`) hoặc hết hạn (`expires_at`), chặn cứng `403 E010` kể cả khi client bỏ header `X-Access-Key`!
   - Cưỡng chế thứ tự đăng ký `(created_at ASC, device_id ASC)` khi Admin giảm `global_max_devices` hoặc `max_devices`.
   - Chống Brute-Force: sai `Access Key` hoặc `Admin Token` ≥ 15 lần / 60s trên cùng `client_ip` → trả `429 E010` trong 60s và ghi 1 dòng `rate_limited` vào `access_audit_logs`.
4. **Swarm 2-Agent & `fitResultToMax` (`src/aiAgents.ts` & `src/mathVerifier.ts`):**
   - Ưu tiên khóa AI theo thứ tự: `security_settings.ai_api_key_override` (nếu Admin cài từ trong App) → `env.GEMINI_API_KEY` → `env.OPENAI_API_KEY`. Khi che khóa trên `/v1/admin/overview`, chỉ trả dạng `AIza...abcd` (`maskSecret`), tuyệt đối không trả khóa thô!
   - Chuỗi fallback model Gemini tự động khi gặp `429`/`503`/`404`: `gemini-3-flash-preview` → `gemini-3.1-flash-lite` → `gemini-3.1-flash-lite-preview`.
   - Mọi `QuestionGradingResult` từ LLM bắt buộc đi qua `fitResultToMax(res, maxScore)` để `suggested_score === round(sum(criteria.earned_points), 2)` và nằm trong `[0, maxScore]`.
