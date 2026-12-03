# EduMark AI — Hệ Thống Chấm Bài Tự Luận Viết Tay Thông Minh (`v0.9.0`)

> **🎯 Mục tiêu cuối cùng (North Star):** Mở **App** → **Chụp bài làm viết tay của học sinh** → **Nhìn trọn vẹn 100% dữ liệu chữ viết tay** → **Chấm bài chuẩn xác**.

Ứng dụng kiến trúc **Swarm 2-Agent (Vision OCR + Reasoning Grader) + SymPy Symbolic Math Verifier + SQLite Persistence + Human-in-the-Loop**.

---

## 📁 Cấu Trúc Dự Án

```text
edumark/
├── backend/app/
│   ├── main.py                      # FastAPI Server, /health, Desktop (/) & Mobile PWA (/app)
│   ├── core/
│   │   ├── config.py                # Settings (.env, AI_PROVIDER, SQLite path, Admin token)
│   │   ├── database.py              # SQLite WAL Persistence (exams, submissions, batch_jobs)
│   │   ├── cache.py                 # MD5 Image Hash Cache (TTL 24h)
│   │   └── storage.py               # Local Storage Engine cho ảnh bài thi
│   ├── models/
│   │   └── schemas.py               # Pydantic V2 Schemas (Rubric, Multi-Page OCR, SymPy, Grading)
│   ├── services/
│   │   ├── preprocessor.py          # EXIF, 4-pt Perspective Warp, Shadow Removal, Deskew, Quality Check
│   │   ├── agent1_ocr.py            # Agent 1: Full-Page Multi-Page OCR (OpenAI/Gemini + Strikethrough + Header)
│   │   ├── math_verifier.py         # Kiểm chứng toán học tất định bằng SymPy
│   │   ├── agent2_grader.py         # Agent 2: Rule-based + OpenAI/Gemini Auto-Rubric + Error Propagation
│   │   ├── pipeline.py              # Orchestrator đa trang (1..10 ảnh/bài)
│   │   ├── batch.py                 # PDF Split (PyMuPDF), ZIP Extract, Async Batch, Excel VnEdu/SMAS
│   │   ├── access_control.py        # v0.9 Check IP (Blacklist/Whitelist/CIDR) & Limit Device 2 tầng
│   │   └── app_distributor.py       # v0.9 Sinh PNG PWA Icons, iOS .mobileconfig WebClip & phân phối APK
│   ├── api/
│   │   ├── routes.py                # REST API /api/v1/* (CRUD Exams, Quality Check, Multi-Page, Review, Export)
│   │   └── manage_routes.py         # v0.9 REST CRUD Bảo mật, IP Rules, Access Keys, Devices, Submissions & /app/*
│   └── static/
│       ├── index.html               # Desktop Split-Screen Dashboard + Trung tâm Quản trị CRUD 5 tab (#crud-manage-modal)
│       ├── mobile.html              # Mobile PWA App Chụp Bài Trực Tiếp (/app)
│       ├── install.html             # v0.9 Cổng tải & cài App $0 cho iPhone (.mobileconfig/PWA) & Samsung (PWA/APK)
│       ├── device-client.js         # v0.9 Định danh thiết bị bền vững & Access Gate tự động
│       ├── theme.css                # v0.7 Design system "Floating Cards": biến màu Sáng/Tối, token, component
│       ├── theme.js                 # v0.7 Cấu hình Tailwind qua biến CSS + áp theme (nạp ngay sau Tailwind CDN)
│       ├── manifest.json            # PWA Manifest
│       └── sw.js                    # Service Worker
├── scripts/gen_theme_palette.py     # Sinh khối biến màu trong theme.css (Sáng = Floating Cards, Tối = bảng màu v0.6)
├── tests/                           # Bộ pytest (kể cả test_v07_ui_theme.py)
├── planning/                        # Bộ SPEC theo chuẩn Spec-First (01 → 03_2026-11-27_ui-floating-cards)
├── brain4agent/                     # Bộ nhớ Não Bộ Đa Tầng V5.2
├── requirements.txt                 # Dependencies chuẩn
├── .env.example                     # Mẫu cấu hình môi trường
└── run_test_flow.py                 # Kịch bản kiểm thử E2E 10 bước
```

---

## 🚀 Cài Đặt & Khởi Chạy Nhanh

### 1. Cài đặt môi trường
```powershell
pip install -r requirements.txt
copy .env.example .env
# Điền GEMINI_API_KEY hoặc OPENAI_API_KEY vào file .env
```

### 2. Chạy Server (Desktop & Mobile PWA)
```powershell
python -m uvicorn backend.app.main:app --reload --port 8000
```
Truy cập:
- **📲 Cổng Tải & Cài App `$0` (iPhone & Samsung):** `http://127.0.0.1:8000/install`
- **📱 Mobile App Chụp Bài (PWA):** `http://127.0.0.1:8000/app`
- **🖥️ Desktop Split-Screen Dashboard & CRUD Manage:** `http://127.0.0.1:8000/`
- **📘 Swagger API Docs:** `http://127.0.0.1:8000/docs`
- **❤️ Health Check:** `http://127.0.0.1:8000/health`

### 3. Chạy Kiểm Thử Tự Động
```powershell
python -m pytest tests/ -v
python run_test_flow.py
```
