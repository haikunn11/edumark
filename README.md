# EduMark AI — Ứng Dụng Di Động Chấm Bài Tự Luận Viết Tay Thông Minh (`v1.1.0`)

> **🎯 Mục tiêu cuối cùng (North Star):** Mở **App** → **Chụp bài làm viết tay của học sinh** → **Nhìn trọn vẹn 100% dữ liệu chữ viết tay** → **Chấm bài chuẩn xác**.

Ứng dụng di động gốc **React Native + Expo SDK 58 (`expo-app/`)** kết hợp **Serverless Cloudflare Worker + D1 SQLite Edge Gateway (`edge-gateway/`)**, vận hành theo kiến trúc **Swarm 2-Agent (Vision OCR + Reasoning Grader) + Deterministic Math Verifier + On-Device SQLite + Human-in-the-Loop**.

---

## 🌟 Điểm Nổi Bật Ở `v1.1.0` (Kiến Trúc App Độc Lập — Chi Phí `$0`)

1. **Onboarding Lần Đầu Tự Động, Cẩm Nang Tra Cứu A–Z & Bài Chấm Mẫu 1-Chạm (`v1.1.0`):**
   - Lần đầu mở App tự động đón người dùng bằng **Lộ trình 5 bước trực quan**; nút **`❓`** trên thanh tiêu đề mở lại **Cẩm nang 3 tab** (`Lộ trình 5 bước`, `Cẩm nang A–Z` tìm kiếm tiếng Việt không dấu, `Checklist Tân thủ`) bất cứ lúc nào.
   - Bấm **`🧪 Nạp Bài Mẫu & Xem Đối Soát Ngay (1 chạm)`** nạp tức thì 1 tờ bài làm Đại số 9 viết tay minh họa (có câu đúng, dòng gạch xóa đỏ và lỗi lan truyền) vào màn Đối soát mà không cần có sẵn bài giấy hay mạng.
2. **Cài App `$0` trên cả iPhone & Samsung (Không tốn phí App Store `$99/năm` hay CH Play `$25`):**
   - **Samsung / Android:** Tải và cài trực tiếp gói **`EduMarkAI-Standalone.apk`** độc lập (tự động build bằng Node 24 & ký chứng chỉ Release thật trên GitHub Actions `build-expo-apk.yml`, chặn quyền thừa `RECORD_AUDIO`/`SYSTEM_ALERT_WINDOW` tránh cảnh báo Samsung Auto Blocker).
   - **iPhone / iPad:** Cài **Expo Go** miễn phí từ App Store rồi quét QR mở thẳng bản Native 100% của EduMark AI (không hết hạn sau 7 ngày, không cần máy Mac hay cắm cáp).
   - **Chấm thử ngay lập tức 0 cấu hình:** Tích hợp sẵn **Chế độ Chấm thử Offline (`mock_demo`)**, hoặc dán **Gemini API Key cá nhân miễn phí**, hoặc kết nối **Edge Gateway của trường/nhóm**.
2. **Kiểm Soát Truy Cập Trên Edge (`edge-gateway/` — Cloudflare Worker + D1 SQLite `$0`):**
   - **Check IP chuẩn xác:** Đọc `CF-Connecting-IP`, hỗ trợ `off` / `blacklist` / `whitelist`, IP đơn & dải CIDR IPv4/IPv6, chống tự khóa Admin (`X-Admin-Token` Anti-Lockout).
   - **Limit Device 2 tầng:** Giới hạn tổng số máy toàn hệ thống (`global_max_devices`) và giới hạn riêng theo từng **Mã truy cập (`Access Key`)** cấp cho giáo viên, kèm Rate-Limit 2 tầng (`10 lần sai/máy/60s`, `60 lần sai/IP/60s`).
3. **Trung Tâm Quản Trị CRUD Toàn Diện Ngay Trong App:**
   - **CRUD dữ liệu trên máy (`DataCrudScreen` + `expo-sqlite`):** Tạo/sửa/xóa Đề thi & Barem (hoặc trích xuất Barem bằng AI từ ảnh chụp tờ đề), tìm kiếm/sửa điểm/duyệt/xóa lẻ/xóa hàng loạt Bài chấm, xuất bảng điểm `.xlsx` gửi Zalo 1 chạm.
   - **CRUD bảo mật từ xa (`AdminHubScreen` -> `/v1/admin/*`):** Quản lý Chính sách bảo mật, Quy tắc IP, Mã truy cập (`Access Key`), Thiết bị đăng ký (Duyệt/Khóa/Xóa/Thu hồi toàn bộ) và Nhật ký truy cập (`Audit Logs`).

---

## 📁 Cấu Trúc Dự Án

```text
edumark/
├── expo-app/                        # [CHÍNH v1.0.0] Ứng dụng React Native 0.88 + Expo SDK 58 (iOS Expo Go & Android APK)
│   ├── App.tsx                      # SafeAreaProvider Shell + 5 Tab điều hướng
│   ├── app.json & eas.json          # Cấu hình gói vn.edumark.ai & EAS Update OTA
│   ├── src/
│   │   ├── core/                    # types.ts, config.ts, deviceIdentity.ts (SecureStore), localDb.ts (SQLite)
│   │   ├── services/                # mathVerifier.ts, imagePrep.ts, excelExporter.ts, gatewayClient.ts
│   │   ├── components/              # AppHeader.tsx, AccessGateModal.tsx
│   │   └── screens/                 # CaptureScreen, ReviewScreen, DataCrudScreen, AdminHubScreen, AccessShareScreen
│   └── tests/core.test.ts           # 15 bài kiểm thử Core & Regression
├── edge-gateway/                    # [EDGE v1.0.0] Cloudflare Workers + D1 SQLite ($0, không cần thẻ tín dụng)
│   ├── wrangler.toml & schema.sql   # Cấu hình Worker + 5 bảng D1 SQLite
│   ├── src/                         # index.ts, ip.ts, access.ts, crud.ts, aiAgents.ts, mathVerifier.ts
│   └── tests/gateway.test.ts        # 19 bài kiểm thử tích hợp D1 SQLite
├── scripts/
│   ├── verify_expo_go_compat.mjs    # Cổng kiểm định tương thích Expo Go SDK & TypeScript
│   └── gen_android_keystore.mjs     # Công cụ sinh khóa ký Release APK bền vững
├── .github/workflows/
│   └── build-expo-apk.yml           # GitHub Actions tự xuất EduMarkAI-Standalone.apk
├── backend/                         # Backend FastAPI tham chiếu (v0.1 → v0.9, bảo toàn 125/125 pytest)
├── tests/                           # Bộ 125 bài pytest của backend Python
├── planning/                        # Hồ sơ thiết kế Spec-First (01 → 06_2026-12-03_native-expo-edge)
└── brain4agent/                     # Bộ nhớ Não Bộ Đa Tầng V5.2
```

---

## 🚀 Hướng Dẫn Chạy & Triển Khai Nhanh (`$0`)

### 1. Mở App trực tiếp trên iPhone (qua Expo Go) & Samsung
```powershell
cd expo-app
npm install
npx expo start --tunnel
```
- **Trên iPhone:** Tải ứng dụng **Expo Go** miễn phí trên App Store → mở Camera iPhone quét mã QR hiển thị trên màn hình terminal để vào thẳng App Native.
- **Trên Samsung / Android:** Tải file **`EduMarkAI-Standalone.apk`** từ mục **GitHub Releases (`latest-apk`)** của repo để cài độc lập, hoặc quét mã QR bằng Expo Go.

### 2. Triển khai Cổng Bảo Mật & AI (`edge-gateway/` lên Cloudflare miễn phí `$0`)
```powershell
cd edge-gateway
npx wrangler login
npx wrangler d1 create edumark-access-db
# Dán database_id nhận được vào edge-gateway/wrangler.toml, sau đó khởi tạo bảng:
npx wrangler d1 execute edumark-access-db --remote --file=./schema.sql
npx wrangler secret put ADMIN_API_TOKEN
npx wrangler secret put GEMINI_API_KEY
npx wrangler deploy
```
Sau khi nhận được URL `https://edumark-edge-gateway.<ten-cua-anh>.workers.dev`, mở tab **🔑 Thiết bị** trên App để dán URL này vào (hoặc truyền vào ô `default_gateway_url` khi bấm chạy GitHub Action `Build Standalone Expo Android APK`).

### 3. Chạy Toàn Bộ Kiểm Thử Tự Động
```powershell
node --test edge-gateway/tests/gateway.test.ts
node --test expo-app/tests/core.test.ts
node scripts/verify_expo_go_compat.mjs
python -m pytest tests/ -n 4 -q
```
