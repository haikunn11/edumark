# 00-ARCHITECTURE — EduMark AI Native Mobile App & Serverless Edge Gateway (v1.0.0)

> **Tier:** 🔴 | **Kiến trúc App-First (`expo-app/` + `edge-gateway/`), tốn `$0` vận hành và `$0` phân phối lên Samsung + iPhone**

---

## 1. Thứ Tự Đọc Bắt Buộc
1. `00-ARCHITECTURE.md` (file này)
2. `01-CONTRACTS.md` (hợp đồng API `edge-gateway`, D1 Schema, On-Device SQLite Schema, Error Codes)
3. `SPEC-P01-edge-gateway.md` (Cloudflare Worker + D1 Serverless Gateway)
4. `SPEC-P02-expo-native-app.md` (Ứng dụng gốc React Native Expo 5 màn hình)
5. `SPEC-P03-zero-cost-release.md` (Phân phối `.apk` độc lập cho Samsung & `Expo Go` OTA cho iPhone)
6. `OPERATIONS.md` & `TESTING-ACCEPTANCE.md`

---

## 2. Mục Tiêu Kiến Trúc (`Goals`)
- **G1 — Native Standalone Mobile App (`Zero Web Server Dependency`):** Toàn bộ giao diện, chụp ảnh liên tiếp, xoay/nén ảnh trên máy, lưu trữ Đề thi & Lịch sử Bài chấm (`expo-sqlite`), đối soát sửa dòng OCR, và xuất file Excel `.xlsx` chia sẻ qua Zalo hoạt động **100% bên trong App điện thoại**, không phụ thuộc bất kỳ Web Server HTML nào.
- **G2 — Luồng Check IP Chuẩn Biên Mạng (`Edge IP Guard`):** Kiểm tra IP thật từ `CF-Connecting-IP` (Cloudflare Edge) hoặc `X-Forwarded-For` rightmost hop, hỗ trợ `off` / `blacklist` / `whitelist` kèm IP đơn và dải CIDR IPv4/IPv6, chống giả mạo, có bất biến Anti-Lockout cho Admin.
- **G3 — Giới Hạn Thiết Bị 2 Tầng Bền Vững (`Persistent 2-Tier Device Limit`):** Định danh phần cứng/ứng dụng lưu trong **iOS Keychain / Android Keystore (`expo-secure-store`)**, đối chiếu trên **Cloudflare D1 SQLite bền vững** (không bao giờ mất dữ liệu khi ngủ đông) theo cả hạn mức toàn cục (`global_max_devices`) lẫn hạn mức từng **Mã truy cập (`Access Key`)**.
- **G4 — Quản Trị CRUD Trực Tiếp Ngay Trong App (`In-App CRUD Manage`):**
  1. **On-Device CRUD (Dữ liệu chấm bài):** Tạo/Đọc/Sửa/Xóa lẻ/Xóa hàng loạt Bài đã chấm (`submissions`) và Đề thi & Barem (`exams`), xuất Excel.
  2. **Remote Admin CRUD (Bảo mật & Thiết bị):** Ngay trong tab **Quản trị** của App (mở bằng `Admin Token`), chủ dự án quản lý trọn vòng đời Chính sách IP, Quy tắc IP/CIDR, Mã truy cập (`Access Keys`), Thiết bị đã đăng ký (`Devices`), Nhật ký chặn và cấu hình `GEMINI_API_KEY` trên Edge Gateway.
- **G5 — Phân Phối App `$0` Cho Cả Samsung & iPhone:**
  - **Samsung / Android:** Xuất file **`EduMarkAI-Standalone.apk`** (Release signed) qua GitHub Actions — người dùng tải về cài trực tiếp thành App độc lập (`$0`, vĩnh viễn).
  - **iPhone / iOS:** Tương thích 100% **Expo Go** chuẩn trên App Store — người dùng tải Expo Go miễn phí và mở dự án EduMark AI chạy Native 60fps (`$0`, không hết hạn 7 ngày, không cần cắm máy tính, cập nhật OTA tức thì qua `eas update`).

---

## 3. Non-Goals
- Không triển khai giao diện Web HTML hay PWA trên `edge-gateway` (`edge-gateway` chỉ trả JSON API gọn nhẹ `< 2 KB`).
- Không cài đặt bất kỳ native library ngoài danh mục chuẩn của **Expo Go** (như `react-native-vision-camera` hay `react-native-fs` thuần) để không làm hỏng khả năng chạy trực tiếp trong **Expo Go** trên iPhone.

---

## 4. Các Bất Biến Kiến Trúc (`Invariants`)
- **B1 — Bất biến Tương thích Expo Go 100%:** Mọi package trong `expo-app/package.json` bắt buộc thuộc danh sách Expo SDK chính thức được đóng gói sẵn trong ứng dụng **Expo Go** hoặc là thư viện JavaScript/TypeScript thuần (`xlsx`). Kiểm chứng tự động bằng `scripts/verify_expo_go_compat.mjs`.
- **B2 — Bất biến Bảo mật Khóa AI (`Zero Secret In APK`):** Không bao giờ nhúng cứng `GEMINI_API_KEY` hay `OPENAI_API_KEY` của chủ dự án vào mã nguồn `expo-app/`. Khóa chính nằm trên `edge-gateway` (biến secret của Cloudflare Worker hoặc cấu hình Admin bảo mật trong D1); chỉ gọi AI sau khi request đã vượt qua cổng **Check IP + Limit Device**. (App vẫn cho phép người dùng tự nhập API Key cá nhân ở chế độ *Tự dùng Key riêng* nếu muốn chạy offline không cần Gateway).
- **B3 — Bất biến Swarm 2-Agent + Kiểm toán Toán học + `fitResultToMax`:** Giữ trọn vẹn triết lý cốt lõi của EduMark AI:
  1. **Agent 1 (Vision OCR):** Đọc trung thực toàn bộ chữ viết tay trên 1..10 trang, gắn cờ gạch xóa (`is_strikethrough`), đọc tên học sinh đầu trang, không tự sửa sai hộ học sinh.
  2. **Math Verifier:** Kiểm chứng tất định tính tương đương biểu thức đại số & phép tính trước khi chấm.
  3. **Agent 2 (Reasoning Grader) + `fitResultToMax`:** Bỏ qua dòng `is_strikethrough`, hỗ trợ Error Propagation, kẹp cứng `suggested_score = Σ criteria` trong đoạn `[0, max_score]` (không bao giờ sinh điểm vượt barem!).
- **B4 — Bất biến Anti-Lockout & Chống Brute-Force:** `X-Admin-Token` hợp lệ luôn vượt qua khóa IP & khóa Thiết bị; bật `Whitelist` tự động thêm IP của Admin nếu chưa được bao phủ; sai `Access Key` hoặc `Admin Token` ≥ 15 lần / 60 giây trên cùng IP bị khóa tạm `429` và ghi Audit Log.
- **B5 — Bảo toàn Tài sản Hiện có:** Giữ nguyên thư mục `backend/` và `tests/` (`125/125 pytest` XANH) không bị phá vỡ.

---

## 5. Vùng Cấm (`Forbidden Zones`)
1. **CẤM dùng API Node.js (`fs`, `path`, `crypto` của Node, `Buffer` toàn cục không polyfill) bên trong `expo-app/src/`:** Hermes engine trên điện thoại không có Node stdlib; dùng `expo-file-system`, `expo-crypto`, `expo-secure-store`.
2. **CẤM dùng thư viện npm nặng hoặc Node-specific bên trong `edge-gateway/`:** Cloudflare Workers chạy chuẩn Web Fetch/WinterCG (`crypto.subtle`, `Request`, `Response`, `D1Database`) — viết TypeScript thuần 0 runtime dependency ngoài để deploy miễn phí siêu nhẹ `< 50 KB`.
3. **CẤM tạo file rác ngoài root repo:** Mọi file của App nằm gọn trong `expo-app/`, mọi file của Gateway nằm gọn trong `edge-gateway/`.
