# EduMark AI — Hệ Thống Chấm Bài Tự Luận Viết Tay Thông Minh (`v1.4.0`)

> **🎯 Mục tiêu cuối cùng (North Star):** Mở **App** → **Chụp bài làm viết tay của học sinh** → **Nhìn trọn vẹn 100% dữ liệu chữ viết tay** → **Chấm bài chuẩn xác**.

**Kiến trúc hợp nhất 1 Backend Python duy nhất ([`backend/app/`](backend/app/main.py))** + **App Di Động Mỏng** (Mobile PWA [`/app`](backend/app/static/mobile.html) cho iPhone/Android & Capacitor APK [`mobile-app/`](mobile-app/capacitor.config.json) cho Samsung/Android), vận hành theo **Swarm 2-Agent (Vision OCR + Reasoning Grader) + OpenCV Preprocessor + SymPy Symbolic Math Verifier + Vector Geometry SVG + Multi-Student Clustering + Smart Gradebook Excel + Human-in-the-Loop**.

---

## 🌟 Năng Lực Cốt Lõi Của EduMark AI (`v1.4.0`)

1. **Chấm Bài Linh Hoạt, Chụp 1 Học Sinh hoặc Cả Xấp Lớp (`student_clusterer.py`, `agent2_grader.py` & `/app`):**
   - Chọn nhanh 3 mức độ chấm **`Thoáng`** (`lenient`, mặc định — ưu tiên đúng phương pháp, không trừ nặng lỗi trình bày nhỏ) | **`Chuẩn mực`** (`standard`) | **`Chặt (HSG)`** (`strict`).
   - Camera khung A4 chụp liên tiếp (`1 học sinh` hoặc `Cả lớp — tự tách HS`), tự động xoay đứng ảnh, đọc tên HS 3 tầng, phân cụm Hard Conflict và chạy nền an toàn trên iPhone (thanh tiến trình ETA).
2. **Dựng Lại Hình Học Vector SVG & Gợi Ý Giải Bài Nâng Cao (`geometry_builder.py`, `geometry-renderer.js`):**
   - Tự động dựng lại hình học phẳng/không gian từ bài làm viết tay sang **Vector SVG** sắc nét (loại bỏ hình gạch `"Bỏ"`, snap trung điểm/tia đối, zoom, so sánh ảnh gốc và lưu ảnh PNG qua iOS Share Sheet) + nút **`📐 Dựng lại hình`** theo từng câu.
   - Bổ sung hộp gấp gọn **`💡 Gợi ý & Hướng dẫn giải`** chuẩn KaTeX cho câu làm sai, bỏ trống hoặc câu phân loại **`⭐ Nâng cao`**.
3. **Tiền Xử Lý Ảnh OpenCV + Kiểm Chứng Toán Học SymPy Thật:**
   - **OpenCV Preprocessor (`preprocessor.py`):** EXIF auto-rotate, duỗi phẳng 4 góc giấy nghiêng, khử bóng tay, tăng tương phản, đo độ mờ Laplacian.
   - **Swarm 2-Agent + 2-Pass Forensic OCR + SymPy (`agent1_ocr.py`, `agent2_grader.py`, `math_verifier.py`):** Lọc dòng gạch xóa, chuẩn hóa LaTeX 2 lớp không còn `a/b`/`sqrt(2)`, kẹp điểm chuẩn xác `0.25đ` qua `fit_result_to_max`, nhận xét khoa học thẳng thắn `Đạt / Lỗi sai / Khắc phục`.
4. **Studio Đề & Barem Toàn Diện On-Device (`.docx` OMML / PDF / Ảnh / AI Tự Tạo Đề, `rubric_builder.py`):**
   - Hỗ trợ tải Word **`.docx`** (đọc cả công thức Word Equation `<m:oMath>`, bảng biểu & hình ảnh nhúng), PDF, ảnh hoặc nhập văn bản/chủ đề theo 3 chế độ: **AI giải trước từ đề**, **Đọc Barem + Đáp án giáo viên tải lên**, và **AI tự tạo đề + barem**, lưu 100% trong **IndexedDB** trên máy người dùng.
5. **PostgreSQL Bảo Mật, Mã Hóa At-Rest & Kiểm Soát Truy Cập (`database.py`, `crypto.py`, `access_control.py`, `manage_routes.py`):**
   - Hỗ trợ **PostgreSQL (`psycopg` v3 + `psycopg_pool`)** làm CSDL chính qua `DATABASE_URL` (tự bật TLS `sslmode=require` khi nối host từ xa, cờ `REQUIRE_POSTGRES=true` chặn fallback nhầm ở production), **mã hóa Fernet `enc:v1:` at-rest** cho bí mật API/OAuth lưu trong DB (`EDUMARK_DB_ENCRYPTION_KEY`), script chuyển dữ liệu `scripts/migrate_sqlite_to_postgres.py`, kèm `docker-compose.yml` (`postgres:16-alpine`) & `render.yaml`.
   - Check IP (`off` / `blacklist` / `whitelist`, IP đơn & CIDR IPv4/IPv6, Anti-Lockout `X-Admin-Token`), Limit Device 2 tầng, API Admin `/api/v1/admin/*` tách riêng và Cổng cài đặt `$0` (`/install`).

---

## 📁 Cấu Trúc Dự Án (1 Backend Duy Nhất — Sạch Gọn)

```text
edumark/
├── backend/
│   └── app/
│       ├── main.py                  # Entry Point FastAPI, AccessGuardMiddleware, /, /app, /install
│       ├── api/                     # routes.py (43+ core APIs) & manage_routes.py (Admin CRUD / IP / Device)
│       ├── core/                    # config.py (v1.4.0), database.py (PostgreSQL + SQLite dual-engine 12 bảng), crypto.py (Fernet enc:v1:), cache.py, storage.py
│       ├── models/schemas.py        # Pydantic V2 Contracts (gồm GeometryDiagramSpec, Hints, DOCX Rubrics)
│       ├── services/                # preprocessor (OpenCV), agent1_ocr, math_verifier (SymPy), geometry_builder,
│       │                            # agent2_grader (lenient|standard|strict + hints), student_clusterer, folder_reassembler,
│       │                            # rubric_builder (.docx OMML + 3 modes), gradebook, batch, pipeline, provider_auth, access_control
│       └── static/                  # mobile.html (/app), geometry-renderer.js, local-store.js (IndexedDB), device-client.js, sw.js
├── admin-portal/                    # Hệ thống Quản trị Riêng (Zero-build SPA, non-root Nginx :8080, 6 tab IP/Keys/Devices/Audit/Data/AI)
├── deploy/vps/                      # Hạ tầng VPS 24/7 (Caddy auto-HTTPS tách app./admin., Postgres nội bộ, backup_postgres.sh, deploy.sh)
├── mobile-app/                      # Capacitor 6 Android APK Wrapper (EduMarkAI.apk)
├── .github/workflows/build-apk.yml  # CI tự động build & phát hành EduMarkAI.apk lên latest-apk
├── docker-compose.yml               # Postgres 16-alpine (scram-sha-256, 127.0.0.1:5432) + App profile
├── scripts/                         # start_admin_portal.py (:8090), start_postgres_local.ps1 (:5433), migrate_sqlite_to_postgres.py
├── tests/                           # Bộ kiểm thử pytest tự động (206 passed, 1 skipped SQLite / 195+ PostgreSQL)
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
