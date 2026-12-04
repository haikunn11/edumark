# Plan: EduMark AI v1.1.0 — Onboarding Lần Đầu, Cẩm Nang Tương Tác & Trải Nghiệm Chấm Mẫu 1-Chạm

| Metadata | Giá trị |
| :--- | :--- |
| **Plan ID** | `07_2026-12-04_user-guide-ux` |
| **SemVer** | `v1.0.0` → `v1.1.0` |
| **Phân loại** | `MINOR` (bổ sung hệ thống Onboarding lần đầu tự động, Cẩm nang hướng dẫn tra cứu A–Z ngay trong App, Checklist tiến độ tân thủ & nút Nạp bài chấm mẫu 1-chạm giúp người mới nắm trọn 100% chức năng) |
| **Tạo lúc** | `2026-12-04T09:32:00+07:00` |
| **Tác giả** | Super Orchestrator + Chủ dự án |
| **Trạng thái** | ✅ ĐÃ HOÀN THÀNH LOCAL (`19/19 Expo Core+Guide` + `Expo Go Gate PASS` + `19/19 Edge Gateway` + `125/125 pytest`) |

---

## 📑 Bảng Trỏ Hồ Sơ SPEC (`specs/`)

| Thứ tự đọc | File SPEC | Phạm vi hợp đồng | Tier |
| :---: | :--- | :--- | :---: |
| 1 | [`specs/00-ARCHITECTURE.md`](specs/00-ARCHITECTURE.md) | Mục tiêu UX lần đầu (`G1`–`G4`), Non-goals, Bất biến không thêm thư viện ngoài Expo Go SDK, Vùng cấm | 🔴 |
| 2 | [`specs/01-CONTRACTS.md`](specs/01-CONTRACTS.md) | Hợp đồng TypeScript `userGuideData.ts`, `deviceIdentity.ts` (`onboarding_v1_done`), Props của `UserGuideModal` & `AppHeader` | 🔴 |
| 3 | [`specs/SPEC-P01-onboarding-handbook.md`](specs/SPEC-P01-onboarding-handbook.md) | Đặc tả 3 tab Hướng dẫn (`Lộ trình 5 bước`, `Cẩm nang A–Z`, `Checklist Tân thủ`), Bài chấm mẫu 1-chạm & thẻ Mẹo nhanh trên `CaptureScreen` | 🟠 |
| 4 | [`specs/OPERATIONS.md`](specs/OPERATIONS.md) | Quy trình cập nhật Hot-Reload trên Expo Go Tunnel & phát hành lại `EduMarkAI-Standalone.apk` (`v1.1.0`) | 🟢 |
| 5 | [`specs/TESTING-ACCEPTANCE.md`](specs/TESTING-ACCEPTANCE.md) | Ma trận kiểm thử tự động (`core.test.ts`, `verify_expo_go_compat.mjs`, `gateway.test.ts`, `pytest`) & Exit Gates `G11-01` → `G11-05` | 🔴 |

---

## 📊 Nhật Ký Quyết Định Có Mốc Thời Gian

### Quyết định đang hiệu lực
| # | Thời điểm | Quyết định | Lý do |
| :---: | :--- | :--- | :--- |
| 1 | `2026-12-04T09:30` | Tự động mở **Onboarding 5 bước** ở lần đầu khởi chạy (`edumark_onboarding_v1_done`), đồng thời đặt nút **`❓`** cố định trên `AppHeader` | Người mới nắm ngay bức tranh 5 phân hệ trong 45 giây đầu mà không sợ mất hướng dẫn sau khi đóng; từ bất kỳ màn hình nào cũng mở lại được chỉ với 1 chạm |
| 2 | `2026-12-04T09:32` | Tích hợp nút **"🧪 Nạp Bài Mẫu Chấm Sẵn & Mở Đối Soát Ngay (1 chạm)"** ngay trong Onboarding và khay trống của `CaptureScreen` | Nhiều giáo viên mở thử App lần đầu khi chưa cầm sẵn tờ bài kiểm tra viết tay; nạp ngay 1 bài Toán lớp 9 mẫu (có đủ câu đúng, dòng gạch xóa, lỗi lan truyền & cảnh báo review) giúp hiểu sâu 100% tính năng trong 3 giây |
| 3 | `2026-12-04T09:32` | Tổ chức Modal Hướng dẫn thành **3 tab riêng biệt**: `✨ Lộ trình 5 bước`, `📖 Cẩm nang A–Z` (có ô tìm kiếm không dấu), và `🚀 Bắt đầu nhanh` (Checklist tiến độ thật) | Tách rõ nhu cầu "lướt nhanh lần đầu" và "tra cứu sâu khi đang chấm/quản trị IP/xuất Excel" |
| 4 | `2026-12-04T09:32` | Giữ **0 dependency mới** trong `expo-app/package.json` | Bảo toàn tuyệt đối tương thích 100% với **Expo Go** trên iPhone và kích thước gọn nhẹ của `EduMarkAI-Standalone.apk` |

### Quyết định bị thay thế
| # | Thời điểm | Quyết định cũ | Thay bằng | Lý do |
| :---: | :--- | :--- | :--- | :--- |
| 1 | `v1.0.0` | Chỉ hiện modal hướng dẫn cấu hình Cổng AI khi giáo viên bấm Chấm bài mà gặp lỗi `GATEWAY_UNCONFIGURED` | Chủ động đón người dùng ngay lần mở App đầu tiên bằng Onboarding trực quan + nút `❓` thường trực + thẻ Mẹo nhanh có thể thu gọn trên màn Chấm bài | Chờ gặp lỗi mới giải thích khiến người dùng lần đầu bỡ ngỡ trước 5 tab chức năng |

---

## 👷 Phân Công Work Packages & Model Tier

| WP | Phạm vi công việc | Thư mục / File sở hữu (cô lập tuyệt đối) | Tier | Phụ thuộc |
| :--- | :--- | :--- | :---: | :---: |
| **WP1** | **Dữ liệu Hướng dẫn, Tìm kiếm Không dấu, Checklist & Trình tạo Bài mẫu + Storage Flag:** Thêm `userGuideData.ts`, mở rộng `deviceIdentity.ts` (`onboarding`, `quick_tips_hidden`), nâng SemVer `1.1.0` & viết Unit Tests | `expo-app/src/core/config.ts`, `expo-app/src/core/deviceIdentity.ts`, `expo-app/src/services/userGuideData.ts`, `expo-app/tests/core.test.ts` | 🟠 | SPEC |
| **WP2** | **Giao diện `UserGuideModal` 3 Tab, Nút `❓` trên `AppHeader` & Thẻ Khởi động nhanh trên `CaptureScreen`:** Kết nối điều hướng sâu tới cả 5 tab từ từng mục hướng dẫn | `expo-app/App.tsx`, `expo-app/src/components/AppHeader.tsx`, `expo-app/src/components/UserGuideModal.tsx`, `expo-app/src/screens/CaptureScreen.tsx` | 🟠 | WP1 |
| **WP3** | **Kiểm định Toàn cục & Đồng bộ Não bộ `v1.1.0`:** Chạy `core.test.ts`, `verify_expo_go_compat.mjs`, `gateway.test.ts`, `pytest`, đồng bộ `brain4agent/` & SemVer `1.1.0` | `expo-app/package.json`, `expo-app/app.json`, `edge-gateway/**`, `backend/app/core/config.py`, `mobile-app/package.json`, `README.md`, `brain4agent/**` | 🟢 | WP1, WP2 |

---

## ✅ Checklist Thực Thi

- [x] **WP1:** Hoàn thành `userGuideData.ts`, cờ lưu trữ `deviceIdentity.ts` & Unit Tests trong `core.test.ts` (`19/19 PASS`)
- [x] **WP2:** Hoàn thành `UserGuideModal.tsx` (3 tab + tìm kiếm không dấu + deep-link + bài mẫu 1-chạm), nút `❓` trên `AppHeader.tsx`, thẻ Mẹo nhanh trên `CaptureScreen.tsx` & nối vào `App.tsx` (`tsc --noEmit` 0 lỗi)
- [x] **WP3:** Vượt toàn bộ cổng kiểm thử (`G11-01` → `G11-05`) & đồng bộ `brain4agent/` lên `v1.1.0`
