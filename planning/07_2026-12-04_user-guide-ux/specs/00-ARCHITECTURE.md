# 00-ARCHITECTURE — Kiến Trúc Hướng Dẫn Sử Dụng & Trải Nghiệm Lần Đầu (v1.1.0)

> **Tier:** 🔴 | **Thứ tự đọc:** `00-ARCHITECTURE.md` → `01-CONTRACTS.md` → `SPEC-P01-onboarding-handbook.md` → `OPERATIONS.md` → `TESTING-ACCEPTANCE.md`

---

## 1. Mục Tiêu (`Goals`)
- **G1 — Hiểu trọn vẹn 5 phân hệ trong < 60 giây đầu:** Người dùng lần đầu mở App (qua iPhone `Expo Go` hoặc Samsung `EduMarkAI-Standalone.apk`) tự động thấy lộ trình 5 bước súc tích, dễ hiểu, đúng ngôn ngữ giáo viên phổ thông Việt Nam.
- **G2 — Học qua Thực hành 1-Chạm (`Zero-Friction Sandbox`):** Cho phép nạp ngay 1 bài kiểm tra Toán mẫu đã chấm chi tiết (kèm ảnh minh họa SVG/PNG nội bộ hoặc trang mẫu, dòng gạch xóa, kiểm chứng đại số và lời phê) vào SQLite cục bộ rồi chuyển sang màn **📝 Đối soát** chỉ bằng 1 nút bấm.
- **G3 — Tra cứu tức thì mọi lúc (`Always-Available Handbook`):** Nút **`❓`** trên `AppHeader` mở lại Cẩm nang 3 tab từ bất kỳ màn hình nào, hỗ trợ tìm kiếm tiếng Việt có dấu & không dấu, kèm nút nhảy thẳng tới đúng màn hình chức năng.
- **G4 — Tăng trải nghiệm màn hình chính (`Contextual UX Polish`):** Khi khay ảnh trên `CaptureScreen` đang trống, hiển thị thẻ **Khởi động nhanh & Mẹo chụp rõ nét** (có thể thu gọn/ẩn đi để không chiếm diện tích khi giáo viên đã quen tay).

## 2. Non-Goals & Vùng Cấm (`Forbidden Zones`)
- **CẤM thêm tab thứ 6 vào thanh điều hướng đáy (`Bottom Tab Bar`):** Trên màn hình điện thoại nhỏ (360–390pt), 6 tab đáy sẽ làm chữ bị cắt cụt và khó bấm. Nút Hướng dẫn **BẮT BUỘC** đặt trên `AppHeader` (`❓`) và trong thẻ trợ giúp ngữ cảnh.
- **CẤM thêm bất kỳ thư viện npm mới nào ngoài danh mục `ALLOWED_DEPENDENCIES`:** Mọi hiệu ứng chuyển bước, thanh tiến độ, tìm kiếm không dấu và accordion phải viết bằng React Native chuẩn + TypeScript thuần để bảo toàn 100% tương thích **Expo Go**.
- **CẤM ép người dùng phải xem hết 5 bước mới được đóng:** Luôn có nút `"Bỏ qua"` / `"Đóng"` rõ ràng ở góc trên phải của Modal (tôn trọng quyền kiểm soát của giáo viên).
- **CẤM gọi mạng khi mở Hướng dẫn hoặc khi nạp Bài chấm mẫu:** Toàn bộ nội dung Cẩm nang và Bài chấm mẫu hoạt động 100% Offline (`0ms` độ trễ mạng).
