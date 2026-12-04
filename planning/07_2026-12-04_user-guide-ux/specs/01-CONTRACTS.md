# 01-CONTRACTS — Hợp Đồng Dữ Liệu & Giao Diện Hướng Dẫn Sử Dụng (v1.1.0)

> **Tier:** 🔴

---

## 1. Cờ Lưu Trữ Bền Vững (`expo-app/src/core/deviceIdentity.ts`)

```ts
export async function getSavedOnboardingCompleted(): Promise<boolean>;
export async function saveOnboardingCompleted(completed: boolean): Promise<void>;

export async function getSavedCaptureTipsHidden(): Promise<boolean>;
export async function saveCaptureTipsHidden(hidden: boolean): Promise<void>;
```
- **BẮT BUỘC:** Lưu qua `readSecret` / `writeSecret` sẵn có (`edumark_onboarding_v1_done`, `edumark_capture_tips_hidden`) để tự động dùng `SecureStore` trên iOS/Android và fallback in-memory/web khi chạy unit test Node.

---

## 2. Hợp Đồng Dữ Liệu & Logic Thuần (`expo-app/src/services/userGuideData.ts`)

```ts
export type GuideTargetTab = 'capture' | 'review' | 'crud' | 'admin' | 'share';

export interface GuideTourStep {
  stepNumber: number;           // 1..5
  id: string;
  badge: string;
  icon: string;
  title: string;
  subtitle: string;
  highlights: string[];         // 3–4 gạch đầu dòng súc tích
  proTip: string;
  targetTab: GuideTargetTab;
  ctaLabel: string;
}

export interface GuideFaqItem {
  id: string;
  category: 'start' | 'capture' | 'review' | 'crud_excel' | 'security_share';
  categoryLabel: string;
  icon: string;
  question: string;
  answer: string;
  steps?: string[];
  targetTab: GuideTargetTab;
  actionLabel: string;
}

export interface QuickStartProgressInput {
  connectionConfigured: boolean; // direct || gateway || demo
  totalExams: number;
  totalSubmissions: number;
  approvedSubmissions: number;
}

export interface QuickStartChecklistItem {
  id: string;
  title: string;
  description: string;
  done: boolean;
  targetTab: GuideTargetTab;
  actionLabel: string;
}

export const GUIDE_TOUR_STEPS: readonly GuideTourStep[];
export const GUIDE_FAQ_ITEMS: readonly GuideFaqItem[];

export function filterGuideFaqItems(
  query: string,
  category?: GuideFaqItem['category'] | 'all',
): GuideFaqItem[];

export function buildQuickStartChecklist(
  input: QuickStartProgressInput,
): {
  items: QuickStartChecklistItem[];
  completedCount: number;
  totalCount: number;
  percent: number;
};

export function buildSampleGuidedSubmission(nowIso?: string): SubmissionRecord;
```

---

## 3. Bảng Phân Loại Lỗi & Hành Vi Caller

| Tình huống | Phân loại | Hành vi bắt buộc của Caller (`App.tsx` / `UserGuideModal`) |
| :--- | :--- | :--- |
| `SecureStore` tạm thời lỗi khi đọc cờ `onboarding_v1_done` | Soft Storage Fallback | Không crash App; trả về `false` ở lần chạy đầu trong phiên và ghi vào `memoryStore` khi người dùng bấm Hoàn tất/Bỏ qua |
| Người dùng bấm **"Nạp Bài Mẫu"** nhiều lần liên tiếp | Idempotent Upsert | Dùng mã cố định `submission_id = 'sub_sample_guide_toan9'` khi gọi `saveLocalSubmission(...)` để cập nhật tại chỗ thay vì sinh hàng chục bản ghi rác trùng lặp trong Kho bài! |
| Từ khóa tìm kiếm trong Cẩm nang không khớp mục nào | Empty Search State | Hiển thị thông báo thân thiện kèm nút `"Xóa bộ lọc"` đặt lại `query = ''` và `category = 'all'` |
