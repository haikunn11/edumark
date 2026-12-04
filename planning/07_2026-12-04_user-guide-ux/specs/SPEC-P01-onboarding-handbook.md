# SPEC-P01 — Onboarding 5 Bước, Cẩm Nang Tra Cứu A–Z & Trải Nghiệm Khởi Động Nhanh

> **Tier:** 🟠

---

## 1. Nút Trợ Giúp Thường Trực Trên `AppHeader.tsx`
- Bổ sung prop `onPressHelp: () => void` và `showHelpDot?: boolean` vào `AppHeaderProps`.
- Hiển thị nút **`❓`** kích thước `34x34` bo góc `11px` ngay bên trái nút đổi giao diện Sáng/Tối (`☀️`/`🌙`).
- Khi `showHelpDot === true` (người dùng chưa hoàn tất/xác nhận Onboarding), hiển thị chấm cam nhỏ (`colors.accent`) ở góc trên phải nút `❓`.

## 2. Modal `UserGuideModal.tsx` (3 Tab Tương Tác)
- Tôn trọng tuyệt đối Safe Area (`useSafeAreaInsets` cho tai thỏ / Dynamic Island iPhone & thanh điều hướng Samsung) và `KeyboardAvoidingView` khi gõ ô tìm kiếm.
- **Tab 1 — `✨ Lộ trình` (5 bước trực quan):**
  1. **Bước 1 — Khởi động 0đ trong 5 giây:** Giải thích 3 chế độ Cổng AI (`Chấm thử Offline`, `Khóa Gemini cá nhân`, `Edge Gateway của trường`) + nút nổi bật **"🧪 Thử Ngay Bài Mẫu Đã Chấm Sẵn (1 chạm)"**.
  2. **Bước 2 — 📸 Chụp & Chấm liên tiếp (1–10 trang):** Giải thích chế độ `AI Auto` vs `Barem cố định`, mẹo chụp thẳng/đủ sáng, tự bỏ qua dòng học sinh gạch xóa và tính điểm bước dưới theo Error Propagation.
  3. **Bước 3 — 📝 Đối soát 1-1 & Chốt điểm:** Giải thích huy hiệu `🟢 Xanh` / `🟡 Vàng` / `🔴 Đỏ`, thanh cảnh báo lệch điểm, sửa dòng chữ OCR để **Chấm lại riêng 1 câu**, ghi đè điểm & bấm **Duyệt bài**.
  4. **Bước 4 — 📚 Kho bài, Tạo Barem AI & Xuất Excel Zalo:** Quản lý đề thi/bài chấm lưu sẵn trên máy (xem được cả khi mất mạng) và xuất file `.xlsx` gửi Zalo/VnEdu.
  5. **Bước 5 — 🛡️ Quản trị IP, Giới hạn Thiết bị & Chia sẻ App `$0`:** Cách dùng `Admin Token` để khóa IP (`Whitelist`/`Blacklist`), cấp `Access Key` giới hạn số máy cho từng giáo viên và gửi link cài App miễn phí cho iPhone (`Expo Go`) + Samsung (`.apk`).
  - Chân modal có thanh chấm tiến độ (`1/5`..`5/5`), nút `← Trước`, `Tiếp theo →` (ở bước 5 đổi thành `Hoàn tất & Bắt đầu ✨`), và trên mỗi thẻ có nút phụ nhảy thẳng tới màn hình tương ứng.
- **Tab 2 — `📖 Cẩm nang A–Z`:**
  - Ô tìm kiếm tức thì (hỗ trợ gõ không dấu: `"gach xoa"`, `"xuat excel"`, `"ip"`, `"ma key"`, `"auto blocker"`...) + dải chip lọc danh mục (`Tất cả`, `Bắt đầu`, `Chụp & AI`, `Đối soát`, `Kho & Excel`, `Bảo mật & Cài App`).
  - Danh sách câu hỏi/tình huống đóng mở (Accordion) kèm hướng dẫn từng bước và nút `"Mở màn hình này →"`. Bao gồm cả bảng giải nghĩa dễ hiểu các mã `E007`, `E008`, `E009`, `E010` và cách tắt tạm *Samsung Auto Blocker*.
- **Tab 3 — `🚀 Bắt đầu nhanh` (Checklist Tân Thủ Tự Động):**
  - Đọc dữ liệu thật từ SQLite cục bộ (`listLocalExams`, `listLocalSubmissions`) và trạng thái kết nối Cổng AI để hiển thị thanh phần trăm hoàn thành (`0%` → `100%`) cho 4 mốc đầu tiên của giáo viên mới:
    1. Bật Cổng AI (hoặc Chế độ Chấm thử Offline)
    2. Xem hoặc tạo Đề thi / Barem chấm
    3. Có bài chấm đầu tiên (chụp thật hoặc nạp bài mẫu)
    4. Đối soát & bấm **Duyệt (`APPROVED`)** chốt điểm bài đầu tiên

## 3. Thẻ Khởi Động Nhanh Trên `CaptureScreen.tsx`
- Khi `pages.length === 0`, hiển thị một thẻ gọn đẹp phía trên cùng (hoặc ẩn đi khi giáo viên bấm `"Ẩn mẹo"` — lưu qua `saveCaptureTipsHidden(true)`, có thể bật lại từ Cẩm nang):
  - 3 quy tắc vàng chụp bài nét (`Đặt phẳng đủ sáng`, `Gạch ngang rõ dòng bỏ`, `Đánh số trang nếu nhiều tờ`).
  - 2 nút hành động nhanh: **`📖 Xem hướng dẫn 5 bước`** và **`🧪 Mở bài chấm mẫu`**.
