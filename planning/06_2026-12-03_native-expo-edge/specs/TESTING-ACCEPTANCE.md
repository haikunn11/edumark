# TESTING-ACCEPTANCE — Ma Trận Kiểm Thử, Cổng Debate & Nghiệm Thu (v1.0.0)

> **Tier:** 🔴

---

## 1. Ma Trận Kiểm Thử Tự Động 3 Tầng

| Mã Gate | Thành phần | Lệnh đo lường tự động | Tiêu chuẩn ĐẠT (`Exit 0`) |
| :---: | :--- | :--- | :--- |
| **G10-01** | **Edge Gateway (`edge-gateway/`)** | `cd edge-gateway && npm test && npm run typecheck` | Kiểm chứng đầy đủ trên D1 SQLite giả lập: Check IP (`CF-Connecting-IP`, CIDR IPv4/IPv6, Blacklist, Whitelist auto-allow Admin), Limit Device 2 tầng (Global + Access Key + Bound Key), Rate-Limit chống brute-force (`429`), Admin CRUD lifecycle, và AI Proxy + `fitResultToMax` kẹp điểm không vượt barem. |
| **G10-02** | **Expo App Core (`expo-app/`)** | `cd expo-app && npm test && npm run typecheck` | Kiểm chứng logic cốt lõi: `fitResultToMax`, `mathVerifier`, `computeAttention`, trình sinh file Excel `.xlsx` base64 hợp lệ đọc ngược lại bằng `xlsx.read()`, và Gateway Client xử lý mã lỗi `E007`/`E009`/`E010`. |
| **G10-03** | **Expo Go Compatibility Gate** | `node scripts/verify_expo_go_compat.mjs` | Xác nhận 100% dependencies nằm trong danh mục tương thích **Expo Go**, 0 import module Node.js cấm trong `expo-app/src/`, `app.json` & `eas.json` chuẩn chỉnh. |
| **G10-04** | **Debate Đa Góc Nhìn 2 Vòng & Red-Team** | 2 Debater độc lập phản biện chéo (`Edge/Security Critic` vs `Expo iOS/Samsung Native Critic`) | Mọi tử huyệt P0/P1 phát hiện qua 2 vòng Debate được vá sạch và có regression test đi kèm. |
| **G10-05** | **Bảo toàn Di sản Backend (`pytest`)** | `python -m pytest tests/ -n 4 -q` | Giữ nguyên `125/125 PASSED, 0 skipped`. |
| **G10-06** | **Chuẩn hóa Bộ Não V5.2 (`v1.0.0`)** | `node "$HOME/.agents/skills/.xay-dung-nao-bo/scripts/init_brain.js" --check` | `EXIT:0`, Root Clean 100%, cập nhật đủ Ma trận 6 Điểm + 2 file Mở rộng Cấu trúc (`project-intro.md`, `-data-architecture.md`). |

---

## 2. Trạng Thái Cổng Nghiệm Thu (`Exit Gates`)
- **G10-01 (`✅ local / ⬜ edge`):** `edge-gateway` TypeScript (`0 errors`) & Unit/Integration Tests **19/19 PASSED (`348ms`)**.
- **G10-02 (`✅ local`):** `expo-app` TypeScript (`tsc --noEmit 0 errors`) & Core Tests **15/15 PASSED (`393ms`)**.
- **G10-03 (`✅ local`):** `verify_expo_go_compat.mjs` **PASSED** (14 dependencies, 16 source files, 0 forbidden Node built-ins) + `.github/workflows/build-expo-apk.yml` (Node 24, `signingConfigs.release`, `apksigner verify`).
- **G10-04 (`✅ local`):** Hoàn tất 2 vòng Debate đối kháng (`Debater 1: Edge/D1/Contract` vs `Debater 2: Expo SDK 58 iOS/Samsung/APK`) & vá sạch toàn bộ điểm đồng thuận P0/P1.
- **G10-05 (`✅ local`):** `125/125 pytest` XANH 100% (0 hồi quy).
- **G10-06 (`✅ local`):** Đồng bộ `brain4agent/` chuẩn `v1.0.0` (`init_brain.js --check` exit `0`).
