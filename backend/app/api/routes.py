from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import contextvars
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import threading
import time
import uuid
from html import escape as html_escape
from urllib.parse import quote
from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel

from backend.app.core.config import settings
from backend.app.core.database import db
from backend.app.models.schemas import (
    ExamRubric,
    ExtractedLine,
    ExtractedQuestion,
    ImageQualityReport,
    LineType,
    MathVerificationSummary,
    QuestionRubric,
    RubricCriterion,
    SmartFolderBatchResult,
    SubmissionGradingRecord,
    SubmissionStatus,
    TeacherReviewRequest,
)
from backend.app.services.agent1_ocr import OCRApiError, OCRLowConfidenceError, vision_agent
from backend.app.services.agent2_grader import (
    fit_result_to_max,
    match_student_questions_to_rubric,
    normalize_grading_strictness,
    reasoning_agent,
)
from backend.app.services.batch import export_to_excel
from backend.app.services.folder_reassembler import (
    ALLOWED_IMAGE_EXTS,
    build_sorted_output_folder,
    grade_student_folder,
    load_images_from_local_folder,
    normalize_question_id,
    zip_sorted_output_folder,
)
from backend.app.services.geometry_builder import extract_geometry_diagram_from_image
from backend.app.services.math_verifier import verify_question_math
from backend.app.services.rubric_builder import (
    DOCX_MAX_COMPRESSED_BYTES,
    extract_rubric_from_files,
    extract_rubric_from_text,
    validate_docx_bytes,
)
from backend.app.services.student_clusterer import (
    grade_smart_folder_multistudent,
    zip_directory_recursive,
)
from backend.app.services.gradebook import (
    create_gradebook,
    fill_batch_into_gradebook,
    fill_submission_into_gradebook,
    import_excel_template,
    list_gradebooks,
    read_gradebook_preview,
    update_gradebook_config,
)
from backend.app.services.pipeline import grading_pipeline
from backend.app.services.preprocessor import assess_capture_quality
from backend.app.services.provider_auth import (
    AIRequestContext,
    _format_credits_402_hint,
    _is_credits_402_error,
    _redact_secret,
    activate_account,
    check_mobile_auth_rate_limit,
    claim_stateless_mobile_oauth,
    complete_google_oauth,
    complete_openrouter_oauth,
    complete_stateless_mobile_oauth,
    create_or_update_api_key_account,
    delete_account,
    get_provider_catalog,
    has_stateless_oauth_state,
    parse_user_ai_headers,
    pop_stateless_oauth_state,
    refresh_stateless_google_oauth,
    reset_ai_request_context,
    sanitize_account,
    set_ai_request_context,
    start_oauth_flow,
    start_stateless_mobile_oauth,
    test_provider_account,
    test_stateless_mobile_provider,
)


class FolderPathGradeRequest(BaseModel):
    folder_path: str
    exam_id: str = "AUTO"
    student_name: str = "Học sinh ẩn danh"
    grading_strictness: str = "lenient"


class GenerateRubricTextRequest(BaseModel):
    exam_text: str = ""
    title: str = ""
    grade: int = 7
    total_points: float = 10.0
    mode: str = "exam_only_presolve"
    question_count: int = 5
    difficulty: str = "mixed"
    topic: str = ""
    save_immediately: bool = True


class RenameStudentRequest(BaseModel):
    student_name: str


class EditedLineInput(BaseModel):
    line_no: int = 1
    raw_text: str = ""
    latex: str = ""
    line_type: str = "equation"
    is_strikethrough: bool = False


class RegradeQuestionRequest(BaseModel):
    question_id: str
    edited_lines: list[EditedLineInput] = []
    run_reread_ocr: bool = False


class CreateGradebookRequest(BaseModel):
    name: str
    exam_id: str = "AUTO"
    columns: list[str] = []
    student_names: list[str] = []


class UpdateGradebookConfigRequest(BaseModel):
    name_col: int | None = None
    score_col: int | None = None
    note_col: int | None = None
    add_column_name: str = ""


class FillSubmissionRequest(BaseModel):
    submission_id: str
    target_row: int | None = None
    score_col: int | None = None
    note_col: int | None = None
    student_name_override: str | None = None
    auto_append: bool = True


class FillBatchRequest(BaseModel):
    batch_id: str = ""
    submission_ids: list[str] = []
    score_col: int | None = None
    note_col: int | None = None
    auto_append: bool = True


class ProviderAccountCreateRequest(BaseModel):
    provider: str
    api_key: str = ""
    label: str = ""
    base_url: str = ""
    vision_model: str = ""
    reasoning_model: str = ""
    activate: bool = True
    verify_live: bool = False


class OAuthStartRequest(BaseModel):
    provider: str
    label: str = ""
    vision_model: str = ""
    reasoning_model: str = ""
    client_id: str = ""
    client_secret: str = ""


class MobileOAuthStartRequest(BaseModel):
    provider: str
    vision_model: str = ""
    reasoning_model: str = ""


class MobileOAuthClaimRequest(BaseModel):
    flow_id: str
    claim_secret: str


class MobileProviderTestRequest(BaseModel):
    provider: str
    auth_type: str = "api_key"
    api_key: str = ""
    access_token: str = ""
    base_url: str = ""
    vision_model: str = ""
    reasoning_model: str = ""


class MobileOAuthRefreshRequest(BaseModel):
    refresh_token: str
    provider: str = "gemini"


class StatelessExcelExportRequest(BaseModel):
    exam_id: str = "AUTO"
    format_type: str = "standard"
    title: str = ""
    records: list[dict] = []
    columns: list[str] = []
    rows: list[list] = []


class StatelessJobClaimRequest(BaseModel):
    job_secret: str = ""


_STATELESS_GRADE_JOBS: dict[str, dict] = {}
_STATELESS_GRADE_JOBS_LOCK = threading.Lock()
_STATELESS_GRADE_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="edumark-async-grade")
_STATELESS_GRADE_JOB_TTL_SECONDS = 600
_STATELESS_GRADE_JOB_MAX_ENTRIES = 32
_STATELESS_GRADE_JOB_MAX_FAILED_AUTH = 5


def clear_stateless_grade_jobs() -> None:
    """Xóa sạch RAM store các phiên chấm bất đồng bộ (dùng cho test / dọn dẹp)."""
    with _STATELESS_GRADE_JOBS_LOCK:
        for job in _STATELESS_GRADE_JOBS.values():
            ev = job.get("cancel_event")
            if ev is not None:
                ev.set()
        _STATELESS_GRADE_JOBS.clear()


def _hash_job_secret(secret: str) -> str:
    return hashlib.sha256((secret or "").encode("utf-8")).hexdigest()


def _prune_stateless_grade_jobs_locked(now: float) -> None:
    expired_ids = [
        jid
        for jid, job in _STATELESS_GRADE_JOBS.items()
        if (
            job.get("status") in ("completed", "failed", "cancelled")
            and float(job.get("completed_at") or 0.0) > 0.0
            and (now - float(job["completed_at"])) > _STATELESS_GRADE_JOB_TTL_SECONDS
        )
        or (
            job.get("status") in ("queued", "running")
            and (now - float(job.get("created_at") or now)) > 1800.0
        )
    ]
    for jid in expired_ids:
        _STATELESS_GRADE_JOBS.pop(jid, None)

    while len(_STATELESS_GRADE_JOBS) >= _STATELESS_GRADE_JOB_MAX_ENTRIES:
        evictable = [
            (float(job.get("completed_at") or job.get("created_at") or 0.0), jid)
            for jid, job in _STATELESS_GRADE_JOBS.items()
            if job.get("status") in ("completed", "failed", "cancelled")
        ]
        if not evictable:
            break
        evictable.sort(key=lambda item: item[0])
        _STATELESS_GRADE_JOBS.pop(evictable[0][1], None)


def _compute_job_eta_seconds(job: dict, now: float) -> int:
    status = str(job.get("status") or "queued")
    if status in ("completed", "failed", "cancelled"):
        return 0
    elapsed = max(0.0, now - float(job.get("created_at") or now))
    page_count = max(1, int(job.get("total_pages") or 1))
    mode = str(job.get("mode") or "single")
    base_total = (8.0 + 4.5 * page_count) if mode == "single" else (10.0 + 5.5 * page_count)
    pct = int(job.get("progress_pct") or 0)
    if pct >= 15 and elapsed >= 1.5:
        obs_total = elapsed * (100.0 / float(max(pct, 15)))
        weight = min(0.8, pct / 100.0)
        est_total = (1.0 - weight) * base_total + weight * obs_total
        rem = int(round(est_total - elapsed))
    else:
        rem = int(round(base_total - elapsed))
    return max(2, rem)


def _format_job_status_payload(job: dict, now: float) -> dict:
    elapsed_sec = max(0, int(round(now - float(job.get("created_at") or now))))
    if job.get("status") in ("completed", "failed", "cancelled") and float(job.get("completed_at") or 0.0) > 0.0:
        elapsed_sec = max(0, int(round(float(job["completed_at"]) - float(job.get("created_at") or job["completed_at"]))))
    return {
        "job_id": job["job_id"],
        "mode": job["mode"],
        "status": job["status"],
        "stage": job["stage"],
        "progress_pct": int(job.get("progress_pct") or 0),
        "detail": str(job.get("detail") or ""),
        "completed_pages": int(job.get("completed_pages") or 0),
        "total_pages": int(job.get("total_pages") or 0),
        "page_count": int(job.get("total_pages") or 0),
        "elapsed_seconds": elapsed_sec,
        "eta_seconds": _compute_job_eta_seconds(job, now),
        "error_code": str(job.get("error_code") or ""),
        "message": str(job.get("error_message") or ""),
        "error": str(job.get("error_message") or ""),
    }


def _verify_job_secret_locked(job_id: str, provided_secret: str) -> dict:
    job = _STATELESS_GRADE_JOBS.get(job_id)
    if not job:
        raise HTTPException(
            status_code=404,
            detail={
                "error_code": "E002",
                "message": "Phiên chấm không tồn tại hoặc đã hết hạn (sau 10 phút). Vui lòng gửi chấm lại.",
            },
        )
    provided_hash = _hash_job_secret((provided_secret or "").strip())
    if not provided_secret or not hmac.compare_digest(job["secret_hash"], provided_hash):
        job["failed_attempts"] = int(job.get("failed_attempts") or 0) + 1
        if job["failed_attempts"] >= _STATELESS_GRADE_JOB_MAX_FAILED_AUTH:
            _STATELESS_GRADE_JOBS.pop(job_id, None)
        raise HTTPException(
            status_code=403,
            detail={"error_code": "E007", "message": "Mã bí mật phiên chấm không hợp lệ."},
        )
    return job


def _register_stateless_grade_job(mode: str, total_pages: int) -> tuple[str, str, threading.Event, dict]:
    now = time.time()
    with _STATELESS_GRADE_JOBS_LOCK:
        _prune_stateless_grade_jobs_locked(now)
        if len(_STATELESS_GRADE_JOBS) >= _STATELESS_GRADE_JOB_MAX_ENTRIES:
            raise HTTPException(
                status_code=503,
                detail={
                    "error_code": "E006",
                    "message": "Máy chủ đang bận xử lý nhiều phiên chấm đồng thời. Vui lòng thử lại sau vài giây.",
                },
            )
        job_id = f"job_{uuid.uuid4().hex[:12]}"
        job_secret = secrets.token_urlsafe(24)
        cancel_ev = threading.Event()
        job_entry = {
            "job_id": job_id,
            "secret_hash": _hash_job_secret(job_secret),
            "mode": mode,
            "status": "queued",
            "stage": "queued",
            "progress_pct": 2,
            "detail": f"Đã tiếp nhận {total_pages} ảnh, đang đưa vào hàng đợi chấm AI...",
            "completed_pages": 0,
            "total_pages": total_pages,
            "created_at": now,
            "completed_at": 0.0,
            "failed_attempts": 0,
            "cancel_event": cancel_ev,
            "result": None,
            "error_code": "",
            "error_message": "",
        }
        _STATELESS_GRADE_JOBS[job_id] = job_entry
        init_payload = _format_job_status_payload(job_entry, now)
    init_payload["job_secret"] = job_secret
    init_payload["expires_in"] = _STATELESS_GRADE_JOB_TTL_SECONDS
    return job_id, job_secret, cancel_ev, init_payload


def _update_stateless_job_progress(
    job_id: str,
    stage: str,
    progress_pct: int,
    detail: str,
    completed_pages: int | None = None,
    total_pages: int | None = None,
) -> None:
    with _STATELESS_GRADE_JOBS_LOCK:
        job = _STATELESS_GRADE_JOBS.get(job_id)
        if not job or job.get("status") in ("completed", "failed", "cancelled"):
            return
        job["status"] = "running"
        job["stage"] = stage
        job["progress_pct"] = max(int(job.get("progress_pct") or 0), min(99, int(progress_pct)))
        if detail:
            job["detail"] = detail
        if completed_pages is not None:
            job["completed_pages"] = max(0, int(completed_pages))
        if total_pages is not None and int(total_pages) > 0:
            job["total_pages"] = int(total_pages)


def _finish_stateless_job_success(job_id: str, result_dict: dict) -> None:
    now = time.time()
    with _STATELESS_GRADE_JOBS_LOCK:
        job = _STATELESS_GRADE_JOBS.get(job_id)
        if not job:
            return
        if job.get("cancel_event") is not None and job["cancel_event"].is_set():
            _STATELESS_GRADE_JOBS.pop(job_id, None)
            return
        job["status"] = "completed"
        job["stage"] = "done"
        job["progress_pct"] = 100
        job["completed_pages"] = job["total_pages"]
        job["detail"] = "Chấm bài hoàn tất! Đang nhận kết quả..."
        job["result"] = result_dict
        job["completed_at"] = now


def _finish_stateless_job_error(job_id: str, exc: Exception, secret_val: str, provider_hint: str = "") -> None:
    now = time.time()
    raw_msg = str(exc) or type(exc).__name__
    safe_msg = _redact_secret(raw_msg, secret_val)
    if raw_msg == "JOB_CANCELLED":
        err_code = "E_CANCELLED"
        err_msg = "Đã hủy phiên chấm theo yêu cầu."
        final_status = "cancelled"
    elif isinstance(exc, OCRLowConfidenceError):
        err_code = "E004"
        err_msg = safe_msg
        final_status = "failed"
    elif isinstance(exc, OCRApiError):
        err_code = exc.error_code
        err_msg = safe_msg
        final_status = "failed"
    elif _is_credits_402_error(safe_msg):
        err_code = "E_CREDITS_402"
        err_msg = _format_credits_402_hint(provider_hint or "openrouter")
        final_status = "failed"
    else:
        err_code = "E006" if ("429" in safe_msg or "quota" in safe_msg.lower() or "rate" in safe_msg.lower()) else "E008"
        err_msg = safe_msg
        final_status = "failed"

    with _STATELESS_GRADE_JOBS_LOCK:
        job = _STATELESS_GRADE_JOBS.get(job_id)
        if not job:
            return
        if final_status == "cancelled":
            _STATELESS_GRADE_JOBS.pop(job_id, None)
            return
        job["status"] = "failed"
        job["stage"] = "failed"
        job["error_code"] = err_code
        job["error_message"] = err_msg
        job["detail"] = err_msg
        job["completed_at"] = now


async def bind_ai_request_context(request: Request):
    """FastAPI dependency gắn AIRequestContext theo từng request (ContextVar, không bao giờ đụng global singletons)."""
    raw_key = request.headers.get("x-user-ai-key") or ""
    try:
        cfg = parse_user_ai_headers(request.headers)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"error_code": "E001", "message": _redact_secret(str(exc), raw_key)},
        )
    ctx = AIRequestContext(config=cfg)
    token = set_ai_request_context(ctx)
    try:
        yield ctx
    finally:
        reset_ai_request_context(token)


def _require_mobile_auth_rate_limit(request: Request) -> None:
    if not check_mobile_auth_rate_limit(_client_ip(request)):
        raise HTTPException(
            status_code=429,
            detail={
                "error_code": "E006",
                "message": "Quá nhiều yêu cầu xác thực AI di động. Vui lòng thử lại sau 60 giây.",
            },
        )


def _sanitize_excel_cell(val):
    """Chống Excel Formula Injection (=, +, -, @, tab/CR) cho mọi ô chuỗi, giữ nguyên kiểu số."""
    if isinstance(val, str):
        stripped = val.lstrip(" \t\r\n")
        if val.startswith(("=", "+", "-", "@", "\t", "\r")) or stripped.startswith(("=", "+", "-", "@")):
            return f"'{val}"
    return val


def _sanitize_record_for_excel(rec: SubmissionGradingRecord) -> SubmissionGradingRecord:
    clean = rec.model_copy(deep=True)
    clean.submission_id = str(_sanitize_excel_cell(clean.submission_id))
    clean.student_name = str(_sanitize_excel_cell(clean.student_name))
    if clean.teacher_note is not None:
        clean.teacher_note = str(_sanitize_excel_cell(clean.teacher_note))
    for qr in clean.question_results:
        qr.question_id = str(_sanitize_excel_cell(qr.question_id))
        qr.teacher_summary_comment = str(_sanitize_excel_cell(qr.teacher_summary_comment))
        for ce in (qr.criteria_evaluations or qr.criteria_evaluation):
            ce.criterion_id = str(_sanitize_excel_cell(ce.criterion_id))
            ce.name = str(_sanitize_excel_cell(ce.name))
            ce.feedback = str(_sanitize_excel_cell(ce.feedback))
    return clean


def _build_custom_table_excel_bytes(title: str, columns: list[str], rows: list[list]) -> bytes:
    """Tạo file .xlsx trực tiếp trên BytesIO cho sổ điểm tùy biến cục bộ (0 disk, 0 SQLite, chống formula injection)."""
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    ws = wb.active
    safe_sheet = re.sub(r"[:\\/?*\[\]]+", "_", (title or "Bang_Diem").strip())[:31] or "Bang_Diem"
    ws.title = safe_sheet

    header_fill = PatternFill(start_color="4F46E5", end_color="4F46E5", fill_type="solid")
    zebra_fill = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")
    header_font = Font(name="Arial", size=11, bold=True, color="FFFFFF")
    normal_font = Font(name="Arial", size=10)
    thin_border = Border(
        left=Side(style="thin", color="CBD5E1"),
        right=Side(style="thin", color="CBD5E1"),
        top=Side(style="thin", color="CBD5E1"),
        bottom=Side(style="thin", color="CBD5E1"),
    )

    safe_cols = [_sanitize_excel_cell(str(c)) for c in columns]
    ws.append(safe_cols)
    for c_idx in range(1, len(safe_cols) + 1):
        cell = ws.cell(row=1, column=c_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = thin_border

    for r_idx, raw_row in enumerate(rows, start=2):
        row_vals = list(raw_row) if isinstance(raw_row, (list, tuple)) else [raw_row]
        safe_row = [_sanitize_excel_cell(v) for v in row_vals]
        ws.append(safe_row)
        for c_idx in range(1, max(len(safe_cols), len(safe_row)) + 1):
            cell = ws.cell(row=r_idx, column=c_idx)
            cell.font = normal_font
            cell.border = thin_border
            if r_idx % 2 == 1:
                cell.fill = zebra_fill

    for col in ws.columns:
        max_len = max(len(str(cell.value or "")) for cell in col)
        ws.column_dimensions[get_column_letter(col[0].column)].width = min(60, max(max_len + 3, 10))

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()

router = APIRouter()

# Giữ tham chiếu dict để tương thích ngược nếu code ngoài có import trực tiếp
EXAM_DB: dict[str, ExamRubric] = {}
SUBMISSION_DB: dict[str, SubmissionGradingRecord] = {}


def get_auto_rubric() -> ExamRubric:
    """Barem linh hoạt: AI tự động nhận diện đề bài trong ảnh và sinh tiêu chí chấm."""
    return ExamRubric(
        exam_id="AUTO",
        title="Tự động nhận diện Đề bài (AI Auto)",
        exam_title="Tự động nhận diện Đề bài (AI Auto)",
        total_points=10.0,
        rubric_version=1,
        questions=[
            QuestionRubric(
                question_id="AUTO",
                question_text="AUTO",
                max_score=10.0,
                total_points=10.0,
                allow_error_propagation=True,
                criteria=[],
            )
        ],
    )


def get_default_secondary_math_rubric() -> ExamRubric:
    """Tạo đề thi mẫu: Kiểm tra Toán 9 - Giải phương trình chứa ẩn ở mẫu."""
    return ExamRubric(
        exam_id="TOAN9_01",
        title="Kiểm tra 15p: Giải phương trình chứa ẩn ở mẫu",
        exam_title="Kiểm tra 15p: Giải phương trình chứa ẩn ở mẫu",
        total_points=2.0,
        rubric_version=1,
        questions=[
            QuestionRubric(
                question_id="Q1",
                question_text="Giải phương trình: x/(x-2) + 1 = 4/(x-2)",
                max_score=2.0,
                total_points=2.0,
                allow_error_propagation=True,
                criteria=[
                    RubricCriterion(
                        criterion_id="Q1_C1_DKXD",
                        name="Tìm điều kiện xác định",
                        description="Đặt điều kiện mẫu thức khác 0: x != 2",
                        max_score=0.5,
                        max_points=0.5,
                        required_logic="x \\neq 2",
                    ),
                    RubricCriterion(
                        criterion_id="Q1_C2_BIEN_DOI",
                        name="Quy đồng và giải phương trình",
                        description="Quy đồng khử mẫu ra 2x = 6 <=> x = 3",
                        max_score=1.0,
                        max_points=1.0,
                        required_logic="x + (x - 2) = 4 \\Leftrightarrow 2x = 6 \\Leftrightarrow x = 3",
                        depends_on=["Q1_C1_DKXD"],
                    ),
                    RubricCriterion(
                        criterion_id="Q1_C3_KET_LUAN",
                        name="Đối chiếu điều kiện và kết luận tập nghiệm",
                        description="Đối chiếu x = 3 thỏa mãn ĐKXĐ, S = {3}",
                        max_score=0.5,
                        max_points=0.5,
                        required_logic="x = 3 thỏa mãn ĐKXĐ, S = {3}",
                        depends_on=["Q1_C2_BIEN_DOI"],
                    ),
                ],
            )
        ],
    )


def _seed_default_exams() -> None:
    for rubric in (get_auto_rubric(), get_default_secondary_math_rubric()):
        if not db.get_exam(rubric.exam_id):
            db.save_exam(rubric)
        EXAM_DB[rubric.exam_id] = rubric


_seed_default_exams()


def _validate_rubric_upload_file(file: UploadFile, content: bytes) -> None:
    """
    Kiểm tra an toàn file tải lên cho Rubric Studio (v1.4.0):
    - Chấp nhận JPEG, PNG, WEBP, PDF, và Word `.docx` (kể cả `application/octet-stream`/rỗng từ iOS Safari).
    - Từ chối file Word cũ `.doc` (theo đuôi hoặc OLE2 magic `\\xd0\\xcf\\x11\\xe0`) bằng thông báo rõ ràng.
    - Giới hạn `<= 25MB` mỗi file + kiểm tra ZIP bomb (`<= 25MB` giải nén, `<= 500` entries) cho `.docx`.
    """
    content_type = (file.content_type or "").lower().strip()
    filename = os.path.basename(file.filename or "")
    low_name = filename.lower()

    if len(content) == 0:
        raise HTTPException(
            status_code=400,
            detail={"error_code": "E001", "message": "File tải lên bị rỗng (0 bytes)."},
        )
    if len(content) > DOCX_MAX_COMPRESSED_BYTES:
        raise HTTPException(
            status_code=413,
            detail={"error_code": "E003", "message": "Dung lượng file vượt quá giới hạn 25MB."},
        )

    # Chặn legacy .doc (OLE2)
    if (low_name.endswith(".doc") and not low_name.endswith(".docx")) or content[:4] == b"\xd0\xcf\x11\xe0":
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "E001",
                "message": "Định dạng Word cũ (.doc) chưa được hỗ trợ. Vui lòng mở file bằng Word hoặc Google Docs, chọn 'Lưu dưới dạng .docx' rồi tải lên lại.",
            },
        )

    is_docx_mime = content_type in (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/octet-stream",
        "",
    )
    if low_name.endswith(".docx") or (
        content_type == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    ):
        if not is_docx_mime and content_type not in ("application/zip", "application/x-zip-compressed"):
            raise HTTPException(
                status_code=400,
                detail={"error_code": "E001", "message": "Định dạng MIME không khớp tệp Word .docx."},
            )
        try:
            validate_docx_bytes(content, filename=filename or "exam.docx")
        except ValueError as exc:
            status_c = 413 if "25MB" in str(exc) else 400
            err_c = "E003" if status_c == 413 else "E001"
            raise HTTPException(status_code=status_c, detail={"error_code": err_c, "message": str(exc)})
        return

    allowed_types = ("image/jpeg", "image/png", "image/jpg", "image/webp", "application/pdf")
    if content_type not in allowed_types and not low_name.endswith((".jpg", ".jpeg", ".png", ".webp", ".pdf")):
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "E001",
                "message": "Định dạng file không hỗ trợ. Chỉ chấp nhận ảnh (JPEG, PNG, WEBP), PDF hoặc Word (.docx).",
            },
        )


def _validate_upload_image_or_pdf(file: UploadFile, content: bytes) -> None:
    content_type = (file.content_type or "").lower()
    filename = (file.filename or "").lower()
    allowed_types = ("image/jpeg", "image/png", "image/jpg", "image/webp", "application/pdf")
    if content_type not in allowed_types and not filename.endswith((".jpg", ".jpeg", ".png", ".webp", ".pdf")):
        raise HTTPException(
            status_code=400,
            detail={"error_code": "E001", "message": "Định dạng file không hỗ trợ. Chỉ chấp nhận JPEG, PNG, WEBP, PDF."},
        )
    if len(content) == 0:
        raise HTTPException(
            status_code=400,
            detail={"error_code": "E001", "message": "File tải lên bị rỗng (0 bytes)."},
        )
    if len(content) > 50 * 1024 * 1024:
        raise HTTPException(
            status_code=413,
            detail={"error_code": "E003", "message": "Dung lượng file vượt quá giới hạn 50MB."},
        )


@router.get("/health")
def health_check():
    db_ok = db.ping()
    return JSONResponse(
        status_code=200 if db_ok else 503,
        content={
            "status": "ok" if db_ok else "degraded",
            "service": "EduMark AI Backbone",
            "version": settings.VERSION,
            "db_ok": db_ok,
        },
    )


@router.get("/system/mobile-access")
def get_mobile_access_info(
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    """Trả về đường dẫn LAN HTTPS, Public Tunnel HTTPS (Tailscale Funnel) & HTTP để mở Mobile App /app."""
    _require_admin_guard(x_admin_token)
    import re as _re
    import socket
    import subprocess

    lan_ip = "127.0.0.1"
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(0.4)
            s.connect(("8.8.8.8", 80))
            cand = s.getsockname()[0]
            if cand and not cand.startswith("127."):
                lan_ip = cand
    except Exception:
        try:
            cand = socket.gethostbyname(socket.gethostname())
            if cand and not cand.startswith("127."):
                lan_ip = cand
        except Exception:
            pass

    public_https_url = ""
    try:
        proc = subprocess.run(
            ["tailscale", "funnel", "status"],
            capture_output=True,
            text=True,
            timeout=1.5,
        )
        if proc.returncode == 0 and proc.stdout:
            m_ts = _re.search(r"(https://[a-zA-Z0-9.-]+\.ts\.net)", proc.stdout)
            if m_ts and "8000" in proc.stdout:
                public_https_url = m_ts.group(1).rstrip("/") + "/app"
    except Exception:
        pass

    project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    cert_ready = os.path.isfile(os.path.join(project_root, "certs", "edumark.crt"))
    return {
        "lan_ip": lan_ip,
        "http_url": f"http://{lan_ip}:8000/app",
        "https_url": f"https://{lan_ip}:8443/app",
        "public_https_url": public_https_url,
        "tunnel_active": bool(public_https_url),
        "cert_ready": cert_ready,
    }


def _validate_safe_id(value: str, label: str = "ID") -> str:
    s = (value or "").strip()
    if not s or ".." in s or "/" in s or "\\" in s or any(ord(c) < 32 for c in s):
        raise HTTPException(
            status_code=400,
            detail={"error_code": "E001", "message": f"{label} không hợp lệ: không được chứa ký tự đường dẫn."},
        )
    return s


def _upsert_env_file(env_path: str, updates: dict[str, str]) -> None:
    """Cập nhật khóa .env an toàn, giữ nguyên mọi biến môi trường hiện có."""
    lines: list[str] = []
    if os.path.isfile(env_path):
        with open(env_path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()

    remaining = {k: str(v) for k, v in updates.items()}
    new_lines: list[str] = []
    for ln in lines:
        stripped = ln.strip()
        if stripped and not stripped.startswith("#") and "=" in ln:
            k = ln.split("=", 1)[0].strip()
            if k in remaining:
                new_lines.append(f"{k}={remaining.pop(k)}")
                continue
        new_lines.append(ln)
    for k, v in remaining.items():
        new_lines.append(f"{k}={v}")

    with open(env_path, "w", encoding="utf-8") as f:
        f.write("\n".join(new_lines) + "\n")


_SAFE_HOST_RE = re.compile(r"^(?:\[[A-Fa-f0-9:.]+\]|[A-Za-z0-9.\-]+)(?::\d{1,5})?$")


def _require_admin_guard(x_admin_token: str | None) -> None:
    expected = (settings.ADMIN_API_TOKEN or "").strip()
    if expected or settings.ENVIRONMENT != "local":
        provided = (x_admin_token or "").strip()
        if not expected or not hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8")):
            raise HTTPException(
                status_code=403,
                detail={"error_code": "E007", "message": "Không có quyền thay đổi cấu hình AI Provider trên môi trường này."},
            )


def _resolve_public_origin(request: Request) -> str:
    if (settings.PUBLIC_BASE_URL or "").strip():
        return settings.PUBLIC_BASE_URL.strip().rstrip("/")
    if settings.TRUST_PROXY_HEADERS:
        proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
        xf_host = (request.headers.get("x-forwarded-host") or "").split(",")[0].strip()
        if xf_host and _SAFE_HOST_RE.fullmatch(xf_host):
            scheme = proto if proto in ("http", "https") else request.url.scheme
            return f"{scheme}://{xf_host}".rstrip("/")
        if proto in ("http", "https"):
            host = (request.headers.get("host") or request.url.netloc or "").strip()
            if host and _SAFE_HOST_RE.fullmatch(host):
                return f"{proto}://{host}".rstrip("/")
    return str(request.base_url).rstrip("/")


def _client_ip(request: Request) -> str:
    from backend.app.services.access_control import extract_client_ip

    return extract_client_ip(request)


@router.get("/config/key-status")
def get_key_status() -> dict:
    from backend.app.services.agent1_ocr import vision_agent

    requires_admin = bool(settings.ADMIN_API_TOKEN or settings.ENVIRONMENT != "local")
    accounts = db.list_provider_accounts()
    active_acc = db.get_active_provider_account()
    if active_acc:
        san = sanitize_account(active_acc)
        return {
            "configured": vision_agent.is_live,
            "provider": san["provider"],
            "provider_display_name": san["provider_display_name"],
            "model": san["vision_model"],
            "vision_model": san["vision_model"],
            "reasoning_model": san["reasoning_model"],
            "active_account_id": san["account_id"],
            "account_label": san["label"],
            "auth_type": san["auth_type"],
            "connected_count": len(accounts),
            "requires_admin_token": requires_admin,
        }

    has_openai = bool(settings.OPENAI_API_KEY and not settings.OPENAI_API_KEY.startswith("mock_"))
    has_gemini = bool(settings.GEMINI_API_KEY and not settings.GEMINI_API_KEY.startswith("mock_"))
    has_key = has_openai or has_gemini
    pref = (settings.AI_PROVIDER or "openai").lower()
    if pref == "gemini" and has_gemini:
        provider, model = "gemini", settings.DEFAULT_VISION_MODEL
        disp = "Google Gemini"
    elif has_openai:
        provider, model = "openai", settings.DEFAULT_OPENAI_MODEL
        disp = "OpenAI"
    elif has_gemini:
        provider, model = "gemini", settings.DEFAULT_VISION_MODEL
        disp = "Google Gemini"
    else:
        provider, model = "mock", settings.DEFAULT_VISION_MODEL
        disp = "Mock Offline"

    return {
        "configured": has_key,
        "provider": provider,
        "provider_display_name": disp,
        "model": model,
        "vision_model": model,
        "reasoning_model": settings.DEFAULT_REASONING_MODEL if provider == "gemini" else model,
        "active_account_id": "",
        "account_label": "",
        "auth_type": "api_key" if has_key else "mock",
        "connected_count": len(accounts),
        "requires_admin_token": requires_admin,
    }


@router.post("/config/key")
def update_api_key(
    req: dict,
    request: Request,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    """Lưu API Key vào runtime & .env an toàn (giữ nguyên biến môi trường khác)."""
    _require_admin_guard(x_admin_token)

    from backend.app.core.cache import cache

    new_key = str(req.get("api_key", "")).strip()
    if not new_key:
        raise HTTPException(status_code=400, detail="API Key không được để trống")
    if any(ch in new_key for ch in ("\r", "\n", "\x00")):
        raise HTTPException(status_code=400, detail="API Key chứa ký tự điều khiển không hợp lệ.")

    if new_key.startswith("sk-or-"):
        target_provider = "openrouter"
        quick_label = "OpenRouter (Quick Key)"
    elif new_key.startswith("sk-"):
        target_provider = "openai"
        quick_label = "OpenAI (Quick Key)"
    else:
        target_provider = "gemini"
        quick_label = "Gemini (Quick Key)"

    try:
        acct = create_or_update_api_key_account(
            provider=target_provider,
            api_key=new_key,
            label=quick_label,
            activate=True,
            verify_live=(not new_key.startswith("mock_")),
            client_ip=_client_ip(request),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    cache.clear()
    project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    env_path = os.path.join(project_root, ".env")
    env_updates: dict[str, str] = {}
    if target_provider == "openai":
        settings.AI_PROVIDER = "openai"
        settings.OPENAI_API_KEY = new_key
        env_updates = {"AI_PROVIDER": "openai", "OPENAI_API_KEY": new_key}
        msg = f"Đã kích hoạt OpenAI ({settings.DEFAULT_OPENAI_MODEL}) thành công!"
    elif target_provider == "openrouter":
        settings.OPENROUTER_API_KEY = new_key
        env_updates = {"OPENROUTER_API_KEY": new_key}
        msg = "Đã kích hoạt OpenRouter thành công!"
    else:
        settings.AI_PROVIDER = "gemini"
        settings.GEMINI_API_KEY = new_key
        env_updates = {"AI_PROVIDER": "gemini", "GEMINI_API_KEY": new_key}
        msg = f"Đã kích hoạt Google Gemini ({settings.DEFAULT_VISION_MODEL}) thành công!"

    if settings.ENVIRONMENT == "local" and env_updates:
        try:
            _upsert_env_file(env_path, env_updates)
        except OSError:
            pass

    db.log_provider_auth_event(
        provider=target_provider,
        event_type="legacy_key_updated",
        status="success",
        detail=f"Cập nhật key qua /config/key cho tài khoản {acct['label']}",
        account_id=acct["account_id"],
        client_ip=_client_ip(request),
    )
    return {"status": "ok", "message": msg, "account": acct}


# --- Exam CRUD ---
@router.get("/exams", response_model=list[ExamRubric])
def list_exams() -> list[ExamRubric]:
    return db.list_exams()


@router.get("/exams/{exam_id}", response_model=ExamRubric)
def get_exam(exam_id: str) -> ExamRubric:
    _validate_safe_id(exam_id, "Mã đề thi")
    exam = db.get_exam(exam_id)
    if not exam:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "E002", "message": f"Không tìm thấy đề thi với mã: {exam_id}"},
        )
    return exam


@router.post("/exams", response_model=ExamRubric)
def create_exam(rubric: ExamRubric) -> ExamRubric:
    rubric.exam_id = _validate_safe_id(rubric.exam_id, "Mã đề thi")
    db.save_exam(rubric)
    EXAM_DB[rubric.exam_id] = rubric
    return rubric


@router.put("/exams/{exam_id}", response_model=ExamRubric)
def update_exam(exam_id: str, rubric: ExamRubric) -> ExamRubric:
    _validate_safe_id(exam_id, "Mã đề thi")
    if not db.get_exam(exam_id):
        raise HTTPException(
            status_code=404,
            detail={"error_code": "E002", "message": f"Không tìm thấy đề thi với mã: {exam_id}"},
        )
    rubric.exam_id = exam_id
    db.save_exam(rubric)
    EXAM_DB[exam_id] = rubric
    return rubric


@router.delete("/exams/{exam_id}")
def delete_exam(
    exam_id: str,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    _require_admin_guard(x_admin_token)
    _validate_safe_id(exam_id, "Mã đề thi")
    if exam_id == "AUTO":
        raise HTTPException(
            status_code=400,
            detail={"error_code": "E001", "message": "Không thể xóa barem hệ thống AUTO."},
        )
    deleted = db.delete_exam(exam_id)
    if not deleted:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "E002", "message": f"Không tìm thấy đề thi với mã: {exam_id}"},
        )
    EXAM_DB.pop(exam_id, None)
    return {"status": "deleted", "exam_id": exam_id}


@router.post("/exams/generate-from-files", response_model=ExamRubric)
async def generate_exam_rubric_from_files(
    files: list[UploadFile] = File(...),
    title: str = Form(""),
    grade: int = Form(7),
    total_points: float = Form(10.0),
    extra_notes: str = Form(""),
    mode: str = Form("exam_only_presolve"),
    save_immediately: bool = Form(True),
    _ai_ctx: AIRequestContext = Depends(bind_ai_request_context),
) -> ExamRubric:
    """Chụp / Tải lên ảnh, PDF hoặc Word (.docx) Đề thi (& Đáp án) -> AI tạo Biểu điểm chuẩn (0 SQLite khi save_immediately=false)."""
    if not files:
        raise HTTPException(
            status_code=400,
            detail={"error_code": "E001", "message": "Vui lòng chọn ít nhất 1 tệp ảnh, PDF hoặc Word (.docx)."},
        )
    if len(files) > 10:
        raise HTTPException(
            status_code=400,
            detail={"error_code": "E001", "message": "Hỗ trợ tối đa 10 tệp cho một đề thi."},
        )

    files_data: list[tuple[str, bytes]] = []
    for f in files:
        content = await f.read()
        _validate_rubric_upload_file(f, content)
        files_data.append((os.path.basename(f.filename or "exam.jpg"), content))

    secret_val = _ai_ctx.config.effective_secret if _ai_ctx.config else ""
    try:
        rubric = await run_in_threadpool(
            extract_rubric_from_files,
            files_data=files_data,
            title=title,
            grade=grade,
            total_points=total_points,
            extra_notes=extra_notes,
            mode=mode,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error_code": "E001", "message": _redact_secret(str(exc), secret_val)})
    except Exception as exc:
        safe_msg = _redact_secret(str(exc), secret_val)
        if _is_credits_402_error(safe_msg):
            raise HTTPException(status_code=402, detail={"error_code": "E_CREDITS_402", "message": safe_msg})
        raise HTTPException(
            status_code=503,
            detail={"error_code": "E008", "message": f"Không thể trích xuất biểu điểm từ đề thi: {safe_msg}"},
        )

    if save_immediately:
        db.save_exam(rubric)
        EXAM_DB[rubric.exam_id] = rubric
    return rubric


@router.post("/exams/generate-from-text", response_model=ExamRubric)
def generate_exam_rubric_from_text(
    req: GenerateRubricTextRequest,
    _ai_ctx: AIRequestContext = Depends(bind_ai_request_context),
) -> ExamRubric:
    """Tạo Biểu điểm chuẩn từ văn bản Đề thi/Đáp án hoặc AI tự soạn đề (`mode='ai_generate'`)."""
    secret_val = _ai_ctx.config.effective_secret if _ai_ctx.config else ""
    try:
        rubric = extract_rubric_from_text(
            exam_text=req.exam_text,
            title=req.title,
            grade=req.grade,
            total_points=req.total_points,
            mode=req.mode,
            question_count=req.question_count,
            difficulty=req.difficulty,
            topic=req.topic,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error_code": "E001", "message": _redact_secret(str(exc), secret_val)})
    except Exception as exc:
        safe_msg = _redact_secret(str(exc), secret_val)
        if _is_credits_402_error(safe_msg):
            raise HTTPException(status_code=402, detail={"error_code": "E_CREDITS_402", "message": safe_msg})
        raise HTTPException(
            status_code=503,
            detail={"error_code": "E008", "message": f"Không thể tạo biểu điểm từ văn bản: {safe_msg}"},
        )

    if req.save_immediately:
        db.save_exam(rubric)
        EXAM_DB[rubric.exam_id] = rubric
    return rubric


# --- Mobile Pre-Capture Quality Check ---
@router.post("/submissions/quality-check", response_model=ImageQualityReport)
async def check_capture_quality(file: UploadFile = File(...)) -> ImageQualityReport:
    """Đánh giá nhanh độ nét & ánh sáng ảnh chụp điện thoại trước khi gửi chấm AI."""
    image_bytes = await file.read()
    _validate_upload_image_or_pdf(file, image_bytes)
    return await run_in_threadpool(assess_capture_quality, image_bytes)


# --- Submissions Listing & Grading ---
@router.get("/submissions", response_model=list[SubmissionGradingRecord])
def list_submissions(
    exam_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
) -> list[SubmissionGradingRecord]:
    return db.list_submissions(exam_id=exam_id, status=status, limit=limit)


def _resolve_rubric(exam_id: str, rubric_json: str = "") -> ExamRubric:
    raw_rj = (rubric_json or "").strip()
    if raw_rj:
        if len(raw_rj.encode("utf-8")) > 512 * 1024:
            raise HTTPException(
                status_code=413,
                detail={"error_code": "E003", "message": "Biểu điểm rubric_json vượt quá giới hạn tối đa 512KB."},
            )
        try:
            return ExamRubric.model_validate_json(raw_rj)
        except Exception as exc:
            raise HTTPException(
                status_code=400,
                detail={"error_code": "E001", "message": f"rubric_json không hợp lệ: {exc}"},
            )
    exam_id_norm = (exam_id or "").strip()
    if not exam_id_norm or exam_id_norm == "AUTO":
        return get_auto_rubric()
    existing = db.get_exam(exam_id_norm)
    if existing:
        return existing
    return get_auto_rubric()


@router.post("/submissions/grade", response_model=SubmissionGradingRecord)
async def grade_submission(
    file: UploadFile = File(...),
    exam_id: str = Form("AUTO"),
    student_name: str = Form("Học sinh ẩn danh"),
    persist: bool = Form(True),
    rubric_json: str = Form(""),
    grading_strictness: str = Form("lenient"),
    _ai_ctx: AIRequestContext = Depends(bind_ai_request_context),
) -> SubmissionGradingRecord:
    """Tải lên 1 ảnh bài thi và chạy qua Pipeline AI tự động (hỗ trợ persist=false không ghi đĩa/SQLite)."""
    image_bytes = await file.read()
    _validate_upload_image_or_pdf(file, image_bytes)
    rubric = _resolve_rubric(exam_id, rubric_json)
    strictness = normalize_grading_strictness(grading_strictness)
    page_name = os.path.basename(file.filename or "p01.jpg")
    secret_val = _ai_ctx.config.effective_secret if _ai_ctx.config else ""

    try:
        record = await run_in_threadpool(
            grading_pipeline.process_submission,
            image_bytes=image_bytes,
            rubric=rubric,
            student_name=student_name,
            persist=persist,
            page_filenames=[page_name],
            grading_strictness=strictness,
        )
    except OCRLowConfidenceError as exc:
        raise HTTPException(status_code=422, detail={"error_code": "E004", "message": _redact_secret(str(exc), secret_val)})
    except OCRApiError as exc:
        safe_msg = _redact_secret(str(exc), secret_val)
        print(f"[Grade OCRApiError] {safe_msg}")
        http_status = 402 if exc.error_code == "E_CREDITS_402" else (429 if exc.error_code == "E006" else 503)
        raise HTTPException(status_code=http_status, detail={"error_code": exc.error_code, "message": safe_msg})

    if persist:
        db.save_submission(record)
        SUBMISSION_DB[record.submission_id] = record
    return record


@router.post("/submissions/grade-multipage", response_model=SubmissionGradingRecord)
async def grade_multipage_submission(
    files: list[UploadFile] = File(...),
    exam_id: str = Form("AUTO"),
    student_name: str = Form("Học sinh ẩn danh"),
    persist: bool = Form(True),
    rubric_json: str = Form(""),
    grading_strictness: str = Form("lenient"),
    _ai_ctx: AIRequestContext = Depends(bind_ai_request_context),
) -> SubmissionGradingRecord:
    """Chấm 1 bài làm viết tay gồm nhiều trang chụp từ App (1..10 ảnh; hỗ trợ persist=false stateless)."""
    if not files:
        raise HTTPException(
            status_code=400,
            detail={"error_code": "E001", "message": "Vui lòng chụp hoặc chọn ít nhất 1 trang bài làm."},
        )
    if len(files) > 10:
        raise HTTPException(
            status_code=400,
            detail={"error_code": "E001", "message": "Một bài nộp hỗ trợ tối đa 10 trang ảnh."},
        )

    pages_bytes: list[bytes] = []
    page_filenames: list[str] = []
    for idx, f in enumerate(files, start=1):
        data = await f.read()
        _validate_upload_image_or_pdf(f, data)
        pages_bytes.append(data)
        page_filenames.append(os.path.basename(f.filename or f"p{idx:02d}.jpg"))

    rubric = _resolve_rubric(exam_id, rubric_json)
    strictness = normalize_grading_strictness(grading_strictness)
    secret_val = _ai_ctx.config.effective_secret if _ai_ctx.config else ""

    try:
        record = await run_in_threadpool(
            grading_pipeline.process_multipage_submission,
            pages_bytes=pages_bytes,
            rubric=rubric,
            student_name=student_name,
            persist=persist,
            page_filenames=page_filenames,
            grading_strictness=strictness,
        )
    except OCRLowConfidenceError as exc:
        raise HTTPException(status_code=422, detail={"error_code": "E004", "message": _redact_secret(str(exc), secret_val)})
    except OCRApiError as exc:
        safe_msg = _redact_secret(str(exc), secret_val)
        print(f"[Grade OCRApiError] {safe_msg}")
        http_status = 402 if exc.error_code == "E_CREDITS_402" else (429 if exc.error_code == "E006" else 503)
        raise HTTPException(status_code=http_status, detail={"error_code": exc.error_code, "message": safe_msg})

    if persist:
        db.save_submission(record)
        SUBMISSION_DB[record.submission_id] = record
    return record


@router.post("/submissions/grade-folder-upload", response_model=SubmissionGradingRecord)
async def grade_folder_upload(
    files: list[UploadFile] = File(...),
    exam_id: str = Form("AUTO"),
    student_name: str = Form("Học sinh ẩn danh"),
    persist: bool = Form(True),
    rubric_json: str = Form(""),
    grading_strictness: str = Form("lenient"),
    _ai_ctx: AIRequestContext = Depends(bind_ai_request_context),
) -> SubmissionGradingRecord:
    """
    Chế độ A (Upload từ Web UI): Nhận cả Folder ảnh bài làm lộn xộn của 1 học sinh,
    OCR song song, tự sắp xếp lại Câu 1 -> 2 -> 3, ghép mảnh cùng câu và chấm trọn bộ.
    """
    files_data: list[tuple[str, bytes]] = []
    for f in files:
        fname = os.path.basename(f.filename or "image.jpg")
        if not fname.lower().endswith(ALLOWED_IMAGE_EXTS):
            continue
        raw = await f.read()
        if len(raw) == 0:
            continue
        if len(raw) > 50 * 1024 * 1024:
            raise HTTPException(
                status_code=413,
                detail={"error_code": "E003", "message": f"File {fname} vượt quá giới hạn 50MB."},
            )
        files_data.append((fname, raw))

    if not files_data:
        raise HTTPException(
            status_code=400,
            detail={"error_code": "E001", "message": "Folder tải lên không chứa file ảnh hợp lệ (.jpg, .png, .webp)."},
        )
    if len(files_data) > 30:
        raise HTTPException(
            status_code=400,
            detail={"error_code": "E001", "message": "Một folder học sinh hỗ trợ tối đa 30 ảnh."},
        )

    rubric = _resolve_rubric(exam_id, rubric_json)
    strictness = normalize_grading_strictness(grading_strictness)
    secret_val = _ai_ctx.config.effective_secret if _ai_ctx.config else ""
    try:
        record = await run_in_threadpool(
            grade_student_folder,
            files_data=files_data,
            rubric=rubric,
            student_name=student_name,
            persist=persist,
            grading_strictness=strictness,
        )
    except OCRLowConfidenceError as exc:
        raise HTTPException(status_code=422, detail={"error_code": "E004", "message": _redact_secret(str(exc), secret_val)})
    except OCRApiError as exc:
        safe_msg = _redact_secret(str(exc), secret_val)
        print(f"[Folder Grade OCRApiError] {safe_msg}")
        http_status = 402 if exc.error_code == "E_CREDITS_402" else (429 if exc.error_code == "E006" else 503)
        raise HTTPException(status_code=http_status, detail={"error_code": exc.error_code, "message": safe_msg})

    if persist:
        db.save_submission(record)
        SUBMISSION_DB[record.submission_id] = record
    return record


@router.post("/submissions/grade-folder-path", response_model=SubmissionGradingRecord)
def grade_folder_path(
    req: FolderPathGradeRequest,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> SubmissionGradingRecord:
    """
    Chế độ A (Đường dẫn Folder local trên máy): Quét trực tiếp thư mục ảnh local,
    OCR song song, tự sắp xếp lại câu lộn xộn và chấm trọn bộ.
    """
    if settings.ENVIRONMENT != "local":
        raise HTTPException(status_code=403, detail={"error_code": "E007", "message": "Chỉ hỗ trợ đọc đường dẫn thư mục local khi ENVIRONMENT=local."})
    _require_admin_guard(x_admin_token)
    try:
        files_data = load_images_from_local_folder(req.folder_path, max_files=30)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail={"error_code": "E002", "message": str(exc)})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error_code": "E001", "message": str(exc)})

    rubric = _resolve_rubric(req.exam_id)
    strictness = normalize_grading_strictness(req.grading_strictness)
    try:
        record = grade_student_folder(
            files_data=files_data,
            rubric=rubric,
            student_name=req.student_name,
            grading_strictness=strictness,
        )
    except OCRLowConfidenceError as exc:
        raise HTTPException(status_code=422, detail={"error_code": "E004", "message": str(exc)})
    except OCRApiError as exc:
        print(f"[Folder Path Grade OCRApiError] {exc}")
        http_status = 429 if exc.error_code == "E006" else 503
        raise HTTPException(status_code=http_status, detail={"error_code": exc.error_code, "message": str(exc)})

    db.save_submission(record)
    SUBMISSION_DB[record.submission_id] = record
    return record


@router.post("/submissions/grade-folder-smart-upload", response_model=SmartFolderBatchResult)
async def grade_folder_smart_upload(
    files: list[UploadFile] = File(...),
    exam_id: str = Form("AUTO"),
    persist: bool = Form(True),
    rubric_json: str = Form(""),
    grading_strictness: str = Form("lenient"),
    _ai_ctx: AIRequestContext = Depends(bind_ai_request_context),
) -> SmartFolderBatchResult:
    """
    Chế độ Thông Minh (v0.3.0 / v1.3.0 Stateless):
    Quét toàn bộ ảnh trong folder, tự xoay ảnh ngang 90°/180°/270°, tự động tách
    nhiều học sinh thành từng nhóm riêng (khi persist=false: 0 ghi đĩa/SQLite).
    """
    files_data: list[tuple[str, bytes]] = []
    for f in files:
        fname = os.path.basename(f.filename or "image.jpg")
        if not fname.lower().endswith(ALLOWED_IMAGE_EXTS):
            continue
        raw = await f.read()
        if len(raw) == 0:
            continue
        if len(raw) > 50 * 1024 * 1024:
            raise HTTPException(
                status_code=413,
                detail={"error_code": "E003", "message": f"File {fname} vượt quá giới hạn 50MB."},
            )
        files_data.append((fname, raw))

    if not files_data:
        raise HTTPException(
            status_code=400,
            detail={"error_code": "E001", "message": "Folder tải lên không chứa file ảnh hợp lệ (.jpg, .png, .webp)."},
        )
    if len(files_data) > 50:
        raise HTTPException(
            status_code=400,
            detail={"error_code": "E001", "message": "Một lần xử lý hỗ trợ tối đa 50 ảnh."},
        )

    rubric = _resolve_rubric(exam_id, rubric_json)
    strictness = normalize_grading_strictness(grading_strictness)
    secret_val = _ai_ctx.config.effective_secret if _ai_ctx.config else ""
    try:
        batch_res = await run_in_threadpool(
            grade_smart_folder_multistudent,
            files_data=files_data,
            rubric=rubric,
            persist=persist,
            grading_strictness=strictness,
        )
    except OCRLowConfidenceError as exc:
        raise HTTPException(status_code=422, detail={"error_code": "E004", "message": _redact_secret(str(exc), secret_val)})
    except OCRApiError as exc:
        safe_msg = _redact_secret(str(exc), secret_val)
        print(f"[Smart Folder OCRApiError] {safe_msg}")
        http_status = 402 if exc.error_code == "E_CREDITS_402" else (429 if exc.error_code == "E006" else 503)
        raise HTTPException(status_code=http_status, detail={"error_code": exc.error_code, "message": safe_msg})

    if persist:
        for rec in batch_res.students:
            db.save_submission(rec)
            SUBMISSION_DB[rec.submission_id] = rec
    return batch_res


# --- v1.4.0 Stateless On-Demand Vector Geometry Reconstruction (0 SQLite, 0 disk) ---
@router.post("/submissions/reconstruct-geometry")
async def reconstruct_geometry_diagram(
    file: UploadFile = File(...),
    question_id: str = Form("Câu 1"),
    question_text: str = Form(""),
    ocr_lines_json: str = Form(""),
    persist: bool = Form(False),
    _ai_ctx: AIRequestContext = Depends(bind_ai_request_context),
):
    """
    Dựng lại hình vẽ Hình học từ ảnh trang bài làm thành đặc tả vector `GeometryDiagramSpec` an toàn (0 SQLite, 0 đĩa).
    Mobile gửi ảnh nén từ IndexedDB + ngữ cảnh OCR câu hỏi, nhận JSON vector để render SVG cục bộ & lưu trên máy.
    """
    image_bytes = await file.read()
    _validate_upload_image_or_pdf(file, image_bytes)
    if len(image_bytes) > 25 * 1024 * 1024:
        raise HTTPException(
            status_code=413,
            detail={"error_code": "E003", "message": "Dung lượng ảnh dựng hình vượt quá 25MB."},
        )

    ctx_parts: list[str] = []
    if (question_text or "").strip():
        ctx_parts.append(question_text.strip())
    if (ocr_lines_json or "").strip():
        try:
            parsed_lines = json.loads(ocr_lines_json)
            if isinstance(parsed_lines, list):
                for item in parsed_lines[:40]:
                    if isinstance(item, str) and item.strip():
                        ctx_parts.append(item.strip())
                    elif isinstance(item, dict):
                        if item.get("is_strikethrough") or str(item.get("line_type") or "").lower() == "scratch":
                            continue
                        txt = str(item.get("raw_text") or item.get("latex") or "").strip()
                        if txt:
                            ctx_parts.append(txt)
        except Exception:
            pass

    context_text = "\n".join(ctx_parts)
    secret_val = _ai_ctx.config.effective_secret if _ai_ctx.config else ""
    try:
        diagram, _ = await run_in_threadpool(
            extract_geometry_diagram_from_image,
            image_bytes=image_bytes,
            question_id=(question_id or "Câu 1").strip(),
            context_text=context_text,
        )
    except OCRApiError as exc:
        safe_msg = _redact_secret(str(exc), secret_val)
        http_status = 402 if exc.error_code == "E_CREDITS_402" else (429 if exc.error_code == "E006" else 503)
        raise HTTPException(status_code=http_status, detail={"error_code": exc.error_code, "message": safe_msg})
    except Exception as exc:
        safe_msg = _redact_secret(str(exc), secret_val)
        if _is_credits_402_error(safe_msg):
            raise HTTPException(status_code=402, detail={"error_code": "E_CREDITS_402", "message": safe_msg})
        raise HTTPException(status_code=503, detail={"error_code": "E008", "message": f"Không thể dựng lại hình: {safe_msg}"})

    if diagram is None:
        raise HTTPException(
            status_code=422,
            detail={
                "error_code": "E004",
                "message": "Không nhận diện được hình vẽ hình học rõ ràng trên trang ảnh này để dựng lại.",
            },
        )

    return JSONResponse(
        status_code=200,
        content={
            "ok": True,
            "question_id": (question_id or "Câu 1").strip(),
            "diagram": diagram.model_dump(mode="json"),
        },
        headers={"Cache-Control": "no-store"},
    )


# --- v1.3.1 Stateless RAM Async Grading Jobs (ZERO SQLite, ZERO disk) ---
@router.post("/submissions/grade-multipage-async", status_code=202)
async def grade_multipage_submission_async(
    files: list[UploadFile] = File(...),
    exam_id: str = Form("AUTO"),
    student_name: str = Form("Học sinh ẩn danh"),
    persist: bool = Form(False),
    rubric_json: str = Form(""),
    grading_strictness: str = Form("lenient"),
    _ai_ctx: AIRequestContext = Depends(bind_ai_request_context),
):
    """
    Khởi chạy phiên chấm đa trang bất đồng bộ trên RAM (HTTP 202 — 0 SQLite, 0 đĩa):
    - Đọc toàn bộ ảnh & sao chép `contextvars.copy_context()` TRƯỚC KHI trả về 202 (an toàn chuyển tab/Zalo/khóa màn hình).
    - Trả về `{job_id, job_secret}` để poll tiến trình + ETA và `/claim` nhận kết quả một lần.
    """
    if not files:
        raise HTTPException(
            status_code=400,
            detail={"error_code": "E001", "message": "Vui lòng chụp hoặc chọn ít nhất 1 trang bài làm."},
        )
    if len(files) > 10:
        raise HTTPException(
            status_code=400,
            detail={"error_code": "E001", "message": "Một bài nộp hỗ trợ tối đa 10 trang ảnh."},
        )

    pages_bytes: list[bytes] = []
    page_filenames: list[str] = []
    for idx, f in enumerate(files, start=1):
        data = await f.read()
        _validate_upload_image_or_pdf(f, data)
        pages_bytes.append(data)
        page_filenames.append(os.path.basename(f.filename or f"p{idx:02d}.jpg"))

    rubric = _resolve_rubric(exam_id, rubric_json)
    strictness = normalize_grading_strictness(grading_strictness)
    persist_flag = bool(persist)
    secret_val = _ai_ctx.config.effective_secret if _ai_ctx.config else ""
    provider_hint = _ai_ctx.config.provider if _ai_ctx.config else ""
    worker_ctx = contextvars.copy_context()

    job_id, _, cancel_ev, init_payload = _register_stateless_grade_job("single", len(pages_bytes))

    def _run_single_job() -> None:
        try:
            _update_stateless_job_progress(job_id, "preprocess", 5, f"Đang tiền xử lý {len(pages_bytes)} trang ảnh...", 0, len(pages_bytes))
            record = grading_pipeline.process_multipage_submission(
                pages_bytes=pages_bytes,
                rubric=rubric,
                student_name=student_name,
                persist=persist_flag,
                page_filenames=page_filenames,
                progress_callback=lambda st, pct, det, done_p, tot_p: _update_stateless_job_progress(
                    job_id, st, pct, det, done_p, tot_p
                ),
                cancel_event=cancel_ev,
                grading_strictness=strictness,
            )
            if persist_flag:
                db.save_submission(record)
                SUBMISSION_DB[record.submission_id] = record
            _finish_stateless_job_success(job_id, record.model_dump(mode="json"))
        except Exception as exc:
            _finish_stateless_job_error(job_id, exc, secret_val, provider_hint)
        finally:
            pages_bytes.clear()

    _STATELESS_GRADE_EXECUTOR.submit(worker_ctx.run, _run_single_job)
    return JSONResponse(status_code=202, content=init_payload, headers={"Cache-Control": "no-store"})


@router.post("/submissions/grade-folder-smart-upload-async", status_code=202)
async def grade_folder_smart_upload_async(
    files: list[UploadFile] = File(...),
    exam_id: str = Form("AUTO"),
    persist: bool = Form(False),
    rubric_json: str = Form(""),
    grading_strictness: str = Form("lenient"),
    _ai_ctx: AIRequestContext = Depends(bind_ai_request_context),
):
    """
    Khởi chạy phiên chấm Cả lớp (tự tách nhiều học sinh) bất đồng bộ trên RAM (HTTP 202 — 0 SQLite, 0 đĩa).
    Giữ tên route chứa `grade-folder-smart-upload` để tương thích tuyệt đối hợp đồng mobile PWA.
    """
    files_data: list[tuple[str, bytes]] = []
    for f in files:
        fname = os.path.basename(f.filename or "image.jpg")
        if not fname.lower().endswith(ALLOWED_IMAGE_EXTS):
            continue
        raw = await f.read()
        if len(raw) == 0:
            continue
        if len(raw) > 50 * 1024 * 1024:
            raise HTTPException(
                status_code=413,
                detail={"error_code": "E003", "message": f"File {fname} vượt quá giới hạn 50MB."},
            )
        files_data.append((fname, raw))

    if not files_data:
        raise HTTPException(
            status_code=400,
            detail={"error_code": "E001", "message": "Folder tải lên không chứa file ảnh hợp lệ (.jpg, .png, .webp)."},
        )
    if len(files_data) > 50:
        raise HTTPException(
            status_code=400,
            detail={"error_code": "E001", "message": "Một lần xử lý hỗ trợ tối đa 50 ảnh."},
        )

    rubric = _resolve_rubric(exam_id, rubric_json)
    strictness = normalize_grading_strictness(grading_strictness)
    persist_flag = bool(persist)
    secret_val = _ai_ctx.config.effective_secret if _ai_ctx.config else ""
    provider_hint = _ai_ctx.config.provider if _ai_ctx.config else ""
    worker_ctx = contextvars.copy_context()

    job_id, _, cancel_ev, init_payload = _register_stateless_grade_job("class", len(files_data))

    def _run_class_job() -> None:
        try:
            _update_stateless_job_progress(job_id, "preprocess", 5, f"Đang tiền xử lý {len(files_data)} ảnh cả lớp...", 0, len(files_data))
            batch_res = grade_smart_folder_multistudent(
                files_data=files_data,
                rubric=rubric,
                persist=persist_flag,
                progress_callback=lambda st, pct, det, done_p, tot_p: _update_stateless_job_progress(
                    job_id, st, pct, det, done_p, tot_p
                ),
                cancel_event=cancel_ev,
                grading_strictness=strictness,
            )
            if persist_flag:
                for rec in batch_res.students:
                    db.save_submission(rec)
                    SUBMISSION_DB[rec.submission_id] = rec
            _finish_stateless_job_success(job_id, batch_res.model_dump(mode="json"))
        except Exception as exc:
            _finish_stateless_job_error(job_id, exc, secret_val, provider_hint)
        finally:
            files_data.clear()

    _STATELESS_GRADE_EXECUTOR.submit(worker_ctx.run, _run_class_job)
    return JSONResponse(status_code=202, content=init_payload, headers={"Cache-Control": "no-store"})


@router.get("/submissions/jobs/{job_id}")
def get_stateless_grade_job_status(
    job_id: str,
    x_job_secret: str | None = Header(default=None, alias="X-Job-Secret"),
):
    """Kiểm tra tiến trình & ETA phiên chấm RAM bất đồng bộ (xác thực qua header X-Job-Secret)."""
    _validate_safe_id(job_id, "Mã phiên chấm")
    now = time.time()
    with _STATELESS_GRADE_JOBS_LOCK:
        _prune_stateless_grade_jobs_locked(now)
        job = _verify_job_secret_locked(job_id, x_job_secret or "")
        payload = _format_job_status_payload(job, now)
    return JSONResponse(status_code=200, content=payload, headers={"Cache-Control": "no-store"})


@router.post("/submissions/jobs/{job_id}/claim")
def claim_stateless_grade_job(
    job_id: str,
    req: StatelessJobClaimRequest,
    x_job_secret: str | None = Header(default=None, alias="X-Job-Secret"),
):
    """
    Nhận kết quả phiên chấm RAM bất đồng bộ (1 lần duy nhất, tự xóa khỏi RAM sau khi claim):
    - Đang chạy (`queued`/`running`): trả HTTP 202 (KHÔNG xóa slot).
    - Hoàn tất / Lỗi: trả HTTP 200 kèm kết quả (hoặc mã lỗi đã redact) và xóa ngay khỏi RAM + `Cache-Control: no-store`.
    """
    _validate_safe_id(job_id, "Mã phiên chấm")
    provided = (req.job_secret or x_job_secret or "").strip()
    now = time.time()
    with _STATELESS_GRADE_JOBS_LOCK:
        _prune_stateless_grade_jobs_locked(now)
        job = _verify_job_secret_locked(job_id, provided)
        if job["status"] in ("queued", "running"):
            payload = _format_job_status_payload(job, now)
            return JSONResponse(status_code=202, content=payload, headers={"Cache-Control": "no-store"})
        popped = _STATELESS_GRADE_JOBS.pop(job_id)

    if popped["status"] == "completed":
        return JSONResponse(
            status_code=200,
            content={
                "job_id": job_id,
                "status": "completed",
                "mode": popped["mode"],
                "result": popped["result"],
            },
            headers={"Cache-Control": "no-store"},
        )
    return JSONResponse(
        status_code=200,
        content={
            "job_id": job_id,
            "status": "failed",
            "mode": popped["mode"],
            "error_code": popped["error_code"],
            "message": popped["error_message"],
            "error": popped["error_message"],
        },
        headers={"Cache-Control": "no-store"},
    )


@router.delete("/submissions/jobs/{job_id}")
def cancel_stateless_grade_job(
    job_id: str,
    x_job_secret: str | None = Header(default=None, alias="X-Job-Secret"),
):
    """Hủy phiên chấm RAM bất đồng bộ và giải phóng ngay slot bộ nhớ."""
    _validate_safe_id(job_id, "Mã phiên chấm")
    now = time.time()
    with _STATELESS_GRADE_JOBS_LOCK:
        _prune_stateless_grade_jobs_locked(now)
        job = _verify_job_secret_locked(job_id, x_job_secret or "")
        ev = job.get("cancel_event")
        if ev is not None:
            ev.set()
        _STATELESS_GRADE_JOBS.pop(job_id, None)
    return JSONResponse(
        status_code=200,
        content={"status": "cancelled", "job_id": job_id},
        headers={"Cache-Control": "no-store"},
    )


@router.post("/submissions/grade-folder-smart-path", response_model=SmartFolderBatchResult)
def grade_folder_smart_path(
    req: FolderPathGradeRequest,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> SmartFolderBatchResult:
    """Chế độ Thông Minh (v0.3.0 — Đường dẫn Folder local): tự xoay ảnh + tách nhiều học sinh + xuất sub-folders."""
    if settings.ENVIRONMENT != "local":
        raise HTTPException(status_code=403, detail={"error_code": "E007", "message": "Chỉ hỗ trợ đọc đường dẫn thư mục local khi ENVIRONMENT=local."})
    _require_admin_guard(x_admin_token)
    try:
        files_data = load_images_from_local_folder(req.folder_path, max_files=50)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail={"error_code": "E002", "message": str(exc)})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error_code": "E001", "message": str(exc)})

    rubric = _resolve_rubric(req.exam_id)
    strictness = normalize_grading_strictness(req.grading_strictness)
    try:
        batch_res = grade_smart_folder_multistudent(
            files_data=files_data,
            rubric=rubric,
            grading_strictness=strictness,
        )
    except OCRLowConfidenceError as exc:
        raise HTTPException(status_code=422, detail={"error_code": "E004", "message": str(exc)})
    except OCRApiError as exc:
        print(f"[Smart Folder Path OCRApiError] {exc}")
        http_status = 429 if exc.error_code == "E006" else 503
        raise HTTPException(status_code=http_status, detail={"error_code": exc.error_code, "message": str(exc)})

    for rec in batch_res.students:
        db.save_submission(rec)
        SUBMISSION_DB[rec.submission_id] = rec
    return batch_res


@router.get("/batches/{batch_id}/export-zip")
def export_smart_batch_zip(batch_id: str):
    """Tải trọn bộ cây thư mục đầu ra đã tách theo từng học sinh (HS_01/, HS_02/... + 00_BANG_DIEM_CA_LOP.xlsx)."""
    if not batch_id.startswith("class_") or any(ch in batch_id for ch in ("/", "\\", "..")):
        raise HTTPException(status_code=400, detail={"error_code": "E001", "message": "Mã lô không hợp lệ."})
    data_dir = os.path.dirname(os.path.abspath(settings.UPLOAD_DIR))
    batch_dir = os.path.join(data_dir, "outputs", batch_id)
    if not os.path.isdir(batch_dir):
        raise HTTPException(status_code=404, detail={"error_code": "E002", "message": f"Không tìm thấy thư mục lô {batch_id}."})

    zip_bytes = zip_directory_recursive(batch_dir)
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename=EduMark_Class_{batch_id}.zip"},
    )


@router.get("/batches/{batch_id}/export-excel")
def export_smart_batch_excel(batch_id: str, format_type: str = "standard"):
    """Xuất lại file Excel bảng điểm mới nhất cho cả lô lớp (sau khi giáo viên sửa tên HS hoặc chấm lại câu)."""
    if not batch_id.startswith("class_") or any(ch in batch_id for ch in ("/", "\\", "..")):
        raise HTTPException(status_code=400, detail={"error_code": "E001", "message": "Mã lô không hợp lệ."})
    records = db.list_submissions_by_prefix(f"{batch_id}_hs")
    if not records:
        raise HTTPException(status_code=404, detail={"error_code": "E002", "message": f"Không tìm thấy dữ liệu học sinh của lô {batch_id}."})

    fmt = format_type.lower() if format_type.lower() in ("standard", "vnedu", "smas") else "standard"
    excel_bytes = export_to_excel(exam_id=records[0].exam_id or "AUTO", records=records, format_type=fmt)
    return Response(
        content=excel_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename=EduMark_BangDiem_{batch_id}.xlsx"},
    )


@router.patch("/submissions/{submission_id}/student", response_model=SubmissionGradingRecord)
def rename_submission_student(submission_id: str, req: RenameStudentRequest) -> SubmissionGradingRecord:
    """Đổi tên học sinh trực tiếp sau khi chấm (cập nhật SQLite & nhãn cụm)."""
    new_name = (req.student_name or "").strip()
    if not new_name:
        raise HTTPException(status_code=400, detail={"error_code": "E001", "message": "Tên học sinh không được để trống."})
    record = db.get_submission(submission_id) or SUBMISSION_DB.get(submission_id)
    if not record:
        raise HTTPException(status_code=404, detail={"error_code": "E002", "message": "Không tìm thấy bài thi."})

    record.student_name = new_name
    record.detected_student_name = new_name
    if record.folder_reassembly:
        record.folder_reassembly.cluster_label = new_name
    db.save_submission(record)
    SUBMISSION_DB[record.submission_id] = record
    return record


@router.post("/submissions/{submission_id}/regrade-question", response_model=SubmissionGradingRecord)
def regrade_submission_question(submission_id: str, req: RegradeQuestionRequest) -> SubmissionGradingRecord:
    """
    Closed-loop HITL (v0.4.0):
    Giáo viên sửa chữ viết tay bị OCR nhầm (hoặc bấm Soi lại ảnh gốc bằng 2-Pass OCR) ->
    hệ thống chạy lại SymPy + chấm lại riêng câu đó + cập nhật tổng điểm vào SQLite.
    """
    record = db.get_submission(submission_id) or SUBMISSION_DB.get(submission_id)
    if not record:
        raise HTTPException(status_code=404, detail={"error_code": "E002", "message": "Không tìm thấy bài thi."})

    _, req_canon = normalize_question_id(req.question_id)
    exam_rubric = db.get_exam(record.exam_id) if record.exam_id and record.exam_id != "AUTO" else None
    rq_match = next(
        (rq for rq in exam_rubric.questions if rq.question_id == req.question_id or normalize_question_id(rq.question_id)[1] == req_canon),
        None,
    ) if exam_rubric else None

    target_q = next(
        (q for q in record.extracted_questions if q.question_id == req.question_id or normalize_question_id(q.question_id)[1] == req_canon),
        None,
    )
    if not target_q and exam_rubric and rq_match:
        m = match_student_questions_to_rubric(record.extracted_questions, exam_rubric.questions)
        target_q = m.get(rq_match.question_id)

    if not target_q:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "E002", "message": f"Không tìm thấy dữ liệu chữ viết tay cho câu '{req.question_id}'."},
        )

    # 1. Nếu giáo viên bấm "Soi lại ảnh gốc" (2-Pass Forensic OCR)
    if req.run_reread_ocr and vision_agent.is_live:
        pages = _discover_submission_page_files(record)
        img_path = ""
        if target_q.source_files:
            src_name = target_q.source_files[0]
            img_path = next((p[2] for p in pages if p[1] == src_name), "")
        if not img_path and pages:
            p_no_hint = target_q.lines[0].page_no if target_q.lines else 1
            img_path = next((p[2] for p in pages if p[0] == p_no_hint), pages[0][2])
        if img_path and os.path.isfile(img_path):
            with open(img_path, "rb") as f:
                img_bytes = f.read()
            prev_lines = [l.raw_text or l.latex for l in target_q.lines]
            cur_q_res = next(
                (qr for qr in record.question_results if qr.question_id == req.question_id or normalize_question_id(qr.question_id)[1] == req_canon),
                None,
            )
            updated_q, rr_usage = vision_agent.reread_question_from_image(
                image_bytes=img_bytes,
                question_id=req.question_id,
                expected_prompt=rq_match.question_text if rq_match else target_q.question_text,
                previous_lines=prev_lines,
                suspected_issue=cur_q_res.teacher_summary_comment if cur_q_res else "",
            )
            if updated_q and updated_q.lines:
                src_label = target_q.source_files[0] if target_q.source_files else ""
                p_no_keep = target_q.lines[0].page_no if target_q.lines else 1
                for nl in updated_q.lines:
                    nl.source_file = src_label
                    nl.page_no = p_no_keep
                target_q.lines = updated_q.lines
                if "2-pass OCR" not in " ".join(target_q.ocr_warnings):
                    target_q.ocr_warnings.append("2-pass OCR đã soi lại ảnh gốc theo yêu cầu giáo viên")
                if rr_usage:
                    record.telemetry.ocr_input_tokens += int(rr_usage.get("input_tokens", 0) or 0)
                    record.telemetry.ocr_output_tokens += int(rr_usage.get("output_tokens", 0) or 0)
                    record.telemetry.ocr_total_tokens += int(rr_usage.get("total_tokens", 0) or 0)
                    record.telemetry.total_tokens += int(rr_usage.get("total_tokens", 0) or 0)

    # 2. Nếu giáo viên trực tiếp sửa từng dòng chữ OCR
    if req.edited_lines:
        default_page_no = target_q.lines[0].page_no if target_q.lines else 1
        default_src = target_q.lines[0].source_file if target_q.lines else (target_q.source_files[0] if target_q.source_files else "")
        new_lines: list[ExtractedLine] = []
        for idx, el in enumerate(req.edited_lines):
            txt = (el.latex or el.raw_text or "").strip()
            if not txt:
                continue
            try:
                lt = LineType(el.line_type.lower())
            except ValueError:
                lt = LineType.EQUATION
            new_lines.append(
                ExtractedLine(
                    line_index=idx,
                    line_no=el.line_no or (idx + 1),
                    page_no=default_page_no,
                    source_file=default_src,
                    raw_text=el.raw_text or txt,
                    latex=txt,
                    raw_latex=txt,
                    confidence=1.0,
                    line_type=LineType.SCRATCH if el.is_strikethrough else lt,
                    unclear=False,
                    is_strikethrough=bool(el.is_strikethrough or lt == LineType.SCRATCH),
                )
            )
        if new_lines:
            target_q.lines = new_lines
            target_q.has_unclear = False
            target_q.confidence = 1.0
            target_q.overall_confidence = 1.0

    # Đồng bộ target_q vào record.extracted_questions nếu được sinh qua Pass 3/4 matcher
    if not any(q_item is target_q for q_item in record.extracted_questions):
        _, target_canon = normalize_question_id(target_q.question_id)
        existing_q_idx = next(
            (
                i
                for i, q_item in enumerate(record.extracted_questions)
                if q_item.question_id == target_q.question_id
                or q_item.question_id == req.question_id
                or normalize_question_id(q_item.question_id)[1] == target_canon
            ),
            None,
        )
        if existing_q_idx is not None:
            record.extracted_questions[existing_q_idx] = target_q
        else:
            record.extracted_questions.append(target_q)

    # 3. Chạy lại SymPy và cập nhật MathVerificationSummary toàn bài
    q_mv = verify_question_math(target_q)
    all_eq = all_v = all_inv = 0
    all_roots: list[str] = []
    all_issues: list[str] = []
    for q_item in record.extracted_questions:
        mv = q_mv if q_item is target_q else verify_question_math(q_item)
        all_eq += mv.equations_checked
        all_v += mv.valid_transitions
        all_inv += mv.invalid_transitions
        all_roots.extend(mv.detected_roots)
        all_issues.extend(f"[{q_item.question_id}] {iss}" for iss in mv.issues)
    record.math_verification = MathVerificationSummary(
        equations_checked=all_eq,
        valid_transitions=all_v,
        invalid_transitions=all_inv,
        detected_roots=all_roots,
        issues=all_issues,
        summary=(
            f"SymPy kiểm chứng {all_eq} PT: {all_v} bước đúng, {all_inv} bước nghi sai."
            if all_eq > 0
            else "Chưa trích xuất được phương trình đại số đơn giản để SymPy kiểm chứng."
        ),
    )

    # 4. Chấm lại riêng câu hỏi này
    existing_idx = next(
        (i for i, qr in enumerate(record.question_results) if qr.question_id == req.question_id or normalize_question_id(qr.question_id)[1] == req_canon),
        None,
    )
    old_qr = record.question_results[existing_idx] if existing_idx is not None else None
    reasoning_agent.reset_last_usage()

    if rq_match is not None:
        new_qr = reasoning_agent.grade_question(
            target_q,
            rq_match,
            run_self_critique=True,
            use_llm=True,
            math_verification=q_mv,
        )
    else:
        _, new_qr = reasoning_agent.grade_auto_rubric(target_q, math_verification=q_mv)
        new_qr.question_id = req.question_id
        if old_qr:
            # v0.7.1: quy đổi CẢ tiêu chí lẫn điểm câu về thang gốc (trước đây chỉ quy đổi điểm câu ⇒ tiêu chí lệch)
            old_max = old_qr.total_points or old_qr.max_score or new_qr.max_score
            new_qr = fit_result_to_max(new_qr, old_max)

    if existing_idx is not None:
        record.question_results[existing_idx] = new_qr
    else:
        record.question_results.append(new_qr)

    had_manual_approved_override = (
        record.status == SubmissionStatus.APPROVED
        and record.final_score is not None
        and abs(float(record.final_score) - float(record.ai_total_score)) > 1e-6
    )
    total_score = round(sum(qr.suggested_score for qr in record.question_results), 2)
    record.ai_total_score = total_score
    if not had_manual_approved_override:
        record.final_score = total_score
    record.needs_teacher_review = bool(
        (record.quality and record.quality.is_blurry)
        or any(qr.needs_review for qr in record.question_results)
    )
    if record.status == SubmissionStatus.FLAGGED_REVIEW and not record.needs_teacher_review:
        record.status = SubmissionStatus.GRADED_DRAFT

    db.save_submission(record)
    SUBMISSION_DB[record.submission_id] = record
    return record


@router.post("/submissions/review", response_model=SubmissionGradingRecord)
def review_submission(req: TeacherReviewRequest) -> SubmissionGradingRecord:
    """Giáo viên xem xét lại điểm số, ghi đè hoặc phê duyệt (Human-in-the-Loop)."""
    record = db.get_submission(req.submission_id) or SUBMISSION_DB.get(req.submission_id)
    if not record:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "E002", "message": "Không tìm thấy bài thi cần duyệt."},
        )

    has_score_change = False
    if req.score_overrides:
        total = 0.0
        matched_any = False
        for q_res in record.question_results:
            if q_res.question_id in req.score_overrides:
                override_val = float(req.score_overrides[q_res.question_id])
                if override_val < 0.0 or override_val > q_res.max_score:
                    raise HTTPException(
                        status_code=400,
                        detail={
                            "error_code": "E001",
                            "message": f"Điểm ghi đè {override_val} phải nằm trong khoảng [0, {q_res.max_score}].",
                        },
                    )
                q_res.suggested_score = override_val
                q_res.earned_points = override_val
                matched_any = True
            total += q_res.suggested_score
        if matched_any:
            record.final_score = round(total, 2)
            has_score_change = True

    if req.final_score_override is not None:
        max_pts = float(record.total_points or 10.0)
        tot_override = float(req.final_score_override)
        if tot_override < 0.0 or tot_override > max_pts:
            raise HTTPException(
                status_code=400,
                detail={
                    "error_code": "E001",
                    "message": f"Tổng điểm ghi đè {tot_override} phải nằm trong khoảng [0, {max_pts}].",
                },
            )
        record.final_score = round(tot_override, 2)
        if len(record.question_results) == 1 and not req.score_overrides:
            record.question_results[0].suggested_score = record.final_score
            record.question_results[0].earned_points = record.final_score
        has_score_change = True

    if req.teacher_note is not None:
        record.teacher_note = req.teacher_note

    if req.approve:
        record.status = SubmissionStatus.APPROVED
        record.needs_teacher_review = False
    elif has_score_change:
        record.needs_teacher_review = False

    db.save_submission(record)
    SUBMISSION_DB[record.submission_id] = record
    return record


@router.get("/submissions/{submission_id}", response_model=SubmissionGradingRecord)
def get_submission(submission_id: str) -> SubmissionGradingRecord:
    record = db.get_submission(submission_id) or SUBMISSION_DB.get(submission_id)
    if not record:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "E002", "message": "Không tìm thấy bài thi"},
        )
    return record


def _discover_submission_page_files(record: SubmissionGradingRecord) -> list[tuple[int, str, str]]:
    """
    Tìm danh sách file ảnh thực tế đã lưu trên đĩa cho submission:
    Trả về list[(page_no, display_source_file, absolute_disk_path)].
    Hỗ trợ cả bài mới có `page_files` lẫn bài đã chấm trước đó (vd `folder_b4d9c000`).
    """
    folder = os.path.join(settings.UPLOAD_DIR, record.exam_id)
    if not os.path.isdir(folder):
        return []

    orig_names = (
        list(record.folder_reassembly.original_file_order)
        if record.folder_reassembly and record.folder_reassembly.original_file_order
        else []
    )

    found: list[tuple[int, str, str]] = []
    if record.page_files:
        for idx, saved_name in enumerate(record.page_files, start=1):
            full_path = os.path.join(folder, saved_name)
            if os.path.isfile(full_path):
                disp = orig_names[idx - 1] if idx - 1 < len(orig_names) else saved_name
                found.append((idx, disp, full_path))
        if found:
            return found

    # Auto-discover theo quy ước tên file: {sub_id}.jpg, {sub_id}_p2.jpg hoặc {sub_id}_p{N}_{name}
    import re as _re
    matched: list[tuple[int, str, str]] = []
    prefix = f"{record.submission_id}_p"
    single_file = os.path.join(folder, f"{record.submission_id}.jpg")
    if os.path.isfile(single_file):
        matched.append((1, f"{record.submission_id}.jpg", single_file))

    for fname in os.listdir(folder):
        if fname.startswith(prefix):
            m = _re.match(rf"^{_re.escape(record.submission_id)}_p(\d+)(?:_(.+))?\.?(.*)$", fname)
            if m:
                p_no = int(m.group(1))
                disp = orig_names[p_no - 1] if p_no - 1 < len(orig_names) else (m.group(2) or fname)
                matched.append((p_no, disp, os.path.join(folder, fname)))

    matched.sort(key=lambda x: x[0])
    return matched


@router.get("/submissions/{submission_id}/pages")
def list_submission_pages(submission_id: str) -> list[dict]:
    """Liệt kê tất cả các trang ảnh của bài nộp kèm danh sách câu AI nhận diện trong từng trang."""
    record = db.get_submission(submission_id) or SUBMISSION_DB.get(submission_id)
    if not record:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "E002", "message": "Không tìm thấy bài thi"},
        )

    pages = _discover_submission_page_files(record)
    result: list[dict] = []
    for p_no, disp_name, _ in pages:
        # Tìm các câu & số dòng đến từ file ảnh này
        q_hits: list[dict] = []
        for q in record.extracted_questions:
            lines_from_file = [
                l for l in q.lines
                if (l.source_file and l.source_file == disp_name) or (not l.source_file and l.page_no == p_no)
            ]
            if lines_from_file or disp_name in (q.source_files or []):
                q_hits.append({"question_id": q.question_id, "line_count": len(lines_from_file)})
        result.append(
            {
                "page_no": p_no,
                "source_file": disp_name,
                "url": f"/api/v1/submissions/{submission_id}/pages/{p_no}",
                "questions": q_hits,
                "total_lines": sum(h["line_count"] for h in q_hits),
            }
        )
    return result


@router.get("/submissions/{submission_id}/pages/{page_no}")
def get_submission_page_image(submission_id: str, page_no: int):
    """Trả về file ảnh JPEG thực tế của trang thứ page_no để hiển thị đối soát trên UI."""
    record = db.get_submission(submission_id) or SUBMISSION_DB.get(submission_id)
    if not record:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "E002", "message": "Không tìm thấy bài thi"},
        )
    pages = _discover_submission_page_files(record)
    for p_no, _, full_path in pages:
        if p_no == page_no:
            return FileResponse(full_path, media_type="image/jpeg")
    raise HTTPException(
        status_code=404,
        detail={"error_code": "E002", "message": f"Không tìm thấy ảnh trang {page_no} của bài {submission_id}"},
    )


@router.get("/submissions/{submission_id}/export-sorted-folder")
def export_sorted_folder_zip(submission_id: str):
    """
    Xuất và tải về thư mục đầu ra gồm toàn bộ ảnh đã được đổi tên & sắp xếp chuẩn
    theo thứ tự câu (01_cau_1_..., 02_cau_2_...) kèm 00_KET_QUA_CHAM.md & 00_ket_qua.json.
    """
    record = db.get_submission(submission_id) or SUBMISSION_DB.get(submission_id)
    if not record:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "E002", "message": "Không tìm thấy bài thi"},
        )
    pages = _discover_submission_page_files(record)
    if not pages:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "E002", "message": "Không tìm thấy file ảnh gốc của bài thi này trên ổ đĩa."},
        )

    out_dir, sorted_names = build_sorted_output_folder(record, pages)
    if record.folder_reassembly:
        record.folder_reassembly.output_folder_path = out_dir
        record.folder_reassembly.sorted_output_files = sorted_names
        db.save_submission(record)

    from urllib.parse import quote
    zip_bytes = zip_sorted_output_folder(out_dir)
    filename = f"EduMark_Sorted_{submission_id}.zip"
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={
            "Content-Disposition": f"attachment; filename={filename}",
            "X-Output-Folder-Path": quote(out_dir, safe=":\\/"),
        },
    )


# --- Batch Processing ---
@router.post("/submissions/batch")
async def batch_grade_submissions(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    exam_id: str = Form("TOAN9_01"),
    async_mode: bool = Form(False),
) -> dict:
    """Tải lên ZIP hoặc PDF nhiều trang để chấm hàng loạt (hỗ trợ chạy nền async_mode=true)."""
    from backend.app.services.batch import (
        split_pdf_pages,
        extract_zip_images,
        batch_manager,
        BatchSizeLimitError,
        ZipExtractionError,
        PDFSplitError,
    )

    rubric = db.get_exam(exam_id)
    if not rubric:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "E002", "message": f"Không tìm thấy Barem cho exam_id: {exam_id}"},
        )

    file_bytes = await file.read()
    filename = (file.filename or "").lower()

    try:
        if filename.endswith(".pdf") or "pdf" in (file.content_type or ""):
            pages = split_pdf_pages(file_bytes, max_pages=50)
            items = [(f"trang_{p_num:02d}", p_bytes) for p_num, p_bytes in pages]
        elif filename.endswith(".zip") or "zip" in (file.content_type or ""):
            items = extract_zip_images(file_bytes, max_files=50)
        else:
            raise HTTPException(
                status_code=400,
                detail={"error_code": "E001", "message": "Chỉ chấp nhận file ZIP hoặc PDF cho xử lý hàng loạt."},
            )

        job = batch_manager.create_job(exam_id=exam_id, total_count=len(items))

        if async_mode:
            background_tasks.add_task(batch_manager.run_batch_sync, job.job_id, items, rubric)
            return job.to_dict()

        completed_job = await run_in_threadpool(batch_manager.run_batch_sync, job.job_id, items, rubric)
        for r in completed_job.results:
            SUBMISSION_DB[r.submission_id] = r
        return completed_job.to_dict()

    except (BatchSizeLimitError, ZipExtractionError, PDFSplitError) as err:
        raise HTTPException(status_code=400, detail={"error_code": "E001", "message": str(err)})


@router.get("/submissions/batch/{job_id}")
def get_batch_job_status(job_id: str) -> dict:
    from backend.app.services.batch import batch_manager

    job_dict = batch_manager.get_job_dict(job_id)
    if not job_dict:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "E002", "message": f"Không tìm thấy batch job với ID: {job_id}"},
        )
    return job_dict


# --- Excel Export ---
@router.post("/exports/excel-stateless")
def export_stateless_excel(req: StatelessExcelExportRequest):
    """
    Xuất file Excel (.xlsx) hoàn toàn stateless trên RAM (`BytesIO` + `openpyxl`, 0 đĩa, 0 SQLite).
    Hỗ trợ đồng thời 2 cấu trúc:
    1. `{exam_id?, format_type?, title?, records: [...]}` (tối đa 200 bài nộp)
    2. `{title?, columns: [...], rows: [[...]]}` (tối đa 500 dòng x 50 cột, chống formula injection `'=`, `'+`, `'-`, `'@`)
    """
    if req.records:
        if len(req.records) > 200:
            raise HTTPException(
                status_code=400,
                detail={"error_code": "E001", "message": "Xuất Excel stateless hỗ trợ tối đa 200 bài thi mỗi lần."},
            )
        parsed_records: list[SubmissionGradingRecord] = []
        for idx, raw_rec in enumerate(req.records, start=1):
            if not isinstance(raw_rec, dict):
                continue
            item = dict(raw_rec)
            item.setdefault("submission_id", f"local_{idx:03d}")
            item.setdefault("exam_id", req.exam_id or "AUTO")
            item.setdefault("status", SubmissionStatus.GRADED_DRAFT.value)
            try:
                rec_obj = SubmissionGradingRecord.model_validate(item)
            except Exception as exc:
                raise HTTPException(
                    status_code=400,
                    detail={"error_code": "E001", "message": f"Bản ghi thứ {idx} không hợp lệ: {exc}"},
                )
            parsed_records.append(_sanitize_record_for_excel(rec_obj))

        if not parsed_records:
            raise HTTPException(
                status_code=400,
                detail={"error_code": "E001", "message": "Danh sách records trống."},
            )
        fmt = (req.format_type or "standard").strip().lower()
        if fmt not in ("standard", "vnedu", "smas"):
            fmt = "standard"
        excel_bytes = export_to_excel(exam_id=req.exam_id or "AUTO", records=parsed_records, format_type=fmt)
        base_slug = re.sub(r"[^0-9A-Za-z._-]+", "_", (req.title or req.exam_id or "EduMark").strip())[:48] or "EduMark"
        filename = f"Bang_Diem_{base_slug}_{fmt}.xlsx"
        return Response(
            content=excel_bytes,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={
                "Content-Disposition": f"attachment; filename={filename}",
                "Cache-Control": "no-store",
            },
        )

    if req.columns:
        if len(req.columns) > 50:
            raise HTTPException(
                status_code=400,
                detail={"error_code": "E001", "message": "Bảng điểm tùy biến hỗ trợ tối đa 50 cột."},
            )
        if len(req.rows) > 500:
            raise HTTPException(
                status_code=400,
                detail={"error_code": "E001", "message": "Bảng điểm tùy biến hỗ trợ tối đa 500 dòng."},
            )
        for row in req.rows:
            if isinstance(row, (list, tuple)) and len(row) > 50:
                raise HTTPException(
                    status_code=400,
                    detail={"error_code": "E001", "message": "Mỗi dòng bảng điểm tùy biến tối đa 50 cột."},
                )
        excel_bytes = _build_custom_table_excel_bytes(req.title or "Bang_Diem", req.columns, req.rows)
        base_slug = re.sub(r"[^0-9A-Za-z._-]+", "_", (req.title or "SoDiem_Local").strip())[:48] or "SoDiem_Local"
        filename = f"{base_slug}.xlsx"
        return Response(
            content=excel_bytes,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={
                "Content-Disposition": f"attachment; filename={filename}",
                "Cache-Control": "no-store",
            },
        )

    raise HTTPException(
        status_code=400,
        detail={"error_code": "E001", "message": "Cần cung cấp danh sách records hoặc columns/rows để xuất Excel."},
    )


@router.get("/exports/excel/{exam_id}")
def export_exam_results_excel(
    exam_id: str,
    format_type: str = "standard",
    approved_only: bool = False,
):
    """Xuất bảng điểm Excel chuẩn hóa (.xlsx) cho VnEdu, SMAS hoặc Standard (chặt theo exam_id)."""
    from backend.app.services.batch import export_to_excel, ExportNoDataError

    records = db.list_submissions(
        exam_id=exam_id,
        status=SubmissionStatus.APPROVED.value if approved_only else None,
        limit=500,
    )

    if not records:
        raise HTTPException(
            status_code=400,
            detail={"error_code": "E001", "message": f"Chưa có bài thi nào thuộc mã đề '{exam_id}' để xuất bảng điểm."},
        )

    fmt = format_type.lower()
    if fmt not in ("standard", "vnedu", "smas"):
        fmt = "standard"

    try:
        excel_bytes = export_to_excel(exam_id=exam_id, records=records, format_type=fmt)
        filename = f"Bang_Diem_{exam_id}_{fmt}.xlsx"
        return Response(
            content=excel_bytes,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )
    except ExportNoDataError as e:
        raise HTTPException(status_code=400, detail={"error_code": "E001", "message": str(e)})


# --- Gradebooks (Sổ điểm & Điền vào file Excel có sẵn theo hàng/cột) ---
@router.get("/gradebooks")
def api_list_gradebooks() -> list[dict]:
    return list_gradebooks()


@router.post("/gradebooks/create")
def api_create_gradebook(req: CreateGradebookRequest) -> dict:
    q_ids: list[str] = []
    if req.exam_id and req.exam_id != "AUTO":
        exam = db.get_exam(req.exam_id)
        if exam and exam.questions:
            q_ids = [q.question_id for q in exam.questions if q.question_id]
    return create_gradebook(
        name=req.name,
        exam_id=req.exam_id,
        columns=req.columns or None,
        student_names=req.student_names or None,
        question_ids=q_ids or None,
    )


@router.post("/gradebooks/upload-template")
async def api_upload_gradebook_template(
    file: UploadFile = File(...),
    name: str = Form(""),
    exam_id: str = Form("AUTO"),
    new_score_col_name: str = Form(""),
) -> dict:
    fname = (file.filename or "").lower()
    if not fname.endswith(".xlsx"):
        raise HTTPException(status_code=400, detail={"error_code": "E001", "message": "Chỉ hỗ trợ mẫu bảng điểm định dạng Excel .xlsx."})
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail={"error_code": "E001", "message": "File Excel tải lên bị rỗng."})
    try:
        return import_excel_template(
            file_bytes=raw,
            filename=file.filename or "BangDiem.xlsx",
            name=name,
            exam_id=exam_id,
            new_score_col_name=new_score_col_name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error_code": "E001", "message": str(exc)})


@router.get("/gradebooks/{gradebook_id}")
def api_get_gradebook(gradebook_id: str) -> dict:
    try:
        return read_gradebook_preview(gradebook_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail={"error_code": "E002", "message": str(exc)})


@router.patch("/gradebooks/{gradebook_id}/config")
def api_update_gradebook_config(gradebook_id: str, req: UpdateGradebookConfigRequest) -> dict:
    try:
        return update_gradebook_config(
            gradebook_id=gradebook_id,
            name_col=req.name_col,
            score_col=req.score_col,
            note_col=req.note_col,
            add_column_name=req.add_column_name,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail={"error_code": "E002", "message": str(exc)})


@router.post("/gradebooks/{gradebook_id}/fill-submission")
def api_fill_submission_into_gradebook(gradebook_id: str, req: FillSubmissionRequest) -> dict:
    rec = db.get_submission(req.submission_id) or SUBMISSION_DB.get(req.submission_id)
    if not rec:
        raise HTTPException(status_code=404, detail={"error_code": "E002", "message": f"Không tìm thấy bài thi '{req.submission_id}'."})
    try:
        return fill_submission_into_gradebook(
            gradebook_id=gradebook_id,
            record=rec,
            target_row=req.target_row,
            score_col=req.score_col,
            note_col=req.note_col,
            student_name_override=req.student_name_override,
            auto_append=req.auto_append,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail={"error_code": "E002", "message": str(exc)})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error_code": "E001", "message": str(exc)})


@router.post("/gradebooks/{gradebook_id}/fill-batch")
def api_fill_batch_into_gradebook(gradebook_id: str, req: FillBatchRequest) -> dict:
    records: list[SubmissionGradingRecord] = []
    if req.batch_id:
        records = db.list_submissions_by_prefix(f"{req.batch_id}_hs")
    elif req.submission_ids:
        for sid in req.submission_ids:
            r = db.get_submission(sid) or SUBMISSION_DB.get(sid)
            if r:
                records.append(r)
    if not records:
        raise HTTPException(status_code=404, detail={"error_code": "E002", "message": "Không tìm thấy danh sách bài thi để điền vào bảng."})
    try:
        return fill_batch_into_gradebook(
            gradebook_id=gradebook_id,
            records=records,
            score_col=req.score_col,
            note_col=req.note_col,
            auto_append=req.auto_append,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail={"error_code": "E002", "message": str(exc)})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error_code": "E001", "message": str(exc)})


@router.get("/gradebooks/{gradebook_id}/download")
def api_download_gradebook_excel(gradebook_id: str):
    meta = db.get_gradebook(gradebook_id)
    if not meta or not os.path.isfile(meta.get("file_path", "")):
        raise HTTPException(status_code=404, detail={"error_code": "E002", "message": "Không tìm thấy file Excel bảng điểm."})
    with open(meta["file_path"], "rb") as f:
        data = f.read()
    from urllib.parse import quote
    safe_dl = quote(f"{meta['name']}.xlsx")
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{safe_dl}"},
    )


# --- AI Provider Auth Hub & Audit Logs (v0.8.0) ---
def _oauth_popup_html(ok: bool, provider: str, account: dict | None = None, error: str = "") -> HTMLResponse:
    payload = {
        "type": "edumark-provider-auth",
        "ok": ok,
        "provider": provider,
        "account": account,
        "error": error,
    }
    payload_js = (
        json.dumps(payload, ensure_ascii=False)
        .replace("</", "<\\/")
        .replace("<!--", "\\u003c!--")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )
    title_text = "Đăng nhập AI Provider thành công!" if ok else "Đăng nhập AI Provider thất bại"
    sub_text = (
        f"Đã kích hoạt tài khoản <strong>{html_escape(str((account or {}).get('label') or provider))}</strong>."
        if ok
        else html_escape(error or "Không thể hoàn tất xác thực OAuth.")
    )
    badge_color = "#10b981" if ok else "#f43f5e"
    html = f"""<!DOCTYPE html>
<html lang="vi">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{title_text}</title></head>
<body style="font-family:system-ui,-apple-system,sans-serif;background:#0f172a;color:#f8fafc;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0;padding:24px;">
  <div style="max-width:440px;width:100%;background:#1e293b;border:1px solid #334155;border-radius:16px;padding:24px;text-align:center;">
    <div style="width:48px;height:48px;border-radius:999px;background:{badge_color};color:#fff;display:inline-flex;align-items:center;justify-content:center;font-size:22px;font-weight:700;margin-bottom:14px;">{"✓" if ok else "!"}</div>
    <h2 style="margin:0 0 8px;font-size:18px;">{title_text}</h2>
    <p style="margin:0 0 18px;font-size:13px;color:#cbd5e1;line-height:1.5;">{sub_text}</p>
    <a href="/" style="display:inline-block;padding:10px 18px;border-radius:10px;background:#4f46e5;color:#fff;text-decoration:none;font-size:13px;font-weight:600;">Quay lại EduMark AI</a>
  </div>
  <script>
    (function() {{
      var msg = {payload_js};
      try {{
        if (window.opener && !window.opener.closed) {{
          window.opener.postMessage(msg, window.location.origin);
        }}
      }} catch (e) {{}}
      if (msg.ok) {{
        setTimeout(function() {{ try {{ window.close(); }} catch (e) {{}} }}, 1100);
      }}
    }})();
  </script>
</body>
</html>"""
    return HTMLResponse(content=html, status_code=200 if ok else 400)


@router.get("/auth/providers/catalog")
def api_get_provider_catalog(request: Request) -> dict:
    origin = _resolve_public_origin(request)
    catalog = get_provider_catalog()
    for item in catalog:
        if item.get("supports_oauth"):
            item["redirect_uri"] = f"{origin}{settings.API_V1_STR}/auth/providers/{item['provider']}/callback"
    return {"origin": origin, "providers": catalog}


@router.get("/auth/providers/accounts")
def api_list_provider_accounts(
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    _require_admin_guard(x_admin_token)
    accounts = [sanitize_account(r) for r in db.list_provider_accounts()]
    active = next((a for a in accounts if a["is_active"]), None)
    return {"accounts": accounts, "active_account": active}


@router.post("/auth/providers/accounts")
def api_create_provider_account(
    req: ProviderAccountCreateRequest,
    request: Request,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    _require_admin_guard(x_admin_token)
    try:
        acct = create_or_update_api_key_account(
            provider=req.provider,
            api_key=req.api_key,
            label=req.label,
            base_url=req.base_url,
            vision_model=req.vision_model,
            reasoning_model=req.reasoning_model,
            activate=req.activate,
            verify_live=req.verify_live,
            client_ip=_client_ip(request),
        )
        return {"status": "ok", "account": acct}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error_code": "E001", "message": str(exc)})


@router.post("/auth/providers/accounts/{account_id}/activate")
def api_activate_provider_account(
    account_id: str,
    request: Request,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    _require_admin_guard(x_admin_token)
    acct = activate_account(account_id, client_ip=_client_ip(request))
    if not acct:
        raise HTTPException(status_code=404, detail={"error_code": "E002", "message": f"Không tìm thấy tài khoản '{account_id}'."})
    return {"status": "ok", "account": acct}


@router.post("/auth/providers/accounts/{account_id}/test")
def api_test_provider_account(
    account_id: str,
    request: Request,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    _require_admin_guard(x_admin_token)
    try:
        return test_provider_account(account_id, client_ip=_client_ip(request))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail={"error_code": "E002", "message": str(exc)})


@router.delete("/auth/providers/accounts/{account_id}")
def api_delete_provider_account(
    account_id: str,
    request: Request,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    _require_admin_guard(x_admin_token)
    ok = delete_account(account_id, client_ip=_client_ip(request))
    if not ok:
        raise HTTPException(status_code=404, detail={"error_code": "E002", "message": f"Không tìm thấy tài khoản '{account_id}'."})
    return {"status": "ok", "deleted": account_id}


@router.post("/auth/providers/oauth/start")
def api_start_provider_oauth(
    req: OAuthStartRequest,
    request: Request,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    _require_admin_guard(x_admin_token)
    try:
        return start_oauth_flow(
            provider=req.provider,
            base_origin=_resolve_public_origin(request),
            label=req.label,
            vision_model=req.vision_model,
            reasoning_model=req.reasoning_model,
            client_id=req.client_id,
            client_secret=req.client_secret,
            client_ip=_client_ip(request),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error_code": "E001", "message": str(exc)})


@router.get("/auth/providers/openrouter/callback")
def api_openrouter_oauth_callback(
    request: Request,
    code: str = Query(default=""),
    state: str = Query(default=""),
    error: str = Query(default=""),
):
    # v1.3.0: Kiểm tra RAM stateless mobile OAuth state TRƯỚC (kể cả khi có ?error=) -> 0 ghi SQLite!
    if state and has_stateless_oauth_state(state, provider="openrouter"):
        if error:
            pop_stateless_oauth_state(state, provider="openrouter")
            safe_err = quote(_redact_secret(f"OpenRouter từ chối: {error}")[:180], safe="")
            return RedirectResponse(
                url=f"/app?tab=account#oauth_error={safe_err}",
                status_code=302,
                headers={"Cache-Control": "no-store"},
            )
        if not code:
            pop_stateless_oauth_state(state, provider="openrouter")
            safe_err = quote("Thiếu mã xác thực (code) từ OpenRouter.", safe="")
            return RedirectResponse(
                url=f"/app?tab=account#oauth_error={safe_err}",
                status_code=302,
                headers={"Cache-Control": "no-store"},
            )
        try:
            res = complete_stateless_mobile_oauth(provider="openrouter", code=code, state=state)
            if res is not None:
                flow_id, prov = res
                return RedirectResponse(
                    url=f"/app?tab=account#oauth_flow={quote(flow_id, safe='')}&provider={quote(prov, safe='')}",
                    status_code=302,
                    headers={"Cache-Control": "no-store"},
                )
        except ValueError as exc:
            safe_err = quote(_redact_secret(str(exc))[:180], safe="")
            return RedirectResponse(
                url=f"/app?tab=account#oauth_error={safe_err}",
                status_code=302,
                headers={"Cache-Control": "no-store"},
            )

    if error:
        db.log_provider_auth_event(
            provider="openrouter",
            event_type="oauth_callback_fail",
            status="failed",
            detail=f"OpenRouter trả về lỗi: {error}",
            client_ip=_client_ip(request),
        )
        return _oauth_popup_html(False, "openrouter", error=f"OpenRouter từ chối: {error}")
    if not code or not state:
        return _oauth_popup_html(False, "openrouter", error="Thiếu mã xác thực (code/state) từ OpenRouter.")
    try:
        acct = complete_openrouter_oauth(code=code, state=state, client_ip=_client_ip(request))
        return _oauth_popup_html(True, "openrouter", account=acct)
    except ValueError as exc:
        return _oauth_popup_html(False, "openrouter", error=str(exc))


@router.get("/auth/providers/gemini/callback")
def api_gemini_oauth_callback(
    request: Request,
    code: str = Query(default=""),
    state: str = Query(default=""),
    error: str = Query(default=""),
):
    # v1.3.0: Kiểm tra RAM stateless mobile OAuth state TRƯỚC (kể cả khi có ?error=) -> 0 ghi SQLite!
    if state and has_stateless_oauth_state(state, provider="gemini"):
        if error:
            pop_stateless_oauth_state(state, provider="gemini")
            safe_err = quote(_redact_secret(f"Google OAuth từ chối: {error}")[:180], safe="")
            return RedirectResponse(
                url=f"/app?tab=account#oauth_error={safe_err}",
                status_code=302,
                headers={"Cache-Control": "no-store"},
            )
        if not code:
            pop_stateless_oauth_state(state, provider="gemini")
            safe_err = quote("Thiếu mã xác thực (code) từ Google.", safe="")
            return RedirectResponse(
                url=f"/app?tab=account#oauth_error={safe_err}",
                status_code=302,
                headers={"Cache-Control": "no-store"},
            )
        try:
            res = complete_stateless_mobile_oauth(provider="gemini", code=code, state=state)
            if res is not None:
                flow_id, prov = res
                return RedirectResponse(
                    url=f"/app?tab=account#oauth_flow={quote(flow_id, safe='')}&provider={quote(prov, safe='')}",
                    status_code=302,
                    headers={"Cache-Control": "no-store"},
                )
        except ValueError as exc:
            safe_err = quote(_redact_secret(str(exc))[:180], safe="")
            return RedirectResponse(
                url=f"/app?tab=account#oauth_error={safe_err}",
                status_code=302,
                headers={"Cache-Control": "no-store"},
            )

    if error:
        db.log_provider_auth_event(
            provider="gemini",
            event_type="oauth_callback_fail",
            status="failed",
            detail=f"Google OAuth trả về lỗi: {error}",
            client_ip=_client_ip(request),
        )
        return _oauth_popup_html(False, "gemini", error=f"Google OAuth từ chối: {error}")
    if not code or not state:
        return _oauth_popup_html(False, "gemini", error="Thiếu mã xác thực (code/state) từ Google.")
    try:
        acct = complete_google_oauth(code=code, state=state, client_ip=_client_ip(request))
        return _oauth_popup_html(True, "gemini", account=acct)
    except ValueError as exc:
        return _oauth_popup_html(False, "gemini", error=str(exc))


# --- Stateless Dual-Secret Mobile OAuth, Test & Refresh (v1.3.0 — ZERO SQLite) ---
@router.post("/auth/mobile/oauth/start")
def api_mobile_oauth_start(req: MobileOAuthStartRequest, request: Request):
    _require_mobile_auth_rate_limit(request)
    try:
        data = start_stateless_mobile_oauth(
            provider=req.provider,
            base_origin=_resolve_public_origin(request),
            vision_model=req.vision_model,
            reasoning_model=req.reasoning_model,
        )
        return JSONResponse(content=data, headers={"Cache-Control": "no-store"})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error_code": "E001", "message": _redact_secret(str(exc))})


@router.post("/auth/mobile/oauth/claim")
def api_mobile_oauth_claim(req: MobileOAuthClaimRequest, request: Request):
    _require_mobile_auth_rate_limit(request)
    status_code, payload = claim_stateless_mobile_oauth(req.flow_id, req.claim_secret)
    if status_code != 200:
        return JSONResponse(
            status_code=status_code,
            content={"detail": payload},
            headers={"Cache-Control": "no-store"},
        )
    return JSONResponse(
        status_code=200,
        content=payload,
        headers={"Cache-Control": "no-store"},
    )


@router.post("/auth/mobile/test")
def api_mobile_provider_test(req: MobileProviderTestRequest, request: Request):
    _require_mobile_auth_rate_limit(request)
    eff_secret = req.access_token or req.api_key
    try:
        res = test_stateless_mobile_provider(
            provider=req.provider,
            auth_type=req.auth_type,
            api_key=req.api_key,
            access_token=req.access_token,
            base_url=req.base_url,
            vision_model=req.vision_model,
            reasoning_model=req.reasoning_model,
        )
        return JSONResponse(content=res, headers={"Cache-Control": "no-store"})
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"error_code": "E001", "message": _redact_secret(str(exc), eff_secret)},
        )


@router.post("/auth/mobile/refresh")
def api_mobile_oauth_refresh(req: MobileOAuthRefreshRequest, request: Request):
    _require_mobile_auth_rate_limit(request)
    try:
        res = refresh_stateless_google_oauth(req.refresh_token)
        return JSONResponse(content=res, headers={"Cache-Control": "no-store"})
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"error_code": "E001", "message": _redact_secret(str(exc), req.refresh_token)},
        )


@router.get("/auth/providers/logs")
def api_list_provider_auth_logs(
    limit: int = Query(default=50, ge=1, le=500),
    provider: str | None = Query(default=None),
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    _require_admin_guard(x_admin_token)
    return {"logs": db.list_provider_auth_logs(limit=limit, provider=provider or None)}
