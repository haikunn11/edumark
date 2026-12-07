from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import contextvars
import hashlib
import os
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Callable
from backend.app.models.schemas import (
    ExamRubric,
    SubmissionGradingRecord,
    SubmissionStatus,
    ExtractedQuestion,
    GradingTelemetry,
    ImageQualityReport,
    LineType,
    MathVerificationSummary,
    QuestionGradingResult,
)
from backend.app.core.cache import cache, compute_image_hash
from backend.app.core.storage import storage
from backend.app.services.preprocessor import preprocessor
from backend.app.services.agent1_ocr import (
    extract_student_name_l2,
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
from backend.app.services.geometry_builder import (
    extract_geometry_diagram_from_image,
    select_primary_geometry_candidate,
)
from backend.app.services.math_verifier import verify_question_math
from backend.app.services.provider_auth import _redact_secret, get_ai_request_context

# Đơn giá tham khảo (USD / 1M tokens) để ước tính chi phí mỗi lượt chấm
_MODEL_PRICING_PER_1M: dict[str, tuple[float, float]] = {
    "gemini-3-flash-preview": (0.15, 0.60),
    "gemini-3.1-flash-lite": (0.075, 0.30),
    "gemini-3.1-pro-preview": (1.25, 5.00),
    "gemini-flash-latest": (0.15, 0.60),
    "gpt-4o-mini": (0.15, 0.60),
}
_VND_PER_USD = 25500.0


def _estimate_cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    if not model or model in ("mock", "rule-based", "cache"):
        return 0.0
    in_price, out_price = _MODEL_PRICING_PER_1M.get(model, (0.15, 0.60))
    return (input_tokens * in_price + output_tokens * out_price) / 1_000_000.0


def build_record_pages(
    page_filenames: list[str],
    extracted_questions: list[ExtractedQuestion],
) -> list[dict]:
    """Tạo danh sách metadata từng trang ảnh (page_no, source_file, questions, total_lines) phục vụ đối soát 1-1 trên Mobile."""
    result: list[dict] = []
    for p_no, src_name in enumerate(page_filenames, start=1):
        q_hits: list[dict] = []
        for q in extracted_questions:
            lines_from_page = [
                l
                for l in q.lines
                if (l.source_file and l.source_file == src_name)
                or (not l.source_file and l.page_no == p_no)
            ]
            if lines_from_page or src_name in (q.source_files or []):
                q_hits.append({"question_id": q.question_id, "line_count": len(lines_from_page)})
        result.append(
            {
                "page_no": p_no,
                "source_file": src_name,
                "questions": q_hits,
                "total_lines": sum(h["line_count"] for h in q_hits),
            }
        )
    return result


class AutomatedGradingPipeline:
    """Orchestrator kết nối toàn bộ luồng: Tiền xử lý (1..N trang) -> Cache -> Agent 1 -> SymPy -> Agent 2 -> HITL."""

    def __init__(self) -> None:
        self.preprocessor = preprocessor
        self.vision_agent = vision_agent
        self.reasoning_agent = reasoning_agent
        self.cache = cache
        self.storage = storage

    def process_submission(
        self,
        image_bytes: bytes,
        rubric: ExamRubric,
        student_name: str = "Học sinh ẩn danh",
        submission_id: str | None = None,
        persist: bool = True,
        page_filenames: list[str] | None = None,
        progress_callback: Callable[[str, int, str, int | None, int | None], None] | None = None,
        cancel_event=None,
        grading_strictness: str = "lenient",
    ) -> SubmissionGradingRecord:
        return self.process_multipage_submission(
            pages_bytes=[image_bytes],
            rubric=rubric,
            student_name=student_name,
            submission_id=submission_id,
            persist=persist,
            page_filenames=page_filenames,
            progress_callback=progress_callback,
            cancel_event=cancel_event,
            grading_strictness=grading_strictness,
        )

    def process_multipage_submission(
        self,
        pages_bytes: list[bytes],
        rubric: ExamRubric,
        student_name: str = "Học sinh ẩn danh",
        submission_id: str | None = None,
        persist: bool = True,
        page_filenames: list[str] | None = None,
        progress_callback: Callable[[str, int, str, int | None, int | None], None] | None = None,
        cancel_event=None,
        grading_strictness: str = "lenient",
    ) -> SubmissionGradingRecord:
        if not pages_bytes:
            raise ValueError("Danh sách trang ảnh bài thi không được rỗng.")

        strictness = normalize_grading_strictness(grading_strictness)
        total_pages = len(pages_bytes)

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
        _report("preprocess", 5, f"Đang tiền xử lý {total_pages} trang ảnh bài làm...", 0)

        sub_id = submission_id or f"sub_{uuid.uuid4().hex[:8]}"
        if len(pages_bytes) == 1:
            img_hash = compute_image_hash(pages_bytes[0])
        else:
            h = hashlib.md5()
            for p in pages_bytes:
                h.update(p)
            img_hash = h.hexdigest()

        logical_filenames = [
            (
                os.path.basename(page_filenames[i])
                if page_filenames and i < len(page_filenames) and page_filenames[i]
                else f"p{i + 1:02d}.jpg"
            )
            for i in range(len(pages_bytes))
        ]
        caller_sent_blank = is_blank_or_default_student_name(student_name)
        initial_display_name = (student_name or "").strip() or "Học sinh ẩn danh"

        record = SubmissionGradingRecord(
            submission_id=sub_id,
            exam_id=rubric.exam_id,
            exam_title=rubric.title,
            student_name=initial_display_name,
            page_count=len(pages_bytes),
            rubric_version=rubric.rubric_version,
            status=SubmissionStatus.UPLOADED,
            image_hash=img_hash,
            cache_hit=False,
            grading_strictness=strictness,
            created_at=datetime.now(timezone.utc).isoformat(),
        )

        # --- BƯỚC 1: Tiền xử lý toàn bộ trang ảnh ---
        t_pre_start = time.perf_counter()
        processed_pages: list[bytes] = []
        reports: list[ImageQualityReport] = []
        saved_filenames: list[str] = []
        for idx, page_bytes in enumerate(pages_bytes, start=1):
            _check_cancelled()
            proc_bytes, q_report = self.preprocessor.process_image(page_bytes)
            processed_pages.append(proc_bytes)
            reports.append(q_report)
            if persist:
                filename = f"{sub_id}.jpg" if idx == 1 else f"{sub_id}_p{idx}.jpg"
                self.storage.save_file(filename, proc_bytes, subfolder=rubric.exam_id)
                saved_filenames.append(filename)
            pre_pct = 5 + int(round(10 * (idx / float(total_pages))))
            _report("preprocess", pre_pct, f"Đã chuẩn hóa trang {idx}/{total_pages}.", 0)
        preprocess_ms = int(round((time.perf_counter() - t_pre_start) * 1000))

        record.page_files = saved_filenames if persist else list(logical_filenames)

        primary_report = reports[0]
        all_transforms: list[str] = []
        all_warnings: list[str] = []
        for idx, r in enumerate(reports, start=1):
            prefix = f"p{idx}:" if len(reports) > 1 else ""
            all_transforms.extend(f"{prefix}{t}" for t in r.applied_transforms)
            all_warnings.extend(f"{prefix}{w}" for w in r.warnings)

        merged_quality = ImageQualityReport(
            is_blurry=any(r.is_blurry for r in reports),
            blur_score=min(r.blur_score for r in reports),
            brightness=round(sum(r.brightness for r in reports) / len(reports), 1),
            is_too_dark=any(r.is_too_dark for r in reports),
            is_overexposed=any(r.is_overexposed for r in reports),
            perspective_corrected=any(r.perspective_corrected for r in reports),
            shadow_removed=any(r.shadow_removed for r in reports),
            is_acceptable=all(r.is_acceptable for r in reports),
            warnings=all_warnings,
            recommendation=primary_report.recommendation,
            applied_transforms=all_transforms,
        )
        record.quality = merged_quality
        record.status = SubmissionStatus.PREPROCESSED

        if merged_quality.is_blurry:
            record.status = SubmissionStatus.FLAGGED_REVIEW
            record.needs_teacher_review = True

        # --- BƯỚC 2: Agent 1 Vision OCR (chỉ dùng shared RAM cache khi persist=True và không override key cá nhân) ---
        _check_cancelled()
        _report("ocr", 15, f"Đang đọc chữ viết tay (0/{total_pages} trang)...", 0)
        t_ocr_start = time.perf_counter()
        if ctx is not None:
            ctx.reset_ocr_usage()
        is_live_key = self.vision_agent.is_live
        record.is_mock = not is_live_key
        cache_key_ocr = f"cache:ocr:{'live' if is_live_key else 'mock'}:{img_hash}"

        cached_extracted = self.cache.get(cache_key_ocr) if use_shared_cache else None
        if cached_extracted:
            extracted_questions = [ExtractedQuestion(**q) for q in cached_extracted]
            record.cache_hit = True
            ocr_usage = {
                "provider": "cache",
                "model": "cache",
                "input_tokens": 0,
                "output_tokens": 0,
                "thinking_tokens": 0,
                "total_tokens": 0,
            }
            _report("ocr", 58, f"Đã tải kết quả OCR {total_pages}/{total_pages} trang từ bộ nhớ đệm.", total_pages)
        else:
            def _on_ocr_page_done(done_p: int, tot_p: int) -> None:
                pct = 15 + int(round(43 * (done_p / float(max(1, tot_p)))))
                _report("ocr", pct, f"Đã đọc chữ viết tay trang {done_p}/{tot_p}...", done_p)

            if len(processed_pages) == 1:
                extracted_questions = self.vision_agent.extract_latex(
                    processed_pages[0],
                    applied_transforms=merged_quality.applied_transforms,
                )
                _on_ocr_page_done(1, 1)
            else:
                try:
                    extracted_questions = self.vision_agent.extract_latex_multipage(
                        processed_pages,
                        applied_transforms=merged_quality.applied_transforms,
                        page_filenames=logical_filenames,
                        progress_callback=_on_ocr_page_done,
                    )
                except TypeError:
                    try:
                        extracted_questions = self.vision_agent.extract_latex_multipage(
                            processed_pages,
                            applied_transforms=merged_quality.applied_transforms,
                            page_filenames=logical_filenames,
                        )
                    except TypeError:
                        # Tương thích monkeypatch không nhận tham số `page_filenames` / `progress_callback`
                        extracted_questions = self.vision_agent.extract_latex_multipage(
                            processed_pages,
                            applied_transforms=merged_quality.applied_transforms,
                        )
                    _on_ocr_page_done(total_pages, total_pages)

            # Gắn tên file trang logic cho từng câu/dòng nếu chưa có (phục vụ đối soát thumbnail Mobile)
            for q in extracted_questions:
                if not q.source_files and logical_filenames:
                    p_nos = sorted({max(1, min(len(logical_filenames), ln.page_no)) for ln in q.lines} or {1})
                    q.source_files = [logical_filenames[p - 1] for p in p_nos]
                for ln in q.lines:
                    if not ln.source_file and logical_filenames:
                        p_idx = max(1, min(len(logical_filenames), ln.page_no)) - 1
                        ln.source_file = logical_filenames[p_idx]

            if use_shared_cache:
                self.cache.set(
                    cache_key_ocr,
                    [q.model_dump() for q in extracted_questions],
                    ttl_seconds=86400,
                )
            if ctx is not None:
                ocr_usage = ctx.snapshot_ocr_usage()
                if not is_user_override and ocr_usage.get("total_tokens", 0) == 0:
                    last_u = dict(getattr(self.vision_agent, "last_usage", {}))
                    if last_u.get("total_tokens", 0) > 0:
                        ocr_usage = last_u
            else:
                ocr_usage = dict(getattr(self.vision_agent, "last_usage", {}))

        # --- Bảo đảm Họ tên học sinh 3 Tầng (L1 prompt -> L2 regex 0-token -> L3 header crop tiền-warp) ---
        detected_name = next(
            (
                q.student_name_detected.strip()
                for q in extracted_questions
                if not is_blank_or_default_student_name(q.student_name_detected)
            ),
            "",
        )
        if not detected_name and extracted_questions:
            p1_lines = [ln for q in extracted_questions for ln in q.lines if ln.page_no <= 1][:5]
            l2_name, l2_cls = extract_student_name_l2(extracted_questions[0].question_text, p1_lines)
            if l2_name:
                detected_name = l2_name
                extracted_questions[0].student_name_detected = l2_name
            if l2_cls and not extracted_questions[0].student_class_detected:
                extracted_questions[0].student_class_detected = l2_cls

        if not detected_name and caller_sent_blank and is_live_key:
            p1_orient = next(
                (q.orientation_deg for q in extracted_questions if q.orientation_deg in (90, 180, 270)),
                0,
            )
            l3_name, l3_cls, l3_usage = self.vision_agent.extract_student_name_from_header(
                pages_bytes[0],
                ocr_orientation_deg=p1_orient,
            )
            if l3_name:
                detected_name = l3_name
                if extracted_questions:
                    extracted_questions[0].student_name_detected = l3_name
                    if l3_cls and not extracted_questions[0].student_class_detected:
                        extracted_questions[0].student_class_detected = l3_cls
            if l3_usage and ctx is not None:
                ocr_usage = ctx.snapshot_ocr_usage()
            elif l3_usage and int(l3_usage.get("total_tokens", 0) or 0) > 0:
                ocr_usage = dict(ocr_usage)
                ocr_usage["input_tokens"] = int(ocr_usage.get("input_tokens", 0) or 0) + int(l3_usage.get("input_tokens", 0) or 0)
                ocr_usage["output_tokens"] = int(ocr_usage.get("output_tokens", 0) or 0) + int(l3_usage.get("output_tokens", 0) or 0)
                ocr_usage["thinking_tokens"] = int(ocr_usage.get("thinking_tokens", 0) or 0) + int(l3_usage.get("thinking_tokens", 0) or 0)
                ocr_usage["total_tokens"] = int(ocr_usage.get("total_tokens", 0) or 0) + int(l3_usage.get("total_tokens", 0) or 0)

        ocr_ms = int(round((time.perf_counter() - t_ocr_start) * 1000))

        record.extracted_questions = extracted_questions
        record.pages = build_record_pages(logical_filenames, extracted_questions)
        record.status = SubmissionStatus.OCR_COMPLETED

        if detected_name:
            record.detected_student_name = detected_name
            if caller_sent_blank:
                record.student_name = detected_name

        # --- BƯỚC 3: Kiểm chứng toán học SymPy (phủ tất cả các câu trích xuất được) ---
        _check_cancelled()
        _report("math_verify", 58, f"Đang kiểm chứng toán học SymPy cho {len(extracted_questions)} câu...", total_pages)
        t_sympy_start = time.perf_counter()
        mv_map = {q.question_id: verify_question_math(q) for q in extracted_questions}

        def _combine_mv_summary(cur_mv_map: dict[str, MathVerificationSummary]) -> MathVerificationSummary | None:
            if len(extracted_questions) == 1:
                return cur_mv_map.get(extracted_questions[0].question_id)
            if len(extracted_questions) > 1:
                all_eq = sum(m.equations_checked for m in cur_mv_map.values())
                all_v = sum(m.valid_transitions for m in cur_mv_map.values())
                all_inv = sum(m.invalid_transitions for m in cur_mv_map.values())
                all_roots = [r for m in cur_mv_map.values() for r in m.detected_roots]
                all_issues = [f"[{qid}] {iss}" for qid, m in cur_mv_map.items() for iss in m.issues]
                return MathVerificationSummary(
                    equations_checked=all_eq,
                    valid_transitions=all_v,
                    invalid_transitions=all_inv,
                    detected_roots=all_roots,
                    issues=all_issues,
                    summary=(
                        f"SymPy kiểm chứng {all_eq} PT ({len(extracted_questions)} câu): {all_v} bước đúng, {all_inv} bước nghi sai."
                        if all_eq > 0
                        else "Chưa trích xuất được phương trình đại số đơn giản để SymPy kiểm chứng."
                    ),
                )
            return None

        primary_mv = _combine_mv_summary(mv_map)
        record.math_verification = primary_mv
        sympy_ms = int(round((time.perf_counter() - t_sympy_start) * 1000))
        _report("math_verify", 64, "Hoàn tất kiểm chứng toán học SymPy.", total_pages)

        # --- BƯỚC 4: Agent 2 Precision Grader (+ Auto-Geometry song song ẩn độ trễ <= 1 hình/bài) ---
        _check_cancelled()
        _report("grading", 66, f"AI đang chấm chi tiết {len(extracted_questions)} câu hỏi...", total_pages)
        t_grade_start = time.perf_counter()
        if hasattr(self.reasoning_agent, "reset_last_usage"):
            self.reasoning_agent.reset_last_usage()

        # Khởi chạy trích xuất vector hình học song song với Agent 2 (ẩn hoàn toàn độ trễ, <= 1 hình/bài)
        geom_pool: ThreadPoolExecutor | None = None
        geom_future = None
        geom_target_q: ExtractedQuestion | None = None
        before_geom_ctx_ocr_tot = ctx.snapshot_ocr_usage().get("total_tokens", 0) if ctx is not None else 0
        if (
            is_live_key
            and len(pages_bytes) <= 6
            and extracted_questions
            and not (cancel_event is not None and getattr(cancel_event, "is_set", lambda: False)())
        ):
            try:
                geom_cand = select_primary_geometry_candidate(extracted_questions)
                if geom_cand is not None:
                    geom_target_q, geom_pno, geom_ctx_text = geom_cand
                    clamped_pno = max(1, min(len(pages_bytes), int(geom_pno or 1)))
                    geom_orient = (
                        geom_target_q.orientation_deg
                        if geom_target_q.orientation_deg in (90, 180, 270)
                        else next(
                            (
                                q.orientation_deg
                                for q in extracted_questions
                                if q.orientation_deg in (90, 180, 270)
                                and any(ln.page_no == clamped_pno for ln in q.lines)
                            ),
                            0,
                        )
                    )
                    geom_pool = ThreadPoolExecutor(max_workers=1)
                    geom_ctx = contextvars.copy_context()
                    geom_future = geom_pool.submit(
                        geom_ctx.run,
                        extract_geometry_diagram_from_image,
                        pages_bytes[clamped_pno - 1],
                        geom_target_q.question_id,
                        geom_ctx_text,
                        geom_orient,
                    )
            except Exception as geom_init_err:
                sec = ctx.config.effective_secret if (ctx and ctx.config) else ""
                print(f"[Pipeline Geometry Init Warning] {_redact_secret(str(geom_init_err), sec)}")

        is_fixed_rubric = rubric.exam_id != "AUTO" and bool(rubric.questions)
        matched_rubric_map: dict[str, ExtractedQuestion] = {}

        if not is_fixed_rubric:
            if len(extracted_questions) > 1:
                try:
                    exam_title, multi_res = self.reasoning_agent.grade_auto_rubric_multi(
                        extracted_questions,
                        mv_map=mv_map,
                        grading_strictness=strictness,
                    )
                except TypeError:
                    exam_title, multi_res = self.reasoning_agent.grade_auto_rubric_multi(
                        extracted_questions,
                        mv_map=mv_map,
                    )
                rubric.title = exam_title
                record.exam_title = exam_title
                record.question_results.extend(multi_res)
                total_ai_score = round(sum(r.suggested_score for r in multi_res), 2)
                any_review_needed = any(r.needs_review for r in multi_res)
                record.total_points = round(sum((r.total_points or r.max_score) for r in multi_res), 2) or 10.0
            elif extracted_questions:
                try:
                    exam_title, q_result = self.reasoning_agent.grade_auto_rubric(
                        extracted_questions,
                        math_verification=primary_mv,
                        grading_strictness=strictness,
                    )
                except TypeError:
                    exam_title, q_result = self.reasoning_agent.grade_auto_rubric(
                        extracted_questions,
                        math_verification=primary_mv,
                    )
                rubric.title = exam_title
                record.exam_title = exam_title
                record.question_results.append(q_result)
                total_ai_score = q_result.suggested_score
                any_review_needed = q_result.needs_review
                record.total_points = q_result.total_points
            else:
                total_ai_score = 0.0
                any_review_needed = True
                record.total_points = 10.0
        else:
            # v1.3.0: Dùng bộ khớp 5 tầng `match_student_questions_to_rubric` + `grade_with_exam_rubric`
            try:
                q_results, matched_rubric_map = self.reasoning_agent.grade_with_exam_rubric(
                    extracted_questions,
                    rubric,
                    mv_map=mv_map,
                    grading_strictness=strictness,
                )
            except TypeError:
                q_results, matched_rubric_map = self.reasoning_agent.grade_with_exam_rubric(
                    extracted_questions,
                    rubric,
                    mv_map=mv_map,
                )
            record.question_results.extend(q_results)
            total_ai_score = round(sum(r.suggested_score for r in q_results), 2)
            any_review_needed = any(r.needs_review for r in q_results)
            record.total_points = (
                round(sum((r.total_points or r.max_score) for r in q_results), 2)
                or rubric.total_points
                or 10.0
            )

        # Thu nhận kết quả dựng lại hình học (timeout cứng 25s, KHÔNG bao giờ làm hỏng lượt chấm!)
        if geom_future is not None:
            try:
                geom_spec, geom_usage = geom_future.result(timeout=25)
                if geom_spec is not None and geom_target_q is not None and record.question_results:
                    target_res = None
                    if is_fixed_rubric and matched_rubric_map:
                        for rq_id, mapped_sq in matched_rubric_map.items():
                            if mapped_sq is geom_target_q or mapped_sq.question_id == geom_target_q.question_id:
                                target_res = next(
                                    (qr for qr in record.question_results if qr.question_id == rq_id),
                                    None,
                                )
                                if target_res is not None:
                                    break
                    if target_res is None:
                        target_res = next(
                            (qr for qr in record.question_results if qr.question_id == geom_target_q.question_id),
                            None,
                        )
                    if target_res is None:
                        target_res = record.question_results[0]
                    target_res.geometry_diagram = geom_spec

                if ctx is not None:
                    after_geom_ctx = ctx.snapshot_ocr_usage()
                    if after_geom_ctx.get("total_tokens", 0) > before_geom_ctx_ocr_tot:
                        ocr_usage = after_geom_ctx
                elif geom_usage and int(geom_usage.get("total_tokens", 0) or 0) > 0:
                    ocr_usage = dict(ocr_usage)
                    ocr_usage["input_tokens"] = int(ocr_usage.get("input_tokens", 0) or 0) + int(geom_usage.get("input_tokens", 0) or 0)
                    ocr_usage["output_tokens"] = int(ocr_usage.get("output_tokens", 0) or 0) + int(geom_usage.get("output_tokens", 0) or 0)
                    ocr_usage["thinking_tokens"] = int(ocr_usage.get("thinking_tokens", 0) or 0) + int(geom_usage.get("thinking_tokens", 0) or 0)
                    ocr_usage["total_tokens"] = int(ocr_usage.get("total_tokens", 0) or 0) + int(geom_usage.get("total_tokens", 0) or 0)
            except Exception as geom_err:
                sec = ctx.config.effective_secret if (ctx and ctx.config) else ""
                print(f"[Pipeline Geometry Warning] Bỏ qua tự dựng hình: {_redact_secret(str(geom_err), sec)}")
            finally:
                if geom_pool is not None:
                    geom_pool.shutdown(wait=False)
        elif geom_pool is not None:
            geom_pool.shutdown(wait=False)

        _report("grading", 86, "Đã hoàn tất chấm sơ khảo toàn bài.", total_pages)

        if ctx is not None:
            grader_usage = ctx.snapshot_grader_usage()
            if not is_user_override and grader_usage.get("total_tokens", 0) == 0:
                last_g = dict(getattr(self.reasoning_agent, "last_usage", {}))
                if last_g.get("total_tokens", 0) > 0:
                    grader_usage = last_g
        else:
            grader_usage = dict(getattr(self.reasoning_agent, "last_usage", {}))

        # --- BƯỚC 4b: 2-Pass Forensic OCR (v1.3.1 — giới hạn <= 2 câu đơn trang, bỏ qua nếu mock hoặc > 8 trang) ---
        if (
            is_live_key
            and len(pages_bytes) <= 8
            and record.question_results
            and not (cancel_event is not None and getattr(cancel_event, "is_set", lambda: False)())
        ):
            try:
                rq_by_id = {rq.question_id: rq for rq in rubric.questions} if is_fixed_rubric else {}
                pass2_candidates: list[tuple[int, float, int, QuestionGradingResult, ExtractedQuestion, int]] = []
                for q_idx, q_res in enumerate(record.question_results):
                    sq = (
                        matched_rubric_map.get(q_res.question_id)
                        if is_fixed_rubric
                        else next((q for q in extracted_questions if q.question_id == q_res.question_id), None)
                    )
                    if not sq or not sq.lines:
                        continue
                    # Chỉ soi lại câu ĐƠN TRANG (chống ghi đè mất dòng câu trải dài 2 trang)
                    distinct_pages = {max(1, min(len(pages_bytes), ln.page_no)) for ln in sq.lines}
                    distinct_files = {sf for sf in (sq.source_files or []) if sf}
                    if len(distinct_pages) > 1 or len(distinct_files) > 1:
                        continue
                    page_no = next(iter(distinct_pages), 1)
                    if page_no < 1 or page_no > len(pages_bytes):
                        continue

                    active_lines = [
                        l for l in sq.lines if not l.is_strikethrough and l.line_type != LineType.SCRATCH
                    ]
                    if not active_lines:
                        continue
                    active_math_lines = [
                        l
                        for l in active_lines
                        if l.line_type in (LineType.EQUATION, LineType.CONDITION, LineType.CONCLUSION)
                    ]

                    q_mv = mv_map.get(sq.question_id)
                    q_max = float(q_res.total_points or q_res.max_score or 0.0)
                    q_score = float(q_res.suggested_score or 0.0)

                    priority = 0
                    if q_mv is not None and q_mv.invalid_transitions > 0:
                        priority = 1
                    elif q_max > 0 and q_score < 0.5 * q_max and len(active_math_lines) >= 2:
                        priority = 2
                    elif bool(sq.has_unclear) or float(sq.confidence or 1.0) < 0.80:
                        priority = 3
                    if priority == 0:
                        continue

                    ratio = (q_score / q_max) if q_max > 0 else 0.0
                    pass2_candidates.append((priority, ratio, q_idx, q_res, sq, page_no))

                pass2_candidates.sort(key=lambda item: (item[0], item[1], item[2]))
                selected_pass2 = pass2_candidates[:2]

                if selected_pass2:
                    _report(
                        "forensic_pass2",
                        88,
                        f"Đang soi lại ảnh gốc độ nét cao cho {len(selected_pass2)} câu nghi vấn...",
                        total_pages,
                    )
                    before_ctx_ocr_tot = ctx.snapshot_ocr_usage().get("total_tokens", 0) if ctx is not None else 0
                    before_ctx_grd_tot = ctx.snapshot_grader_usage().get("total_tokens", 0) if ctx is not None else 0

                    def _run_one_reread(cand_tuple):
                        _, _, q_idx_c, q_res_c, sq_c, page_no_c = cand_tuple
                        p_orient = (
                            sq_c.orientation_deg
                            if sq_c.orientation_deg in (90, 180, 270)
                            else next(
                                (
                                    q.orientation_deg
                                    for q in extracted_questions
                                    if q.orientation_deg in (90, 180, 270)
                                    and any(ln.page_no == page_no_c for ln in q.lines)
                                ),
                                0,
                            )
                        )
                        try:
                            hi_bytes = prepare_oriented_page_bytes(
                                pages_bytes[page_no_c - 1],
                                ocr_orientation_deg=p_orient,
                                max_side=2400,
                            )
                        except Exception:
                            hi_bytes = pages_bytes[page_no_c - 1]
                        exp_prompt = (
                            rq_by_id[q_res_c.question_id].question_text
                            if q_res_c.question_id in rq_by_id
                            else sq_c.question_text
                        )
                        prev_lns = [l.raw_text or l.latex for l in sq_c.lines]
                        upd_q, rr_u = self.vision_agent.reread_question_from_image(
                            image_bytes=hi_bytes,
                            question_id=q_res_c.question_id,
                            expected_prompt=exp_prompt,
                            previous_lines=prev_lns,
                            suspected_issue=q_res_c.teacher_summary_comment,
                        )
                        return q_idx_c, q_res_c, sq_c, page_no_c, prev_lns, upd_q, rr_u

                    reread_outputs = []
                    with ThreadPoolExecutor(max_workers=len(selected_pass2)) as rr_pool:
                        rr_futs = [
                            rr_pool.submit(contextvars.copy_context().run, _run_one_reread, cand)
                            for cand in selected_pass2
                        ]
                        for fut in rr_futs:
                            try:
                                reread_outputs.append(fut.result())
                            except Exception as one_rr_err:
                                sec = ctx.config.effective_secret if (ctx and ctx.config) else ""
                                print(f"[Pipeline 2-Pass Warning] {_redact_secret(str(one_rr_err), sec)}")

                    extra_ocr_in = extra_ocr_out = extra_ocr_th = extra_ocr_tot = 0
                    extra_grd_in = extra_grd_out = extra_grd_th = extra_grd_tot = 0
                    pass2_changed = False

                    for q_idx_c, q_res_c, sq_c, page_no_c, prev_lns, upd_q, rr_u in reread_outputs:
                        if rr_u:
                            extra_ocr_in += int(rr_u.get("input_tokens", 0) or 0)
                            extra_ocr_out += int(rr_u.get("output_tokens", 0) or 0)
                            extra_ocr_th += int(rr_u.get("thinking_tokens", 0) or 0)
                            extra_ocr_tot += int(rr_u.get("total_tokens", 0) or 0)

                        if not upd_q or not upd_q.lines:
                            continue
                        # Chống rơi dòng khi 2-Pass trả về bản cụt bất thường
                        if len(upd_q.lines) < max(1, len(sq_c.lines) // 2):
                            continue
                        old_active_cnt = sum(
                            1 for l in sq_c.lines if not l.is_strikethrough and l.line_type != LineType.SCRATCH
                        )
                        new_active_cnt = sum(
                            1 for l in upd_q.lines if not l.is_strikethrough and l.line_type != LineType.SCRATCH
                        )
                        if old_active_cnt >= 2 and new_active_cnt < max(1, old_active_cnt // 2):
                            continue

                        old_sig = re.sub(r"\s+", "", "".join(prev_lns))
                        new_sig = re.sub(r"\s+", "", "".join(l.raw_text or l.latex for l in upd_q.lines))
                        if not new_sig or new_sig == old_sig:
                            continue

                        src_name = logical_filenames[page_no_c - 1]
                        reindexed_lines = [
                            nl.model_copy(
                                update={
                                    "line_index": li,
                                    "line_no": li + 1,
                                    "page_no": page_no_c,
                                    "source_file": src_name,
                                }
                            )
                            for li, nl in enumerate(upd_q.lines)
                        ]
                        sq_c.lines = reindexed_lines
                        act_lns = [l for l in reindexed_lines if not l.is_strikethrough] or reindexed_lines
                        if act_lns:
                            mean_c = round(sum(l.confidence for l in act_lns) / len(act_lns), 2)
                            sq_c.confidence = mean_c
                            sq_c.overall_confidence = mean_c
                            sq_c.has_unclear = any(l.unclear and not l.is_strikethrough for l in reindexed_lines)
                        warn_msg = "2-pass OCR đã soi lại ảnh gốc độ nét cao và hiệu chỉnh nét chữ."
                        if warn_msg not in sq_c.ocr_warnings:
                            sq_c.ocr_warnings.append(warn_msg)

                        new_mv = verify_question_math(sq_c)
                        mv_map[sq_c.question_id] = new_mv
                        old_max = float(q_res_c.total_points or q_res_c.max_score or 0.0) or None

                        if not is_user_override and hasattr(self.reasoning_agent, "last_usage"):
                            self.reasoning_agent.last_usage = {
                                "provider": "rule",
                                "model": "rule-based",
                                "input_tokens": 0,
                                "output_tokens": 0,
                                "thinking_tokens": 0,
                                "total_tokens": 0,
                            }
                        if is_fixed_rubric and q_res_c.question_id in rq_by_id:
                            try:
                                new_res = self.reasoning_agent.grade_question(
                                    sq_c,
                                    rq_by_id[q_res_c.question_id],
                                    run_self_critique=True,
                                    use_llm=True,
                                    math_verification=new_mv,
                                    grading_strictness=strictness,
                                )
                            except TypeError:
                                new_res = self.reasoning_agent.grade_question(
                                    sq_c,
                                    rq_by_id[q_res_c.question_id],
                                    run_self_critique=True,
                                    use_llm=True,
                                    math_verification=new_mv,
                                )
                        else:
                            try:
                                _, new_res = self.reasoning_agent.grade_auto_rubric(
                                    sq_c,
                                    math_verification=new_mv,
                                    grading_strictness=strictness,
                                )
                            except TypeError:
                                _, new_res = self.reasoning_agent.grade_auto_rubric(
                                    sq_c,
                                    math_verification=new_mv,
                                )
                        new_res.question_id = q_res_c.question_id
                        if q_res_c.geometry_diagram is not None and new_res.geometry_diagram is None:
                            new_res.geometry_diagram = q_res_c.geometry_diagram
                        record.question_results[q_idx_c] = fit_result_to_max(new_res, old_max)
                        pass2_changed = True

                        if ctx is None:
                            last_g2 = dict(getattr(self.reasoning_agent, "last_usage", {}))
                            extra_grd_in += int(last_g2.get("input_tokens", 0) or 0)
                            extra_grd_out += int(last_g2.get("output_tokens", 0) or 0)
                            extra_grd_th += int(last_g2.get("thinking_tokens", 0) or 0)
                            extra_grd_tot += int(last_g2.get("total_tokens", 0) or 0)

                    # Đồng bộ usage không bị cộng trùng khi đã ghi trong AIRequestContext
                    if ctx is not None:
                        after_ctx_ocr = ctx.snapshot_ocr_usage()
                        if after_ctx_ocr.get("total_tokens", 0) > before_ctx_ocr_tot:
                            ocr_usage = after_ctx_ocr
                        elif extra_ocr_tot > 0:
                            ocr_usage = dict(ocr_usage)
                            ocr_usage["input_tokens"] = int(ocr_usage.get("input_tokens", 0) or 0) + extra_ocr_in
                            ocr_usage["output_tokens"] = int(ocr_usage.get("output_tokens", 0) or 0) + extra_ocr_out
                            ocr_usage["thinking_tokens"] = int(ocr_usage.get("thinking_tokens", 0) or 0) + extra_ocr_th
                            ocr_usage["total_tokens"] = int(ocr_usage.get("total_tokens", 0) or 0) + extra_ocr_tot

                        after_ctx_grd = ctx.snapshot_grader_usage()
                        if after_ctx_grd.get("total_tokens", 0) > before_ctx_grd_tot:
                            grader_usage = after_ctx_grd
                    else:
                        if extra_ocr_tot > 0:
                            ocr_usage = dict(ocr_usage)
                            ocr_usage["input_tokens"] = int(ocr_usage.get("input_tokens", 0) or 0) + extra_ocr_in
                            ocr_usage["output_tokens"] = int(ocr_usage.get("output_tokens", 0) or 0) + extra_ocr_out
                            ocr_usage["thinking_tokens"] = int(ocr_usage.get("thinking_tokens", 0) or 0) + extra_ocr_th
                            ocr_usage["total_tokens"] = int(ocr_usage.get("total_tokens", 0) or 0) + extra_ocr_tot
                        if extra_grd_tot > 0:
                            grader_usage = dict(grader_usage)
                            grader_usage["input_tokens"] = int(grader_usage.get("input_tokens", 0) or 0) + extra_grd_in
                            grader_usage["output_tokens"] = int(grader_usage.get("output_tokens", 0) or 0) + extra_grd_out
                            grader_usage["thinking_tokens"] = int(grader_usage.get("thinking_tokens", 0) or 0) + extra_grd_th
                            grader_usage["total_tokens"] = int(grader_usage.get("total_tokens", 0) or 0) + extra_grd_tot

                    if pass2_changed:
                        total_ai_score = round(sum(r.suggested_score for r in record.question_results), 2)
                        any_review_needed = any(r.needs_review for r in record.question_results)
                        record.pages = build_record_pages(logical_filenames, extracted_questions)
                        record.math_verification = _combine_mv_summary(mv_map)

                    _report("forensic_pass2", 96, "Hoàn tất đối soát câu nghi vấn.", total_pages)
            except Exception as rr_block_exc:
                sec = ctx.config.effective_secret if (ctx and ctx.config) else ""
                print(f"[Pipeline 2-Pass Warning] Bỏ qua 2-Pass Forensic OCR: {_redact_secret(str(rr_block_exc), sec)}")

        grading_ms = int(round((time.perf_counter() - t_grade_start) * 1000))
        total_ms = int(round((time.perf_counter() - t_total_start) * 1000))

        # --- Tổng hợp Telemetry (Thời gian, Token, Chi phí) ---
        ocr_in = int(ocr_usage.get("input_tokens", 0) or 0)
        ocr_out = int(ocr_usage.get("output_tokens", 0) or 0)
        ocr_th = int(ocr_usage.get("thinking_tokens", 0) or 0)
        ocr_tot = int(ocr_usage.get("total_tokens", ocr_in + ocr_out + ocr_th) or 0)
        ocr_model = str(ocr_usage.get("model", "mock"))

        grd_in = int(grader_usage.get("input_tokens", 0) or 0)
        grd_out = int(grader_usage.get("output_tokens", 0) or 0)
        grd_th = int(grader_usage.get("thinking_tokens", 0) or 0)
        grd_tot = int(grader_usage.get("total_tokens", grd_in + grd_out + grd_th) or 0)
        grd_model = str(grader_usage.get("model", "rule-based"))

        cost_usd = _estimate_cost_usd(ocr_model, ocr_in, ocr_out + ocr_th) + _estimate_cost_usd(
            grd_model, grd_in, grd_out + grd_th
        )
        provider_name = (
            ocr_usage.get("provider")
            if ocr_usage.get("provider") not in (None, "", "cache", "mock")
            else grader_usage.get("provider", "mock")
        )
        if provider_name in (None, "", "mock", "rule") and is_user_override and ctx is not None and ctx.config is not None:
            provider_name = ctx.config.provider

        record.telemetry = GradingTelemetry(
            total_ms=total_ms,
            preprocess_ms=preprocess_ms,
            ocr_ms=ocr_ms,
            sympy_ms=sympy_ms,
            grading_ms=grading_ms,
            provider=str(provider_name or "mock"),
            ocr_model=ocr_model,
            grader_model=grd_model,
            ocr_input_tokens=ocr_in,
            ocr_output_tokens=ocr_out,
            ocr_thinking_tokens=ocr_th,
            ocr_total_tokens=ocr_tot,
            grader_input_tokens=grd_in,
            grader_output_tokens=grd_out,
            grader_thinking_tokens=grd_th,
            grader_total_tokens=grd_tot,
            total_input_tokens=ocr_in + grd_in,
            total_output_tokens=ocr_out + grd_out,
            total_thinking_tokens=ocr_th + grd_th,
            total_tokens=ocr_tot + grd_tot,
            estimated_cost_usd=round(cost_usd, 6),
            estimated_cost_vnd=round(cost_usd * _VND_PER_USD, 1),
        )

        # --- BƯỚC 5: Hoàn tất chấm sơ khảo (HITL Tagging) ---
        record.ai_total_score = round(total_ai_score, 2)
        record.final_score = record.ai_total_score
        if not getattr(record, "total_points", None):
            record.total_points = round(sum(q.total_points for q in record.question_results), 2) or 10.0
        llm_overall = (
            self.reasoning_agent.consume_last_overall_comment()
            if hasattr(self.reasoning_agent, "consume_last_overall_comment")
            else ""
        )
        record.overall_comment = build_concise_overall_comment(
            record.question_results,
            record.ai_total_score,
            record.total_points,
            llm_overall=llm_overall,
        )
        record.needs_teacher_review = any_review_needed or record.quality.is_blurry
        record.status = (
            SubmissionStatus.FLAGGED_REVIEW
            if record.needs_teacher_review
            else SubmissionStatus.GRADED_DRAFT
        )
        _report("done", 100, "Chấm bài hoàn tất!", total_pages)

        return record


grading_pipeline = AutomatedGradingPipeline()
