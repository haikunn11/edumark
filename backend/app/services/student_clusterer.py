from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import contextvars
from dataclasses import dataclass, field
import hashlib
import io
import os
import re
import shutil
import time
import uuid
import zipfile
from datetime import datetime, timezone
from typing import Callable
from PIL import Image

from backend.app.core.cache import cache, compute_image_hash
from backend.app.core.config import settings
from backend.app.core.storage import storage
from backend.app.models.schemas import (
    ExamRubric,
    ExtractedQuestion,
    FolderReassemblyReport,
    GradingTelemetry,
    ImageQualityReport,
    LineType,
    MathVerificationSummary,
    QuestionGradingResult,
    SmartFolderBatchResult,
    SubmissionGradingRecord,
    SubmissionStatus,
)
from backend.app.services.agent1_ocr import (
    is_blank_or_default_student_name,
    prepare_oriented_page_bytes,
    vision_agent,
)
from backend.app.services.agent2_grader import (
    build_concise_overall_comment,
    fit_result_to_max,
    normalize_grading_strictness,
    reasoning_agent,
)
from backend.app.services.batch import export_to_excel
from backend.app.services.folder_reassembler import (
    _slugify_vi,
    build_sorted_output_folder,
    normalize_question_id,
    reassemble_extracted_questions,
)
from backend.app.services.math_verifier import verify_question_math
from backend.app.services.pipeline import _estimate_cost_usd, _VND_PER_USD, build_record_pages
from backend.app.services.preprocessor import preprocessor
from backend.app.services.provider_auth import get_ai_request_context


@dataclass
class PageProfile:
    page_index: int
    filename: str
    raw_bytes: bytes
    proc_bytes: bytes
    saved_filename: str
    saved_disk_path: str
    quality: ImageQualityReport
    questions: list[ExtractedQuestion]
    student_name: str = ""
    student_class: str = ""
    paper_brand: str = ""
    handwriting_style: str = ""
    orientation_deg: int = 0
    was_rotated: bool = False
    cache_hit: bool = False
    ocr_usage: dict = field(default_factory=dict)

    @property
    def canonical_qids(self) -> set[str]:
        return {normalize_question_id(q.question_id)[1] for q in self.questions if q.question_id}


_EMPTY_TOKENS = {"", "khongro", "chuaro", "unknown", "none", "null", "na", "khongco", "hocsinh", "chuaroten"}


def _norm_token(s: str) -> str:
    raw = (s or "").strip()
    if not raw:
        return ""
    tok = re.sub(r"[^0-9a-zA-Z]+", "", _slugify_vi(raw)).lower()
    return "" if tok in _EMPTY_TOKENS else tok


def _rotate_jpeg_cw(image_bytes: bytes, deg_cw: int) -> bytes:
    """Xoay ảnh JPEG theo chiều kim đồng hồ (90 / 180 / 270 độ) để chữ đứng thẳng."""
    if deg_cw not in (90, 180, 270):
        return image_bytes
    img = Image.open(io.BytesIO(image_bytes))
    # PIL.Image.rotate xoay ngược chiều kim đồng hồ -> dùng -deg_cw để xoay cùng chiều kim đồng hồ
    rotated = img.rotate(-deg_cw, expand=True)
    out = io.BytesIO()
    rotated.convert("RGB").save(out, format="JPEG", quality=92, optimize=True)
    return out.getvalue()


def _has_hard_conflict(cluster_pages: list[PageProfile], candidate: PageProfile) -> bool:
    """
    Trả về True nếu chắc chắn `candidate` KHÔNG thuộc cùng học sinh với `cluster_pages`:
    1. Khác Họ tên (cả hai đều có tên rõ ràng).
    2. Khác thương hiệu giấy (vd HAI TIEN vs KOKUYO vs KLONG vs ClassMate vs THIEN LONG).
    3. Cùng giải trùng ít nhất 1 câu hoàn chỉnh (trùng >= 2 mã câu, hoặc trùng câu chính như Câu 2a, Câu 3).
    """
    c_name = _norm_token(candidate.student_name)
    c_brand = _norm_token(candidate.paper_brand)
    c_qids = candidate.canonical_qids

    cluster_names = {_norm_token(p.student_name) for p in cluster_pages if _norm_token(p.student_name)}
    cluster_brands = {_norm_token(p.paper_brand) for p in cluster_pages if _norm_token(p.paper_brand)}
    cluster_qids: set[str] = set()
    for p in cluster_pages:
        cluster_qids.update(p.canonical_qids)

    # 1. Khác tên học sinh
    if c_name and cluster_names and c_name not in cluster_names:
        return True

    # 2. Khác thương hiệu giấy (vở)
    if c_brand and cluster_brands and c_brand not in cluster_brands:
        return True

    # 3. Trùng mã câu hoàn chỉnh (vd cả 2 ảnh đều làm Câu 2a, hoặc cả 2 đều làm Bài 3)
    # Nếu cùng Họ tên rõ ràng (`c_name in cluster_names`), không tách vì học sinh có thể viết tiếp 1 câu dài sang trang 2
    if c_name and cluster_names and c_name in cluster_names:
        return False

    overlap = c_qids.intersection(cluster_qids)
    # Bỏ qua nhãn chung chung kiểu "Câu chưa đánh số"
    meaningful_overlap = {q for q in overlap if q != "Câu chưa đánh số"}
    if meaningful_overlap:
        return True

    return False


def cluster_pages_into_students(pages: list[PageProfile]) -> list[tuple[str, str, list[PageProfile]]]:
    """
    Thuật toán gom cụm trang bài làm thành từng học sinh độc lập (An toàn — CẤM gộp nhầm học sinh):
    Trả về list[(student_label, cluster_reason, list[PageProfile])].
    """
    clusters: list[dict] = []

    for page in pages:
        p_name = _norm_token(page.student_name)
        p_brand = _norm_token(page.paper_brand)
        matched_cluster = None
        match_reason = ""

        # Ưu tiên 1: Ghép theo TRÙNG HỌ TÊN (không xung đột)
        if p_name:
            for cl in clusters:
                cl_names = {_norm_token(p.student_name) for p in cl["pages"] if _norm_token(p.student_name)}
                if p_name in cl_names and not _has_hard_conflict(cl["pages"], page):
                    matched_cluster = cl
                    match_reason = f"Ghép tự động theo Họ tên: {page.student_name}"
                    break

        # Ưu tiên 2: Ghép theo CÙNG THƯƠNG HIỆU GIẤY + câu hỏi nối tiếp KHÔNG TRÙNG
        if matched_cluster is None and p_brand:
            for cl in clusters:
                cl_brands = {_norm_token(p.paper_brand) for p in cl["pages"] if _norm_token(p.paper_brand)}
                if p_brand in cl_brands and not _has_hard_conflict(cl["pages"], page):
                    matched_cluster = cl
                    match_reason = f"Ghép theo cùng loại giấy ({page.paper_brand}) + câu hỏi nối tiếp không trùng"
                    break

        if matched_cluster is not None:
            matched_cluster["pages"].append(page)
            if match_reason and match_reason not in matched_cluster["reasons"]:
                matched_cluster["reasons"].append(match_reason)
        else:
            clusters.append({"pages": [page], "reasons": []})

    result: list[tuple[str, str, list[PageProfile]]] = []
    for idx, cl in enumerate(clusters, start=1):
        cl_pages: list[PageProfile] = cl["pages"]
        detected_name = next((p.student_name.strip() for p in cl_pages if p.student_name.strip()), "")
        detected_brand = next((p.paper_brand.strip() for p in cl_pages if p.paper_brand.strip()), "")

        if detected_name:
            label = detected_name
        elif detected_brand:
            label = f"Học sinh {idx:02d} (Giấy {detected_brand})"
        else:
            label = f"Học sinh {idx:02d} (Chưa rõ tên)"

        if cl["reasons"]:
            reason = "; ".join(cl["reasons"])
        elif len(cl_pages) == 1:
            reason = (
                f"Tách riêng 1 học sinh ({detected_brand or 'ảnh đơn'})"
                if not detected_name
                else f"Nhận diện trực tiếp theo tên {detected_name}"
            )
        else:
            reason = f"Nhóm {len(cl_pages)} trang"

        result.append((label, reason, cl_pages))

    return result


def zip_directory_recursive(root_dir: str) -> bytes:
    """Đóng gói toàn bộ cây thư mục (bao gồm mọi thư mục con HS_01/, HS_02/... + Excel) thành file ZIP."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for dirpath, _, filenames in os.walk(root_dir):
            for fname in sorted(filenames):
                full_path = os.path.join(dirpath, fname)
                rel_path = os.path.relpath(full_path, root_dir)
                zf.write(full_path, arcname=rel_path)
    return buf.getvalue()


def grade_smart_folder_multistudent(
    files_data: list[tuple[str, bytes]],
    rubric: ExamRubric,
    max_workers: int = 2,
    persist: bool = True,
    progress_callback: Callable[[str, int, str, int | None, int | None], None] | None = None,
    cancel_event=None,
    grading_strictness: str = "lenient",
) -> SmartFolderBatchResult:
    """
    Chế độ Thông Minh (v0.3.0 / v1.3.0 Stateless / v1.3.1 Progress):
    1. Tiền xử lý & OCR từng ảnh (đọc kèm hướng xoay 90°/180°/270°, hãng giấy, nét chữ, tên HS).
    2. Tự động xoay thẳng đứng các ảnh chụp ngang/ngược (chỉ lưu đĩa khi persist=True).
    3. Tự động phân cụm nhiều học sinh (`cluster_pages_into_students`) — CẤM gộp nhầm học sinh trùng câu!
    4. Với từng học sinh: sắp xếp đúng thứ tự Câu 1 -> 2 -> 3, kiểm chứng SymPy, chấm điểm riêng.
    5. Khi persist=False: 0 file ghi vào uploads/outputs, 0 shared cache, giới hạn 2-pass OCR <= 1 câu/HS (bỏ qua nếu > 8 trang),
       và trả về đầy đủ `page_files` + `pages` để Mobile đối soát thumbnail cục bộ 1-1.
    """
    if not files_data:
        raise ValueError("Danh sách ảnh trong folder không được rỗng.")

    strictness = normalize_grading_strictness(grading_strictness)
    total_pages = len(files_data)

    def _report(stage: str, pct: int, detail: str, done_pages: int | None = None) -> None:
        if progress_callback is not None:
            try:
                progress_callback(stage, max(0, min(100, int(pct))), detail, done_pages, total_pages)
            except Exception:
                pass

    def _check_cancelled() -> None:
        if cancel_event is not None and getattr(cancel_event, "is_set", lambda: False)():
            raise RuntimeError("JOB_CANCELLED")

    t_total_start = time.perf_counter()
    ctx = get_ai_request_context()
    is_user_override = bool(ctx is not None and ctx.config is not None)
    use_shared_cache = bool(persist and not is_user_override)

    _check_cancelled()
    _report("preprocess", 5, f"Đang tiền xử lý {total_pages} ảnh cả lớp...", 0)

    batch_id = f"class_{uuid.uuid4().hex[:8]}"
    is_live_key = vision_agent.is_live
    workers = max(1, min(max_workers, len(files_data)))
    active_provider_label = (
        ctx.config.provider
        if (is_user_override and ctx is not None and ctx.config is not None)
        else ((vision_agent.active_provider_name or vision_agent._active_provider()) if is_live_key else "mock")
    )

    # --- BƯỚC 1: Tiền xử lý toàn bộ ảnh ---
    t_pre_start = time.perf_counter()
    if persist:
        upload_dir = os.path.join(settings.UPLOAD_DIR, rubric.exam_id)
        os.makedirs(upload_dir, exist_ok=True)

    def _pre_one(idx_item: tuple[int, tuple[str, bytes]]):
        idx, (fname, raw_bytes) = idx_item
        proc_bytes, q_rep = preprocessor.process_image(raw_bytes)
        if persist:
            safe_fn = re.sub(r"[^0-9a-zA-Z._-]", "_", fname)
            saved_name = f"{batch_id}_p{idx}_{safe_fn}"
            disk_path = storage.save_file(saved_name, proc_bytes, subfolder=rubric.exam_id)
        else:
            saved_name = fname
            disk_path = ""
        return idx, fname, raw_bytes, proc_bytes, saved_name, disk_path, q_rep

    with ThreadPoolExecutor(max_workers=workers) as pool:
        pre_futures = [
            pool.submit(contextvars.copy_context().run, _pre_one, item)
            for item in enumerate(files_data, start=1)
        ]
        pre_items = [f.result() for f in pre_futures]
    preprocess_ms = int(round((time.perf_counter() - t_pre_start) * 1000))
    _check_cancelled()
    _report("ocr", 15, f"Đang đọc chữ viết tay (0/{total_pages} ảnh)...", 0)

    # --- BƯỚC 2: OCR song song có giãn nhịp + Tự xoay ảnh chụp ngang 90°/180°/270° ---
    t_ocr_start = time.perf_counter()

    def _ocr_one(item) -> PageProfile:
        idx, fname, raw_bytes, proc_bytes, saved_name, disk_path, q_rep = item
        img_hash = compute_image_hash(raw_bytes)
        cache_key = f"cache:ocr:v3:{'live' if is_live_key else 'mock'}:{img_hash}"
        cached = cache.get(cache_key) if use_shared_cache else None
        if cached:
            qs = [ExtractedQuestion(**q) for q in cached]
            cache_hit = True
            usage = {"provider": "cache", "model": "cache", "input_tokens": 0, "output_tokens": 0, "thinking_tokens": 0, "total_tokens": 0}
        else:
            if is_live_key and idx > 1:
                time.sleep(0.4 * ((idx - 1) % max(1, workers)))
            qs, usage = vision_agent.extract_latex_with_usage(proc_bytes, applied_transforms=q_rep.applied_transforms)
            if use_shared_cache:
                cache.set(cache_key, [q.model_dump() for q in qs], ttl_seconds=86400)
            cache_hit = False

        s_name = next(
            (q.student_name_detected.strip() for q in qs if not is_blank_or_default_student_name(q.student_name_detected)),
            "",
        )
        s_cls = next((q.student_class_detected.strip() for q in qs if q.student_class_detected.strip()), "")
        p_brand = next((q.paper_brand_detected.strip() for q in qs if q.paper_brand_detected.strip()), "")
        hw_style = next((q.handwriting_style.strip() for q in qs if q.handwriting_style.strip()), "")
        orient = next((q.orientation_deg for q in qs if q.orientation_deg in (90, 180, 270)), 0)

        pre_rot_deg = 0
        for tr in q_rep.applied_transforms:
            m_rot = re.match(r"^auto_rotated_(90|180|270)deg_cw$", tr)
            if m_rot:
                pre_rot_deg = int(m_rot.group(1))
                break

        was_rotated = pre_rot_deg in (90, 180, 270)
        final_proc = proc_bytes
        if was_rotated:
            orient = pre_rot_deg
        elif orient in (90, 180, 270):
            try:
                final_proc = _rotate_jpeg_cw(proc_bytes, orient)
                if persist and disk_path:
                    with open(disk_path, "wb") as f:
                        f.write(final_proc)
                was_rotated = True
                q_rep.applied_transforms.append(f"auto_rotated_{orient}deg_cw")
            except Exception:
                was_rotated = False

        return PageProfile(
            page_index=idx,
            filename=fname,
            raw_bytes=raw_bytes,
            proc_bytes=final_proc,
            saved_filename=saved_name,
            saved_disk_path=disk_path,
            quality=q_rep,
            questions=qs,
            student_name=s_name,
            student_class=s_cls,
            paper_brand=p_brand,
            handwriting_style=hw_style,
            orientation_deg=orient,
            was_rotated=was_rotated,
            cache_hit=cache_hit,
            ocr_usage=usage,
        )

    page_profiles: list[PageProfile] = []
    ocr_done_count = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        ocr_futures = [
            pool.submit(contextvars.copy_context().run, _ocr_one, item)
            for item in pre_items
        ]
        for fut in as_completed(ocr_futures):
            page_profiles.append(fut.result())
            ocr_done_count += 1
            pct = 15 + int(round(43 * (ocr_done_count / float(max(1, total_pages)))))
            _report("ocr", pct, f"Đã đọc chữ viết tay ảnh {ocr_done_count}/{total_pages}...", ocr_done_count)
    page_profiles.sort(key=lambda p: p.page_index)
    ocr_ms = int(round((time.perf_counter() - t_ocr_start) * 1000))

    rotated_images = [f"{p.filename} ({p.orientation_deg}°)" for p in page_profiles if p.was_rotated]

    # --- BƯỚC 3: Tự động phân cụm thành từng Học Sinh ---
    _check_cancelled()
    student_clusters = cluster_pages_into_students(page_profiles)
    _report("math_verify", 60, f"Đã phân tách thành {len(student_clusters)} học sinh; đang kiểm tra toán & chấm bài...", total_pages)

    batch_out_root = ""
    if persist:
        data_dir = os.path.dirname(os.path.abspath(settings.UPLOAD_DIR))
        batch_out_root = os.path.join(data_dir, "outputs", batch_id)
        os.makedirs(batch_out_root, exist_ok=True)

    # --- BƯỚC 4: Chấm riêng từng học sinh & Xuất từng thư mục con HS_01/, HS_02/... (khi persist=True) ---
    t_sympy_total = 0.0
    t_grade_total = 0.0
    student_records: list[SubmissionGradingRecord] = []

    total_grd_in = 0
    total_grd_out = 0
    total_grd_th = 0
    total_grd_tot = 0
    last_grd_model = "rule-based"

    # Giới hạn 2-pass OCR ở chế độ stateless: bỏ qua nếu > 8 trang, tối đa 1 câu/HS nếu <= 8 trang
    max_reread_per_student = 0 if (not persist and len(files_data) > 8) else (1 if not persist else 2)

    total_students_n = max(1, len(student_clusters))
    for s_idx, (s_label, cluster_reason, cl_pages) in enumerate(student_clusters, start=1):
        _check_cancelled()
        s_pct = 64 + int(round(28 * ((s_idx - 1) / float(total_students_n))))
        _report("grading", s_pct, f"Đang chấm học sinh {s_idx}/{total_students_n} ({s_label})...", total_pages)
        sub_id = f"{batch_id}_hs{s_idx:02d}"
        per_file_qs = [(p.filename, p.questions) for p in cl_pages]
        reassembled_qs, reassembly_rep = reassemble_extracted_questions(per_file_qs)

        detected_name = next((p.student_name for p in cl_pages if not is_blank_or_default_student_name(p.student_name)), "")
        l3_ocr_in = l3_ocr_out = l3_ocr_th = l3_ocr_tot = 0
        if not detected_name and is_live_key and cl_pages and (persist or len(files_data) <= 8):
            l3_name, _, l3_usage = vision_agent.extract_student_name_from_header(
                cl_pages[0].raw_bytes,
                ocr_orientation_deg=cl_pages[0].orientation_deg,
            )
            if l3_name:
                detected_name = l3_name
                s_label = l3_name
                if reassembled_qs:
                    reassembled_qs[0].student_name_detected = l3_name
            if l3_usage:
                l3_ocr_in += int(l3_usage.get("input_tokens", 0) or 0)
                l3_ocr_out += int(l3_usage.get("output_tokens", 0) or 0)
                l3_ocr_th += int(l3_usage.get("thinking_tokens", 0) or 0)
                l3_ocr_tot += int(l3_usage.get("total_tokens", 0) or 0)

        # SymPy kiểm chứng từng câu của học sinh này
        t_s0 = time.perf_counter()
        mv_map: dict[str, MathVerificationSummary] = {}
        eq_c = v_c = inv_c = 0
        roots: list[str] = []
        issues: list[str] = []
        for q in reassembled_qs:
            mv = verify_question_math(q)
            mv_map[q.question_id] = mv
            eq_c += mv.equations_checked
            v_c += mv.valid_transitions
            inv_c += mv.invalid_transitions
            roots.extend(mv.detected_roots)
            issues.extend(f"[{q.question_id}] {iss}" for iss in mv.issues)
        s_sympy_ms = int(round((time.perf_counter() - t_s0) * 1000))
        t_sympy_total += s_sympy_ms

        combined_mv = MathVerificationSummary(
            equations_checked=eq_c,
            valid_transitions=v_c,
            invalid_transitions=inv_c,
            detected_roots=roots,
            issues=issues,
            summary=(
                f"SymPy kiểm chứng {eq_c} PT trên {len(reassembled_qs)} câu: {v_c} bước đúng, {inv_c} bước nghi sai."
                if eq_c > 0
                else "Chưa trích xuất được phương trình đại số đơn giản để SymPy kiểm chứng."
            ),
        )

        # Agent 2 chấm riêng bài học sinh này (Ưu tiên Biểu điểm chuẩn cố định nếu giáo viên đã chọn đề)
        t_g0 = time.perf_counter()
        reasoning_agent.reset_last_usage()
        q_results: list[QuestionGradingResult] = []
        matched_rubric_map: dict[str, ExtractedQuestion] = {}
        exam_title = rubric.title
        is_fixed_rubric = rubric.exam_id != "AUTO" and bool(rubric.questions)
        if not is_fixed_rubric:
            try:
                exam_title, q_results = reasoning_agent.grade_auto_rubric_multi(
                    reassembled_qs,
                    mv_map=mv_map,
                    grading_strictness=strictness,
                )
            except TypeError:
                exam_title, q_results = reasoning_agent.grade_auto_rubric_multi(reassembled_qs, mv_map=mv_map)
        else:
            try:
                q_results, matched_rubric_map = reasoning_agent.grade_with_exam_rubric(
                    reassembled_qs,
                    rubric,
                    mv_map=mv_map,
                    grading_strictness=strictness,
                )
            except TypeError:
                q_results, matched_rubric_map = reasoning_agent.grade_with_exam_rubric(reassembled_qs, rubric, mv_map=mv_map)

        # Lưu usage lần chấm đầu (ưu tiên AIRequestContext chống race condition)
        g_usage_first = (
            ctx.snapshot_grader_usage()
            if ctx is not None
            else dict(getattr(reasoning_agent, "last_usage", {}))
        )
        reread_grd_in = reread_grd_out = reread_grd_th = reread_grd_tot = 0

        # --- BƯỚC 4b: 2-Pass Forensic OCR Re-Read (có giới hạn riêng cho persist=False) ---
        reread_ocr_in = reread_ocr_out = reread_ocr_th = reread_ocr_tot = 0
        if is_live_key and q_results and max_reread_per_student > 0:
            page_by_fname = {p.filename: p for p in cl_pages}
            rq_by_id = {rq.question_id: rq for rq in rubric.questions} if is_fixed_rubric else {}
            reread_count = 0
            for q_idx, q_res in enumerate(q_results):
                if reread_count >= max_reread_per_student:
                    break
                sq = matched_rubric_map.get(q_res.question_id) if is_fixed_rubric else next(
                    (q for q in reassembled_qs if q.question_id == q_res.question_id), None
                )
                if not sq or not sq.lines or not sq.source_files:
                    continue
                # Chỉ soi lại câu ĐƠN TRANG (chống ghi đè mất dòng câu trải dài nhiều trang)
                distinct_files = {sf for sf in (sq.source_files or []) if sf}
                distinct_pages = {l.page_no for l in sq.lines}
                if len(distinct_files) > 1 or len(distinct_pages) > 1:
                    continue
                q_mv = mv_map.get(sq.question_id)
                has_issue = (
                    (q_mv is not None and q_mv.invalid_transitions > 0)
                    or (
                        q_res.suggested_score < (q_res.max_score or q_res.total_points or 1.0)
                        and any(c.status in ("failed", "partial") for c in q_res.criteria_evaluations)
                    )
                )
                if not has_issue:
                    continue
                src_page = page_by_fname.get(sq.source_files[0])
                if not src_page:
                    continue

                reread_count += 1
                try:
                    _report("forensic_pass2", min(95, 86 + s_idx), f"Đang soi lại ảnh gốc câu {q_res.question_id} ({s_label})...", total_pages)
                    expected_prompt = rq_by_id[q_res.question_id].question_text if q_res.question_id in rq_by_id else sq.question_text
                    prev_lines = [l.raw_text or l.latex for l in sq.lines]
                    try:
                        hi_bytes = prepare_oriented_page_bytes(
                            src_page.raw_bytes,
                            ocr_orientation_deg=src_page.orientation_deg,
                            max_side=2400,
                        )
                    except Exception:
                        hi_bytes = src_page.proc_bytes
                    updated_q, rr_usage = vision_agent.reread_question_from_image(
                        image_bytes=hi_bytes,
                        question_id=q_res.question_id,
                        expected_prompt=expected_prompt,
                        previous_lines=prev_lines,
                        suspected_issue=q_res.teacher_summary_comment,
                    )
                    reread_ocr_in += int(rr_usage.get("input_tokens", 0) or 0)
                    reread_ocr_out += int(rr_usage.get("output_tokens", 0) or 0)
                    reread_ocr_th += int(rr_usage.get("thinking_tokens", 0) or 0)
                    reread_ocr_tot += int(rr_usage.get("total_tokens", 0) or 0)

                    if updated_q and updated_q.lines and len(updated_q.lines) >= max(1, len(sq.lines) // 2):
                        old_sig = re.sub(r"\s+", "", "".join(prev_lines))
                        new_sig = re.sub(r"\s+", "", "".join(l.raw_text or l.latex for l in updated_q.lines))
                        if new_sig and new_sig != old_sig:
                            orig_pno = sq.lines[0].page_no if sq.lines else 1
                            sq.lines = [
                                nl.model_copy(
                                    update={
                                        "line_index": li,
                                        "line_no": li + 1,
                                        "page_no": orig_pno,
                                        "source_file": sq.source_files[0],
                                    }
                                )
                                for li, nl in enumerate(updated_q.lines)
                            ]
                            sq.ocr_warnings.append("2-pass OCR đã soi lại ảnh gốc và hiệu chỉnh nét chữ")
                            new_mv = verify_question_math(sq)
                            mv_map[sq.question_id] = new_mv
                            reasoning_agent.reset_last_usage()
                            if is_fixed_rubric and q_res.question_id in rq_by_id:
                                try:
                                    q_results[q_idx] = reasoning_agent.grade_question(
                                        sq,
                                        rq_by_id[q_res.question_id],
                                        run_self_critique=True,
                                        use_llm=True,
                                        math_verification=new_mv,
                                        grading_strictness=strictness,
                                    )
                                except TypeError:
                                    q_results[q_idx] = reasoning_agent.grade_question(
                                        sq,
                                        rq_by_id[q_res.question_id],
                                        run_self_critique=True,
                                        use_llm=True,
                                        math_verification=new_mv,
                                    )
                            else:
                                try:
                                    _, new_res = reasoning_agent.grade_auto_rubric(
                                        sq,
                                        math_verification=new_mv,
                                        grading_strictness=strictness,
                                    )
                                except TypeError:
                                    _, new_res = reasoning_agent.grade_auto_rubric(sq, math_verification=new_mv)
                                new_res.question_id = q_res.question_id
                                q_results[q_idx] = fit_result_to_max(new_res, q_res.total_points or q_res.max_score or None)
                            rr_g = (
                                ctx.snapshot_grader_usage()
                                if ctx is not None
                                else dict(getattr(reasoning_agent, "last_usage", {}))
                            )
                            reread_grd_in += int(rr_g.get("input_tokens", 0) or 0)
                            reread_grd_out += int(rr_g.get("output_tokens", 0) or 0)
                            reread_grd_th += int(rr_g.get("thinking_tokens", 0) or 0)
                            reread_grd_tot += int(rr_g.get("total_tokens", 0) or 0)
                except Exception as rr_exc:
                    print(f"[2-Pass Warning] Bỏ qua soi lại {q_res.question_id}: {rr_exc}")

        s_grade_ms = int(round((time.perf_counter() - t_g0) * 1000))
        t_grade_total += s_grade_ms

        g_in = int(g_usage_first.get("input_tokens", 0) or 0) + reread_grd_in
        g_out = int(g_usage_first.get("output_tokens", 0) or 0) + reread_grd_out
        g_th = int(g_usage_first.get("thinking_tokens", 0) or 0) + reread_grd_th
        g_tot = int(g_usage_first.get("total_tokens", 0) or 0) + reread_grd_tot
        g_model = str(g_usage_first.get("model", "rule-based"))
        total_grd_in += g_in
        total_grd_out += g_out
        total_grd_th += g_th
        total_grd_tot += g_tot
        if g_model != "rule-based":
            last_grd_model = g_model

        s_ocr_in = sum(int(p.ocr_usage.get("input_tokens", 0) or 0) for p in cl_pages) + reread_ocr_in + l3_ocr_in
        s_ocr_out = sum(int(p.ocr_usage.get("output_tokens", 0) or 0) for p in cl_pages) + reread_ocr_out + l3_ocr_out
        s_ocr_th = sum(int(p.ocr_usage.get("thinking_tokens", 0) or 0) for p in cl_pages) + reread_ocr_th + l3_ocr_th
        s_ocr_tot = sum(int(p.ocr_usage.get("total_tokens", 0) or 0) for p in cl_pages) + reread_ocr_tot + l3_ocr_tot
        s_ocr_model = next((str(p.ocr_usage.get("model")) for p in cl_pages if p.ocr_usage.get("model") not in ("", None, "cache")), "mock")
        s_cost_usd = _estimate_cost_usd(s_ocr_model, s_ocr_in, s_ocr_out + s_ocr_th) + _estimate_cost_usd(g_model, g_in, g_out + g_th)

        logical_student_files = [p.filename for p in cl_pages]
        student_saved_files: list[str] = []
        student_disk_items: list[tuple[int, str, str]] = []
        if persist:
            for p_idx, p in enumerate(cl_pages, start=1):
                safe_fn = re.sub(r"[^0-9a-zA-Z._-]", "_", p.filename)
                s_fname = f"{sub_id}_p{p_idx}_{safe_fn}"
                s_path = storage.save_file(s_fname, p.proc_bytes, subfolder=rubric.exam_id)
                student_saved_files.append(s_fname)
                student_disk_items.append((p_idx, p.filename, s_path))

        ai_score = round(sum(q.suggested_score for q in q_results), 2)
        max_pts = round(sum(q.total_points or q.max_score for q in q_results), 2) or 10.0
        llm_overall = (
            reasoning_agent.consume_last_overall_comment()
            if hasattr(reasoning_agent, "consume_last_overall_comment")
            else ""
        )
        overall_cmt = build_concise_overall_comment(q_results, ai_score, max_pts, llm_overall=llm_overall)
        needs_rev = any(q.needs_review for q in q_results) or any(p.quality.is_blurry for p in cl_pages) or (not detected_name and len(cl_pages) > 1)

        reassembly_rep.cluster_label = s_label
        reassembly_rep.cluster_reason = cluster_reason
        reassembly_rep.rotated_files = [f"{p.filename} ({p.orientation_deg}°)" for p in cl_pages if p.was_rotated]

        h_sub = hashlib.md5(b"".join(p.raw_bytes for p in cl_pages)).hexdigest()
        s_rec = SubmissionGradingRecord(
            submission_id=sub_id,
            exam_id=rubric.exam_id,
            exam_title=exam_title,
            student_name=s_label,
            detected_student_name=detected_name,
            page_count=len(cl_pages),
            page_files=student_saved_files if persist else logical_student_files,
            pages=build_record_pages(logical_student_files, reassembled_qs),
            rubric_version=rubric.rubric_version,
            status=SubmissionStatus.FLAGGED_REVIEW if needs_rev else SubmissionStatus.GRADED_DRAFT,
            image_hash=h_sub,
            cache_hit=all(p.cache_hit for p in cl_pages),
            is_mock=not is_live_key,
            quality=cl_pages[0].quality,
            extracted_questions=reassembled_qs,
            math_verification=combined_mv,
            folder_reassembly=reassembly_rep,
            telemetry=GradingTelemetry(
                total_ms=s_sympy_ms + s_grade_ms,
                preprocess_ms=0,
                ocr_ms=0,
                sympy_ms=s_sympy_ms,
                grading_ms=s_grade_ms,
                provider=active_provider_label,
                ocr_model=s_ocr_model,
                grader_model=g_model,
                ocr_input_tokens=s_ocr_in,
                ocr_output_tokens=s_ocr_out,
                ocr_thinking_tokens=s_ocr_th,
                ocr_total_tokens=s_ocr_tot,
                grader_input_tokens=g_in,
                grader_output_tokens=g_out,
                grader_thinking_tokens=g_th,
                grader_total_tokens=g_tot,
                total_input_tokens=s_ocr_in + g_in,
                total_output_tokens=s_ocr_out + g_out,
                total_thinking_tokens=s_ocr_th + g_th,
                total_tokens=s_ocr_tot + g_tot,
                estimated_cost_usd=round(s_cost_usd, 6),
                estimated_cost_vnd=round(s_cost_usd * _VND_PER_USD, 1),
            ),
            question_results=q_results,
            ai_total_score=ai_score,
            total_points=max_pts,
            final_score=ai_score,
            grading_strictness=strictness,
            overall_comment=overall_cmt,
            needs_teacher_review=needs_rev,
            created_at=datetime.now(timezone.utc).isoformat(),
        )

        # Chỉ xuất thư mục con trên đĩa khi persist=True
        if persist and batch_out_root:
            sub_folder_name = f"HS_{s_idx:02d}_{_slugify_vi(s_label)[:28]}"
            sub_out_dir = os.path.join(batch_out_root, sub_folder_name)
            tmp_dir, sorted_names = build_sorted_output_folder(s_rec, student_disk_items)
            if os.path.isdir(sub_out_dir):
                shutil.rmtree(sub_out_dir)
            shutil.copytree(tmp_dir, sub_out_dir)

            s_rec.folder_reassembly.output_folder_path = sub_out_dir
            s_rec.folder_reassembly.sorted_output_files = sorted_names
        student_records.append(s_rec)

    # --- BƯỚC 5: Xuất Excel tổng hợp cả lớp + File báo cáo phân loại (CHỈ khi persist=True) ---
    excel_path = ""
    if persist and batch_out_root:
        excel_path = os.path.join(batch_out_root, "00_BANG_DIEM_CA_LOP.xlsx")
        if student_records:
            excel_bytes = export_to_excel(exam_id=rubric.exam_id, records=student_records, format_type="standard")
            with open(excel_path, "wb") as f:
                f.write(excel_bytes)

    total_ocr_in = sum(r.telemetry.ocr_input_tokens for r in student_records)
    total_ocr_out = sum(r.telemetry.ocr_output_tokens for r in student_records)
    total_ocr_th = sum(r.telemetry.ocr_thinking_tokens for r in student_records)
    total_ocr_tot = sum(r.telemetry.ocr_total_tokens for r in student_records)
    ocr_model_top = next((str(p.ocr_usage.get("model")) for p in page_profiles if p.ocr_usage.get("model") not in ("", None, "cache")), "mock")

    total_ms = int(round((time.perf_counter() - t_total_start) * 1000))
    batch_cost_usd = _estimate_cost_usd(ocr_model_top, total_ocr_in, total_ocr_out + total_ocr_th) + _estimate_cost_usd(
        last_grd_model, total_grd_in, total_grd_out + total_grd_th
    )

    batch_telemetry = GradingTelemetry(
        total_ms=total_ms,
        preprocess_ms=preprocess_ms,
        ocr_ms=ocr_ms,
        sympy_ms=int(t_sympy_total),
        grading_ms=int(t_grade_total),
        provider=active_provider_label,
        ocr_model=ocr_model_top,
        grader_model=last_grd_model,
        ocr_input_tokens=total_ocr_in,
        ocr_output_tokens=total_ocr_out,
        ocr_thinking_tokens=total_ocr_th,
        ocr_total_tokens=total_ocr_tot,
        grader_input_tokens=total_grd_in,
        grader_output_tokens=total_grd_out,
        grader_thinking_tokens=total_grd_th,
        grader_total_tokens=total_grd_tot,
        total_input_tokens=total_ocr_in + total_grd_in,
        total_output_tokens=total_ocr_out + total_grd_out,
        total_thinking_tokens=total_ocr_th + total_grd_th,
        total_tokens=total_ocr_tot + total_grd_tot,
        estimated_cost_usd=round(batch_cost_usd, 6),
        estimated_cost_vnd=round(batch_cost_usd * _VND_PER_USD, 1),
    )

    if persist and batch_out_root:
        summary_lines = [
            f"# Báo Cáo Phân Loại & Chấm Cả Folder — `{batch_id}`",
            f"- **Tổng số ảnh quét:** {len(page_profiles)} ảnh",
            f"- **Số học sinh tự động tách được:** **{len(student_records)} học sinh**",
            f"- **Ảnh tự động xoay đứng:** {', '.join(rotated_images) if rotated_images else 'Không có'}",
            f"- **Tổng thời gian:** {total_ms / 1000:.2f}s | **Tổng tokens:** {batch_telemetry.total_tokens:,} | **Tổng chi phí:** ~{batch_telemetry.estimated_cost_vnd}đ VND",
            "",
            "## Danh Sách Thư Mục Từng Học Sinh",
        ]
        for s_idx, rec in enumerate(student_records, start=1):
            sub_name = os.path.basename(rec.folder_reassembly.output_folder_path) if rec.folder_reassembly else rec.submission_id
            q_list = ", ".join(q.question_id for q in rec.extracted_questions)
            summary_lines.append(
                f"{s_idx}. **`{sub_name}/`** — **{rec.student_name}** | {rec.page_count} ảnh | Câu: {q_list} | Điểm: **{rec.ai_total_score}/{rec.total_points}đ** | *{rec.folder_reassembly.cluster_reason if rec.folder_reassembly else ''}*"
            )

        with open(os.path.join(batch_out_root, "00_TONG_HOP_PHAN_LOAI.md"), "w", encoding="utf-8") as f:
            f.write("\n".join(summary_lines) + "\n")

    summary_str = (
        f"Đã quét {len(page_profiles)} ảnh -> tự động tách thành {len(student_records)} học sinh độc lập"
        + (f" (đã xoay đứng {len(rotated_images)} ảnh chụp ngang)" if rotated_images else "")
        + "."
    )
    _report("done", 100, f"Hoàn tất chấm {len(student_records)} học sinh!", total_pages)

    return SmartFolderBatchResult(
        batch_id=batch_id,
        exam_id=rubric.exam_id,
        total_images_scanned=len(page_profiles),
        total_students_detected=len(student_records),
        output_root_folder=batch_out_root,
        excel_file_path=excel_path,
        rotated_images=rotated_images,
        telemetry=batch_telemetry,
        students=student_records,
        summary=summary_str,
    )
