# EduMark AI — Hệ Thống Chấm Bài Tự Luận Viết Tay Thông Minh (`v1.3.2`)

> **🎯 Mục tiêu cuối cùng (North Star):** Mở **App** → **Chụp bài làm viết tay của học sinh** → **Nhìn trọn vẹn 100% dữ liệu chữ viết tay** → **Chấm bài chuẩn xác**.

**Kiến trúc hợp nhất 1 Backend Python duy nhất ([`backend/app/`](backend/app/main.py))** + **App Di Động Mỏng** (Mobile PWA [`/app`](backend/app/static/mobile.html) cho iPhone/Android & Capacitor APK [`mobile-app/`](mobile-app/capacitor.config.json) cho Samsung/Android), vận hành theo **Swarm 2-Agent (Vision OCR + Reasoning Grader) + OpenCV Preprocessor + SymPy Symbolic Math Verifier + Multi-Student Clustering + Smart Gradebook Excel + Human-in-the-Loop**.

---

## 🌟 Năng Lực Cốt Lõi Của EduMark AI (`v1.3.2`)

1. **Chụp 1 Học Sinh hoặc Chụp Cả Xấp Lớp Tự Tách Học Sinh (`student_clusterer.py` & `/app`):**
   - Camera khung A4 chụp liên tiếp ngay trên điện thoại (`1 học sinh` hoặc `Cả lớp — tự tách HS`).
   - Tự động xoay đứng ảnh `90° / 180° / 270°`, đọc tên/hãng giấy/nét chữ, lọc mực đỏ giáo viên, phân cụm Hard Conflict chống gộp nhầm học sinh, và xuất bảng điểm + thư mục con từng học sinh (`HS_01/`, `HS_02/`...).
2. **Tiền Xử Lý Ảnh OpenCV + Kiểm Chứng Toán Học SymPy Thật:**
   - **OpenCV Preprocessor (`preprocessor.py`):** EXIF auto-rotate, duỗi phẳng 4 góc giấy nghiêng (4-point perspective warp), khử bóng tay, tăng tương phản, đo độ mờ Laplacian cảnh báo tức thì trước khi chấm.
   - **Swarm 2-Agent + 2-Pass Forensic OCR + SymPy (`agent1_ocr.py`, `agent2_grader.py`, `math_verifier.py`):** Lọc bỏ dòng gạch xóa (`is_strikethrough`), sửa escape backslash LaTeX trước `json.loads` chống lỗi ký tự điều khiển, kiểm chứng tương đương đại số/số học/phần trăm/góc bằng **SymPy** (hỗ trợ `\dfrac`, `\tfrac`, `\frac12`, căn lồng nhau), kẹp điểm chuẩn xác bằng `fit_result_to_max`, và **2-Pass soi lại ảnh gốc** cho câu nghi sai.
   - **Hiển thị công thức Toán sắc nét bằng KaTeX** trên cả Mobile `/app` lẫn Desktop `/`.
3. **Biểu Điểm Chuẩn AI, Batch PDF/ZIP & Điền Sổ Điểm Excel Mẫu (`rubric_builder.py`, `batch.py`, `gradebook.py`):**
   - Trích xuất Biểu điểm chuẩn từ ảnh/PDF/văn bản đề thi; xử lý hàng loạt ZIP/PDF (`PyMuPDF`); upload trực tiếp file `.xlsx` mẫu sẵn của trường (VnEdu/SMAS), tự dò hàng/cột và khớp tên tiếng Việt không dấu để điền điểm + lời phê.
4. **Kiểm Soát Truy Cập & Phân Quyền Tách Biệt Ở Tầng Backend (`access_control.py`, `manage_routes.py`):**
   - Check IP (`off` / `blacklist` / `whitelist`, IP đơn & CIDR IPv4/IPv6, Anti-Lockout `X-Admin-Token`), Limit Device 2 tầng (`global_max_devices` + `access_keys.max_devices`), CRUD API `/api/v1/admin/*` độc lập sẵn sàng cho trang quản trị riêng của chủ hệ thống.
   - Cổng cài đặt `$0` (`/install`) hỗ trợ iPhone (Apple WebClip `.mobileconfig` + Safari PWA) & Samsung/Android (PWA 1-chạm + tải `EduMarkAI.apk`).

---

## 📁 Cấu Trúc Dự Án (1 Backend Duy Nhất — Sạch Gọn)

```text
edumark/
├── backend/
│   └── app/
│       ├── main.py                  # Entry Point FastAPI, AccessGuardMiddleware, /, /app, /install
│       ├── api/                     # routes.py (42 core APIs) & manage_routes.py (Admin CRUD / IP / Device)
│       ├── core/                    # config.py (v1.3.2), database.py (SQLite WAL 12 bảng), cache.py (MD5 24h), storage.py
│       ├── models/schemas.py        # Pydantic V2 Contracts
│       ├── services/                # preprocessor (OpenCV), agent1_ocr (per-page + 3-layer name), math_verifier (SymPy),
│       │                            # agent2_grader, student_clusterer, folder_reassembler, rubric_builder, gradebook,
│       │                            # batch, pipeline (persist=false stateless), provider_auth (ContextVar + mobile OAuth),
│       │                            # access_control, app_distributor
│       └── static/                  # mobile.html (/app), local-store.js (IndexedDB), device-client.js, index.html (/), install.html, sw.js
├── mobile-app/                      # Capacitor 6 Android APK Wrapper (EduMarkAI.apk)
├── .github/workflows/build-apk.yml  # CI tự động build & phát hành EduMarkAI.apk lên latest-apk
├── scripts/                         # start_https_mobile.py (LAN HTTPS Camera), gen_theme_palette.py
├── tests/                           # Bộ kiểm thử pytest tự động (170 tests)
├── planning/                        # Hồ sơ SPEC-First
└── brain4agent/                     # Bộ nhớ Não Bộ Đa Tầng V5.2
```

---

## 🚀 Chạy Nhanh & Kiểm Thử

```powershell
# 1. Cài dependencies Python
pip install -r requirements.txt

# 2. Chạy Backend + Mobile App (/app) & Desktop (/)
python -m uvicorn backend.app.main:app --host 0.0.0.0 --port 8008 --reload

# Hoặc chạy kèm HTTPS LAN cho Camera trực tiếp trên điện thoại:
python scripts/start_https_mobile.py

# 3. Chạy toàn bộ bộ kiểm thử tự động
python -m pytest tests/ -n 4 -q
```
