# SPEC-P03 — Phân Phối App $0 Cho Samsung (`.apk` Độc Lập) & iPhone (`Expo Go` OTA)

> **Tier:** 🟠 | **Áp dụng cho:** `WP4` (`.github/workflows/build-expo-apk.yml`, `expo-app/eas.json`, `scripts/verify_expo_go_compat.mjs`)

---

## 1. Quy Trình Xuất File `EduMarkAI-Standalone.apk` Miễn Phí 100% Trên GitHub Actions
- Không phụ thuộc hạn mức xếp hàng của EAS Build Cloud (vốn giới hạn số lượt build miễn phí/tháng), ta dựng workflow **`.github/workflows/build-expo-apk.yml`** tự build hoàn toàn miễn phí không giới hạn trên máy chủ `ubuntu-latest` của GitHub Actions:
  1. Cài đặt Node.js 20, Java 17 (Temurin) và Android SDK + Gradle Cache.
  2. Chạy `npm ci` và `node ../scripts/verify_expo_go_compat.mjs` để kiểm định dự án sạch lỗi TypeScript & tương thích Expo Go.
  3. Chạy `npx expo prebuild --platform android --clean` để sinh project Android gốc hoàn chỉnh chứa toàn bộ JS bundle & tài nguyên bên trong APK (chạy độc lập 100% offline UI!).
  4. Tạo keystore ký Release chuẩn V2/V3 (hoặc dùng `EXPO_ANDROID_KEYSTORE_BASE64` từ GitHub Secret nếu có; fallback sinh release keystore tự động để không bao giờ gãy CI) và chạy `./gradlew assembleRelease`!
  5. Đóng gói file `EduMarkAI-Standalone.apk` lên cả **GitHub Actions Artifact** lẫn **GitHub Releases (`tag: latest-apk`)**!
- Người dùng **Samsung / Android** chỉ cần bấm link tải `EduMarkAI-Standalone.apk` gửi qua Zalo là cài thành App độc lập ngay lập tức (`$0`, không tốn `$25` CH Play).

---

## 2. Quy Trình Phát Hành Lên iPhone Qua `Expo Go` (`$0`, Vĩnh Viễn Không Hết Hạn)
- Cấu hình sẵn `expo-app/app.json` và `expo-app/eas.json` với `updates` & `runtimeVersion: { "policy": "sdkVersion" }`.
- Chủ dự án chỉ cần chạy 2 lệnh miễn phí 1 lần trên máy tính:
  ```powershell
  cd expo-app
  npx eas-cli login
  npx eas-cli update --branch production --message "Release EduMark AI v1.0.0"
  ```
- Người dùng **iPhone**:
  1. Lên App Store tải ứng dụng chính hãng **Expo Go** (`$0`).
  2. Đăng nhập tài khoản thành viên được cấp và bấm chọn **EduMark AI** → chạy Native 100% toàn màn hình, không bao giờ hết hạn 7 ngày, không cần cắm cáp máy tính!
  3. Mọi quyền sử dụng thực tế (ai được chấm bài, từ IP nào, tối đa mấy máy iPhone/Samsung) đều bị khóa chặt bởi `edge-gateway` (Check IP + Limit Device)!

---

## 3. Bộ Kiểm Tra Tương Thích Expo Go Tự Động (`scripts/verify_expo_go_compat.mjs`)
- Kiểm tra tự động `expo-app/package.json` và mã nguồn `expo-app/src/**`:
  1. Mọi dependency không nằm trong danh mục cho phép của Expo Go SDK + pure JS allowlist sẽ bị báo ĐỎ ngay lập tức.
  2. Quét cấm import các module Node.js (`fs`, `path`, `net`, `tls`, `child_process`) trong `expo-app/src/**`.
  3. Chạy `npx tsc --noEmit` trong `expo-app/` đảm bảo 0 lỗi kiểu dữ liệu TypeScript.
