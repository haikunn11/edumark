from __future__ import annotations

from fastapi.testclient import TestClient

from backend.app.core.config import settings
from backend.app.main import app
from backend.app.models.schemas import (
    ExamRubric,
    ExtractedLine,
    ExtractedQuestion,
    LineType,
    QuestionRubric,
    RubricCriterion,
)
from backend.app.services.agent1_ocr import (
    FULL_PAGE_HANDWRITING_OCR_PROMPT,
    clean_and_normalize_math_latex,
    parse_and_validate_ocr_json,
)
from backend.app.services.agent2_grader import (
    _SCIENTIFIC_TONE_AND_LATEX_RULES,
    format_scientific_math_latex,
    reasoning_agent,
)
from backend.app.services.math_verifier import verify_question_math

client = TestClient(app)


# ==============================================================================
# 1. Version v1.3.2 & Scientific Zero-Flattery Prompt Rules
# ==============================================================================
def test_v132_01_version_and_scientific_zero_flattery_prompts(monkeypatch):
    assert settings.VERSION == "1.4.0"
    assert client.get("/health").json()["version"] == "1.4.0"
    assert client.get("/api/v1/health").json()["version"] == "1.4.0"

    # Quy tắc văn phong khoa học & cấm nịnh nọt xuất hiện rõ trong rule chung và cả 4 prompt Agent 2
    for forbidden in ("rất tốt", "xuất sắc", "tuyệt vời", "đáng khen", "khích lệ"):
        assert forbidden in _SCIENTIFIC_TONE_AND_LATEX_RULES
    assert "Đạt:" in _SCIENTIFIC_TONE_AND_LATEX_RULES
    assert "Lỗi sai:" in _SCIENTIFIC_TONE_AND_LATEX_RULES
    assert "Khắc phục:" in _SCIENTIFIC_TONE_AND_LATEX_RULES
    assert r"\frac{a}{b}" in _SCIENTIFIC_TONE_AND_LATEX_RULES
    assert r"\sqrt{2}" in _SCIENTIFIC_TONE_AND_LATEX_RULES

    q_sample = ExtractedQuestion(
        question_id="Câu 1",
        lines=[ExtractedLine(line_no=1, raw_text="2x = 6", latex="2x = 6")],
    )
    rub_sample = QuestionRubric(
        question_id="Câu 1",
        question_text="Giải PT",
        max_score=2.0,
        criteria=[RubricCriterion(criterion_id="C1", name="Giải", max_score=2.0)],
    )

    p_auto = reasoning_agent._build_auto_rubric_prompt([q_sample])
    p_rub = reasoning_agent._build_rubric_prompt(q_sample, rub_sample)
    assert "VĂN PHONG KHOA HỌC" in p_auto
    assert "CHUẨN LATEX TUYỆT ĐỐI" in p_auto
    assert "VĂN PHONG KHOA HỌC" in p_rub
    assert "CHUẨN LATEX TUYỆT ĐỐI" in p_rub
    # Không còn câu kêu gọi "khích lệ" ở yêu cầu sinh lời phê
    assert "Lời phê sư phạm chi tiết, cụ thể, khích lệ" not in p_auto
    assert "Lời phê sư phạm bằng tiếng Việt, khích lệ" not in p_rub

    # Kiểm tra prompt của _grade_auto_rubric_batch và grade_with_exam_rubric
    seen_prompts: list[str] = []

    def fake_gemini(prompt: str):
        seen_prompts.append(prompt)
        return {
            "detected_exam_title": "Đề v1.3.2",
            "questions": [
                {
                    "question_id": "Câu 1",
                    "total_points": 2.0,
                    "suggested_score": 2.0,
                    "confidence": 0.96,
                    "teacher_summary_comment": "Đúng kết quả -13/60 và sqrt(2).",
                    "criteria_evaluations": [
                        {
                            "criterion_id": "C1",
                            "name": "Tính sqrt(4/25) + 1/2",
                            "score": 2.0,
                            "max_score": 2.0,
                            "status": "passed",
                            "feedback": "Biến đổi a/b => đúng.",
                        }
                    ],
                }
            ],
        }

    monkeypatch.setattr(reasoning_agent, "api_key", "AIzaTestV132Prompt01")
    monkeypatch.setattr(reasoning_agent, "_generate_gemini_json", fake_gemini)

    reasoning_agent._grade_auto_rubric_batch([q_sample])
    reasoning_agent.grade_with_exam_rubric(
        [q_sample],
        ExamRubric(exam_id="E132", title="Đề 132", total_points=2.0, questions=[rub_sample]),
    )
    assert len(seen_prompts) == 2
    for pr in seen_prompts:
        assert "VĂN PHONG KHOA HỌC" in pr
        assert "CHUẨN LATEX TUYỆT ĐỐI" in pr

    # Prompt OCR bắt buộc dùng \frac, \sqrt, \triangle, \widehat, \parallel trong trường "latex"
    assert r"\frac{tử}{mẫu}" in FULL_PAGE_HANDWRITING_OCR_PROMPT
    assert r"\sqrt{...}" in FULL_PAGE_HANDWRITING_OCR_PROMPT
    assert r"\triangle ABC" in FULL_PAGE_HANDWRITING_OCR_PROMPT
    assert r"\widehat{ABC}" in FULL_PAGE_HANDWRITING_OCR_PROMPT
    assert r"\parallel" in FULL_PAGE_HANDWRITING_OCR_PROMPT


# ==============================================================================
# 2. format_scientific_math_latex: Conversion + Strict Protections + Idempotency
# ==============================================================================
def test_v132_02_format_scientific_math_latex_conversions_and_protections():
    # A. Chuyển đổi đầy đủ các dạng ASCII toán học sang LaTeX chuẩn
    assert format_scientific_math_latex("Phân số a/b và kết quả -13/60.") == r"Phân số $\frac{a}{b}$ và kết quả $-\frac{13}{60}$."
    assert format_scientific_math_latex("Giá trị sqrt(2) và sqrt(4/25).") == r"Giá trị $\sqrt{2}$ và $\sqrt{\frac{4}{25}}$."
    assert format_scientific_math_latex("Căn lồng sqrt(1 + sqrt(4)).") == r"Căn lồng $\sqrt{1 + \sqrt{4}}$."
    assert format_scientific_math_latex("Suy ra AB // DC và ΔAMB = ΔDMC.") == r"Suy ra $AB \parallel DC$ và $\triangle AMB$ = $\triangle DMC$."
    assert format_scientific_math_latex(r"Đổi \(a/b + sqrt(2)\) và \[x <= 3/4\].") == r"Đổi $\frac{a}{b} + \sqrt{2}$ và $$x \le \frac{3}{4}$$."
    assert format_scientific_math_latex("Từ đó => x >= 0 và x != 1.") == r"Từ đó $\Rightarrow$ x $\ge$ 0 và x $\neq$ 1."
    assert format_scientific_math_latex(r"Tập $x \in \mathbb{N}^*$ và $2 * 3 = 6$.") == r"Tập $x \in \mathbb{N}^*$ và $2 \cdot 3 = 6$."

    # B. Bảo vệ TUYỆT ĐỐI điểm số, ngày tháng, bộ đếm, tỉ lệ chữ, URL, và \frac có sẵn
    protected_samples = [
        "Đạt 0.75/1.0đ cho ý này.",
        "Tổng điểm 8/10 điểm (mức 0.5/1.5 và 1/1).",
        "Bài kiểm tra ngày 04/12/2026 (hạn ngày 25/11).",
        "Đọc trang 2/4 với 9/9 câu và 3/3 bước kiểm chứng.",
        "Chương trình Toán THCS/THPT, xét trường hợp c/g/c, phân loại Đúng/Sai, lỗi nhân/chia và dấu/số.",
        "Xem tài liệu tại https://edumark.example.com/v1/2/3/report.",
        r"Kết quả chuẩn là $\frac{1}{12}$ và $\sqrt{\frac{4}{25}}$.",
        "Vận tốc xe là 15 m/s trên đoạn đường.",
    ]
    for sample in protected_samples:
        out = format_scientific_math_latex(sample)
        assert out == sample, f"Bị sửa nhầm chuỗi cần bảo vệ:\n  IN:  {sample}\n  OUT: {out}"

    # C. Idempotency: gọi 2 lần liên tiếp cho kết quả y hệt nhau
    mixed = r"Đạt: biến đổi đúng bước 1 (0.75/1.0đ) | Lỗi sai: tính sai sqrt(4/25) => ra -13/60 thay vì 2/5, kiểm tra trang 2/4 ngày 04/12/2026, AB // DC."
    once = format_scientific_math_latex(mixed)
    twice = format_scientific_math_latex(once)
    assert once == twice
    assert r"$\sqrt{\frac{4}{25}}$" in once
    assert r"$-\frac{13}{60}$" in once
    assert r"$\frac{2}{5}$" in once
    assert r"$AB \parallel DC$" in once
    assert "0.75/1.0đ" in once
    assert "trang 2/4" in once
    assert "04/12/2026" in once


# ==============================================================================
# 3. OCR clean_and_normalize_math_latex & parse_and_validate_ocr_json
# ==============================================================================
def test_v132_03_ocr_clean_and_normalize_math_latex():
    assert clean_and_normalize_math_latex("x = -3/4 + sqrt(4/25)") == r"x = -\frac{3}{4} + \sqrt{\frac{4}{25}}"
    assert clean_and_normalize_math_latex("sqrt(2) + 11/16") == r"\sqrt{2} + \frac{11}{16}"
    # Giữ nguyên lệnh \frac sẵn có, ngày tháng, điểm số, bộ đếm
    assert clean_and_normalize_math_latex(r"\frac{x+4}{4} = \frac{1}{g}") == r"\frac{x+4}{4} = \frac{1}{g}"
    assert clean_and_normalize_math_latex("Ngày 04/12/2026 - Trang 1/2") == "Ngày 04/12/2026 - Trang 1/2"
    assert clean_and_normalize_math_latex("Điểm 0.75/1.0đ THCS/THPT") == "Điểm 0.75/1.0đ THCS/THPT"

    raw_ocr = """{
      "student_name_detected": "Phạm Minh Anh",
      "questions": [{
        "question_id": "Câu 1",
        "lines": [
          {"line_no": 1, "raw_text": "x = sqrt(4/25) - 3/4", "latex": "x = sqrt(4/25) - 3/4", "line_type": "equation", "confidence": 0.95}
        ]
      }]
    }"""
    qs = parse_and_validate_ocr_json(raw_ocr)
    assert qs[0].lines[0].latex == r"x = \sqrt{\frac{4}{25}} - \frac{3}{4}"


# ==============================================================================
# 4. Defense-in-Depth Normalization in Agent 2 Parsers, Rule Fallback & SymPy
# ==============================================================================
def test_v132_04_agent2_parsers_rules_and_math_verifier_normalize_latex():
    # A. _parse_auto_rubric_response tự động chuẩn hóa raw ASCII trong feedback/name/summary
    _, auto_res = reasoning_agent._parse_auto_rubric_response(
        {
            "detected_exam_title": "Kiểm tra Toán 7",
            "total_points": 2.0,
            "suggested_score": 1.5,
            "teacher_summary_comment": "Đạt: tính đúng sqrt(4/25) = 2/5 | Lỗi sai: rút gọn ra -3/4 => sai dấu | Khắc phục: tính lại thành 3/4.",
            "criteria_evaluations": [
                {
                    "criterion_id": "C1",
                    "name": "Tính căn sqrt(4/25) và phân số 1/2",
                    "score": 1.5,
                    "max_score": 2.0,
                    "status": "partial",
                    "feedback": "Đạt 1.5/2.0đ; sai tại -3/4 (nên là 3/4).",
                }
            ],
        },
        primary_qid="Câu 1",
    )
    assert r"$\sqrt{\frac{4}{25}}$" in auto_res.teacher_summary_comment
    assert r"$-\frac{3}{4}$" in auto_res.teacher_summary_comment
    assert r"$\Rightarrow$" in auto_res.teacher_summary_comment
    assert r"$\frac{3}{4}$" in auto_res.teacher_summary_comment
    assert r"$\sqrt{\frac{4}{25}}$" in auto_res.criteria_evaluations[0].name
    assert r"$\frac{1}{2}$" in auto_res.criteria_evaluations[0].name
    assert "1.5/2.0đ" in auto_res.criteria_evaluations[0].feedback
    assert r"$-\frac{3}{4}$" in auto_res.criteria_evaluations[0].feedback

    # B. _parse_rubric_response cũng tự động chuẩn hóa
    rub = QuestionRubric(
        question_id="Câu 2",
        question_text="Hình học",
        max_score=2.0,
        criteria=[RubricCriterion(criterion_id="C2_1", name="Chứng minh AB // DC", max_score=2.0)],
    )
    rub_res = reasoning_agent._parse_rubric_response(
        {
            "suggested_score": 2.0,
            "teacher_summary_comment": "Chứng minh đầy đủ ΔAMB = ΔDMC => AB // DC.",
            "criteria_evaluations": [
                {
                    "criterion_id": "C2_1",
                    "name": "Chứng minh AB // DC",
                    "score": 2.0,
                    "max_score": 2.0,
                    "status": "passed",
                    "feedback": "Suy ra góc so le trong => AB // DC.",
                }
            ],
        },
        rub,
    )
    assert r"$\triangle AMB$" in rub_res.teacher_summary_comment
    assert r"$AB \parallel DC$" in rub_res.teacher_summary_comment
    assert r"$AB \parallel DC$" in rub_res.criteria_evaluations[0].name

    # C. _grade_with_rules (offline fallback) KHÔNG dùng ngôn từ nịnh nọt ("rất tốt", "khích lệ"...)
    q_ok = ExtractedQuestion(
        question_id="Q1",
        lines=[
            ExtractedLine(line_no=1, raw_text="ĐKXĐ: x != 2", latex=r"x \neq 2", line_type=LineType.CONDITION),
            ExtractedLine(line_no=2, raw_text="2x = 6 <=> x = 3", latex=r"2x = 6 \Leftrightarrow x = 3", line_type=LineType.EQUATION),
            ExtractedLine(line_no=3, raw_text="Đối chiếu ĐKXĐ: x = 3 thỏa mãn. Vậy S = {3}", latex=r"S = \{3\}", line_type=LineType.CONCLUSION),
        ],
    )
    rub_ok = QuestionRubric(
        question_id="Q1",
        question_text="Giải PT",
        max_score=2.0,
        criteria=[
            RubricCriterion(criterion_id="C1_DKXD", name="ĐKXĐ", max_score=0.5),
            RubricCriterion(criterion_id="C2_BIEN_DOI", name="Biến đổi", max_score=1.0, required_logic="2x = 6 <=> x = 3"),
            RubricCriterion(criterion_id="C3_KET_LUAN", name="Kết luận", max_score=0.5, required_logic="x = 3"),
        ],
    )
    rule_res = reasoning_agent._grade_with_rules(q_ok, rub_ok)
    low_comment = rule_res.teacher_summary_comment.lower()
    for banned in ("rất tốt", "xuất sắc", "tuyệt vời", "đáng khen", "khích lệ"):
        assert banned not in low_comment

    # D. math_verifier.py định dạng LaTeX cho summary & issues khi nghiệm là phân số (vd 1/2 -> \frac{1}{2})
    q_frac_err = ExtractedQuestion(
        question_id="Câu 3",
        lines=[
            ExtractedLine(line_no=1, raw_text="2x = 1", latex="2x = 1", line_type=LineType.EQUATION),
            ExtractedLine(line_no=2, raw_text="4x = -3", latex="4x = -3", line_type=LineType.EQUATION),
        ],
    )
    mv = verify_question_math(q_frac_err)
    assert mv.invalid_transitions == 1
    assert r"$\frac{1}{2}$" in mv.summary
    assert r"$-\frac{3}{4}$" in mv.summary
    assert "biến đổi/tính toán" in mv.summary  # Không phá cụm từ ghép tiếng Việt!

    # Counter `1/1 bước` trong summary hợp lệ được bảo vệ (không biến thành \frac{1}{1})
    q_valid = ExtractedQuestion(
        question_id="Câu 4",
        lines=[
            ExtractedLine(line_no=1, raw_text="2x = 6", latex="2x = 6", line_type=LineType.EQUATION),
            ExtractedLine(line_no=2, raw_text="x = 3", latex="x = 3", line_type=LineType.EQUATION),
        ],
    )
    mv_ok = verify_question_math(q_valid)
    assert mv_ok.valid_transitions == 1
    assert "1/1 bước" in mv_ok.summary
    assert r"\frac{1}{1}" not in mv_ok.summary


def test_v132_05_concise_overall_comment():
    from backend.app.models.schemas import QuestionGradingResult
    from backend.app.services.agent2_grader import build_concise_overall_comment

    q_full = QuestionGradingResult(question_id="Câu 1a", suggested_score=1.0, total_points=1.0, teacher_summary_comment="Chi tiết câu 1a rất dài...")
    q_weak = QuestionGradingResult(question_id="Câu 2c", suggested_score=1.0, total_points=1.5, teacher_summary_comment="Chi tiết câu 2c rất dài...")

    # Fallback synthesis stays concise & never repeats per-question prose
    out_mixed = build_concise_overall_comment([q_full, q_weak], 2.0, 2.5, llm_overall="")
    assert "1/2 câu trọn điểm" in out_mixed
    assert "Câu 2c" in out_mixed
    assert "Chi tiết câu 1a" not in out_mixed
    assert "Chi tiết câu 2c" not in out_mixed

    out_perfect = build_concise_overall_comment([q_full], 1.0, 1.0, llm_overall="")
    assert "1/1 câu trọn điểm" in out_perfect

    # LLM overall_comment is normalized to standard LaTeX & kept concise
    out_llm = build_concise_overall_comment(
        [q_full, q_weak],
        2.0,
        2.5,
        llm_overall="Nắm vững phép tính phân số, nhưng cần sửa lỗi viết |x + 1/3| = -1/4 ở Câu 2c và lập luận AB // DC.",
    )
    assert r"$\frac{1}{3}$" in out_llm or r"\frac{1}{3}" in out_llm
    assert r"$AB \parallel DC$" in out_llm
    assert len(out_llm) <= 460


def test_v132_06_desktop_and_mobile_structured_feedback_layout():
    import re
    import shutil
    import subprocess

    idx_res = client.get("/")
    mob_res = client.get("/app")
    assert idx_res.status_code == 200
    assert mob_res.status_code == 200
    idx_html = idx_res.text
    mob_html = mob_res.text

    # 1. Desktop index.html MUST NOT concatenate per-question comments with ' • '
    assert ".join(' • ')" not in idx_html
    assert "allComments" not in idx_html

    # 2. Desktop index.html uses holistic overall_comment BEFORE #criteria-list + structured helpers + v1.4.0 parity
    assert "data.overall_comment" in idx_html
    assert "Nhận xét tổng quát" in idx_html
    assert "function formatStructuredFeedbackHtml" in idx_html
    assert "function formatMathTextForDisplay" in idx_html
    assert "/static/geometry-renderer.js" in idx_html
    assert "Gợi ý &amp; Hướng dẫn giải" in idx_html
    assert idx_html.index('id="ai-feedback-box"') < idx_html.index('id="criteria-list"')

    # 3. Validate syntax and structured row output in Node.js (when available)
    if shutil.which("node") is not None:
        for label, html_doc in [("index.html", idx_html), ("mobile.html", mob_html)]:
            scripts = re.findall(r"<script\b[^>]*>([\s\S]*?)</script>", html_doc, flags=re.IGNORECASE)
            inline_blocks = [s for s in scripts if s.strip()]
            assert inline_blocks, f"Expected inline <script> in {label}"
            joined_js = "\n;\n".join(inline_blocks)
            chk = subprocess.run(
                ["node", "--check", "-"],
                input=joined_js,
                text=True,
                capture_output=True,
                encoding="utf-8",
            )
            assert chk.returncode == 0, f"{label} inline JS syntax error: {chk.stderr}"

        # Extract math + structured feedback helpers directly from index.html and mobile.html
        s_idx_math = idx_html.index("function replaceBalancedSqrt(")
        e_idx_math = idx_html.index("function formatMathSnippet(")
        idx_math_block = idx_html[s_idx_math:e_idx_math]

        s_mob_math = mob_html.index("function replaceBalancedSqrt(")
        e_mob_math = mob_html.index("function hasVietnameseProse(")
        mob_math_block = mob_html[s_mob_math:e_mob_math]

        node_driver = r"""
const sample = "Đạt: giải đúng x = 23/20. | Lỗi sai: quên ĐKXĐ $|x - 1| != 0$ ở bước 2. | Khắc phục: bổ sung bước đối chiếu.";
const out = formatStructuredFeedbackHtml(sample);
if (!out.includes(">Đạt</span>") || !out.includes(">Lỗi sai</span>") || !out.includes(">Khắc phục</span>")) {
  throw new Error("Missing structured badges: " + out);
}
if (!out.includes("$\\frac{23}{20}$")) {
  throw new Error("Missing LaTeX fraction: " + out);
}
if (!/\$\|x - 1\| \\neq\s+0\$/.test(out)) {
  throw new Error("Broke absolute value |x - 1|: " + out);
}
if (out.includes(" | ")) {
  throw new Error("Left unsplit pipe separator: " + out);
}
console.log("OK");
"""
        for label, prefix, esc_def in [
            ("index.html", idx_math_block, "function escapeHtml(s){return String(s??'').replace(/[&<>\"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',\"'\":'&#39;'}[c]));}\n"),
            ("mobile.html", mob_math_block, "function mobEscapeHtml(s){return String(s??'').replace(/[&<>\"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',\"'\":'&#39;'}[c]));}\n"),
        ]:
            proc = subprocess.run(
                ["node", "-e", esc_def + prefix + "\n" + node_driver],
                text=True,
                capture_output=True,
                encoding="utf-8",
            )
            assert proc.returncode == 0, f"{label} Node check failed: {proc.stderr}\n{proc.stdout}"
            assert proc.stdout.strip() == "OK"


