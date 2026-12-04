# OPERATIONS — Hướng Dẫn Khởi Chạy & Vận Hành App + Edge Gateway ($0)

> **Tier:** 🟢

---

## 1. Triển Khai Cổng Ngầm `edge-gateway` Lên Cloudflare Workers + D1 (`$0`, Không Cần Thẻ Thanh Toán)
Chỉ làm 1 lần duy nhất (mất ~2 phút):
```powershell
cd "d:\dự án ma\edumark\edge-gateway"
npm install
npx wrangler login
npx wrangler d1 create edumark-access-db
# Điền database_id vừa sinh vào wrangler.toml, sau đó khởi tạo bảng SQLite D1:
npx wrangler d1 execute edumark-access-db --remote --file=schema.sql
# Cài khóa bí mật Admin & Gemini trên đám mây Cloudflare (không lộ trong APK):
npx wrangler secret put ADMIN_API_TOKEN
npx wrangler secret put GEMINI_API_KEY
# Phát hành cổng API lên mạng biên Cloudflare toàn cầu ($0):
npx wrangler deploy
```
Sau khi lệnh `wrangler deploy` trả về địa chỉ `https://edumark-edge-gateway.<ten-ban>.workers.dev`, anh dán địa chỉ này vào `DEFAULT_GATEWAY_URL` trong `expo-app/src/core/config.ts` (hoặc đổi trực tiếp ngay trong tab **Thiết bị** của App)!

---

## 2. Chạy Thử & Phát Hành Mobile App (`expo-app/`)
### A. Test ngay lập tức trên iPhone / Samsung bằng Expo Go (cùng mạng hoặc Tunnel):
```powershell
cd "d:\dự án ma\edumark\expo-app"
npm install
npx expo start --tunnel
```
Mở app **Expo Go** trên iPhone quét mã QR hiện trên màn hình là chạy ngay!

### B. Đẩy bản chính thức lên đám mây Expo cho người dùng iPhone mở mọi lúc mọi nơi (`$0`):
```powershell
cd "d:\dự án ma\edumark\expo-app"
npx eas-cli login
npx eas-cli init
npx eas-cli update --branch production --message "EduMark AI v1.0.0"
```

### C. Xuất file cài `EduMarkAI-Standalone.apk` cho Samsung (`$0`):
- Tự động: mỗi lần `git push` nhánh `main` (hoặc bấm **Run workflow** `Build Standalone Expo Android APK` trên GitHub), GitHub Actions tự xuất file **`EduMarkAI-Standalone.apk`** gắn thẳng vào GitHub Releases (`latest-apk`)!

---

## 3. Kế Hoạch Rollback & Cứu Hộ
- **Anti-Lockout:** Nếu Admin bật nhầm `Whitelist` IP trên App rồi đổi mạng 4G, chỉ cần mở tab **Quản trị** trong App (có lưu sẵn `Admin Token` trong Keychain/Keystore) → vượt mọi rào cản IP/Device và bấm **"+ Whitelist IP hiện tại của tôi"**.
- **Rollback OTA iPhone:** Chạy lại `npx eas-cli update --branch production` từ commit ổn định trước đó.
