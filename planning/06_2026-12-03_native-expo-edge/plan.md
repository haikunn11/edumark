# Plan: EduMark AI v1.0.0 — Ứng Dụng Di Động Độc Lập (React Native Expo) & Serverless Edge Gateway ($0)

| Metadata | Giá trị |
| :--- | :--- |
| **Plan ID** | `06_2026-12-03_native-expo-edge` |
| **SemVer** | `v0.9.0` → `v1.0.0` |
| **Phân loại** | `MAJOR` (chuyển hướng kiến trúc sản phẩm chính từ Web/PWA sang **Native Mobile App độc lập** `expo-app/` + **Cloudflare Worker D1 Edge Gateway** `edge-gateway/`; giữ nguyên `backend/` để đối chiếu & bảo toàn 125 pytest cũ) |
| **Tạo lúc** | `2026-12-03T16:17:00+07:00` |
| **Tác giả** | Super Orchestrator + Chủ dự án |
| **Trạng thái** | 🔄 ĐÃ THAY THẾ BỞI `v1.2.0` (Chủ dự án chốt **Hướng 1** ngày `2026-12-04T12:11`: dọn bỏ `expo-app/` và `edge-gateway/` để hợp nhất 100% về 1 Backend Python duy nhất `backend/app/` nhằm khôi phục OpenCV, SymPy, tách xấp cả lớp `student_clusterer`, 2-Pass OCR, Sổ điểm Excel và KaTeX; giữ thư mục plan theo Path Invariant) |

---

## 📑 Bảng Trỏ Hồ Sơ SPEC (`specs/`)

| Thứ tự đọc | File SPEC | Phạm vi hợp đồng | Tier |
| :---: | :--- | :--- | :---: |
| 1 | [`specs/00-ARCHITECTURE.md`](specs/00-ARCHITECTURE.md) | Mục tiêu `G1`–`G5`, Non-goals, Bất biến kiến trúc App-First, Vùng cấm (Expo Go SDK) | 🔴 |
| 2 | [`specs/01-CONTRACTS.md`](specs/01-CONTRACTS.md) | Schema D1 SQLite & On-Device SQLite, REST Contracts `edge-gateway`, Mã lỗi | 🔴 |
| 3 | [`specs/SPEC-P01-edge-gateway.md`](specs/SPEC-P01-edge-gateway.md) | Cloudflare Worker + D1 (`$0`): Check IP (`CF-Connecting-IP`), Limit Device 2 tầng, Admin CRUD & Swarm 2-Agent AI Proxy | 🟠 |
| 4 | [`specs/SPEC-P02-expo-native-app.md`](specs/SPEC-P02-expo-native-app.md) | React Native Expo App (`expo-app/`): Chụp liên tiếp, Đối soát HITL, On-Device SQLite/Excel CRUD & Màn hình Admin CRUD | 🟠 |
| 5 | [`specs/SPEC-P03-zero-cost-release.md`](specs/SPEC-P03-zero-cost-release.md) | Xuất `EduMarkAI-Standalone.apk` cho Samsung (GitHub Actions) & Phát hành OTA `Expo Go` cho iPhone (`$0`) | 🟠 |
| 6 | [`specs/OPERATIONS.md`](specs/OPERATIONS.md) | Quy trình deploy Worker D1 miễn phí, `eas update` cho iPhone Expo Go & CI Build Release APK | 🟢 |
| 7 | [`specs/TESTING-ACCEPTANCE.md`](specs/TESTING-ACCEPTANCE.md) | Ma trận Unit/Integration Test (`edge-gateway` + `expo-app` + `pytest`), Cổng Debate 2 vòng & Exit Gates | 🔴 |

---

## 📊 Nhật Ký Quyết Định Có Mốc Thời Gian

### Quyết định đang hiệu lực
| # | Thời điểm | Quyết định | Lý do |
| :---: | :--- | :--- | :--- |
| 1 | `2026-12-03T15:39` | Chốt định hướng sản phẩm là **Mobile App độc lập**, không deploy Web/WebApp | Chủ dự án xác nhận đi theo hướng App cài trên máy thay vì nuôi server Web/PWA |
| 2 | `2026-12-03T16:15` | Chọn kiến trúc **Hướng A: React Native (Expo) + Cloudflare Workers & D1 SQLite (`$0`)** | Samsung có file `.apk` độc lập cài trực tiếp; iPhone mở Native 100% qua **Expo Go** (`$0`, không mất `$99/năm`, không hết hạn 7 ngày, không cần cắm cáp máy tính) |
| 3 | `2026-12-03T16:17` | Tách cổng kiểm soát truy cập & AI Proxy lên **Cloudflare Workers + D1 (`edge-gateway/`)** | D1 là SQLite đám mây bền vững miễn phí (`$0`, không cần thẻ Visa, không mất dữ liệu sau 15 phút ngủ đông như Cloud Run), có sẵn `CF-Connecting-IP` chuẩn xác cho Check IP và giấu kín `GEMINI_API_KEY` khỏi file `.apk` |
| 4 | `2026-12-03T16:17` | Chỉ sử dụng các gói chuẩn nằm trong **Expo Go SDK** (`expo-image-picker`, `expo-image-manipulator`, `expo-sqlite`, `expo-secure-store`, `expo-crypto`, `expo-file-system`, `expo-sharing`, `expo-clipboard`, `react-native-safe-area-context`, `xlsx`) | Bất biến sống còn để dự án mở trực tiếp trong **Expo Go** trên iPhone mà không bị lỗi thiếu custom native module (gỡ `expo-camera` thừa & chặn `RECORD_AUDIO`/`SYSTEM_ALERT_WINDOW` tránh Samsung Auto Blocker) |
| 6 | `2026-12-03T17:25` | Vá đồng thuận 2 vòng Debate (`DEFAULT_GATEWAY_URL = ''`, `mock_demo` Offline, ảnh bền vững `edumark_pages/` rebase container iOS, 2-tier rate-limit, ký Release `.apk` thật) | Chống Subdomain Takeover, không mất ảnh bài làm khi App Store cập nhật Expo Go trên iPhone, không vượt trần 10ms CPU Cloudflare Free Tier, và không dính `CN=Android Debug` trên Samsung |
| 5 | `2026-12-03T16:17` | Lưu lịch sử Đề thi & Bài đã chấm ngay trong **SQLite nội bộ điện thoại (`expo-sqlite`)** | Giáo viên xem lại bài chấm, sửa điểm, xuất Excel gửi Zalo siêu tốc ngay trên máy kể cả khi mất mạng; không tốn dung lượng lưu trữ đám mây |

### Quyết định bị thay thế
| # | Thời điểm | Quyết định cũ | Thay bằng | Lý do |
| :---: | :--- | :--- | :--- | :--- |
| 1 | `v0.5.0`–`v0.9.0` | Đóng gói Capacitor WebView mỏng (`mobile-app/`) chuyển hướng về FastAPI Web Server (`Cloud Run` / `Render`) & cài WebClip `.mobileconfig` / PWA | Ứng dụng gốc **React Native Expo (`expo-app/`)** chạy độc lập trên máy + **Serverless Edge Gateway (`edge-gateway/`)** chỉ làm nhiệm vụ Check IP, Limit Device, Admin Policy & AI Proxy | Chủ dự án không đi hướng Web/WebApp; Cloud Run đòi bật Billing và mất SQLite khi cold-start |

---

## 👷 Phân Công Work Packages & Model Tier

| WP | Phạm vi công việc | Thư mục / File sở hữu (cô lập tuyệt đối) | Tier | Phụ thuộc |
| :--- | :--- | :--- | :---: | :---: |
| **WP1** | **Serverless Edge Gateway (`edge-gateway/`):** D1 Schema, Check IP (`CF-Connecting-IP`/CIDR), Limit Device 2 tầng, Rate-Limit, Admin CRUD API & Swarm 2-Agent AI Proxy + Test Suite | `edge-gateway/**` | 🟠 | SPEC |
| **WP2** | **Expo App Core & Data Layer (`expo-app/` nền tảng):** Khởi tạo Expo SDK TypeScript, `expo-sqlite` On-Device CRUD, `expo-secure-store` Device ID, Math Verifier + `fitResultToMax`, Excel `.xlsx` Exporter & Gateway Client + Core Tests | `expo-app/package.json`, `expo-app/app.json`, `expo-app/eas.json`, `expo-app/tsconfig.json`, `expo-app/src/core/**`, `expo-app/src/services/**`, `expo-app/tests/**` | 🟠 | SPEC |
| **WP3** | **Expo App Native Screens (`expo-app/` UI 5 màn hình):** Chụp & Chấm liên tiếp, Đối soát HITL, Kho Đề & Bài chấm CRUD, Trung tâm Admin CRUD (IP/Device/Access Keys) & Cài đặt/Chia sẻ | `expo-app/App.tsx`, `expo-app/index.ts`, `expo-app/src/theme/**`, `expo-app/src/components/**`, `expo-app/src/screens/**`, `expo-app/assets/**` | 🟠 | WP2 |
| **WP4** | **CI Build Standalone Release APK & Scripts (`$0` Samsung + iPhone Expo Go):** Workflow `.github/workflows/build-expo-apk.yml` + script kiểm định tương thích Expo Go | `.github/workflows/build-expo-apk.yml`, `scripts/verify_expo_go_compat.mjs` | 🟠 | WP2, WP3 |
| **WP5** | **Debate Đa Góc Nhìn 2 Vòng + Thẩm Định Đối Kháng + Vá Đồng Thuận & Test Toàn Cục** | Kiểm định chéo `edge-gateway/` + `expo-app/` + `tests/` | 🔴 | WP1..WP4 |
| **WP6** | **Đồng Bộ Não Bộ `brain4agent/` (Ma trận 6 điểm + 2 file Mở rộng Cấu trúc `project-intro.md`, `-data-architecture.md`) & SemVer `1.0.0`** | `brain4agent/**`, `README.md`, `backend/app/core/config.py` | 🟢 | WP5 |

---

## ✅ Checklist Thực Thi

- [x] **WP1:** Hoàn thành `edge-gateway/` (Cloudflare Worker + D1 Check IP, Limit Device, Admin CRUD, Swarm 2-Agent AI Proxy) + Unit Tests PASS
- [x] **WP2:** Hoàn thành tầng Core & Services của `expo-app/` (On-Device SQLite, SecureStore Device ID, Math Verifier, Excel Exporter, API Client) + Unit Tests PASS
- [x] **WP3:** Hoàn thành trọn bộ 5 màn hình Native trong `expo-app/` (`TypeScript tsc --noEmit` 0 lỗi)
- [x] **WP4:** Hoàn thành `.github/workflows/build-expo-apk.yml` (tự xuất `EduMarkAI-Standalone.apk`) & `verify_expo_go_compat.mjs` PASS
- [x] **WP5:** Chạy **Debate 2 vòng** + vá toàn bộ điểm đồng thuận + vượt qua toàn bộ bộ test (`edge-gateway` 19/19, `expo-app` 15/15, `verify_expo_go_compat` PASS, `pytest` 125/125)
- [x] **WP6:** Đồng bộ `brain4agent/` (gồm cả `project-intro.md` & `-data-architecture.md`) lên chuẩn `v1.0.0`
