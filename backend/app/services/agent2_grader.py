from __future__ import annotations

from contextvars import ContextVar
import json
import math
import re
from backend.app.models.schemas import (
    ExamRubric,
    ExtractedQuestion,
    LineType,
    QuestionRubric,
    RubricCriterion,
    QuestionGradingResult,
    CriterionEvaluation,
    MathVerificationSummary,
)
from backend.app.core.config import settings
from backend.app.services.math_verifier import verify_question_math
from backend.app.services.provider_auth import (
    _format_credits_402_hint,
    _is_credits_402_error,
    _redact_secret,
    get_ai_request_context,
)


def match_student_questions_to_rubric(
    student_qs: list[ExtractedQuestion],
    rubric_qs: list[QuestionRubric],
) -> dict[str, ExtractedQuestion]:
    """
    Khớp thông minh danh sách câu hỏi học sinh viết (`a`, `b`, `c`, `Câu 2a`, `Bài 3`...)
    vào danh sách câu hỏi trong Biểu điểm chuẩn (`Câu 1`, `Câu 2a`, `Câu 2b`, `Câu 3`...).
    Trả về dict[rubric_question_id -> ExtractedQuestion].
    """
    from backend.app.services.folder_reassembler import normalize_question_id

    matched: dict[str, ExtractedQuestion] = {}
    used_student_indices: set[int] = set()

    # Tầng 1: Khớp chính xác theo nhãn chuẩn hóa (vd "Bài 2a" == "Câu 2a")
    student_canon = [(idx, normalize_question_id(q.question_id)[1], q) for idx, q in enumerate(student_qs)]
    for rq in rubric_qs:
        _, r_lbl = normalize_question_id(rq.question_id)
        for idx, s_lbl, sq in student_canon:
            if idx in used_student_indices:
                continue
            if s_lbl == r_lbl or sq.question_id.strip().lower() == rq.question_id.strip().lower():
                matched[rq.question_id] = sq
                used_student_indices.add(idx)
                break

    # Tầng 2: Khớp viết tắt chữ cái đơn (vd học sinh ghi "a", "b", "c" cho "Câu 2a", "Câu 2b", "Câu 2c")
    unmatched_rubrics = [rq for rq in rubric_qs if rq.question_id not in matched]
    for idx, s_lbl, sq in student_canon:
        if idx in used_student_indices:
            continue
        m_letter = re.fullmatch(r"(?:câu|cau|bài|bai)?\s*([a-z])", sq.question_id.strip(), re.IGNORECASE)
        if not m_letter:
            continue
        sub = m_letter.group(1).lower()
        candidates = [
            rq
            for rq in unmatched_rubrics
            if rq.question_id not in matched
            and re.search(rf"\d+\s*{re.escape(sub)}$", rq.question_id.strip(), re.IGNORECASE)
        ]
        if len(candidates) == 1:
            matched[candidates[0].question_id] = sq
            used_student_indices.add(idx)
        elif len(candidates) > 1:
            s_nums = set(re.findall(r"\d+", " ".join(l.raw_text or l.latex for l in sq.lines)))
            best_rq = max(
                candidates,
                key=lambda rq: len(s_nums.intersection(set(re.findall(r"\d+", rq.question_text)))),
            )
            matched[best_rq.question_id] = sq
            used_student_indices.add(idx)

    # Tầng 3: Gom các ý con của học sinh (vd Câu 2a, 2b, 2c) vào câu cha trong Rubric (vd Câu 2)
    for rq in rubric_qs:
        if rq.question_id in matched:
            continue
        m_parent = re.search(r"(\d+)$", rq.question_id.strip())
        if not m_parent:
            continue
        p_num = m_parent.group(1)
        child_items = [
            (idx, sq)
            for idx, s_lbl, sq in student_canon
            if idx not in used_student_indices
            and re.search(rf"(?:câu|bài|q)?\s*{re.escape(p_num)}\s*[a-z]$", s_lbl, re.IGNORECASE)
        ]
        if child_items:
            merged_lines = []
            merged_srcs: list[str] = []
            for idx, sq in child_items:
                used_student_indices.add(idx)
                for l in sq.lines:
                    nl = l.model_copy(deep=True)
                    nl.line_no = len(merged_lines) + 1
                    nl.line_index = len(merged_lines)
                    merged_lines.append(nl)
                for sf in sq.source_files:
                    if sf not in merged_srcs:
                        merged_srcs.append(sf)
            matched[rq.question_id] = ExtractedQuestion(
                question_id=rq.question_id,
                question_text=rq.question_text,
                source_files=merged_srcs,
                lines=merged_lines,
            )

    # Tầng 4: Khớp ngược từ 1 câu cha của học sinh (vd OCR gom chung "Câu 4") sang các ý con chưa khớp trong Rubric ("Câu 4a", "Câu 4b", "Câu 4c")
    sub_header_re = re.compile(r"^\s*(?:ý\s*|câu\s*\d+\s*|bài\s*\d+\s*)?([a-z])\s*[).:\-]", re.IGNORECASE)
    for idx, s_lbl, sq in student_canon:
        if idx in used_student_indices:
            continue
        m_p = re.search(r"(?:câu|bài|q)?\s*(\d+)$", s_lbl, re.IGNORECASE)
        if not m_p:
            continue
        p_num = m_p.group(1)
        child_rubrics: list[tuple[str, QuestionRubric]] = []
        for rq in rubric_qs:
            if rq.question_id in matched:
                continue
            m_c = re.search(rf"(?:câu|bài|q)?\s*{re.escape(p_num)}\s*([a-z])$", rq.question_id.strip(), re.IGNORECASE)
            if m_c:
                child_rubrics.append((m_c.group(1).lower(), rq))
        if not child_rubrics:
            continue

        # Chia các dòng trong câu cha theo tiêu đề từng ý con (a), b), c)...) nếu có
        buckets: dict[str, list] = {}
        leading_lines: list = []
        active_sub: str | None = None
        for ln in sq.lines:
            txt_head = (ln.raw_text or ln.latex or "").strip()
            m_sh = sub_header_re.match(txt_head)
            if m_sh and any(sl == m_sh.group(1).lower() for sl, _ in child_rubrics):
                active_sub = m_sh.group(1).lower()
            if active_sub is None:
                leading_lines.append(ln)
            else:
                buckets.setdefault(active_sub, []).append(ln)

        if buckets:
            first_sub = next(iter(buckets))
            if leading_lines:
                buckets[first_sub] = leading_lines + buckets[first_sub]
            for sub_letter, rq in child_rubrics:
                sub_lines = buckets.get(sub_letter, [])
                if not sub_lines:
                    continue
                renum = []
                for li, l in enumerate(sub_lines):
                    nl = l.model_copy(deep=True)
                    nl.line_index = li
                    nl.line_no = li + 1
                    renum.append(nl)
                matched[rq.question_id] = ExtractedQuestion(
                    question_id=rq.question_id,
                    question_text=rq.question_text,
                    source_files=list(sq.source_files),
                    lines=renum,
                )
        else:
            # Không tách rõ đầu mục con trong dòng -> truyền toàn bộ bài làm câu cha vào từng ý con của Rubric
            for _, rq in child_rubrics:
                matched[rq.question_id] = ExtractedQuestion(
                    question_id=rq.question_id,
                    question_text=rq.question_text,
                    source_files=list(sq.source_files),
                    lines=[l.model_copy(deep=True) for l in sq.lines],
                )
        used_student_indices.add(idx)

    # Tầng 5: Bài thi chỉ có đúng 1 câu trong đề và 1 câu trong bài làm (vd mã câu ghi tự do)
    if not matched and len(rubric_qs) == 1 and len(student_qs) == 1:
        matched[rubric_qs[0].question_id] = student_qs[0]

    return matched


DEFAULT_KEYWORD_PATTERNS: dict[str, str] = {
    "dkxd": r"(đkxđ|điều kiện|đk|xác định|mẫu.*khác.*0)",
    "bien_doi": r"(biến đổi|rút gọn|quy đồng|⇔|=>|chuyển vế|nhân|chia)",
    "giai_pt": r"(giải|nghiệm|x\s*=\s*|⇒|tương đương)",
    "ket_luan": r"(kết luận|vậy|đáp số|kl|kết quả|s\s*=|tập nghiệm)",
    "doi_chieu": r"(đối chiếu|thỏa mãn|tm|thay.*vào|kiểm tra|loại)",
}

PARTIAL_CREDIT_DEFAULTS = {
    "method_correct_calc_wrong": 0.5,
    "incomplete_step": 0.3,
    "correct_but_no_explanation": 0.7,
}


def compute_confidence(
    ocr_confidence: float,
    match_quality: float,
    has_ambiguity: bool = False,
) -> tuple[float, str]:
    """
    Tính điểm tự tin (Confidence Scoring):
    confidence = ocr_confidence * 0.4 + match_quality * 0.5 + (0.1 nếu rõ ràng)
    """
    conf = (ocr_confidence * 0.4) + (match_quality * 0.5) + (0.1 if not has_ambiguity else 0.0)
    conf = max(0.0, min(1.0, round(conf, 2)))
    if conf >= 0.90:
        level = "green"
    elif conf >= 0.70:
        level = "yellow"
    else:
        level = "red"
    return conf, level


def _active_lines_of(question: ExtractedQuestion):
    """Chỉ lấy các dòng thực sự được học sinh giữ lại (bỏ qua dòng gạch xóa/scratch)."""
    return [l for l in question.lines if not l.is_strikethrough and l.line_type != LineType.SCRATCH]


from backend.app.services.agent1_ocr import _extract_balanced_json, _repair_json_backslashes, _safe_json_loads


def _extract_json_dict(text: str) -> dict | list:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()
    try:
        return _safe_json_loads(cleaned)
    except json.JSONDecodeError:
        candidate = _extract_balanced_json(cleaned)
        if candidate:
            return _safe_json_loads(candidate)
        repaired = _repair_json_backslashes(cleaned)
        try:
            return json.loads(repaired, strict=False)
        except json.JSONDecodeError:
            candidate = _extract_balanced_json(repaired)
            if candidate:
                return _safe_json_loads(candidate)
            raise ValueError("Không tìm thấy cấu trúc JSON hợp lệ từ phản hồi chấm bài.")


_SCORE_EPS = 0.01

_URL_PROTECT_RE = re.compile(r"https?://[^\s<>\"']+", flags=re.IGNORECASE)
_MATH_SPAN_SPLIT_RE = re.compile(r"(\$\$[\s\S]*?\$\$|\$(?:\\.|[^$\\])+\$)")
_TEX_TEXT_BLOCK_RE = re.compile(r"\\text\s*\{[^{}]*\}")
_PROSE_PROTECT_PATTERNS: tuple[re.Pattern, ...] = (
    # Ngày tháng đầy đủ (04/12/2026) và có ngữ cảnh tiếng Việt (ngày 25/11)
    re.compile(r"\b\d{1,2}/\d{1,2}/\d{2,4}\b"),
    re.compile(r"(?:ngày|ngay|hôm|hom|tháng|thang|hạn|han|lịch|lich|sáng|chiều|tối|đêm)\s+\d{1,2}/\d{1,2}\b", flags=re.IGNORECASE),
    # Điểm số kèm đơn vị (0.75/1.0đ, 8/10 điểm) hoặc thập phân (0.5/1.5, 0.75/1.0)
    re.compile(r"\b\d+(?:[.,]\d+)?\s*/\s*\d+(?:[.,]\d+)?\s*(?:đ|điểm|diem|pt|pts)(?![A-Za-zÀ-ỹ0-9_])", flags=re.IGNORECASE),
    re.compile(r"\b\d+[.,]\d+\s*/\s*\d+(?:[.,]\d+)?\b"),
    re.compile(r"\b\d+\s*/\s*\d+[.,]\d+\b"),
    re.compile(r"(?:điểm|diem|đạt|dat|tổng|tong|thang|chấm|cham|mức)\s*[:=]?\s*\d+(?:[.,]\d+)?\s*/\s*\d+(?:[.,]\d+)?\b", flags=re.IGNORECASE),
    # Bộ đếm trang/câu/bước/ảnh (trang 2/4, 9/9 câu, 3/3 bước) & tỉ lệ n/n (1/1, 2/2)
    re.compile(
        r"(?:trang|câu|cau|bài|bai|ảnh|anh|bước|buoc|tiêu\s*chí|tieu\s*chi|ý|y|mục|muc|học\s*sinh|hoc\s*sinh|hs|lần|lan|phần|phan|dòng|dong|phương\s*trình|pt)\s+\d+\s*/\s*\d+\b",
        flags=re.IGNORECASE,
    ),
    re.compile(
        r"\b\d+\s*/\s*\d+\s+(?:trang|câu|cau|bài|bai|ảnh|anh|bước|buoc|tiêu\s*chí|tieu\s*chi|ý|y|học\s*sinh|hoc\s*sinh|hs|lần|lan|phần|phan|dòng|dong|phương\s*trình|biểu\s*thức|nghiệm)\b",
        flags=re.IGNORECASE,
    ),
    re.compile(r"(?<![-\w/.])\b(\d+)/\1\b(?![\w/.])"),
    # Chuỗi nhiều dấu gạch chéo (c/g/c, a/b/c) & từ tiếng Việt/Anh ghép bằng dấu gạch (THCS/THPT, Đúng/Sai, nhân/chia)
    re.compile(r"(?<![A-Za-zÀ-ỹ0-9_])[A-Za-zÀ-ỹ0-9]+(?:/[A-Za-zÀ-ỹ0-9]+){2,}(?![A-Za-zÀ-ỹ0-9_])"),
    re.compile(r"[A-Za-zÀ-ỹ]{2,}/[A-Za-zÀ-ỹ]{2,}"),
    # Đơn vị vật lý/tốc độ phổ biến (m/s, km/h)
    re.compile(r"\b(?:m/s|km/h|km/giờ|l/s|g/cm|kg/m)\b", flags=re.IGNORECASE),
)

_SCIENTIFIC_TONE_AND_LATEX_RULES = """QUY TẮC VĂN PHONG KHOA HỌC & CHUẨN LATEX (BẮT BUỘC TUYỆT ĐỐI):
- VĂN PHONG KHOA HỌC, KHÁCH QUAN, THẲNG THẮN, NGẮN GỌN:
  + TUYỆT ĐỐI KHÔNG nịnh nọt, KHÔNG dùng lời khen sáo rỗng hay sến (CẤM các cụm từ: "rất tốt", "xuất sắc", "tuyệt vời", "giải quyết rất tốt", "vận dụng tốt", "xử lý tốt", "đáng khen", "khích lệ").
  + Nếu đúng trọn vẹn: nêu ngắn gọn, trung tính đúng thao tác và kết quả đạt được (vd: "Đúng thứ tự phép tính, quy đồng và rút gọn chuẩn xác ra $\\frac{1}{12}$.").
  + Nếu có lỗi sai hoặc thiếu sót: trình bày trực diện theo cấu trúc khoa học: `Đạt: ... | Lỗi sai: chỉ rõ dòng và bản chất sai toán học | Khắc phục: hướng sửa trực tiếp`.
- CHUẨN LATEX TUYỆT ĐỐI (KHÔNG VIẾT THÔ ASCII):
  + MỌI phân số, căn thức, lũy thừa, trị tuyệt đối, tập hợp, góc, tam giác, quan hệ song song/vuông góc trong `teacher_summary_comment`, `criteria_evaluations[].name`, `criteria_evaluations[].feedback`, `hint_steps`, và `suggested_solution` BẮT BUỘC viết bằng LaTeX chuẩn đặt trong `$...$` (vd: `$\\frac{a}{b}$`, `$\\sqrt{2}$`, `$\\sqrt{\\frac{4}{25}}$`, `$\\left(\\frac{-1}{3}\\right)^2$`, `$\\triangle AMB = \\triangle DMC$`, `$\\widehat{BMA}$`, `$AB \\parallel DC$`, `$\\Rightarrow$`, `$\\le$`, `$\\ge$`, `$\\neq$`, `$\\in$`, `$\\cdot$`).
  + TUYỆT ĐỐI KHÔNG viết thô kiểu `a/b`, `-13/60`, `sqrt(2)`, `sqrt(4/25)`, `=>`, `//`, `!=`!"""

_HINTS_AND_SOLUTIONS_RULES = """QUY TẮC ĐỘ KHÓ, GỢI Ý & HƯỚNG DẪN GIẢI (CHỐNG PHÌNH TOKEN):
- Gắn `"difficulty_level"`: `"basic"` (tính toán/1-2 bước cơ bản), `"medium"` (vận dụng chuẩn nhiều bước/hình học thông thường), hoặc `"advanced"` (bài nâng cao/chứng minh khó/bất đẳng thức/tìm tham số/vẽ thêm đường phụ).
- Gắn `"is_unsolved": true` nếu học sinh bỏ trống hoặc không có bước giải toán hợp lệ nào, ngược lại `false`.
- **CHỈ SINH `hint_steps` (2-4 gạch đầu dòng ngắn gọn) VÀ `suggested_solution` (lời giải chuẩn súc tích <= 6 dòng, dùng LaTeX `$...$`, văn phong khoa học không nịnh nọt) KHI:** `suggested_score < total_points` HOẶC `is_unsolved == true` HOẶC `difficulty_level == "advanced"`.
- **BẮT BUỘC ĐỂ RỖNG (`"hint_steps": []`, `"suggested_solution": ""`)** đối với các câu `basic` hoặc `medium` đã đạt trọn điểm (`suggested_score >= total_points`) để giữ JSON gọn nhẹ."""

_VALID_GRADING_STRICTNESS = frozenset({"lenient", "standard", "strict"})


def normalize_grading_strictness(raw: str | None) -> str:
    """Chuẩn hóa mức độ chặt khi chấm bài: `lenient` (mặc định) | `standard` | `strict`."""
    val = str(raw or "").strip().lower()
    if val in _VALID_GRADING_STRICTNESS:
        return val
    return "lenient"


def _build_strictness_policy(strictness: str) -> str:
    mode = normalize_grading_strictness(strictness)
    if mode == "strict":
        return (
            "CHÍNH SÁCH ĐỘ CHẶT CHẤM BÀI — CHẶT / THI HỌC SINH GIỎI (`strict`):\n"
            "- Chấm nghiêm ngặt từng tiêu chí và lập luận toán học theo chuẩn đề thi chuyên/HSG (bội số `0.25đ`).\n"
            "- Trừ trọn điểm tiêu chí tương ứng nếu nhảy bước chứng minh quan trọng, thiếu ĐKXĐ/đối chiếu nghiệm, "
            "hoặc mắc lỗi bản chất/ký hiệu như giá trị tuyệt đối bằng số âm (`|A| = -k`, quên `|A| \\ge 0`).\n"
            "- Error Propagation: bảo lưu đúng 50% điểm phương pháp cho các bước sau nếu chỉ sai tính toán thuần túy.\n"
            '- Bỏ qua hoàn toàn mọi hình vẽ, nháp hoặc đoạn lời giải bị học sinh gạch xóa hoặc ghi chữ `"Bỏ"` / `"Gạch bỏ"`.'
        )
    if mode == "standard":
        return (
            "CHÍNH SÁCH ĐỘ CHẶT CHẤM BÀI — CHUẨN MỰC (`standard`):\n"
            "- Chấm cân bằng theo từng bước trong biểu điểm (bội số `0.25đ`).\n"
            "- Thiếu ĐKXĐ/đối chiếu nghiệm hoặc lỗi ký hiệu/khái niệm như viết `|A| = -k` (vd `|x + 1/3| = 1/4 hoặc -1/4`): "
            "trừ hợp lý `0.25đ` đến `0.5đ` theo mức độ ảnh hưởng đến kết quả.\n"
            "- Cách giải khác hợp lệ ra đúng kết quả được trọn điểm; Error Propagation bảo lưu 50% điểm phương pháp.\n"
            '- Bỏ qua hoàn toàn mọi hình vẽ, nháp hoặc đoạn lời giải bị học sinh gạch xóa hoặc ghi chữ `"Bỏ"` / `"Gạch bỏ"`.'
        )
    return (
        "CHÍNH SÁCH ĐỘ CHẶT CHẤM BÀI — THOÁNG / THỰC TẾ GIÁO VIÊN (`lenient`, mặc định):\n"
        "- Chấm sát thực tế giáo viên Việt Nam: ưu tiên ĐÚNG PHƯƠNG PHÁP và BẢN CHẤT TOÁN HỌC (bội số `0.25đ`).\n"
        "- KHÔNG trừ nặng tay vì lỗi ký hiệu trình bày nhỏ, gộp bước tính nhẩm hiển nhiên, hoặc cách giải khác hợp lệ ra đúng đáp số.\n"
        "- Ví dụ: nếu học sinh viết tắt kiểu `|A| = -k` (vd `|x + 1/3| = 1/4 hoặc -1/4`) nhưng sau đó tách và giải đúng cả 2 trường hợp TH1 & TH2 "
        "-> chỉ nhắc nhẹ hoặc trừ tối đa `0.25đ`, TUYỆT ĐỐI KHÔNG trừ 50% điểm câu.\n"
        "- Error Propagation: nếu bước trước sai số học nhẹ nhưng các bước sau giữ đúng phương pháp -> bảo lưu 50% đến 75% điểm phương pháp.\n"
        '- Bỏ qua hoàn toàn mọi hình vẽ, nháp hoặc đoạn lời giải bị học sinh gạch xóa hoặc ghi chữ `"Bỏ"` / `"Gạch bỏ"`.'
    )


def _extract_hints_and_solution(
    data: dict,
    earned: float,
    max_pts: float,
    fallback_rubric: QuestionRubric | None = None,
) -> tuple[str, bool, list[str], str]:
    """Trích xuất & chuẩn hóa LaTeX cho `difficulty_level`, `is_unsolved`, `hint_steps`, `suggested_solution` kèm chống phình token."""
    raw_diff = str(data.get("difficulty_level") or "").strip().lower()
    if raw_diff not in ("basic", "medium", "advanced"):
        rb_diff = str(getattr(fallback_rubric, "difficulty_level", "basic") or "basic").strip().lower()
        diff = rb_diff if rb_diff in ("basic", "medium", "advanced") else "basic"
    else:
        diff = raw_diff

    is_unsolved = bool(data.get("is_unsolved", False))
    solved_full = bool(max_pts > 0 and earned >= max_pts - _SCORE_EPS and not is_unsolved)

    # Chống phình: câu basic/medium đạt trọn điểm -> luôn để rỗng hint_steps & suggested_solution
    if solved_full and diff != "advanced":
        return diff, False, [], ""

    raw_hints = data.get("hint_steps")
    hints: list[str] = []
    if isinstance(raw_hints, list):
        for h in raw_hints[:6]:
            hs = str(h or "").strip()
            if hs:
                hints.append(format_scientific_math_latex(hs))
    elif isinstance(raw_hints, str) and raw_hints.strip():
        hints.append(format_scientific_math_latex(raw_hints.strip()))

    sol = format_scientific_math_latex(str(data.get("suggested_solution") or "").strip())

    # Fallback 0-token từ QuestionRubric khi bài sai/chưa làm/nâng cao mà LLM bỏ trống gợi ý
    if fallback_rubric is not None and (not solved_full or diff == "advanced"):
        if not hints and getattr(fallback_rubric, "hint_steps", None):
            hints = [format_scientific_math_latex(str(h).strip()) for h in fallback_rubric.hint_steps[:6] if str(h or "").strip()]
        if not sol and getattr(fallback_rubric, "reference_solution", ""):
            sol = format_scientific_math_latex(str(fallback_rubric.reference_solution).strip())

    return diff, is_unsolved, hints, sol


def _replace_balanced_ascii_sqrt(s: str, inner_transform=None, wrap_dollar: bool = False) -> str:
    """Chuyển `sqrt(...)` (cân bằng ngoặc đơn, hỗ trợ lồng nhau) sang `\\sqrt{...}` hoặc `$\\sqrt{...}$`."""
    out: list[str] = []
    n = len(s)
    i = 0
    while i < n:
        m = re.search(r"(?<![\\A-Za-zÀ-ỹ0-9_])sqrt\s*\(", s[i:])
        if not m:
            out.append(s[i:])
            break
        start_abs = i + m.start()
        open_paren = i + m.end() - 1
        depth = 0
        close_paren = -1
        for j in range(open_paren, n):
            ch = s[j]
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    close_paren = j
                    break
        if close_paren == -1:
            out.append(s[i : open_paren + 1])
            i = open_paren + 1
            continue
        out.append(s[i:start_abs])
        raw_inner = s[open_paren + 1 : close_paren].strip()
        rec_inner = _replace_balanced_ascii_sqrt(raw_inner, inner_transform=inner_transform, wrap_dollar=False)
        if inner_transform is not None:
            rec_inner = inner_transform(rec_inner)
        latex_sqrt = f"\\sqrt{{{rec_inner}}}"
        out.append(f"${latex_sqrt}$" if wrap_dollar else latex_sqrt)
        i = close_paren + 1
    return "".join(out)


def _normalize_math_span_inner(expr: str) -> str:
    """Chuẩn hóa nội dung BÊN TRONG cặp `$...$` / `$$...$$`: chuyển `sqrt(...)`, `a/b`, `=>`, `<=`, `>=`, `!=`, `//`, `*`."""
    if not expr:
        return expr
    # Bảo vệ các khối \text{...} để không sửa chữ tiếng Việt bên trong
    text_stash: list[str] = []

    def _stash_tex_text(m: re.Match) -> str:
        idx = len(text_stash)
        text_stash.append(m.group(0))
        return f"\x01TXT{idx}\x01"

    s = _TEX_TEXT_BLOCK_RE.sub(_stash_tex_text, expr)

    # Chuẩn hóa ký hiệu Unicode sang lệnh LaTeX
    s = (
        s.replace("⇔", "\\Leftrightarrow")
        .replace("⇒", "\\Rightarrow")
        .replace("≠", "\\neq")
        .replace("≤", "\\le")
        .replace("≥", "\\ge")
        .replace("−", "-")
        .replace("×", "\\times")
        .replace("∈", "\\in")
        .replace("∉", "\\notin")
        .replace("∠", "\\angle")
        .replace("⊥", "\\perp")
        .replace("∥", "\\parallel")
    )
    s = re.sub(r"Δ\s*([A-Z]{2,4})\b", r"\\triangle \1", s)

    # Chuyển sqrt(...) cân bằng ngoặc (đệ quy chuẩn hóa phân số bên trong!)
    s = _replace_balanced_ascii_sqrt(s, inner_transform=_normalize_math_span_inner, wrap_dollar=False)

    # Toán tử so sánh / suy ra / song song / nhân
    s = re.sub(r"(?<![<>=!])<=>(?![<>=])", r"\\Leftrightarrow", s)
    s = re.sub(r"(?<![<>=!])=>(?![<>=])", r"\\Rightarrow", s)
    s = re.sub(r"(?<![<>=!])<=(?![<>=])", r"\\le", s)
    s = re.sub(r"(?<![<>=!])>=(?![<>=])", r"\\ge", s)
    s = re.sub(r"(?<![<>=!])!=(?![<>=])", r"\\neq", s)
    s = re.sub(r"(?<![/])//(?![/])", r" \\parallel ", s)
    s = re.sub(r"(?<![\\^\{])\*(?!\})", r" \\cdot ", s)

    # Phân số có ngoặc đơn không lồng nhau: (x+1)/(x-2), (-1)/3, 2/(x-1)
    s = re.sub(
        r"\(([^()]{1,40})\)\s*/\s*\(([^()]{1,40})\)",
        lambda m: f"\\frac{{{m.group(1).strip()}}}{{{m.group(2).strip()}}}",
        s,
    )
    s = re.sub(
        r"\(([^()]{1,40})\)\s*/\s*([0-9]+(?:\.[0-9]+)?|[a-zA-Z](?:_[0-9a-zA-Z]+)?)(?![\w./])",
        lambda m: f"\\frac{{{m.group(1).strip()}}}{{{m.group(2).strip()}}}",
        s,
    )
    s = re.sub(
        r"(?<![\\/\w.])([0-9]+(?:\.[0-9]+)?|[a-zA-Z](?:_[0-9a-zA-Z]+)?)\s*/\s*\(([^()]{1,40})\)",
        lambda m: f"\\frac{{{m.group(1).strip()}}}{{{m.group(2).strip()}}}",
        s,
    )

    # Phân số đơn giản: 1/12, -3/4 (dấu trừ nằm ngoài -> -\frac{3}{4}), a/b, 2x/3, x^2/4, \sqrt{2}/2
    _atom = r"(?:\\sqrt\{[^{}]+\}|[0-9]+(?:[a-zA-Z](?![a-zA-Z]))?|[a-zA-Z](?![a-zA-Z])(?:_[0-9a-zA-Z])?)(?:\^(?:\{[^{}]+\}|[0-9a-zA-Z]))?"
    _simple_frac_re = re.compile(rf"(?<![\\/\w])(?<!\d\.)({_atom})\s*/\s*({_atom})(?![/\w])(?!\.\d)")
    for _ in range(3):
        nxt = _simple_frac_re.sub(lambda m: f"\\frac{{{m.group(1)}}}{{{m.group(2)}}}", s)
        if nxt == s:
            break
        s = nxt

    s = re.sub(r"[ \t]{2,}", " ", s)

    for idx, orig in enumerate(text_stash):
        s = s.replace(f"\x01TXT{idx}\x01", orig)
    return s


def _normalize_prose_span(seg: str) -> str:
    """Chuẩn hóa toán học nằm NGOÀI `$...$` trong lời nhận xét tiếng Việt mà tuyệt đối không phá điểm số, ngày tháng, bộ đếm, URL."""
    if not seg:
        return seg
    protected: list[str] = []

    def _stash(m: re.Match) -> str:
        idx = len(protected)
        protected.append(m.group(0))
        return f"\x02PRT{idx}\x02"

    s = seg
    for pat in _PROSE_PROTECT_PATTERNS:
        s = pat.sub(_stash, s)

    # 1. sqrt(...) -> $\sqrt{...}$ (chuẩn hóa phân số/toán tử bên trong căn)
    s = _replace_balanced_ascii_sqrt(s, inner_transform=_normalize_math_span_inner, wrap_dollar=True)

    # Tạm bảo vệ các đoạn $...$ vừa sinh từ sqrt(...) để không bị bọc $ lồng nhau
    def _stash_new_math(m: re.Match) -> str:
        idx = len(protected)
        protected.append(m.group(0))
        return f"\x02PRT{idx}\x02"

    s = _MATH_SPAN_SPLIT_RE.sub(_stash_new_math, s)

    # 2. Quan hệ hình học: AB // DC -> $AB \parallel DC$, ΔAMB -> $\triangle AMB$
    s = re.sub(r"\b([A-Z]{2,3})\s*//\s*([A-Z]{2,3})\b", lambda m: _stash(re.match(r".*", f"${m.group(1)} \\parallel {m.group(2)}$")), s)
    s = re.sub(r"Δ\s*([A-Z]{2,4})\b", lambda m: _stash(re.match(r".*", f"$\\triangle {m.group(1)}$")), s)

    # 3. Phân số số học trong văn xuôi (vd -13/60 -> $-\frac{13}{60}$, 11/16 -> $\frac{11}{16}$)
    def _fmt_num_frac(m: re.Match) -> str:
        sign = "-" if m.group(1) == "-" else ""
        num, den = m.group(2), m.group(3)
        return _stash(re.match(r".*", f"${sign}\\frac{{{num}}}{{{den}}}$"))

    s = re.sub(r"(?<![\\A-Za-zÀ-ỹ0-9_/-])(?<!\d\.)(-?)(\d+)/(\d+)(?![A-Za-zÀ-ỹ0-9_/])(?!\.\d)", _fmt_num_frac, s)

    # 4. Phân số biến đơn ngắn trong văn xuôi (vd a/b -> $\frac{a}{b}$, -x/2 -> $-\frac{x}{2}$, 1/x -> $\frac{1}{x}$)
    def _fmt_var_frac(m: re.Match) -> str:
        sign = "-" if m.group(1) == "-" else ""
        num, den = m.group(2), m.group(3)
        return _stash(re.match(r".*", f"${sign}\\frac{{{num}}}{{{den}}}$"))

    s = re.sub(
        r"(?<![\\A-Za-zÀ-ỹ0-9_/-])(?<!\d\.)(-?)([a-zA-Z0-9])/([a-zA-Z0-9])(?![A-Za-zÀ-ỹ0-9_/])(?!\.\d)",
        lambda m: (
            _fmt_var_frac(m)
            if (m.group(2).isalpha() or m.group(3).isalpha()) and m.group(2) != "đ" and m.group(3) != "đ"
            else m.group(0)
        ),
        s,
    )

    # 5. Toán tử ASCII rời ngoài $...$
    s = re.sub(r"(?<![<>=!])<=>(?![<>=])", r"$\\Leftrightarrow$", s)
    s = re.sub(r"(?<![<>=!])=>(?![<>=])", r"$\\Rightarrow$", s)
    s = re.sub(r"(?<![<>=!])<=(?![<>=])", r"$\\le$", s)
    s = re.sub(r"(?<![<>=!])>=(?![<>=])", r"$\\ge$", s)
    s = re.sub(r"(?<![<>=!])!=(?![<>=])", r"$\\neq$", s)

    # Khôi phục toàn bộ placeholder theo thứ tự ngược để hỗ trợ lồng nhau an toàn
    for idx in range(len(protected) - 1, -1, -1):
        s = s.replace(f"\x02PRT{idx}\x02", protected[idx])
    return s


def format_scientific_math_latex(text: str) -> str:
    """
    Hậu xử lý tất định (defense-in-depth v1.3.2) chuẩn hóa toàn bộ công thức Toán sang LaTeX chuẩn (`$...$`):
    - Chuyển `\\(...\\)` -> `$...$`, `\\[...\\]` -> `$$...$$`.
    - Chuẩn hóa `sqrt(...)`, phân số `a/b`, `-13/60`, `=>`, `<=`, `>=`, `!=`, `AB // DC`, `ΔAMB`.
    - Tuyệt đối bảo vệ URL, điểm số (`0.75/1.0đ`, `8/10 điểm`, `1/1`, `0.5/1.5`), ngày tháng (`04/12/2026`, `ngày 25/11`),
      bộ đếm (`trang 2/4`, `9/9 câu`), chuỗi chữ (`THCS/THPT`, `c/g/c`, `Đúng/Sai`, `nhân/chia`) và lệnh `\\frac` sẵn có.
    """
    if not text or not isinstance(text, str):
        return text or ""

    urls: list[str] = []

    def _stash_url(m: re.Match) -> str:
        idx = len(urls)
        urls.append(m.group(0))
        return f"\x00URL{idx}\x00"

    s = _URL_PROTECT_RE.sub(_stash_url, text)
    # Chuẩn hóa delimiter \( ... \) và \[ ... \]
    s = re.sub(r"\\\[([\s\S]*?)\\\]", lambda m: f"$${m.group(1).strip()}$$", s)
    s = re.sub(r"\\\(([\s\S]*?)\\\)", lambda m: f"${m.group(1).strip()}$", s)

    parts = _MATH_SPAN_SPLIT_RE.split(s)
    out: list[str] = []
    for idx, part in enumerate(parts):
        if not part:
            continue
        if idx % 2 == 1:
            if part.startswith("$$") and part.endswith("$$") and len(part) >= 4:
                inner = _normalize_math_span_inner(part[2:-2])
                out.append(f"$${inner}$$")
            elif part.startswith("$") and part.endswith("$") and len(part) >= 2:
                inner = _normalize_math_span_inner(part[1:-1])
                out.append(f"${inner}$")
            else:
                out.append(part)
        else:
            out.append(_normalize_prose_span(part))

    result = "".join(out)
    for idx, url in enumerate(urls):
        result = result.replace(f"\x00URL{idx}\x00", url)
    return result


def _safe_float(val, default: float = 0.0) -> float:
    if val is None or val == "":
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _unique_evals(res: QuestionGradingResult) -> list[CriterionEvaluation]:
    """Lấy `criteria_evaluations` làm nguồn DUY NHẤT và cho `criteria_evaluation` trỏ cùng list.

    Khi tạo mới, 2 trường cùng trỏ 1 list; nhưng bản ghi đọc lại từ SQLite/JSON có 2 list RIÊNG cùng nội dung —
    gộp cả hai sẽ đếm trùng tiêu chí (đo 2026-11-27: hs27 Câu 1d ra 0.74 thay vì 0.75)."""
    evals = res.criteria_evaluations or res.criteria_evaluation or []
    res.criteria_evaluations = evals
    res.criteria_evaluation = evals
    return list(evals)


def _allocate_quarter_points(weights: list[float], target_total: float) -> list[float]:
    """
    Phân bổ tổng điểm `target_total` theo trọng số `weights` thành các bội số đẹp của `0.25đ`
    bằng thuật toán Hamilton (largest remainder) trên đơn vị phần tư điểm (`total_quarters = round(target * 4)`),
    bảo đảm tổng bằng CHÍNH XÁC `target_total` và KHÔNG sinh số lẻ xấu kiểu `0.33`, `0.67`.
    Khi `target_total * 4` không phải số nguyên hoặc `total_quarters < len(weights)`, tự động rơi về chia 2 chữ số thập phân.
    """
    n = len(weights)
    if n == 0:
        return []
    if target_total <= 0:
        return [0.0] * n

    safe_w = [max(1e-6, float(w)) for w in weights]
    w_sum = sum(safe_w)
    q_float = float(target_total) * 4.0
    total_q = int(round(q_float))
    if abs(q_float - total_q) < 1e-6 and total_q >= n:
        raw = [total_q * (w / w_sum) for w in safe_w]
        floors = [max(1, int(math.floor(x))) for x in raw]
        diff = total_q - sum(floors)
        if diff > 0:
            order = sorted(
                range(n),
                key=lambda i: (raw[i] - floors[i], safe_w[i]),
                reverse=True,
            )
            for i in order[:diff]:
                floors[i] += 1
        elif diff < 0:
            rem = -diff
            while rem > 0:
                reducible = [i for i in range(n) if floors[i] > 1]
                if not reducible:
                    break
                reducible.sort(key=lambda i: (raw[i] - floors[i], -safe_w[i]))
                for i in reducible:
                    if rem <= 0:
                        break
                    floors[i] -= 1
                    rem -= 1
        return [round(q * 0.25, 2) for q in floors]

    out: list[float] = []
    acc = 0.0
    for idx, w in enumerate(safe_w):
        if idx == n - 1:
            val = round(max(0.05, target_total - acc), 2)
        else:
            val = round(max(0.05, target_total * (w / w_sum)), 2)
            acc = round(acc + val, 2)
        out.append(val)
    return out


def fit_result_to_max(res: QuestionGradingResult, new_max: float | None = None) -> QuestionGradingResult:
    """Đưa kết quả 1 câu về ĐÚNG thang điểm (v0.7.1 — planning/04_2026-11-27_grader-score-clamp).

    1. Nếu tiêu chí được chấm theo thang lớn hơn điểm tối đa của câu (vd LLM chấm lại theo thang 10 cho câu 1đ)
       ⇒ quy đổi TỈ LỆ từng tiêu chí (điểm đạt & điểm tối đa) về thang của câu.
    2. Điểm câu = Σ điểm tiêu chí (phần thầy cô kiểm được), KHÔNG dùng `suggested_score` tự khai của LLM.
    3. Kẹp điểm câu trong [0, điểm tối đa].
    Không có tiêu chí ⇒ quy đổi theo tỉ lệ thang cũ/thang mới rồi kẹp.
    """
    old_total = float(res.total_points or res.max_score or 0.0)
    target = float(new_max if new_max is not None else old_total)
    evals = _unique_evals(res)

    raw_suggested = max(0.0, float(res.suggested_score or res.earned_points or 0.0))

    if evals and target > 0:
        # Suy luận max_points cho tiêu chí nếu LLM bỏ trống trường max_score/max_points
        inferred_share = round(target / len(evals), 2)
        for e in evals:
            cur_max = float(e.max_points or e.max_score or 0.0)
            cur_earned = float(e.earned_points or e.score or 0.0)
            if cur_max <= 0.0:
                m_inf = round(max(cur_earned, inferred_share), 2)
                e.max_score = e.max_points = m_inf

        crit_max = sum(float(e.max_points or e.max_score or 0.0) for e in evals)
        scale_from = crit_max if crit_max > 0 else old_total
        if scale_from > target + _SCORE_EPS:
            k = target / scale_from
            for e in evals:
                m = round(float(e.max_points or e.max_score or 0.0) * k, 2)
                s = round(min(m, float(e.earned_points or e.score or 0.0) * k), 2)
                e.max_score = e.max_points = m
                e.score = e.earned_points = s

        earned = sum(float(e.earned_points or e.score or 0.0) for e in evals)
        # Bảo toàn suggested_score khi LLM lược bỏ hoàn toàn score/earned_points của các tiêu chí không failed
        if earned <= 0.0 and raw_suggested > 0.0:
            eligible = [e for e in evals if str(e.status).lower() != "failed"]
            if eligible:
                scaled_suggested = raw_suggested
                if old_total > target + _SCORE_EPS:
                    scaled_suggested *= target / old_total
                eff_max_sum = sum(float(e.max_points or e.max_score or 0.0) for e in eligible)
                max_cap = min(target, eff_max_sum) if eff_max_sum > 0 else target
                distribute_total = min(max_cap, round(scaled_suggested, 2))
                remaining = distribute_total
                for idx, e in enumerate(eligible):
                    m_c = float(e.max_points or e.max_score or 0.0)
                    if idx == len(eligible) - 1:
                        s_c = round(max(0.0, min(m_c, remaining)), 2)
                    else:
                        ratio = (m_c / eff_max_sum) if eff_max_sum > 0 else (1.0 / len(eligible))
                        s_c = round(max(0.0, min(m_c, distribute_total * ratio)), 2)
                        remaining = round(remaining - s_c, 2)
                    e.score = e.earned_points = s_c
                earned = sum(float(e.earned_points or e.score or 0.0) for e in evals)
    else:
        earned = raw_suggested
        if target > 0 and old_total > target + _SCORE_EPS:
            earned *= target / old_total

    if target > 0:
        res.max_score = res.total_points = round(target, 2)
        earned = min(earned, target)
    earned = round(max(0.0, earned), 2)
    res.suggested_score = res.earned_points = earned
    return res


_LAST_OVERALL_COMMENT_VAR: ContextVar[str] = ContextVar("edumark_last_overall_comment", default="")


def build_concise_overall_comment(
    question_results: list[QuestionGradingResult],
    total_score: float,
    max_score: float,
    llm_overall: str = "",
) -> str:
    """
    Tạo nhận xét tổng quát ngắn gọn (2–3 câu, khoa học, không nịnh nọt, không lặp chi tiết từng câu).
    """
    raw = re.sub(r"\s+", " ", str(llm_overall or "")).strip()
    if raw:
        formatted = format_scientific_math_latex(raw)
        if len(formatted) > 460:
            # Cắt gọn tối đa 3 câu trọn vẹn (tránh cắt giữa cụm $...$)
            parts = re.split(r"(?<=[.!?])\s+(?=[^$])", formatted)
            clipped = " ".join(parts[:3]).strip()
            if len(clipped) > 460:
                clipped = clipped[:457].rstrip(" ,;:") + "..."
            formatted = clipped
        return formatted

    total_q = len(question_results or [])
    score_txt = f"{total_score:g}/{max_score:g}đ" if max_score > 0 else f"{total_score:g}đ"
    if total_q == 0:
        return f"Đã hoàn tất chấm điểm ({score_txt})."

    full_qs: list[str] = []
    weak_qs: list[str] = []
    for qr in question_results:
        q_max = float(qr.total_points or qr.max_score or 0.0)
        q_earned = float(qr.suggested_score if qr.suggested_score is not None else (qr.earned_points or 0.0))
        qid = (qr.question_id or "Câu").strip()
        if q_max > 0 and q_earned + 0.01 >= q_max:
            full_qs.append(qid)
        else:
            weak_qs.append(qid)

    if not weak_qs:
        return f"Đạt {score_txt} ({len(full_qs)}/{total_q} câu trọn điểm). Bài làm hoàn chỉnh, lập luận và tính toán chính xác, chưa phát hiện sai sót."

    weak_preview = ", ".join(weak_qs[:4]) + ("..." if len(weak_qs) > 4 else "")
    if full_qs:
        return (
            f"Đạt {score_txt} ({len(full_qs)}/{total_q} câu trọn điểm). "
            f"Nắm chắc các dạng cơ bản nhưng còn sai sót trọng tâm ở {weak_preview} — xem phân tích cụ thể tại từng câu phía trên."
        )
    return (
        f"Đạt {score_txt} (0/{total_q} câu trọn điểm). "
        f"Cần rà soát lại phương pháp và tính toán ở {weak_preview} theo từng mục chi tiết phía trên."
    )


class ReasoningGradingAgent:
    """Agent 2: Chấm điểm theo Barem từng bước + Kiểm chứng SymPy + Error Propagation."""

    def __init__(self, api_key: str | None = None) -> None:
        self.api_key = api_key or settings.GEMINI_API_KEY
        self.openai_api_key = settings.OPENAI_API_KEY
        self.openai_base_url: str = ""
        self.openai_extra_headers: dict[str, str] = {}
        self.active_provider_name: str = ""
        self.active_account_id: str = ""
        self.gemini_oauth_credentials: dict | None = None
        self.model_name = settings.DEFAULT_REASONING_MODEL
        self.openai_model = settings.DEFAULT_OPENAI_MODEL
        self.last_overall_comment: str = ""
        self.last_usage: dict = {
            "provider": "rule",
            "model": "rule-based",
            "input_tokens": 0,
            "output_tokens": 0,
            "thinking_tokens": 0,
            "total_tokens": 0,
        }

    def reset_last_usage(self) -> None:
        _LAST_OVERALL_COMMENT_VAR.set("")
        self.last_overall_comment = ""
        ctx = get_ai_request_context()
        if ctx is not None:
            ctx.reset_grader_usage()
            if ctx.config is not None:
                return
        self.last_usage = {
            "provider": "rule",
            "model": "rule-based",
            "input_tokens": 0,
            "output_tokens": 0,
            "thinking_tokens": 0,
            "total_tokens": 0,
        }

    def _resolve_runtime(self) -> dict:
        ctx = get_ai_request_context()
        if ctx is not None and ctx.config is not None:
            cfg = ctx.config
            is_gemini = cfg.protocol == "gemini"
            return {
                "protocol": "gemini" if is_gemini else "openai",
                "provider_name": cfg.provider,
                "api_key": cfg.api_key if (is_gemini and cfg.auth_type != "oauth") else "",
                "oauth_credentials": (
                    {"access_token": cfg.access_token}
                    if (is_gemini and cfg.auth_type == "oauth" and cfg.access_token)
                    else None
                ),
                "account_id": "",
                "openai_api_key": "" if is_gemini else cfg.api_key,
                "openai_base_url": "" if is_gemini else cfg.base_url,
                "openai_extra_headers": {} if is_gemini else dict(cfg.extra_headers or {}),
                "reasoning_model": cfg.reasoning_model or self.model_name,
                "openai_model": cfg.reasoning_model or self.openai_model,
                "is_user_override": True,
                "secret": cfg.effective_secret,
            }
        return {
            "protocol": self._global_active_provider(),
            "provider_name": self.active_provider_name or "",
            "api_key": self.api_key,
            "oauth_credentials": self.gemini_oauth_credentials,
            "account_id": self.active_account_id,
            "openai_api_key": self.openai_api_key,
            "openai_base_url": self.openai_base_url,
            "openai_extra_headers": dict(self.openai_extra_headers or {}),
            "reasoning_model": self.model_name,
            "openai_model": self.openai_model,
            "is_user_override": False,
            "secret": (
                (self.gemini_oauth_credentials or {}).get("access_token")
                or self.api_key
                or self.openai_api_key
                or ""
            ),
        }

    def _global_active_provider(self) -> str:
        has_oai = bool(
            (self.active_provider_name == "custom" and self.openai_base_url)
            or (self.openai_api_key and not self.openai_api_key.startswith("mock_"))
        )
        has_gem = bool(
            (self.api_key and not self.api_key.startswith("mock_"))
            or (self.gemini_oauth_credentials and self.gemini_oauth_credentials.get("access_token"))
        )
        if self.active_provider_name:
            if self.active_provider_name == "gemini":
                return "gemini" if has_gem else "mock"
            return "openai" if has_oai else "mock"
        pref = (settings.AI_PROVIDER or "openai").lower()
        if pref == "gemini" and has_gem:
            return "gemini"
        if pref == "openai" and has_oai:
            return "openai"
        if has_oai:
            return "openai"
        if has_gem:
            return "gemini"
        return "mock"

    def _set_last_overall_comment(self, text: str) -> None:
        clean = str(text or "").strip()
        if clean:
            _LAST_OVERALL_COMMENT_VAR.set(clean)
            if not self._resolve_runtime().get("is_user_override"):
                self.last_overall_comment = clean

    def consume_last_overall_comment(self) -> str:
        val = (_LAST_OVERALL_COMMENT_VAR.get() or "").strip()
        _LAST_OVERALL_COMMENT_VAR.set("")
        if val:
            return val
        if not self._resolve_runtime().get("is_user_override"):
            fallback = (self.last_overall_comment or "").strip()
            self.last_overall_comment = ""
            return fallback
        return ""

    def _record_usage(self, usage: dict, rt: dict) -> None:
        ctx = get_ai_request_context()
        if ctx is not None:
            ctx.record_grader_usage(usage)
        if not rt.get("is_user_override"):
            self.last_usage = dict(usage)

    @property
    def has_openai_live(self) -> bool:
        ctx = get_ai_request_context()
        if ctx is not None and ctx.config is not None:
            cfg = ctx.config
            if cfg.protocol != "openai_compatible":
                return False
            if cfg.provider == "custom" and cfg.base_url:
                return True
            return bool(cfg.api_key and not cfg.api_key.startswith("mock_"))
        if self.active_provider_name == "custom" and self.openai_base_url:
            return True
        return bool(self.openai_api_key and not self.openai_api_key.startswith("mock_"))

    @property
    def has_gemini_live(self) -> bool:
        ctx = get_ai_request_context()
        if ctx is not None and ctx.config is not None:
            cfg = ctx.config
            if cfg.protocol != "gemini":
                return False
            return bool(
                (cfg.api_key and not cfg.api_key.startswith("mock_"))
                or (cfg.access_token and not cfg.access_token.startswith("mock_"))
            )
        has_key = bool(self.api_key and not self.api_key.startswith("mock_"))
        has_oauth = bool(self.gemini_oauth_credentials and self.gemini_oauth_credentials.get("access_token"))
        return has_key or has_oauth

    @property
    def is_live(self) -> bool:
        return self._active_provider() != "mock"

    def _active_provider(self) -> str:
        ctx = get_ai_request_context()
        if ctx is not None and ctx.config is not None:
            cfg = ctx.config
            if cfg.protocol == "gemini":
                return "gemini" if self.has_gemini_live else "mock"
            return "openai" if self.has_openai_live else "mock"
        return self._global_active_provider()

    def _openai_chat_json(self, client, prompt: str, max_tokens: int = 8192, model_override: str = ""):
        kwargs: dict = {
            "model": model_override or self.openai_model,
            "messages": [{"role": "user", "content": prompt}],
            "response_format": {"type": "json_object"},
            "temperature": 0.0,
            "max_tokens": max_tokens,
        }
        try:
            return client.chat.completions.create(**kwargs)
        except Exception as exc:
            err_s = str(exc).lower()
            if "response_format" in err_s or "400" in err_s or "json_object" in err_s:
                kwargs.pop("response_format", None)
                return client.chat.completions.create(**kwargs)
            raise

    def grade_question(
        self,
        question: ExtractedQuestion,
        rubric: QuestionRubric,
        run_self_critique: bool = True,
        use_llm: bool = False,
        math_verification: MathVerificationSummary | None = None,
        grading_strictness: str = "lenient",
    ) -> QuestionGradingResult:
        """
        Chấm chi tiết 1 câu hỏi theo Barem tiêu chí.
        Hỗ trợ chế độ AUTO (Zero-Shot), Rule-based tất định (kèm SymPy), và LLM (OpenAI/Gemini).
        """
        strictness = normalize_grading_strictness(grading_strictness)
        if rubric.question_id == "AUTO" or not rubric.criteria or rubric.question_text == "AUTO":
            _, auto_res = self.grade_auto_rubric(
                question,
                math_verification=math_verification,
                grading_strictness=strictness,
            )
            return auto_res

        has_standard_rules = any(
            any(
                k in c.criterion_id.lower() or k in c.name.lower()
                for k in ("dkxd", "điều kiện", "bien_doi", "quy đồng", "giải", "ket_luan", "kết luận")
            )
            for c in rubric.criteria
        )

        if use_llm or not has_standard_rules:
            rt = self._resolve_runtime()
            provider = self._active_provider()
            if provider == "openai":
                try:
                    return self._call_openai_reasoning_grader(
                        question,
                        rubric,
                        math_verification,
                        grading_strictness=strictness,
                    )
                except Exception as e:
                    print(f"[Agent 2 Warning] OpenAI Reasoning failed: {_redact_secret(str(e), rt.get('secret', ''))}. Falling back to Rule Engine.")
            elif provider == "gemini":
                try:
                    return self._call_gemini_reasoning_grader(
                        question,
                        rubric,
                        math_verification,
                        grading_strictness=strictness,
                    )
                except Exception as e:
                    print(f"[Agent 2 Warning] Gemini Reasoning failed: {_redact_secret(str(e), rt.get('secret', ''))}. Falling back to Rule Engine.")

        return self._grade_with_rules(question, rubric, run_self_critique, math_verification)

    def _call_openai_prompt_json(self, prompt: str, timeout: float = 45.0) -> dict | list:
        from backend.app.services.provider_auth import build_openai_client

        rt = self._resolve_runtime()
        client = build_openai_client(
            api_key=rt["openai_api_key"],
            base_url=rt["openai_base_url"],
            extra_headers=rt["openai_extra_headers"],
            timeout=timeout,
        )
        try:
            resp = self._openai_chat_json(client, prompt, max_tokens=8192, model_override=rt["openai_model"])
        except Exception as exc:
            err_s = _redact_secret(str(exc), rt.get("secret", ""))
            if _is_credits_402_error(err_s):
                raise RuntimeError(_format_credits_402_hint(rt["provider_name"] or "openrouter")) from exc
            raise RuntimeError(err_s) from exc
        usage = getattr(resp, "usage", None)
        if usage:
            in_t = int(getattr(usage, "prompt_tokens", 0) or 0)
            out_t = int(getattr(usage, "completion_tokens", 0) or 0)
            tot_t = int(getattr(usage, "total_tokens", in_t + out_t) or (in_t + out_t))
            self._record_usage(
                {
                    "provider": rt["provider_name"] or "openai",
                    "model": rt["openai_model"],
                    "input_tokens": in_t,
                    "output_tokens": out_t,
                    "thinking_tokens": 0,
                    "total_tokens": tot_t,
                },
                rt,
            )
        return _extract_json_dict(resp.choices[0].message.content or "")

    @staticmethod
    def _rescale_results_to_total(results: list[QuestionGradingResult], target_total: float) -> list[QuestionGradingResult]:
        if not results or target_total <= 0:
            return results
        raw_weights = [float(r.total_points or r.max_score or 0.0) for r in results]
        if sum(raw_weights) <= 0:
            weights = [1.0] * len(results)
        else:
            weights = [w if w > 0 else 0.25 for w in raw_weights]
        allocated_maxes = _allocate_quarter_points(weights, target_total)
        return [fit_result_to_max(r, max(0.05, q_max)) for r, q_max in zip(results, allocated_maxes)]

    def _grade_auto_rubric_batch(
        self,
        questions: list[ExtractedQuestion],
        mv_map: dict[str, MathVerificationSummary] | None = None,
        target_total_points: float = 10.0,
        enforce_exact_scale: bool = False,
        grading_strictness: str = "lenient",
    ) -> tuple[str, list[QuestionGradingResult]]:
        from backend.app.services.folder_reassembler import normalize_question_id

        strictness = normalize_grading_strictness(grading_strictness)
        strictness_policy = _build_strictness_policy(strictness)
        provider = self._active_provider()
        blocks: list[str] = []
        for q in questions:
            src_note = f" [Từ ảnh: {', '.join(q.source_files)}]" if q.source_files else ""
            blocks.append(f"=== {q.question_id}: {q.question_text or 'Bài làm học sinh'}{src_note} ===")
            for l in _active_lines_of(q):
                blocks.append(f"  Dòng {l.line_no} [{l.line_type.value}]: {l.raw_text or l.latex}")
            q_mv = mv_map.get(q.question_id) if mv_map else None
            if q_mv and q_mv.equations_checked > 0:
                blocks.append(f"  [SymPy kiểm chứng {q.question_id}]: {q_mv.summary}")

        all_solutions = "\n".join(blocks)
        scale_rule = (
            f"Phân bổ TỔNG THANG ĐIỂM CHÍNH XÁC BẰNG {target_total_points:.2f}đ cho riêng {len(questions)} câu hỏi dưới đây."
            if enforce_exact_scale
            else f"Phân bổ hợp lý tổng thang điểm {target_total_points:.1f}đ cho tất cả các câu (hoặc tổng điểm thực tế nếu đề có ghi sẵn điểm từng câu)."
        )
        prompt = f"""Bạn là Giám khảo chấm thi môn Toán THCS/THPT Việt Nam.
Dưới đây là toàn bộ bài làm của 1 học sinh đã được hệ thống gom từ nhiều ảnh chụp và sắp xếp lại ĐÚNG THỨ TỰ CÂU HỎI:

{all_solutions}

NHIỆM VỤ:
1. Chấm ĐỘC LẬP TỪNG CÂU HỎI đúng theo `question_id` đã liệt kê ở trên (KHÔNG gộp câu, KHÔNG bỏ sót BẤT KỲ câu nào trong {len(questions)} câu).
2. {scale_rule} BẮT BUỘC chia mọi mức điểm câu và điểm tiêu chí theo bội số đẹp `0.25đ` (`0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 2.0...`) theo chuẩn chấm thi Việt Nam; TUYỆT ĐỐI KHÔNG dùng số lẻ như `0.33`, `0.67`, `1.43`.
3. Đối chiếu với kết quả kiểm chứng SymPy cho từng câu; chỉ rõ dòng sai (nếu có) và áp dụng Error Propagation theo chính sách độ chặt bên dưới.

{strictness_policy}

{_HINTS_AND_SOLUTIONS_RULES}

{_SCIENTIFIC_TONE_AND_LATEX_RULES}

TRẢ VỀ JSON HỢP LỆ:
{{
  "detected_exam_title": "<Tên bài kiểm tra và khối lớp>",
  "overall_comment": "<Nhận xét TỔNG QUÁT toàn bài trong đúng 2-3 câu ngắn, khoa học, khách quan, KHÔNG nịnh nọt, KHÔNG liệt kê lại chi tiết từng câu: chỉ nêu mức đạt chung/mảng kiến thức làm chắc và 1-2 lỗ hổng trọng tâm nhất cần sửa (dùng LaTeX chuẩn $...$ nếu có công thức)>",
  "questions": [
    {{
      "question_id": "Câu 1",
      "total_points": 3.0,
      "suggested_score": 2.5,
      "difficulty_level": "medium",
      "is_unsolved": false,
      "hint_steps": ["<Chỉ điền khi sai/chưa làm/nâng cao; để [] nếu câu cơ bản-trung bình đã đạt trọn điểm>"],
      "suggested_solution": "<Chỉ điền khi sai/chưa làm/nâng cao; để rỗng nếu câu cơ bản-trung bình đã đạt trọn điểm>",
      "error_propagation_detected": false,
      "affected_steps": [],
      "confidence": 0.95,
      "confidence_level": "green",
      "teacher_summary_comment": "<Nhận xét khoa học, khách quan, thẳng thắn; dùng LaTeX chuẩn $...$>",
      "criteria_evaluations": [
        {{
          "criterion_id": "C1_1",
          "name": "<Tên bước chấm (dùng LaTeX chuẩn $...$ nếu có công thức)>",
          "score": 1.5,
          "max_score": 1.5,
          "status": "passed",
          "error_type": "none",
          "feedback": "<Đánh giá ngắn gọn, thẳng thắn, dùng LaTeX chuẩn $...$>"
        }}
      ]
    }}
  ]
}}
"""
        if provider == "openai":
            data = self._call_openai_prompt_json(prompt, timeout=60.0)
        else:
            data = self._generate_gemini_json(prompt)

        if isinstance(data, list) and len(data) == 1 and isinstance(data[0], dict) and "questions" in data[0]:
            data = data[0]

        if isinstance(data, list):
            exam_title = f"Bài kiểm tra Toán ({len(questions)} câu)"
            raw_q_list = data
        else:
            exam_title = str(data.get("detected_exam_title", f"Bài kiểm tra Toán ({len(questions)} câu)"))
            if data.get("overall_comment"):
                self._set_last_overall_comment(str(data.get("overall_comment") or ""))
            raw_q_list = data.get("questions", [])
            if not raw_q_list and "criteria_evaluations" in data:
                raw_q_list = [data]

        # Kiểm toán phủ 1-1 theo danh sách input `questions`
        input_exact = {q.question_id: q.question_id for q in questions}
        input_canon: dict[str, list[str]] = {}
        for q in questions:
            _, c_lbl = normalize_question_id(q.question_id)
            input_canon.setdefault(c_lbl, []).append(q.question_id)

        matched_by_qid: dict[str, QuestionGradingResult] = {}
        unmatched_raw: list[dict] = []

        for q_item in raw_q_list:
            if not isinstance(q_item, dict):
                continue
            raw_qid = str(q_item.get("question_id") or "").strip()
            target_qid = ""
            if raw_qid in input_exact and raw_qid not in matched_by_qid:
                target_qid = raw_qid
            elif raw_qid:
                _, c_lbl = normalize_question_id(raw_qid)
                for cand in input_canon.get(c_lbl, []):
                    if cand not in matched_by_qid:
                        target_qid = cand
                        break
            if target_qid:
                _, q_res = self._parse_auto_rubric_response(q_item, target_qid)
                matched_by_qid[target_qid] = q_res
            else:
                unmatched_raw.append(q_item)

        # Gán phần tử trả về không khớp tên vào vị trí trống tương ứng (nếu còn)
        remaining_slots = [q.question_id for q in questions if q.question_id not in matched_by_qid]
        for q_item, slot_qid in zip(unmatched_raw, remaining_slots):
            _, q_res = self._parse_auto_rubric_response(q_item, slot_qid)
            matched_by_qid[slot_qid] = q_res

        # Bù bất kỳ câu nào bị LLM bỏ sót bằng follow-up call + quy đổi đúng thang điểm
        missing_qs = [q for q in questions if q.question_id not in matched_by_qid]
        if missing_qs:
            returned_list = [matched_by_qid[q.question_id] for q in questions if q.question_id in matched_by_qid]
            returned_max_sum = sum(float(r.total_points or r.max_score or 0.0) for r in returned_list)
            leftover = round(target_total_points - returned_max_sum, 2)

            if leftover >= 0.25 * len(missing_qs):
                missing_budgets = _allocate_quarter_points([1.0] * len(missing_qs), leftover)
            else:
                all_budgets = _allocate_quarter_points([1.0] * len(questions), target_total_points)
                missing_budgets = all_budgets[-len(missing_qs) :]
                if returned_list:
                    keep_budget = round(max(0.25, target_total_points - sum(missing_budgets)), 2)
                    rescaled_returned = self._rescale_results_to_total(returned_list, keep_budget)
                    for r in rescaled_returned:
                        matched_by_qid[r.question_id] = r

            for mq, expected_q_max in zip(missing_qs, missing_budgets):
                q_mv = mv_map.get(mq.question_id) if mv_map else None
                try:
                    try:
                        _, follow_res = self.grade_auto_rubric(
                            mq,
                            math_verification=q_mv,
                            grading_strictness=strictness,
                        )
                    except TypeError:
                        _, follow_res = self.grade_auto_rubric(mq, math_verification=q_mv)
                except Exception:
                    c1_max, c2_max = _allocate_quarter_points([0.7, 0.3], expected_q_max)
                    fallback_rubric = QuestionRubric(
                        question_id=mq.question_id,
                        question_text=mq.question_text or f"Giải {mq.question_id}",
                        max_score=expected_q_max,
                        total_points=expected_q_max,
                        criteria=[
                            RubricCriterion(criterion_id=f"{mq.question_id}_C1", name="Biến đổi và lời giải", max_score=c1_max),
                            RubricCriterion(criterion_id=f"{mq.question_id}_C2", name="Kết luận", max_score=c2_max),
                        ],
                    )
                    follow_res = self._grade_with_rules(mq, fallback_rubric, math_verification=q_mv)
                follow_res.question_id = mq.question_id
                matched_by_qid[mq.question_id] = fit_result_to_max(follow_res, expected_q_max)

        ordered_results = [matched_by_qid[q.question_id] for q in questions if q.question_id in matched_by_qid]
        actual_sum = sum(float(r.total_points or r.max_score or 0.0) for r in ordered_results)
        if enforce_exact_scale and abs(actual_sum - target_total_points) > 0.02:
            ordered_results = self._rescale_results_to_total(ordered_results, target_total_points)
        elif missing_qs and actual_sum > target_total_points + 0.05:
            ordered_results = self._rescale_results_to_total(ordered_results, target_total_points)

        return exam_title, ordered_results

    def grade_auto_rubric_multi(
        self,
        questions: list[ExtractedQuestion],
        mv_map: dict[str, MathVerificationSummary] | None = None,
        target_total_points: float = 10.0,
        grading_strictness: str = "lenient",
    ) -> tuple[str, list[QuestionGradingResult]]:
        """
        Chấm TRỌN BỘ bài làm gồm nhiều câu hỏi:
        - `<= 12` câu: chấm trong 1 lần gọi LLM duy nhất kèm kiểm toán phủ 1-1.
        - `> 12` câu: chia chunk `<= 8` câu với `chunk_max` theo bội số đẹp `0.25đ` sao cho tổng thang điểm bằng CHÍNH XÁC `10.0`.
        - Mọi câu bị LLM bỏ sót đều được chấm bổ sung và quy đổi qua `fit_result_to_max`.
        """
        strictness = normalize_grading_strictness(grading_strictness)
        if not questions:
            return "Bài thi trống", []
        if len(questions) == 1:
            mv = mv_map.get(questions[0].question_id) if mv_map else None
            try:
                title, single_res = self.grade_auto_rubric(
                    questions[0],
                    math_verification=mv,
                    grading_strictness=strictness,
                )
            except TypeError:
                title, single_res = self.grade_auto_rubric(questions[0], math_verification=mv)
            return title, [single_res]

        provider = self._active_provider()
        if provider == "mock":
            q_budgets = _allocate_quarter_points([1.0] * len(questions), target_total_points)
            results: list[QuestionGradingResult] = []
            for q, pts in zip(questions, q_budgets):
                c1_max, c2_max = _allocate_quarter_points([0.7, 0.3], pts)
                rubric = QuestionRubric(
                    question_id=q.question_id,
                    question_text=q.question_text or f"Giải {q.question_id}",
                    max_score=pts,
                    total_points=pts,
                    criteria=[
                        RubricCriterion(criterion_id=f"{q.question_id}_C1_BIEN_DOI", name="Biến đổi và lời giải", max_score=c1_max),
                        RubricCriterion(criterion_id=f"{q.question_id}_C2_KET_LUAN", name="Kết luận", max_score=c2_max),
                    ],
                )
                q_mv = mv_map.get(q.question_id) if mv_map else None
                results.append(self._grade_with_rules(q, rubric, math_verification=q_mv))
            return f"Bài thi Toán ({len(questions)} câu — Chế độ Offline)", results

        if len(questions) <= 12:
            return self._grade_auto_rubric_batch(
                questions,
                mv_map=mv_map,
                target_total_points=target_total_points,
                enforce_exact_scale=False,
                grading_strictness=strictness,
            )

        # > 12 câu: chia nhóm <= 8 câu với tổng chunk_max theo bội số 0.25đ bằng chính xác target_total_points (10.0)
        chunks: list[list[ExtractedQuestion]] = [questions[i : i + 8] for i in range(0, len(questions), 8)]
        chunk_budgets = _allocate_quarter_points([float(len(c)) for c in chunks], target_total_points)
        all_results: list[QuestionGradingResult] = []
        detected_title = ""

        for chunk, chunk_max in zip(chunks, chunk_budgets):
            c_title, c_res = self._grade_auto_rubric_batch(
                chunk,
                mv_map=mv_map,
                target_total_points=chunk_max,
                enforce_exact_scale=True,
                grading_strictness=strictness,
            )
            if not detected_title and c_title:
                detected_title = c_title
            all_results.extend(c_res)

        final_sum = sum(float(r.total_points or r.max_score or 0.0) for r in all_results)
        if abs(final_sum - target_total_points) > 0.02:
            all_results = self._rescale_results_to_total(all_results, target_total_points)

        return detected_title or f"Bài kiểm tra Toán ({len(questions)} câu)", all_results

    def grade_with_exam_rubric(
        self,
        student_qs: list[ExtractedQuestion],
        exam_rubric: ExamRubric,
        mv_map: dict[str, MathVerificationSummary] | None = None,
        grading_strictness: str = "lenient",
    ) -> tuple[list[QuestionGradingResult], dict[str, ExtractedQuestion]]:
        """
        Chấm toàn bộ bài làm của 1 học sinh theo ĐÚNG 1 Biểu điểm chuẩn cố định (`exam_rubric`).
        - Khớp thông minh câu viết tắt (`a, b, c` -> `Câu 2a, 2b, 2c`).
        - Câu học sinh không làm -> 0.0 / max_score (chống chấm phồng thang điểm 10!) và tự động hiển thị
          `reference_solution` + `hint_steps` từ barem ở chi phí 0 token!
        - Hỗ trợ chunk `<= 8` khi `> 12` câu đã làm & tự bù câu bị LLM bỏ sót.
        """
        from backend.app.services.folder_reassembler import normalize_question_id

        strictness = normalize_grading_strictness(grading_strictness)
        strictness_policy = _build_strictness_policy(strictness)
        matched_map = match_student_questions_to_rubric(student_qs, exam_rubric.questions)
        provider = self._active_provider()

        def _make_unsolved_rubric_result(rq_item: QuestionRubric) -> QuestionGradingResult:
            r_hints = [
                format_scientific_math_latex(str(h).strip())
                for h in (rq_item.hint_steps or [])[:6]
                if str(h or "").strip()
            ]
            r_sol = format_scientific_math_latex(str(rq_item.reference_solution or "").strip())
            return QuestionGradingResult(
                question_id=rq_item.question_id,
                suggested_score=0.0,
                earned_points=0.0,
                max_score=rq_item.max_score,
                total_points=rq_item.total_points or rq_item.max_score,
                confidence=1.0,
                confidence_level="green",
                teacher_summary_comment="Học sinh chưa làm câu này (không tìm thấy trong bài nộp).",
                difficulty_level=rq_item.difficulty_level if rq_item.difficulty_level in ("basic", "medium", "advanced") else "basic",
                is_unsolved=True,
                hint_steps=r_hints,
                suggested_solution=r_sol,
            )

        attempted_pairs: list[tuple[QuestionRubric, ExtractedQuestion]] = []
        for rq in exam_rubric.questions:
            sq = matched_map.get(rq.question_id)
            if sq and _active_lines_of(sq):
                attempted_pairs.append((rq, sq))

        if provider == "mock" or not attempted_pairs:
            results: list[QuestionGradingResult] = []
            for rq in exam_rubric.questions:
                sq = matched_map.get(rq.question_id)
                if not sq or not _active_lines_of(sq):
                    results.append(_make_unsolved_rubric_result(rq))
                else:
                    q_mv = mv_map.get(sq.question_id) if mv_map else None
                    res = self._grade_with_rules(sq, rq, run_self_critique=True, math_verification=q_mv)
                    res.question_id = rq.question_id
                    results.append(res)
            return results, matched_map

        pair_chunks = (
            [attempted_pairs]
            if len(attempted_pairs) <= 12
            else [attempted_pairs[i : i + 8] for i in range(0, len(attempted_pairs), 8)]
        )
        graded_by_qid: dict[str, QuestionGradingResult] = {}

        for chunk_pairs in pair_chunks:
            blocks: list[str] = []
            for rq, sq in chunk_pairs:
                crits_txt = "\n".join(
                    f"    - [{c.criterion_id}] {c.name} (tối đa {c.max_points or c.max_score}đ): {c.required_logic or c.description}"
                    for c in rq.criteria
                )
                ref_sol_txt = (
                    f"  LỜI GIẢI & ĐÁP ÁN CHUẨN THAM KHẢO:\n    {rq.reference_solution.strip()}\n"
                    if (rq.reference_solution or "").strip()
                    else ""
                )
                lines_txt = "\n".join(
                    f"    Dòng {l.line_no} [{l.line_type.value}]: {l.raw_text or l.latex}"
                    for l in _active_lines_of(sq)
                )
                q_mv = mv_map.get(sq.question_id) if mv_map else None
                sympy_txt = f"\n    [SymPy kiểm chứng]: {q_mv.summary}" if (q_mv and q_mv.equations_checked > 0) else ""
                blocks.append(
                    f"=== {rq.question_id} (Tối đa: {rq.total_points or rq.max_score}đ | Mức độ: {rq.difficulty_level}) ===\n"
                    f"  ĐỀ BÀI CHUẨN: {rq.question_text}\n"
                    f"{ref_sol_txt}"
                    f"  BIỂU ĐIỂM & ĐÁP ÁN CHUẨN:\n{crits_txt}\n"
                    f"  BÀI LÀM HỌC SINH (mã gốc: {sq.question_id}):\n{lines_txt}{sympy_txt}"
                )

            prompt = f"""Bạn là Giám khảo chấm thi môn Toán THCS/THPT Việt Nam.
ĐỀ THI CHUẨN: {exam_rubric.title} (Tổng thang điểm cả đề: {exam_rubric.total_points}đ).

Dưới đây là các câu học sinh ĐÃ LÀM kèm Đề bài chuẩn, Lời giải chuẩn (nếu có) và Biểu điểm chuẩn:
{chr(10).join(blocks)}

QUY TẮC CHẤM CHUẨN XÁC TUYỆT ĐỐI:
1. Chấm CHÍNH XÁC theo `ĐỀ BÀI CHUẨN`, `LỜI GIẢI & ĐÁP ÁN CHUẨN THAM KHẢO` và `BIỂU ĐIỂM & ĐÁP ÁN CHUẨN` ở trên (KHÔNG tự bịa đề khác, KHÔNG đổi `max_score` của từng câu, KHÔNG bỏ sót câu nào). Dùng bước điểm đẹp `0.25đ` (`0.25, 0.5, 0.75, 1.0...`) cho từng tiêu chí khi cho điểm từng phần.
2. Giữ NGUYÊN `question_id` đúng như trong Biểu điểm chuẩn.
3. Học sinh giải bằng cách khác hợp lệ nhưng ra đúng kết quả vẫn được trọn điểm.

{strictness_policy}

{_HINTS_AND_SOLUTIONS_RULES}

{_SCIENTIFIC_TONE_AND_LATEX_RULES}

TRẢ VỀ JSON HỢP LỆ:
{{
  "overall_comment": "<Nhận xét TỔNG QUÁT toàn bài trong đúng 2-3 câu ngắn, khoa học, khách quan, KHÔNG nịnh nọt, KHÔNG liệt kê lại chi tiết từng câu: chỉ nêu mức đạt chung và 1-2 lỗi trọng tâm lớn nhất cần khắc phục (dùng LaTeX chuẩn $...$)>",
  "questions": [
    {{
      "question_id": "Câu 2a",
      "total_points": 1.0,
      "suggested_score": 1.0,
      "difficulty_level": "basic",
      "is_unsolved": false,
      "hint_steps": [],
      "suggested_solution": "",
      "error_propagation_detected": false,
      "affected_steps": [],
      "confidence": 0.96,
      "confidence_level": "green",
      "teacher_summary_comment": "<Nhận xét khoa học, khách quan, thẳng thắn theo đúng biểu điểm; dùng LaTeX $...$>",
      "criteria_evaluations": [
        {{
          "criterion_id": "C2A_1",
          "name": "<Tên tiêu chí (dùng LaTeX chuẩn $...$ nếu có công thức)>",
          "score": 0.5,
          "max_score": 0.5,
          "status": "passed",
          "error_type": "none",
          "feedback": "<Nhận xét ngắn gọn, thẳng thắn, dùng LaTeX chuẩn $...$>"
        }}
      ]
    }}
  ]
}}
"""
            if provider == "openai":
                data = self._call_openai_prompt_json(prompt, timeout=60.0)
            else:
                data = self._generate_gemini_json(prompt)

            if isinstance(data, list) and len(data) == 1 and isinstance(data[0], dict) and "questions" in data[0]:
                data = data[0]
            if isinstance(data, dict) and data.get("overall_comment"):
                self._set_last_overall_comment(str(data.get("overall_comment") or ""))
            raw_q_list = data if isinstance(data, list) else data.get("questions", [])

            rq_by_qid = {rq.question_id: rq for rq, _ in chunk_pairs}
            rq_by_canon = {normalize_question_id(rq.question_id)[1]: rq for rq, _ in chunk_pairs}
            for idx, q_item in enumerate(raw_q_list):
                if not isinstance(q_item, dict):
                    continue
                fallback_rq = chunk_pairs[idx][0] if idx < len(chunk_pairs) else None
                qid = str(q_item.get("question_id") or (fallback_rq.question_id if fallback_rq else f"Câu {idx + 1}"))
                target_rq = rq_by_qid.get(qid) or rq_by_canon.get(normalize_question_id(qid)[1]) or fallback_rq
                if target_rq:
                    q_res = self._parse_rubric_response(q_item, target_rq)
                    graded_by_qid[target_rq.question_id] = q_res

        final_results: list[QuestionGradingResult] = []
        for rq in exam_rubric.questions:
            if rq.question_id in graded_by_qid:
                final_results.append(graded_by_qid[rq.question_id])
            elif rq.question_id not in matched_map or not _active_lines_of(matched_map[rq.question_id]):
                final_results.append(_make_unsolved_rubric_result(rq))
            else:
                sq = matched_map[rq.question_id]
                q_mv = mv_map.get(sq.question_id) if mv_map else None
                try:
                    res = self.grade_question(
                        sq,
                        rq,
                        run_self_critique=True,
                        use_llm=True,
                        math_verification=q_mv,
                        grading_strictness=strictness,
                    )
                except TypeError:
                    res = self.grade_question(sq, rq, run_self_critique=True, use_llm=True, math_verification=q_mv)
                res.question_id = rq.question_id
                final_results.append(fit_result_to_max(res, rq.total_points or rq.max_score))

        return final_results, matched_map

    def grade_auto_rubric(
        self,
        question: ExtractedQuestion | list[ExtractedQuestion],
        math_verification: MathVerificationSummary | None = None,
        grading_strictness: str = "lenient",
    ) -> tuple[str, QuestionGradingResult]:
        """
        Tự động nhận diện Đề bài từ bài viết tay và chấm linh hoạt (Auto-Rubric Zero-Shot).
        Hỗ trợ đầy đủ cả OpenAI và Google Gemini (theo settings.AI_PROVIDER).
        """
        strictness = normalize_grading_strictness(grading_strictness)
        provider = self._active_provider()
        if provider == "openai":
            return self._call_openai_auto_reasoning_grader(
                question,
                math_verification,
                grading_strictness=strictness,
            )
        if provider == "gemini":
            return self._call_gemini_auto_reasoning_grader(
                question,
                math_verification,
                grading_strictness=strictness,
            )

        # Fallback offline khi chưa cài API key
        primary_q = question[0] if isinstance(question, list) else question
        rubric = QuestionRubric(
            question_id=primary_q.question_id,
            question_text="Giải phương trình",
            max_score=10.0,
            total_points=10.0,
            criteria=[
                RubricCriterion(criterion_id="C1_BIEN_DOI", name="Biến đổi và lời giải", max_score=7.0),
                RubricCriterion(criterion_id="C2_KET_LUAN", name="Kết luận", max_score=3.0),
            ],
        )
        return "Bài toán Toán học (Chế độ Offline)", self._grade_with_rules(
            primary_q, rubric, math_verification=math_verification
        )

    def _build_auto_rubric_prompt(
        self,
        q_list: list[ExtractedQuestion],
        math_verification: MathVerificationSummary | None = None,
        grading_strictness: str = "lenient",
    ) -> str:
        strictness = normalize_grading_strictness(grading_strictness)
        strictness_policy = _build_strictness_policy(strictness)
        solution_lines: list[str] = []
        for q_item in q_list:
            if q_item.question_text:
                solution_lines.append(
                    f"=== {q_item.question_id}: {q_item.question_text} (Khối: {q_item.grade_level or 'THCS'}) ==="
                )
            for l in _active_lines_of(q_item):
                solution_lines.append(
                    f"Trang {l.page_no} - Dòng {l.line_no or l.line_index + 1} [{l.line_type.value}]: {l.raw_text or l.latex or l.raw_latex}"
                )

        student_solution = "\n".join(solution_lines) or "(Học sinh để trống bài làm)"
        sympy_block = ""
        if math_verification and math_verification.equations_checked > 0:
            sympy_block = f"\nKẾT QUẢ KIỂM CHỨNG TOÁN HỌC SYMPY (TẤT ĐỊNH):\n- {math_verification.summary}\n"
            if math_verification.issues:
                sympy_block += "\n".join(f"- CẢNH BÁO: {iss}" for iss in math_verification.issues) + "\n"

        return f"""Bạn là Giám khảo chấm thi môn Toán THCS/THPT Việt Nam.
BÀI LÀM CỦA HỌC SINH (Đã loại bỏ các dòng học sinh gạch bỏ):
{student_solution}
{sympy_block}
NHIỆM VỤ SƯ PHẠM (ZERO-SHOT PRECISION GRADING):
1. Tự động nhận diện Đề bài và Khối lớp thực tế từ bài làm của học sinh.
2. Xây dựng Barem điểm (tổng 10.0đ) DỰA 100% vào bài toán và phương pháp thực tế học sinh trình bày, sử dụng bội số điểm đẹp `0.25đ` (`0.25, 0.5, 0.75, 1.0...`). Không tự bịa cách giải học sinh không viết.
3. Đối chiếu từng bước tính toán với kết quả kiểm chứng SymPy (nếu có); chỉ rõ dòng sai (nếu có).
4. CHỈ yêu cầu ĐKXĐ nếu bài toán thực sự có mẫu thức chứa ẩn hoặc căn thức.

{strictness_policy}

{_HINTS_AND_SOLUTIONS_RULES}

{_SCIENTIFIC_TONE_AND_LATEX_RULES}

TRẢ VỀ JSON HỢP LỆ:
{{
  "detected_exam_title": "<Tên đề bài và khối lớp>",
  "grade_level": "<Khối lớp>",
  "total_points": 10.0,
  "suggested_score": 10.0,
  "difficulty_level": "medium",
  "is_unsolved": false,
  "hint_steps": [],
  "suggested_solution": "",
  "error_propagation_detected": false,
  "affected_steps": [],
  "confidence": 0.95,
  "confidence_level": "green",
  "teacher_summary_comment": "<Nhận xét khoa học, khách quan, thẳng thắn; dùng LaTeX chuẩn $...$>",
  "criteria_evaluations": [
    {{
      "criterion_id": "T1",
      "name": "<Tên bước chấm (dùng LaTeX chuẩn $...$ nếu có công thức)>",
      "score": 5.0,
      "max_score": 5.0,
      "status": "passed",
      "error_type": "none",
      "feedback": "<Đánh giá ngắn gọn, thẳng thắn, dùng LaTeX chuẩn $...$>"
    }}
  ]
}}
"""

    def _parse_auto_rubric_response(
        self,
        data: dict | list,
        primary_qid: str,
    ) -> tuple[str, QuestionGradingResult]:
        if isinstance(data, list):
            data = next((item for item in data if isinstance(item, dict)), {})
        if not isinstance(data, dict):
            data = {}
        if "criteria_evaluations" not in data and isinstance(data.get("questions"), list) and data["questions"]:
            first_q = data["questions"][0]
            if isinstance(first_q, dict):
                data = {**data, **first_q}

        evals: list[CriterionEvaluation] = []
        for idx, c_data in enumerate(data.get("criteria_evaluations", [])):
            raw_score_val = (
                c_data.get("score")
                if c_data.get("score") is not None
                else (
                    c_data.get("earned_points")
                    if c_data.get("earned_points") is not None
                    else c_data.get("points_earned")
                )
            )
            raw_max_val = (
                c_data.get("max_score")
                if c_data.get("max_score") is not None
                else c_data.get("max_points")
            )
            if raw_max_val is not None and raw_max_val != "":
                max_c = max(0.0, _safe_float(raw_max_val, 0.0))
            else:
                max_c = max(0.0, _safe_float(raw_score_val, 0.0))
            earned_c = max(0.0, min(max_c, _safe_float(raw_score_val, 0.0)))
            evals.append(
                CriterionEvaluation(
                    criterion_id=str(c_data.get("criterion_id", f"C{idx + 1}")),
                    name=format_scientific_math_latex(str(c_data.get("name", f"Tiêu chí {idx + 1}"))),
                    score=earned_c,
                    earned_points=earned_c,
                    max_score=max_c,
                    max_points=max_c,
                    status=str(c_data.get("status", "passed")),
                    matched=c_data.get("status") != "failed",
                    error_type=str(c_data.get("error_type", "none")),
                    feedback=format_scientific_math_latex(str(c_data.get("feedback", ""))),
                )
            )

        total_max = max(0.1, _safe_float(data.get("total_points"), 10.0))
        total_pts = max(0.0, min(total_max, _safe_float(data.get("suggested_score"), sum(e.score for e in evals))))
        exam_title = str(data.get("detected_exam_title", "Bài thi Toán học"))
        conf = max(0.0, min(1.0, _safe_float(data.get("confidence"), 0.92)))
        conf_lvl = "green" if conf >= 0.90 else ("yellow" if conf >= 0.70 else "red")

        q_res = QuestionGradingResult(
            question_id=primary_qid,
            suggested_score=round(total_pts, 2),
            earned_points=round(total_pts, 2),
            max_score=total_max,
            total_points=total_max,
            self_critique_applied=True,
            needs_review=(conf_lvl == "red" or bool(data.get("error_propagation_detected", False))),
            review_reasons=[],
            criteria_evaluation=evals,
            criteria_evaluations=evals,
            error_propagation_detected=bool(data.get("error_propagation_detected", False)),
            affected_steps=[str(s) for s in data.get("affected_steps", [])],
            confidence=round(conf, 2),
            confidence_level=conf_lvl,
            teacher_summary_comment=format_scientific_math_latex(
                str(data.get("teacher_summary_comment", "Đã hoàn tất chấm điểm theo tiêu chí."))
            ),
        )
        # v0.7.1: điểm câu = Σ tiêu chí (không tin suggested_score tự khai), quy đổi nếu tiêu chí vượt thang câu
        fitted = fit_result_to_max(q_res, total_max)
        diff, is_unsolved, hints, sol = _extract_hints_and_solution(
            data,
            earned=float(fitted.suggested_score or 0.0),
            max_pts=float(fitted.total_points or fitted.max_score or total_max),
            fallback_rubric=None,
        )
        fitted.difficulty_level = diff
        fitted.is_unsolved = is_unsolved
        fitted.hint_steps = hints
        fitted.suggested_solution = sol
        return exam_title, fitted

    def _call_openai_auto_reasoning_grader(
        self,
        question: ExtractedQuestion | list[ExtractedQuestion],
        math_verification: MathVerificationSummary | None = None,
        grading_strictness: str = "lenient",
    ) -> tuple[str, QuestionGradingResult]:
        q_list = question if isinstance(question, list) else [question]
        primary_qid = q_list[0].question_id if q_list else "Q1"
        prompt = self._build_auto_rubric_prompt(q_list, math_verification, grading_strictness=grading_strictness)
        data = self._call_openai_prompt_json(prompt, timeout=30.0)
        return self._parse_auto_rubric_response(data, primary_qid)

    def _generate_gemini_json(self, prompt: str) -> dict:
        """Gọi Gemini Reasoning kèm chuỗi model fallback tự động & tối ưu thinking_budget để nhanh."""
        from google.genai import types
        from backend.app.services.provider_auth import build_gemini_client

        rt = self._resolve_runtime()
        client = build_gemini_client(
            api_key=rt["api_key"],
            oauth_credentials=rt["oauth_credentials"],
            account_id=rt["account_id"],
            timeout_ms=65_000,
        )
        candidate_models: list[str] = []
        for m in (
            rt["reasoning_model"],
            "gemini-3-flash-preview",
            "gemini-3.1-flash-lite",
            "gemini-3.1-flash-lite-preview",
            "gemini-flash-lite-latest",
            "gemini-2.5-flash",
        ):
            if m and m not in candidate_models:
                candidate_models.append(m)

        last_exc: Exception | None = None
        for model_id in candidate_models:
            try:
                cfg_kwargs: dict = {
                    "response_mime_type": "application/json",
                    "temperature": 0.0,
                    "max_output_tokens": 16384,
                }
                try:
                    # Giới hạn thinking budget nhỏ (256) giúp chấm nhanh ~2-4s mà vẫn chuẩn toán
                    cfg_kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=256)
                except Exception:
                    pass

                try:
                    response = client.models.generate_content(
                        model=model_id,
                        contents=[prompt],
                        config=types.GenerateContentConfig(**cfg_kwargs),
                    )
                except Exception as tc_err:
                    if any(k in str(tc_err).lower() for k in ("thinking", "invalid_argument", "400")) and "thinking_config" in cfg_kwargs:
                        cfg_kwargs.pop("thinking_config", None)
                        response = client.models.generate_content(
                            model=model_id,
                            contents=[prompt],
                            config=types.GenerateContentConfig(**cfg_kwargs),
                        )
                    else:
                        raise

                um = getattr(response, "usage_metadata", None)
                if um:
                    in_t = int(getattr(um, "prompt_token_count", 0) or 0)
                    out_t = int(getattr(um, "candidates_token_count", 0) or 0)
                    th_t = int(getattr(um, "thoughts_token_count", 0) or 0)
                    tot_t = int(getattr(um, "total_token_count", in_t + out_t + th_t) or (in_t + out_t + th_t))
                    self._record_usage(
                        {
                            "provider": "gemini",
                            "model": model_id,
                            "input_tokens": in_t,
                            "output_tokens": out_t,
                            "thinking_tokens": th_t,
                            "total_tokens": tot_t,
                        },
                        rt,
                    )
                return _extract_json_dict(response.text or "")
            except Exception as e:
                last_exc = e
                err_s = _redact_secret(str(e), rt.get("secret", ""))
                if any(code in err_s for code in ("401", "403", "API_KEY_INVALID", "PERMISSION_DENIED")):
                    raise RuntimeError(err_s) from e
                print(f"[Agent 2 Fallback] Model {model_id} lỗi ({err_s[:100]}), thử model kế tiếp...")
                continue

        raise RuntimeError(
            _redact_secret(str(last_exc or "Gemini Reasoning thất bại trên tất cả model dự phòng."), rt.get("secret", ""))
        )

    def _call_gemini_auto_reasoning_grader(
        self,
        question: ExtractedQuestion | list[ExtractedQuestion],
        math_verification: MathVerificationSummary | None = None,
        grading_strictness: str = "lenient",
    ) -> tuple[str, QuestionGradingResult]:
        q_list = question if isinstance(question, list) else [question]
        primary_qid = q_list[0].question_id if q_list else "Q1"
        prompt = self._build_auto_rubric_prompt(q_list, math_verification, grading_strictness=grading_strictness)
        data = self._generate_gemini_json(prompt)
        return self._parse_auto_rubric_response(data, primary_qid)

    def _build_rubric_prompt(
        self,
        question: ExtractedQuestion,
        rubric: QuestionRubric,
        math_verification: MathVerificationSummary | None = None,
        grading_strictness: str = "lenient",
    ) -> str:
        strictness = normalize_grading_strictness(grading_strictness)
        strictness_policy = _build_strictness_policy(strictness)
        criteria_desc = "\n".join(
            f"- Mã {c.criterion_id} ({c.name}): Tối đa {c.max_points or c.max_score}đ. Yêu cầu: {c.required_logic or c.description}"
            for c in rubric.criteria
        )
        ref_sol_block = (
            f"\nLỜI GIẢI & ĐÁP ÁN CHUẨN THAM KHẢO:\n{rubric.reference_solution.strip()}\n"
            if (rubric.reference_solution or "").strip()
            else ""
        )
        student_solution = "\n".join(
            f"Trang {l.page_no} - Dòng {l.line_no or l.line_index + 1} [{l.line_type.value}]: {l.raw_text or l.latex or l.raw_latex}"
            for l in _active_lines_of(question)
        )
        sympy_block = ""
        if math_verification and math_verification.equations_checked > 0:
            sympy_block = f"\nKIỂM CHỨNG TOÁN HỌC SYMPY:\n- {math_verification.summary}\n"

        return f"""Bạn là Giám khảo chấm thi môn Toán THCS/THPT Việt Nam.
ĐỀ BÀI: {rubric.question_text or 'Giải toán'} (Tổng điểm tối đa: {rubric.total_points or rubric.max_score}đ | Mức độ: {rubric.difficulty_level}){ref_sol_block}
BAREM TIÊU CHÍ:
{criteria_desc}

BÀI LÀM CỦA HỌC SINH (Đã lọc bỏ dòng gạch xóa):
{student_solution}
{sympy_block}
QUY TẮC SƯ PHẠM BẮT BUỘC:
1. Đánh giá từng tiêu chí trong Barem (`passed` | `partial` | `failed`), điểm từng tiêu chí nằm trong `[0, max_points]` và ưu tiên bội số đẹp `0.25đ`.
2. CHỈ trừ điểm tiêu chí ĐKXĐ nếu bài toán thực sự có mẫu thức chứa ẩn hoặc căn thức.

{strictness_policy}

{_HINTS_AND_SOLUTIONS_RULES}

{_SCIENTIFIC_TONE_AND_LATEX_RULES}

TRẢ VỀ JSON HỢP LỆ:
{{
  "suggested_score": 1.25,
  "difficulty_level": "{rubric.difficulty_level}",
  "is_unsolved": false,
  "hint_steps": [],
  "suggested_solution": "",
  "error_propagation_detected": false,
  "affected_steps": [],
  "confidence": 0.95,
  "confidence_level": "green",
  "teacher_summary_comment": "...",
  "criteria_evaluations": [
    {{
      "criterion_id": "...",
      "score": 0.5,
      "max_score": 0.5,
      "status": "passed",
      "error_type": "none",
      "feedback": "..."
    }}
  ]
}}
"""

    def _parse_rubric_response(self, data: dict | list, rubric: QuestionRubric) -> QuestionGradingResult:
        if isinstance(data, list):
            data = next((item for item in data if isinstance(item, dict)), {})
        if not isinstance(data, dict):
            data = {}
        if "criteria_evaluations" not in data and isinstance(data.get("questions"), list) and data["questions"]:
            first_q = data["questions"][0]
            if isinstance(first_q, dict):
                data = {**data, **first_q}

        rubric_criteria = list(rubric.criteria or [])
        rubric_crit_by_id = {
            str(rc.criterion_id).strip().lower(): rc
            for rc in rubric_criteria
            if str(rc.criterion_id or "").strip()
        }
        evals: list[CriterionEvaluation] = []
        for idx, c_data in enumerate(data.get("criteria_evaluations", [])):
            if not isinstance(c_data, dict):
                continue
            raw_score_val = (
                c_data.get("score")
                if c_data.get("score") is not None
                else (
                    c_data.get("earned_points")
                    if c_data.get("earned_points") is not None
                    else c_data.get("points_earned")
                )
            )
            raw_max_val = (
                c_data.get("max_score")
                if c_data.get("max_score") is not None
                else c_data.get("max_points")
            )
            cid_raw = str(c_data.get("criterion_id", "")).strip()
            matched_rc = rubric_crit_by_id.get(cid_raw.lower()) if cid_raw else None
            if matched_rc is None and idx < len(rubric_criteria):
                matched_rc = rubric_criteria[idx]
            if matched_rc is not None:
                rc_max = float(matched_rc.max_points or matched_rc.max_score or 0.0)
                default_max = rc_max if rc_max > 0.0 else max(0.0, _safe_float(raw_score_val, 0.5))
            else:
                default_max = max(0.5, _safe_float(raw_score_val, 0.5))
            if raw_max_val is not None and raw_max_val != "":
                max_c = max(0.0, _safe_float(raw_max_val, default_max))
            else:
                max_c = max(0.0, default_max)
            earned_c = max(0.0, min(max_c, _safe_float(raw_score_val, 0.0)))
            evals.append(
                CriterionEvaluation(
                    criterion_id=cid_raw or (matched_rc.criterion_id if matched_rc else f"C{idx + 1}"),
                    name=format_scientific_math_latex(str(c_data.get("name") or (matched_rc.name if matched_rc else ""))),
                    score=earned_c,
                    earned_points=earned_c,
                    max_score=max_c,
                    max_points=max_c,
                    status=str(c_data.get("status", "passed")),
                    matched=c_data.get("status") != "failed",
                    error_type=str(c_data.get("error_type", "none")),
                    feedback=format_scientific_math_latex(str(c_data.get("feedback", ""))),
                )
            )
        max_total = rubric.total_points or rubric.max_score
        total_pts = max(0.0, min(max_total, _safe_float(data.get("suggested_score"), sum(e.score for e in evals))))
        conf = max(0.0, min(1.0, _safe_float(data.get("confidence"), 0.9)))
        conf_lvl = "green" if conf >= 0.90 else ("yellow" if conf >= 0.70 else "red")

        q_res = QuestionGradingResult(
            question_id=rubric.question_id,
            suggested_score=round(total_pts, 2),
            earned_points=round(total_pts, 2),
            max_score=max_total,
            total_points=max_total,
            self_critique_applied=True,
            needs_review=(conf_lvl == "red"),
            review_reasons=[],
            criteria_evaluation=evals,
            criteria_evaluations=evals,
            error_propagation_detected=bool(data.get("error_propagation_detected", False)),
            affected_steps=[str(s) for s in data.get("affected_steps", [])],
            confidence=round(conf, 2),
            confidence_level=conf_lvl,
            teacher_summary_comment=format_scientific_math_latex(
                str(data.get("teacher_summary_comment", "Đã hoàn tất chấm điểm theo tiêu chí."))
            ),
        )
        # v0.7.1: điểm câu = Σ tiêu chí, kẹp theo điểm tối đa của barem
        fitted = fit_result_to_max(q_res, max_total)
        diff, is_unsolved, hints, sol = _extract_hints_and_solution(
            data,
            earned=float(fitted.suggested_score or 0.0),
            max_pts=float(fitted.total_points or fitted.max_score or max_total),
            fallback_rubric=rubric,
        )
        fitted.difficulty_level = diff
        fitted.is_unsolved = is_unsolved
        fitted.hint_steps = hints
        fitted.suggested_solution = sol
        return fitted

    def _call_openai_reasoning_grader(
        self,
        question: ExtractedQuestion,
        rubric: QuestionRubric,
        math_verification: MathVerificationSummary | None = None,
        grading_strictness: str = "lenient",
    ) -> QuestionGradingResult:
        prompt = self._build_rubric_prompt(
            question,
            rubric,
            math_verification,
            grading_strictness=grading_strictness,
        )
        data = self._call_openai_prompt_json(prompt, timeout=30.0)
        return self._parse_rubric_response(data, rubric)

    def _call_gemini_reasoning_grader(
        self,
        question: ExtractedQuestion,
        rubric: QuestionRubric,
        math_verification: MathVerificationSummary | None = None,
        grading_strictness: str = "lenient",
    ) -> QuestionGradingResult:
        prompt = self._build_rubric_prompt(
            question,
            rubric,
            math_verification,
            grading_strictness=grading_strictness,
        )
        data = self._generate_gemini_json(prompt)
        return self._parse_rubric_response(data, rubric)

    def _grade_with_rules(
        self,
        question: ExtractedQuestion,
        rubric: QuestionRubric,
        run_self_critique: bool = True,
        math_verification: MathVerificationSummary | None = None,
    ) -> QuestionGradingResult:
        """Thuật toán chấm điểm Rule-based ngoại tuyến (lọc bỏ dòng gạch xóa + kết hợp SymPy)."""
        active_lines = _active_lines_of(question)
        full_text = " ".join([f"{l.raw_text} {l.latex} {l.raw_latex}" for l in active_lines])
        full_text_lower = full_text.lower()
        criteria_evals: list[CriterionEvaluation] = []
        review_reasons: list[str] = []

        mv = math_verification if math_verification is not None else verify_question_math(question)
        if mv.invalid_transitions > 0:
            review_reasons.extend(mv.issues[:2])

        has_unclear_lines = any(l.unclear for l in active_lines) or question.has_unclear
        if has_unclear_lines:
            review_reasons.append("Bài làm có nét chữ bị mờ, gạch xóa hoặc nhòe nét.")

        matched_criteria_count = 0
        has_ambiguity = False

        for crit in rubric.criteria:
            crit_id = crit.criterion_id.lower()
            max_pt = crit.max_points or crit.max_score
            custom_regex = "|".join([re.escape(k) for k in crit.keywords]) if crit.keywords else None

            if "dkxd" in crit_id or "điều kiện" in crit.name.lower():
                pattern = custom_regex or DEFAULT_KEYWORD_PATTERNS["dkxd"]
                has_cond = any(l.line_type == LineType.CONDITION for l in active_lines) or bool(
                    re.search(pattern, full_text_lower)
                )
                if has_cond:
                    score, status, err = max_pt, "passed", "none"
                    fb = "Đã đặt điều kiện xác định chính xác."
                    matched_criteria_count += 1
                else:
                    score, status, err = 0.0, "failed", "missing_condition"
                    cond_desc = f" ({crit.required_logic})" if crit.required_logic else ""
                    fb = f"Thiếu bước đặt điều kiện xác định{cond_desc}."

            elif "bien_doi" in crit_id or "quy đồng" in crit.name.lower() or "giải" in crit.name.lower():
                req_pattern = (
                    "|".join(
                        [
                            re.escape(k.strip())
                            for k in crit.required_logic.replace("\\Leftrightarrow", "<=>").split("<=>")
                            if k.strip()
                        ]
                    )
                    if crit.required_logic
                    else None
                )
                pattern = custom_regex or req_pattern or DEFAULT_KEYWORD_PATTERNS["bien_doi"]
                has_exact_transform = bool(re.search(pattern, full_text_lower)) if (custom_regex or req_pattern) else False
                has_any_transform = any(l.line_type == LineType.EQUATION for l in active_lines)

                if has_exact_transform and mv.invalid_transitions == 0:
                    score, status, err = max_pt, "passed", "none"
                    fb = "Quy đồng và giải phương trình chính xác."
                    matched_criteria_count += 1
                elif has_any_transform:
                    score = round(max_pt * PARTIAL_CREDIT_DEFAULTS["method_correct_calc_wrong"], 2)
                    status, err = "partial", "calculation"
                    fb = "Có thực hiện biến đổi phương trình nhưng có sai sót trong quá trình rút gọn/tính toán."
                    has_ambiguity = True
                else:
                    score, status, err = 0.0, "failed", "missing_step"
                    fb = "Chưa thực hiện các bước biến đổi phương trình."

            elif "ket_luan" in crit_id or "kết luận" in crit.name.lower():
                if crit.required_logic:
                    root_patterns = re.findall(r"(?:x\s*=\s*\d+|s\s*=\s*\{[^}]*\})", crit.required_logic.lower())
                    if root_patterns:
                        has_exact_root = any(p in full_text_lower for p in root_patterns)
                    else:
                        has_exact_root = bool(re.search(r"(x\s*=\s*\d+|s\s*=\s*\{)", full_text_lower))
                else:
                    has_exact_root = bool(re.search(r"(x\s*=\s*\d+|s\s*=\s*\{)", full_text_lower))

                has_any_root = bool(re.search(r"(x\s*=\s*\d+|s\s*=\s*\{)", full_text_lower))
                has_verify = bool(re.search(r"(thỏa mãn|tm|đkxđ|nhận)", full_text_lower))

                if has_exact_root and has_verify:
                    score, status, err = max_pt, "passed", "none"
                    fb = "Kết luận tập nghiệm và có đối chiếu điều kiện đầy đủ."
                    matched_criteria_count += 1
                elif has_any_root and not has_exact_root:
                    score, status, err = 0.0, "failed", "calculation"
                    fb = "Kết luận nghiệm sai do tính toán sai số ở bước trước."
                elif has_exact_root and not has_verify:
                    score = round(max_pt * 0.5, 2) if max_pt > 0.5 else 0.0
                    status = "partial" if score > 0 else "failed"
                    err = "missing_step"
                    fb = "Có tìm ra nghiệm nhưng quên đối chiếu với điều kiện xác định trước khi kết luận."
                    has_ambiguity = True
                else:
                    score, status, err = 0.0, "failed", "wrong_conclusion"
                    fb = "Chưa kết luận đúng tập nghiệm."

            else:
                has_refusal_only = bool(
                    re.search(r"(?:không biết làm|chưa làm|bỏ trống|em chịu|em không làm được)", full_text_lower)
                ) and not any(l.line_type == LineType.EQUATION for l in active_lines)
                has_math_expr = any(
                    (
                        l.line_type in (LineType.EQUATION, LineType.CONDITION, LineType.CONCLUSION)
                        and bool(
                            re.search(
                                r"[=<>+\-*/^°⊥]|//|\\(?:frac|sqrt|angle|widehat|triangle|Rightarrow|Leftrightarrow|neq|le|ge)",
                                f"{l.raw_text} {l.latex}",
                            )
                        )
                    )
                    for l in active_lines
                )
                has_custom_kw = bool(custom_regex and re.search(custom_regex, full_text_lower))
                substantive_len = len(re.sub(r"\s+", "", full_text)) >= 12
                has_substantive_steps = (
                    bool(active_lines)
                    and not has_refusal_only
                    and (has_custom_kw or has_math_expr or (substantive_len and len(active_lines) >= 2))
                )
                if has_substantive_steps:
                    if mv.invalid_transitions > 0:
                        score = round(max_pt * PARTIAL_CREDIT_DEFAULTS["method_correct_calc_wrong"], 2)
                        status, err = "partial", "calculation"
                        fb = f"Có trình bày bước làm cho '{crit.name or crit.description}' nhưng SymPy phát hiện lỗi tính toán."
                        has_ambiguity = True
                    else:
                        score, status, err = max_pt, "passed", "none"
                        fb = f"Đạt yêu cầu: {crit.name or crit.description}"
                        matched_criteria_count += 1
                else:
                    score, status, err = 0.0, "failed", "missing_step"
                    fb = f"Chưa có bước toán học/lời giải cụ thể cho tiêu chí '{crit.name or crit.description}' (cần giáo viên duyệt)."
                    has_ambiguity = True
                    msg_custom = "Có tiêu chí tùy chỉnh chưa đủ dữ kiện để chấm tự động."
                    if msg_custom not in review_reasons:
                        review_reasons.append(msg_custom)

            criteria_evals.append(
                CriterionEvaluation(
                    criterion_id=crit.criterion_id,
                    name=format_scientific_math_latex(crit.name),
                    score=score,
                    earned_points=score,
                    max_score=max_pt,
                    max_points=max_pt,
                    status=status,
                    matched=(status != "failed"),
                    error_type=err,
                    feedback=format_scientific_math_latex(fb),
                )
            )

        # Error Propagation Detection
        error_prop_detected = False
        affected_steps: list[str] = []

        if rubric.allow_error_propagation and len(criteria_evals) >= 2:
            first_calc_error_idx = None
            for idx, eval_item in enumerate(criteria_evals):
                if eval_item.error_type == "calculation":
                    first_calc_error_idx = idx
                    break

            if first_calc_error_idx is not None:
                for next_idx in range(first_calc_error_idx + 1, len(criteria_evals)):
                    next_eval = criteria_evals[next_idx]
                    if next_eval.status in ("failed", "partial"):
                        error_prop_detected = True
                        affected_steps.append(next_eval.criterion_id)
                        restored_pts = round(next_eval.max_points * 0.5, 2)
                        next_eval.earned_points = max(next_eval.earned_points, restored_pts)
                        next_eval.score = next_eval.earned_points
                        next_eval.error_type = "error_propagation"
                        next_eval.feedback = (
                            f"Lỗi lan truyền: Phương pháp giải đúng nhưng đáp số sai do lấy số liệu từ "
                            f"bước trước ({criteria_evals[first_calc_error_idx].criterion_id}). "
                            f"Bảo lưu {restored_pts}đ điểm phương pháp."
                        )

        total_awarded = round(sum(c.earned_points for c in criteria_evals), 2)
        total_awarded = min(total_awarded, rubric.total_points or rubric.max_score)

        match_quality = matched_criteria_count / max(1, len(rubric.criteria))
        calc_conf, conf_level = compute_confidence(
            ocr_confidence=question.confidence,
            match_quality=match_quality,
            has_ambiguity=has_ambiguity or bool(review_reasons),
        )

        needs_review = conf_level == "red" or bool(review_reasons) or error_prop_detected

        failed_feedbacks = [c.feedback for c in criteria_evals if c.status == "failed"]
        if not failed_feedbacks and not error_prop_detected:
            summary = "Đạt trọn điểm các tiêu chí của câu hỏi; biến đổi và kết luận đúng yêu cầu."
        elif error_prop_detected:
            summary = "Đạt: đúng phương pháp ở các bước sau | Lỗi sai: sai sót tính toán ở bước trước gây lan truyền kết quả | Khắc phục: kiểm tra lại phép tính tại bước phát sinh lỗi."
        else:
            summary = f"Lỗi sai: {'; '.join(failed_feedbacks)} | Khắc phục: bổ sung đầy đủ các bước thiếu và đối chiếu lại kết quả."
        summary = format_scientific_math_latex(summary)

        max_q_pts = rubric.total_points or rubric.max_score
        is_unsolved_rule = not bool(active_lines)
        diff_rule, _, hints_rule, sol_rule = _extract_hints_and_solution(
            {"difficulty_level": rubric.difficulty_level, "is_unsolved": is_unsolved_rule},
            earned=total_awarded,
            max_pts=max_q_pts,
            fallback_rubric=rubric,
        )

        return QuestionGradingResult(
            question_id=rubric.question_id,
            suggested_score=total_awarded,
            earned_points=total_awarded,
            max_score=max_q_pts,
            total_points=max_q_pts,
            self_critique_applied=run_self_critique,
            needs_review=needs_review,
            review_reasons=review_reasons,
            criteria_evaluation=criteria_evals,
            criteria_evaluations=criteria_evals,
            error_propagation_detected=error_prop_detected,
            affected_steps=affected_steps,
            confidence=calc_conf,
            confidence_level=conf_level,
            teacher_summary_comment=summary,
            difficulty_level=diff_rule,
            is_unsolved=is_unsolved_rule,
            hint_steps=hints_rule,
            suggested_solution=sol_rule,
        )


reasoning_agent = ReasoningGradingAgent()
