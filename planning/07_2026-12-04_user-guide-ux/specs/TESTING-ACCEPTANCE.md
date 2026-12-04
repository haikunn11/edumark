# TESTING-ACCEPTANCE — Ma Trận Kiểm Thử & Nghiệm Thu (v1.1.0)

> **Tier:** 🔴

---

## 1. Ma Trận Kiểm Thử Tự Động

| Mã Gate | Thành phần | Lệnh đo lường tự động | Tiêu chuẩn ĐẠT (`Exit 0`) |
| :---: | :--- | :--- | :--- |
| **G11-01** | **Unit Test Hướng dẫn & Core (`expo-app/`)** | `node --test expo-app/tests/core.test.ts` | Kiểm chứng đầy đủ: (1) `GUIDE_TOUR_STEPS` đủ 5 bước chuẩn, (2) `filterGuideFaqItems` tìm đúng tiếng Việt không dấu (`"xuat excel"`, `"gach xoa"`, `"auto blocker"`), (3) `buildQuickStartChecklist` tính đúng `%` tiến độ, (4) `buildSampleGuidedSubmission` tạo bài mẫu hợp lệ toán học + idempotent `submission_id = 'sub_sample_guide_toan9'`, (5) cờ `getSavedOnboardingCompleted` / `saveOnboardingCompleted`. |
| **G11-02** | **Expo Go Compatibility & TypeScript Gate** | `node scripts/verify_expo_go_compat.mjs` | 100% dependencies nằm trong allowlist Expo Go SDK, 0 module Node cấm, `tsc --noEmit` **0 errors** trên toàn bộ `expo-app/`. |
| **G11-03** | **Edge Gateway Regression (`edge-gateway/`)** | `node --test edge-gateway/tests/gateway.test.ts` | Giữ nguyên `19/19 PASSED` + `npm --prefix edge-gateway run typecheck` `0 errors`. |
| **G11-04** | **Legacy Backend Regression (`pytest`)** | `python -m pytest tests/ -n 4 -q` | Giữ nguyên `125/125 PASSED`. |
| **G11-05** | **Chuẩn hóa Bộ Não V5.2 (`v1.1.0`)** | `node "$HOME/.agents/skills/.xay-dung-nao-bo/scripts/init_brain.js" --check` | `EXIT:0`, Root Clean 100%, đồng bộ SemVer `1.1.0` và 6 điểm bắt buộc trong `brain4agent/`. |

---

## 2. Trạng Thái Cổng Nghiệm Thu (`Exit Gates`)
- **G11-01 (`✅ local`):** `expo-app` Core + User Guide Tests **19/19 PASSED (`697ms`)**.
- **G11-02 (`✅ local`):** `verify_expo_go_compat.mjs` **PASSED** (`14 dependencies`, `18 source files`, `tsc --noEmit 0 errors`).
- **G11-03 (`✅ local`):** `edge-gateway` **19/19 PASSED (`743ms`, `tsc 0 errors`)**.
- **G11-04 (`✅ local`):** `125/125 pytest` XANH 100%.
- **G11-05 (`✅ local`):** `brain4agent/` đồng bộ `v1.1.0` (`init_brain.js --check` exit `0`).
