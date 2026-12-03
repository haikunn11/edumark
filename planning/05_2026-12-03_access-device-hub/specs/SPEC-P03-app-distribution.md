# SPEC-P03 — Phân Phối & Tải App Miễn Phí $0 Cho iPhone + Samsung (`app_distributor.py` + `/install`)

> **Tier:** 🟠 | **Áp dụng cho:** `WP1` (`backend/app/services/app_distributor.py`), `WP2` (`install.html`, `manifest.json`, `sw.js`, `mobile-app/www/index.html`, `build-apk.yml`)

---

## 1. Giải Quyết Triệt Để Bài Toán "Tải App Không Tốn Tiền CH Play / App Store"

| Hệ điều hành | Rào cản của Kho App trả phí | Giải pháp `$0` triển khai trong EduMark AI v0.9.0 |
| :--- | :--- | :--- |
| **iPhone / iPad (iOS)** | App Store thu `$99/năm` (~2.5 triệu/năm); sideload `.ipa` miễn phí (AltStore/Sideloadly) bị Apple thu hồi sau mỗi **7 ngày** và cần cáp cắm máy tính. | **Kép 2 phương thức Vĩnh Viễn (`$0`, không hết hạn):**<br>1. **Hồ sơ App iOS (`.mobileconfig` WebClip):** Bấm 1 nút tải hồ sơ cấu hình Apple chuẩn, tạo icon **EduMark AI** ngoài màn hình chính, mở tràn viền (`FullScreen=true`), bật đủ Camera sau.<br>2. **Safari PWA Chuẩn:** Bổ sung bộ icon PNG thật (`180x180`) + `<link rel="apple-touch-icon">` để chọn *Chia sẻ → Thêm vào MH chính* ra icon sắc nét như App gốc. |
| **Samsung / Android** | Google Play thu `$25` + bắt buộc **20 tester thử nghiệm liên tục 14 ngày** mới duyệt public; máy Samsung mới (One UI 6+) có **Auto Blocker** cảnh báo file `.apk` lạ. | **Kép 2 phương thức Linh Hoạt (`$0`, cài ngay trong 10 giây):**<br>1. **Cài Web App PWA 1-chạm (`beforeinstallprompt`):** Bấm nút *"Cài App Ngay"* trên Chrome / Samsung Internet → cài thành App thật trong ngăn kéo ứng dụng, **không bị Samsung Auto Blocker chặn**.<br>2. **Tải trực tiếp `EduMarkAI.apk`:** Tải thẳng từ server (`/api/v1/app/download/apk` hoặc GitHub Release `latest-apk`), kèm hướng dẫn minh họa 2 bước tắt tạm *Tự động chặn (Auto Blocker)* cho máy Samsung. |
| **Zalo / Messenger** | Người Việt thường gửi link cài qua Zalo; trình duyệt nhúng trong Zalo chặn cài PWA & chặn tải `.mobileconfig`. | Trang `/install` tự nhận diện `Zalo` / `FBAN` / `FBAV` trong `User-Agent` và hiện ngay hộp chỉ dẫn nổi bật: *"Bấm dấu `⋯` góc phải trên → Mở bằng trình duyệt (Safari / Chrome)"*. |

---

## 2. Đặc Tả `backend/app/services/app_distributor.py`
1. **`ensure_pwa_icons(static_dir: str) -> dict[int, str]`:**
   - Dùng `Pillow` (`PIL.Image`, `ImageDraw`, `ImageFont`) vẽ tự động bộ 3 icon PNG sắc nét nền xanh `#3382BF` bo góc chuẩn, chữ `E` trắng đậm + tia sáng cam `#F6AF2F` đặc trưng EduMark AI ở kích thước `180x180`, `192x192`, `512x512` lưu vào `backend/app/static/icons/icon-{size}.png` nếu chưa tồn tại.
2. **`generate_ios_mobileconfig(base_origin: str, app_title: str = "EduMark AI") -> bytes`:**
   - Dùng `plistlib.dumps(..., fmt=plistlib.FMT_XML)` tạo file cấu hình Apple Configuration Profile hợp lệ:
     - `PayloadType`: `"Configuration"`, `PayloadVersion`: `1`
     - `PayloadIdentifier`: `"vn.edumark.ai.webclip.profile"`
     - `PayloadUUID`: UUID tất định theo `base_origin` (`uuid.uuid5(uuid.NAMESPACE_URL, base_origin)`) để cài đè mượt không nhân đôi icon!
     - `PayloadDisplayName`: `"EduMark AI — Ứng dụng Chấm Bài"`
     - `PayloadDescription`: `"Cài đặt biểu tượng ứng dụng EduMark AI toàn màn hình lên iPhone/iPad (Miễn phí, an toàn, có thể gỡ bất kỳ lúc nào)."`
     - `PayloadContent`: mảng 1 phần tử kiểu `"com.apple.webClip.managed"`:
       - `URL`: `f"{base_origin.rstrip('/')}/app?from=ios_profile"`
       - `Label`: `app_title`
       - `Icon`: raw bytes của `icon-180.png` (`plistlib` tự mã hóa `<data>` Base64 chuẩn Apple!)
       - `FullScreen`: `True`
       - `IsRemovable`: `True`
       - `Precomposed`: `True`
3. **`resolve_apk_status(base_origin: str) -> dict`:**
   - Kiểm tra lần lượt:
     1. `os.path.join(data_dir, "EduMarkAI.apk")` (file Admin upload qua CRUD UI)
     2. `os.path.join(project_root, "dist", "EduMarkAI.apk")` (file build sẵn local `3.49 MB`)
   - Trả về `{ "local_apk_ready": bool, "local_apk_path": str, "local_apk_size_bytes": int, "external_apk_url": str, "apk_download_url": f"{base_origin}/api/v1/app/download/apk" }`.

---

## 3. Đặc Tả Cổng Cài Đặt `/install` (`backend/app/static/install.html`)
- Nạp đúng chuẩn v0.7: `<script src="https://cdn.tailwindcss.com"></script>` rồi `<script src="/static/theme.js"></script>` rồi `<link rel="stylesheet" href="/static/theme.css">`, `<script src="/static/device-client.js"></script>`. **Cấm đặt `tailwind.config` inline.**
- Giao diện tự động chọn tab theo thiết bị đang mở (`iPhone/iPad`, `Samsung / Android`, `Máy tính / QR`), nhưng vẫn cho phép người dùng bấm chuyển xem tab khác:
  - **Cảnh báo In-App Browser (`#inapp-browser-banner`):** Tự hiện khi mở trong Zalo / Messenger / Facebook / TikTok kèm nút Copy Link nhanh.
  - **Khối iPhone / iPad (`#install-panel-ios`):**
    - Cách 1 (Khuyên dùng — 1 chạm): Nút **"Tải Hồ Sơ Cài Đặt iPhone (.mobileconfig)"** trỏ tới `/api/v1/app/ios-profile.mobileconfig` + 3 bước ngắn gọn (*1. Bấm Cho phép → 2. Mở Cài đặt iPhone > Đã tải về hồ sơ → 3. Bấm Cài đặt*).
    - Cách 2 (Không qua Cài đặt): Hướng dẫn trực quan trên Safari (*1. Bấm nút Chia sẻ `[↑]` dưới đáy Safari → 2. Cuộn chọn "Thêm vào Màn hình chính" → 3. Bấm Thêm*).
  - **Khối Samsung / Android (`#install-panel-android`):**
    - Cách 1 (Khuyên dùng cho Samsung — Không bị Auto Blocker chặn): Nút **"Cài App Ngay (1 chạm)"** kích hoạt `deferredInstallPrompt.prompt()` trên Chrome / Samsung Internet (nếu trình duyệt đã cài hoặc chưa bắn event thì hiện hướng dẫn *Bấm dấu `⋮` góc phải trình duyệt → Thêm vào màn hình chính / Cài đặt ứng dụng*).
    - Cách 2 (File APK truyền thống): Nút **"Tải file EduMarkAI.apk"** (`/api/v1/app/download/apk`, hiện dung lượng MB nếu có sẵn) + hộp mở rộng **"Máy Samsung báo 'Tự động chặn (Auto Blocker)'? Xem cách mở trong 5 giây"** (*Cài đặt → Bảo mật và quyền riêng tư → Tự động chặn → Tắt tạm thời → Cài xong bật lại*).
  - **Khối Máy tính / Chia sẻ QR (`#install-panel-qr`):**
    - Hiển thị mã QR lớn trỏ tới `window.location.origin + '/install'` để giáo viên khác giơ camera iPhone hoặc Samsung lên quét là vào thẳng trang cài!
  - **Khối Kiểm tra Kết nối & Mã truy cập (`#install-access-status`):**
    - Hiển thị xanh/đỏ trạng thái IP & Thiết bị hiện tại từ `/api/v1/access/check` và nút **"Mở App Chấm Bài Ngay (`/app`)"**.

---

## 4. Nâng Cấp Launcher APK (`mobile-app/www/index.html`) & CI (`build-apk.yml`)
- Trong `mobile-app/www/index.html`:
  - Tự sinh `edumark_device_id` lưu `localStorage` và thêm ô nhập **Mã truy cập (tùy chọn)** nếu server bật giới hạn thiết bị theo mã; truyền `?from=apk&did=<device_id>&akey=<access_key>` khi mở `/app` để WebView nhận lại đúng `device_id` & `access_key` của APK! (Trên `device-client.js`, nếu URL có `?did=...` hoặc `?akey=...`, lưu ngay vào `localStorage` & cookie rồi xóa query nhạy cảm khỏi thanh địa chỉ bằng `history.replaceState`).
- Trong `.github/workflows/build-apk.yml`:
  - Thêm `permissions: contents: write` và bước phát hành tự động `EduMarkAI.apk` lên GitHub Release tag `latest-apk` (`softprops/action-gh-release@v2`) khi chạy trên nhánh chính hoặc `workflow_dispatch`, giúp link `https://github.com/haikunn11/edumark/releases/download/latest-apk/EduMarkAI.apk` luôn có bản mới nhất hoàn toàn miễn phí!
