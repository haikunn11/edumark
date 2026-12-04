# SPEC-P02 — Ứng Dụng Di Động Độc Lập React Native Expo (`expo-app/`)

> **Tier:** 🟠 | **Áp dụng cho:** `WP2` & `WP3` (`expo-app/**`)

---

## 1. Danh Sách Dependencies Chuẩn Expo Go (Cấm Vượt Rào)
Chỉ cài đặt các gói sau trong `expo-app/package.json` để đảm bảo **100% mở thẳng được trong Expo Go trên iPhone** VÀ **build thẳng ra `.apk` độc lập trên Samsung**:
- Core: `expo`, `react`, `react-native`, `expo-status-bar`
- Phần cứng & Lưu trữ chuẩn Expo SDK:
  - `expo-camera` / `expo-image-picker` (chụp ảnh bài thi liên tiếp & chọn nhiều ảnh từ thư viện)
  - `expo-image-manipulator` (nén/thu gọn chiều dài tối đa `1600px` JPEG `0.82` & xoay ảnh `90°` ngay trên điện thoại)
  - `expo-sqlite` (lưu bền vững `local_exams` và `local_submissions` ngay trên máy)
  - `expo-secure-store` + `expo-crypto` (sinh & cất giữ `edumark_device_id`, `edumark_access_key`, `edumark_admin_token` trong iOS Keychain / Android Keystore)
  - `expo-file-system` + `expo-sharing` (xuất bảng điểm Excel `.xlsx` và mở bảng chia sẻ gốc của iOS/Samsung bắn thẳng qua Zalo)
  - `expo-clipboard` (sao chép nhanh Mã thiết bị, Mã truy cập, Tin nhắn mời cài App)
- Pure JS: `xlsx` (sinh file Excel `.xlsx` chuẩn nhiều cột trên Hermes engine, 0 native code).

---

## 2. Thiết Kế Thị Giác (Floating Cards Native Theme)
Chuyển thể hệ màu **Floating Cards** sang React Native `StyleSheet` (`src/theme/colors.ts`):
- Nền chính: `#DCE4EC`, Thẻ nổi (`Card`): `#FFFFFF` bo góc `20px` đổ bóng mềm, Chữ chính: `#0F172A`, Chữ phụ: `#475569`, Xanh chủ đạo: `#3382BF`, Cam nhấn: `#F6AF2F`, Xanh duyệt: `#10B981`, Đỏ cảnh báo: `#E11D48`. Hỗ trợ chuyển đổi Sáng / Tối ngay trong App!

---

## 3. Đặc Tả 5 Màn Hình Chính (`src/screens/`)
1. **📸 Tab 1 — Chụp & Chấm (`CaptureScreen.tsx`):**
   - Chọn Đề / Barem từ `local_exams` (`AUTO` hoặc đề giáo viên đã tạo), nhập tên HS tùy chọn.
   - Nút lớn **"Chụp trang bài làm"** (`ImagePicker.launchCameraAsync`) & **"Chọn nhiều ảnh từ máy"** (`allowsMultipleSelection: true`, tối đa 10 trang).
   - Khay ảnh xem trước: hỗ trợ **Xoay 90°** (`ImageManipulator`), xóa trang lẻ, xóa hết.
   - Nút **"Chấm Bài Bằng AI"**: gọi `GatewayClient.gradeSubmission(...)` (hoặc gọi thẳng Gemini nếu người dùng bật *Chế độ Key cá nhân*), lưu ngay bản ghi vào `expo-sqlite` và nhảy sang Tab Đối soát! (Nếu vướng `403 E009`/`E010`, tự mở Modal Cổng Truy Cập hiện rõ IP máy + Device ID + ô nhập Mã truy cập).
2. **📝 Tab 2 — Đối Soát & Duyệt (`ReviewScreen.tsx`):**
   - Thanh chọn trang ảnh (xem ảnh phóng to), thẻ tổng điểm + Thanh Chú Ý (`computeAttention`: cảnh báo nếu `needs_review` hoặc lệch tiêu chí).
   - Hiển thị 100% từng dòng chữ viết tay AI đọc được (đánh dấu gạch ngang chữ học sinh tự gạch bỏ `is_strikethrough`), cho phép **bấm sửa trực tiếp dòng chữ OCR** rồi bấm **"Chấm lại câu này"**.
   - Xem chi tiết từng tiêu chí chấm, sửa tên học sinh, sửa điểm chốt / ghi lời phê và bấm **"Duyệt Bài (Approve)"** lưu thẳng vào `expo-sqlite`.
3. **📚 Tab 3 — Kho Dữ Liệu CRUD (`DataCrudScreen.tsx`):**
   - **Phân mục Bài Đã Chấm (`Submissions CRUD`):** Tìm kiếm theo tên HS, lọc trạng thái, chọn nhiều bài để **Xóa hàng loạt**, sửa nhanh tên/điểm/lời phê, xóa lẻ, và nút **"Xuất Excel (.xlsx) gửi Zalo"** (tạo file `.xlsx` thật gồm STT, Họ tên, Mã đề, Điểm từng câu, Tổng điểm, Nhận xét, Trạng thái rồi gọi `Sharing.shareAsync`).
   - **Phân mục Đề & Barem (`Exams CRUD`):** Tạo đề chuẩn mới (chụp ảnh tờ đề hoặc dán văn bản đề thi → gọi `/v1/ai/extract-rubric` hoặc tạo tay), sửa tiêu đề/khối lớp, xóa đề cũ (bảo vệ đề `AUTO`).
4. **🛡️ Tab 4 — Quản Trị Hệ Thống (`AdminHubScreen.tsx` — Remote CRUD Manage):**
   - Khóa bằng `Admin Token` (nhập 1 lần lưu vào `SecureStore`). Điều khiển trực tiếp `edge-gateway` qua 4 phân mục gọn gàng:
     - **Chính sách & AI Key:** Bật/tắt Check IP (`Off`/`Blacklist`/`Whitelist`) + nút **"+ Whitelist IP hiện tại của tôi"**, bật/tắt Limit Device + `global_max_devices`, bật/tắt bắt buộc `Access Key`, cập nhật `GEMINI_API_KEY` trực tiếp lên Edge Gateway!
     - **Check IP CRUD:** Thêm / Sửa / Bật-Tắt / Xóa IP hoặc CIDR (`Allow`/`Block`), xem `hit_count` & xóa Audit Logs.
     - **Thiết bị & Mã truy cập CRUD:** Tạo / Sửa (`max_devices`, hạn dùng) / Khóa / Xóa `Access Keys` + nút **Copy tin nhắn hướng dẫn cài kèm Mã** gửi Zalo; Duyệt (`active`) / Đổi tên / Khóa (`blocked`) / Thu hồi lẻ hoặc Thu hồi toàn bộ `Devices`.
5. **🔑 Tab 5 — Thiết Bị & Chia Sẻ App (`AccessShareScreen.tsx`):**
   - Hiển thị **Địa chỉ IP hiện tại**, **Mã Thiết Bị (`Device ID`)** (có nút Copy), trạng thái slot thiết bị (`1/2 máy`), ô nhập/đổi **Mã truy cập (`Access Key`)**, ô đổi địa chỉ `Edge Gateway URL` (kèm tùy chọn dùng API Key cá nhân offline).
   - Khối **"Chia sẻ App `$0` cho người khác"** có nút Copy hướng dẫn cài đặt sẵn cho **Máy Samsung (link tải `EduMarkAI-Standalone.apk`)** và **Máy iPhone (cài `Expo Go` trên App Store + mở dự án)**.
