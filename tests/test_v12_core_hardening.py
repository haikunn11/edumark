"""v1.2.0 — Core Python Backend Hardening Regression Tests.

Kiểm chứng các bản vá lõi chấm bài AI được hợp nhất trực tiếp vào backend Python duy nhất:
1. Sửa escape backslash LaTeX trước json.loads cho Agent 1 OCR, Agent 2 Grader và Rubric Builder
   (chống biến \\frac, \\text, \\neq, \\boxed, \\rightarrow, \\frac12 thành ký tự điều khiển ASCII \\f/\\t/\\n/\\b/\\r
   nhưng vẫn giữ nguyên xuống dòng \\n trong lời phê tiếng Việt).
2. Bảo toàn điểm suggested_score & tiêu chí trong fit_result_to_max khi LLM lược bỏ max_score/earned_points,
   đồng thời hỗ trợ alias earned_points/max_points mà không phá bất biến v0.7.1.
3. Mở rộng SymPy math_verifier hỗ trợ \\dfrac, \\tfrac, \\frac12 và căn bậc hai lồng nhau \\sqrt{...}.
"""
from __future__ import annotations

import pytest

from backend.app.models.schemas import (
    CriterionEvaluation,
    ExtractedLine,
    ExtractedQuestion,
    LineType,
    QuestionGradingResult,
    QuestionRubric,
    RubricCriterion,
)
from backend.app.services.agent1_ocr import _safe_json_loads
from backend.app.services.agent2_grader import _extract_json_dict, fit_result_to_max, reasoning_agent
from backend.app.services.math_verifier import verify_question_math
from backend.app.services.rubric_builder import _parse_rubric_json


def test_v12_01_grader_json_repairs_latex_before_json_loads_preserving_newlines():
    raw = (
        '{"suggested_score": 2.0, "total_points": 2.0, '
        '"teacher_summary_comment": "Bước 1 đúng.\\nBước 2 cần ghi rõ \\neq 2 và \\boxed{3}.", '
        '"criteria_evaluations": [{"criterion_id": "C1", "name": "Giải \\frac{x+1}{x-2} = \\frac12", '
        '"earned_points": 2.0, "max_points": 2.0, "status": "passed", '
        '"feedback": "Đúng \\text{nghiệm} \\rightarrow x = 3"}]}'
    )
    parsed = _extract_json_dict(raw)
    assert isinstance(parsed, dict)
    comment = parsed["teacher_summary_comment"]
    assert "\n" in comment  # giữ nguyên xuống dòng tiếng Việt
    assert "\\neq 2" in comment
    assert "\\boxed{3}" in comment
    assert "\x08" not in comment  # không biến \boxed thành backspace
    crit = parsed["criteria_evaluations"][0]
    assert "\\frac{x+1}{x-2}" in crit["name"]
    assert "\\frac12" in crit["name"]
    assert "\x0c" not in crit["name"]  # không biến \frac thành form-feed
    assert "\\text{nghiệm}" in crit["feedback"]
    assert "\\rightarrow" in crit["feedback"]
    assert "\t" not in crit["feedback"]
    assert "\r" not in crit["feedback"]


def test_v12_02_rubric_builder_repairs_latex_before_json_loads():
    raw = (
        '{"title": "Đề Toán 9", "grade": 9, "total_points": 10.0, "questions": ['
        '{"question_id": "Câu 1", "question_text": "Giải \\frac{x}{x-2} = 3 (x \\neq 2)", "max_score": 2.0, '
        '"criteria": [{"criterion_id": "C1_1", "name": "ĐKXĐ", "max_score": 0.5, '
        '"required_logic": "\\text{ĐKXĐ: } x \\neq 2 \\rightarrow x = 3"}]}]}'
    )
    rubric = _parse_rubric_json(raw, "Đề Toán 9", 9, 10.0)
    q1 = rubric.questions[0]
    assert "\\frac{x}{x-2}" in q1.question_text
    assert "\\neq 2" in q1.question_text
    assert "\x0c" not in q1.question_text
    assert "\\text{ĐKXĐ: }" in q1.criteria[0].required_logic
    assert "\\rightarrow" in q1.criteria[0].required_logic
    assert "\t" not in q1.criteria[0].required_logic


def test_v12_03_ocr_safe_json_loads_handles_frac12_and_nested_commands():
    raw = '{"latex": "\\frac12 + \\tfrac{3}{4} + \\textbf{kq} = \\theta_1"}'
    parsed = _safe_json_loads(raw)
    assert parsed["latex"] == "\\frac12 + \\tfrac{3}{4} + \\textbf{kq} = \\theta_1"


def test_v12_04_fit_result_to_max_preserves_score_when_criteria_omit_max_or_earned():
    # Trường hợp 1: tiêu chí bỏ trống max_score (0.0) khi quy đổi thang 10 -> 2.0
    res_missing_max = QuestionGradingResult(
        question_id="Câu 1",
        suggested_score=5.0,
        max_score=10.0,
        total_points=10.0,
        criteria_evaluation=[
            CriterionEvaluation(criterion_id="C1", score=2.5, earned_points=2.5, max_score=0.0, max_points=0.0, status="passed"),
            CriterionEvaluation(criterion_id="C2", score=2.5, earned_points=2.5, max_score=0.0, max_points=0.0, status="passed"),
        ],
    )
    fitted1 = fit_result_to_max(res_missing_max, 2.0)
    assert fitted1.max_score == 2.0
    assert fitted1.suggested_score > 0.0
    assert fitted1.suggested_score <= 2.0

    # Trường hợp 2: tiêu chí bỏ trống toàn bộ earned_points (status=passed) nhưng suggested_score=4.0/5.0
    res_missing_earned = QuestionGradingResult(
        question_id="Câu 2",
        suggested_score=4.0,
        max_score=5.0,
        total_points=5.0,
        criteria_evaluation=[
            CriterionEvaluation(criterion_id="C1", score=0.0, earned_points=0.0, max_score=2.5, max_points=2.5, status="passed"),
            CriterionEvaluation(criterion_id="C2", score=0.0, earned_points=0.0, max_score=2.5, max_points=2.5, status="partial"),
        ],
    )
    fitted2 = fit_result_to_max(res_missing_earned, 5.0)
    assert fitted2.suggested_score == pytest.approx(4.0, abs=0.02)
    assert sum(c.earned_points for c in fitted2.criteria_evaluations) == pytest.approx(4.0, abs=0.02)

    # Trường hợp 3: parse alias earned_points / max_points
    rubric = QuestionRubric(
        question_id="Câu 3",
        max_score=2.0,
        total_points=2.0,
        criteria=[RubricCriterion(criterion_id="C3_1", name="Giải đúng", max_score=2.0)],
    )
    parsed_res = reasoning_agent._parse_rubric_response(
        {"suggested_score": 2.0, "criteria_evaluations": [{"criterion_id": "C3_1", "earned_points": 1.5, "max_points": 2.0}]},
        rubric,
    )
    assert parsed_res.suggested_score == 1.5


def test_v12_05_sympy_verifier_supports_dfrac_tfrac_frac12_and_nested_sqrt():
    q = ExtractedQuestion(
        question_id="Câu 1",
        lines=[
            ExtractedLine(line_no=1, raw_text="", latex=r"\dfrac{x}{2} = \frac12", line_type=LineType.EQUATION),
            ExtractedLine(line_no=2, raw_text="", latex=r"\tfrac{x}{2} = \frac{1}{2}", line_type=LineType.EQUATION),
            ExtractedLine(line_no=3, raw_text="", latex=r"x = 1", line_type=LineType.EQUATION),
        ],
    )
    summary = verify_question_math(q)
    assert summary.equations_checked >= 2
    assert summary.invalid_transitions == 0

    q_sqrt = ExtractedQuestion(
        question_id="Câu 2",
        lines=[
            ExtractedLine(line_no=1, raw_text="", latex=r"\sqrt{7 + \sqrt{4}} = 3", line_type=LineType.EQUATION),
        ],
    )
    summary_sqrt = verify_question_math(q_sqrt)
    assert summary_sqrt.invalid_transitions == 0


def test_v12_06_oauth_popup_html_escapes_script_breakout_xss():
    """A-P0-1: OAuth popup HTML phải escape </, <!--, \\u2028, \\u2029 trong JSON nội tuyến <script>."""
    from fastapi.testclient import TestClient
    from backend.app.api.routes import _oauth_popup_html
    from backend.app.main import app

    payload_xss = "</script><script>alert(1)</script><!--\u2028\u2029"
    resp = _oauth_popup_html(False, "openrouter", error=payload_xss)
    body = resp.body.decode("utf-8")
    assert body.lower().count("</script>") == 1
    script_part = body[body.index("<script>") : body.index("</script>")]
    assert "<\\/script>" in script_part
    assert "\\u003c!--" in script_part
    assert "\u2028" not in script_part and "\u2029" not in script_part
    assert "\\u2028" in script_part and "\\u2029" in script_part
    assert "&lt;/script&gt;" in body

    client = TestClient(app)
    cb = client.get("/api/v1/auth/providers/openrouter/callback", params={"error": "</script><script>alert(1)</script>"})
    assert cb.status_code == 400
    assert cb.text.lower().count("</script>") == 1
    assert "<\\/script>" in cb.text


def test_v12_07_latex_escape_preserves_vietnamese_prose_and_supports_extended_cmds():
    """Unicode lookahead bảo toàn \\toàn bộ và bỏ bare \\nu bảo toàn \\nu = x + 1; hỗ trợ bigl/bigr/nmid/rvert/frown/textstyle."""
    raw_vn = '{"comment": "Đúng\\toàn bộ\\nu = x + 1", "latex": "x \\to 0, \\bigl(a\\bigr) \\nmid b \\rvert \\frown \\textstyle \\frac{1}{2}"}'
    parsed = _safe_json_loads(raw_vn)
    assert parsed["comment"] == "Đúng\toàn bộ\nu = x + 1"
    assert "\\to 0" in parsed["latex"]
    assert "\\bigl(a\\bigr)" in parsed["latex"]
    assert "\\nmid" in parsed["latex"]
    assert "\\rvert" in parsed["latex"]
    assert "\\frown" in parsed["latex"]
    assert "\\textstyle" in parsed["latex"]
    assert "\\frac{1}{2}" in parsed["latex"]

    # Ngay cả khi JSON không có lệnh LaTeX nào, \toàn bộ và \nu vẫn giữ nguyên tab/newline chuẩn
    raw_plain = '{"text": "Bước 1\\nu = x + 1\\toàn bộ"}'
    parsed_plain = _safe_json_loads(raw_plain)
    assert parsed_plain["text"] == "Bước 1\nu = x + 1\toàn bộ"


def test_v12_08_extract_balanced_json_skips_non_json_brackets():
    """_extract_balanced_json bỏ qua [Câu 1] trước object JSON trong Grader và Rubric Builder."""
    from backend.app.services.agent1_ocr import _extract_balanced_json

    raw_grader = 'Kết quả [Câu 1]: {"suggested_score": 8.0, "affected_steps": []} (ghi chú [xong])'
    extracted = _extract_balanced_json(raw_grader)
    assert extracted == '{"suggested_score": 8.0, "affected_steps": []}'
    parsed_grader = _extract_json_dict(raw_grader)
    assert parsed_grader == {"suggested_score": 8.0, "affected_steps": []}

    raw_rubric = (
        'Biểu điểm [Toán 7]: {"title": "Đề 7", "grade": 7, "total_points": 2.0, '
        '"questions": [{"question_id": "Câu 1", "question_text": "x + 1 = 2", "max_score": 2.0}]} [hết]'
    )
    rubric = _parse_rubric_json(raw_rubric, "Đề 7", 7, 2.0)
    assert rubric.title == "Đề 7"
    assert len(rubric.questions) == 1
    assert rubric.questions[0].question_id == "Câu 1"


def test_v12_09_reread_auth_error_fails_fast_and_gemini_client_timeout_fallback(monkeypatch):
    """401/403/API_KEY_INVALID/PERMISSION_DENIED ở reread_question_from_image phải ném GeminiAPIError ngay;
    chuỗi fallback có gemini-2.5-flash cuối cùng; build_gemini_client truyền HttpOptions(timeout=45000)."""
    from types import SimpleNamespace
    from backend.app.services import provider_auth
    from backend.app.services.agent1_ocr import GeminiAPIError, VisionOcrAgent

    agent = VisionOcrAgent(api_key="AIza-invalid-key")
    agent.active_provider_name = "gemini"
    agent.openai_api_key = ""

    calls = []

    def fake_gen(model, **kwargs):
        calls.append(model)
        raise RuntimeError("403 PERMISSION_DENIED: API_KEY_INVALID")

    fake_client = SimpleNamespace(models=SimpleNamespace(generate_content=fake_gen))
    monkeypatch.setattr(provider_auth, "build_gemini_client", lambda **kw: fake_client)

    with pytest.raises(GeminiAPIError):
        agent.reread_question_from_image(b"\xff\xd8\xff\xd9", "Câu 1")
    assert len(calls) == 1

    # Kiểm tra thứ tự fallback của Agent 2 giữ primary Gemini 3.x và có gemini-2.5-flash ở cuối
    seen_models: list[str] = []

    def fake_gen_fallback(model, **kwargs):
        seen_models.append(model)
        if model == "gemini-2.5-flash":
            return SimpleNamespace(text='{"ok": true}', usage_metadata=None)
        raise RuntimeError("429 RESOURCE_EXHAUSTED")

    orig_key = reasoning_agent.api_key
    orig_model = reasoning_agent.model_name
    monkeypatch.setattr(reasoning_agent, "api_key", "AIza-test-fallback")
    monkeypatch.setattr(reasoning_agent, "model_name", "gemini-3-flash-preview")
    monkeypatch.setattr(
        provider_auth,
        "build_gemini_client",
        lambda **kw: SimpleNamespace(models=SimpleNamespace(generate_content=fake_gen_fallback)),
    )
    res_fb = reasoning_agent._generate_gemini_json("test fallback")
    assert res_fb == {"ok": True}
    assert seen_models[0] == "gemini-3-flash-preview"
    assert seen_models.index("gemini-3.1-flash-lite") < seen_models.index("gemini-3.1-flash-lite-preview")
    assert seen_models[-1] == "gemini-2.5-flash"
    assert reasoning_agent.model_name == "gemini-3-flash-preview"
    monkeypatch.setattr(reasoning_agent, "api_key", orig_key)
    monkeypatch.setattr(reasoning_agent, "model_name", orig_model)

    # Kiểm tra build_gemini_client truyền http_options timeout=45000
    monkeypatch.undo()
    captured_client_kwargs = {}
    import google.genai as real_genai

    def fake_client_ctor(**kwargs):
        captured_client_kwargs.update(kwargs)
        return SimpleNamespace(**kwargs)

    monkeypatch.setattr(real_genai, "Client", fake_client_ctor)
    provider_auth.build_gemini_client(api_key="AIza-timeout-check")
    assert "http_options" in captured_client_kwargs
    assert captured_client_kwargs["http_options"].timeout == 45_000


def test_v12_10_rubric_max_lookup_auto_failed_and_partial_failed_fit_and_custom_rules():
    """Kiểm chứng:
    1. _parse_rubric_response dùng max_points thật của rubric khi LLM bỏ trống max_score/max_points.
    2. _parse_auto_rubric_response không gán max_c=5.0 cho tiêu chí failed thiếu max_score.
    3. fit_result_to_max phân bổ suggested_score cho các tiêu chí không failed kể cả khi có tiêu chí failed.
    4. _grade_with_rules không cho điểm tiêu chí tùy chỉnh nếu học sinh không có bước toán thực chất.
    """
    rubric = QuestionRubric(
        question_id="Câu 1",
        max_score=2.0,
        total_points=2.0,
        criteria=[
            RubricCriterion(criterion_id="C1", name="Biến đổi", max_score=1.5, max_points=1.5),
            RubricCriterion(criterion_id="C2", name="Kết luận", max_score=0.5, max_points=0.5),
        ],
    )
    parsed = reasoning_agent._parse_rubric_response(
        {
            "suggested_score": 1.75,
            "criteria_evaluations": [
                {"criterion_id": "C1", "score": 1.25, "status": "partial"},
                {"criterion_id": "UNMATCHED_ID", "score": 0.5, "status": "passed"},
            ],
        },
        rubric,
    )
    assert parsed.criteria_evaluations[0].max_points == 1.5
    assert parsed.criteria_evaluations[0].earned_points == 1.25
    assert parsed.criteria_evaluations[1].max_points == 0.5
    assert parsed.criteria_evaluations[1].earned_points == 0.5
    assert parsed.suggested_score == 1.75

    # Auto-rubric: tiêu chí failed thiếu max_score không được phồng thành 5.0 làm bẹp tiêu chí passed
    _, auto_res = reasoning_agent._parse_auto_rubric_response(
        {
            "total_points": 2.0,
            "suggested_score": 1.0,
            "criteria_evaluations": [
                {"criterion_id": "A1", "score": 1.0, "max_score": 1.0, "status": "passed"},
                {"criterion_id": "A2", "score": None, "status": "failed"},
            ],
        },
        "Câu 2",
    )
    assert auto_res.suggested_score == pytest.approx(1.0, abs=0.02)
    assert auto_res.criteria_evaluations[0].earned_points == pytest.approx(1.0, abs=0.02)
    assert auto_res.criteria_evaluations[1].earned_points == 0.0

    # fit_result_to_max với 1 passed + 1 failed đều bị LLM lược bỏ earned_points
    mixed = QuestionGradingResult(
        question_id="Câu 3",
        suggested_score=1.5,
        max_score=2.0,
        total_points=2.0,
        criteria_evaluation=[
            CriterionEvaluation(criterion_id="C1", score=0.0, earned_points=0.0, max_score=1.5, max_points=1.5, status="passed"),
            CriterionEvaluation(criterion_id="C2", score=0.0, earned_points=0.0, max_score=0.5, max_points=0.5, status="failed"),
        ],
    )
    fitted = fit_result_to_max(mixed, 2.0)
    assert fitted.suggested_score == pytest.approx(1.5, abs=0.02)
    assert fitted.criteria_evaluations[0].earned_points == pytest.approx(1.5, abs=0.02)
    assert fitted.criteria_evaluations[1].earned_points == 0.0

    # _grade_with_rules custom criterion: từ chối cho điểm khi học sinh chỉ viết lời từ chối/rỗng
    custom_rubric = QuestionRubric(
        question_id="Câu 4",
        max_score=1.0,
        total_points=1.0,
        criteria=[RubricCriterion(criterion_id="C4_CUSTOM", name="Chứng minh song song", max_score=1.0)],
    )
    q_blank = ExtractedQuestion(
        question_id="Câu 4",
        lines=[ExtractedLine(line_no=1, raw_text="Em không biết làm bài này", latex="", line_type=LineType.TEXT)],
    )
    res_blank = reasoning_agent._grade_with_rules(q_blank, custom_rubric)
    assert res_blank.suggested_score == 0.0
    assert res_blank.criteria_evaluations[0].status == "failed"
    assert res_blank.needs_review is True

    q_math = ExtractedQuestion(
        question_id="Câu 4",
        lines=[ExtractedLine(line_no=1, raw_text="Ta có a ⊥ c và b ⊥ c => a // b", latex="a \\perp c, b \\perp c \\Rightarrow a // b", line_type=LineType.EQUATION)],
    )
    res_math = reasoning_agent._grade_with_rules(q_math, custom_rubric)
    assert res_math.suggested_score == 1.0


def test_v12_11_sympy_nested_braces_shorthand_decimal_vn_sqrt_and_root_loss():
    """SymPy: cân bằng ngoặc, shorthand \\frac 10 2, \\sqrt arithmetic, thập phân vs hàng nghìn VN, và phát hiện mất nghiệm."""
    from backend.app.services.math_verifier import _latex_frac_to_ascii

    assert _latex_frac_to_ascii(r"\frac12") == "((1)/(2))"
    assert "((1)/(0))" not in _latex_frac_to_ascii(r"\frac 10 2")

    q_nested = ExtractedQuestion(
        question_id="Câu 1",
        lines=[
            ExtractedLine(line_no=1, raw_text="", latex=r"\frac{\sqrt{4}}{2} = 1", line_type=LineType.EQUATION),
            ExtractedLine(line_no=2, raw_text="", latex=r"\sqrt{\frac{9}{4}} = \frac{3}{2}", line_type=LineType.EQUATION),
            ExtractedLine(line_no=3, raw_text="", latex=r"\sqrt{9} + \sqrt{16} = 7", line_type=LineType.EQUATION),
        ],
    )
    mv_nested = verify_question_math(q_nested)
    assert mv_nested.valid_transitions == 3
    assert mv_nested.invalid_transitions == 0

    q_alg_braces = ExtractedQuestion(
        question_id="Câu 1b",
        lines=[
            ExtractedLine(line_no=1, raw_text="", latex=r"\frac{x^{2}-1}{x-1} = 3", line_type=LineType.EQUATION),
            ExtractedLine(line_no=2, raw_text="", latex=r"x + 1 = 3", line_type=LineType.EQUATION),
            ExtractedLine(line_no=3, raw_text="", latex=r"x = 2", line_type=LineType.EQUATION),
        ],
    )
    mv_alg = verify_question_math(q_alg_braces)
    assert mv_alg.equations_checked == 3
    assert mv_alg.valid_transitions == 2
    assert mv_alg.invalid_transitions == 0

    q_dec_vn = ExtractedQuestion(
        question_id="Câu 2",
        lines=[
            ExtractedLine(line_no=1, raw_text="1.125 * 8 = 9", latex="1.125 * 8 = 9", line_type=LineType.EQUATION),
            ExtractedLine(line_no=2, raw_text="250.000 * 2 = 500.000", latex="250.000 * 2 = 500.000", line_type=LineType.EQUATION),
            ExtractedLine(line_no=3, raw_text="1.250.000 * 2 = 2.500.000", latex="1.250.000 * 2 = 2.500.000", line_type=LineType.EQUATION),
        ],
    )
    mv_dec_vn = verify_question_math(q_dec_vn)
    assert mv_dec_vn.valid_transitions == 3
    assert mv_dec_vn.invalid_transitions == 0

    # Mất nghiệm (x^2 = 4 => x = 2) phải bị cảnh báo
    q_lost_root = ExtractedQuestion(
        question_id="Câu 3",
        lines=[
            ExtractedLine(line_no=1, raw_text="x^2 = 4", latex="x^2 = 4", line_type=LineType.EQUATION),
            ExtractedLine(line_no=2, raw_text="x = 2", latex="x = 2", line_type=LineType.EQUATION),
        ],
    )
    mv_lost = verify_question_math(q_lost_root)
    assert mv_lost.invalid_transitions == 1

    # Phân nhánh trường hợp (TH1 / TH2) không bị cảnh báo sai
    q_branched = ExtractedQuestion(
        question_id="Câu 3b",
        lines=[
            ExtractedLine(line_no=1, raw_text="x^2 = 4", latex="x^2 = 4", line_type=LineType.EQUATION),
            ExtractedLine(line_no=2, raw_text="TH1: x = 2", latex="x = 2", line_type=LineType.EQUATION),
            ExtractedLine(line_no=3, raw_text="TH2: x = -2", latex="x = -2", line_type=LineType.EQUATION),
        ],
    )
    mv_br = verify_question_math(q_branched)
    assert mv_br.invalid_transitions == 0


def test_v12_12_normalize_question_id_rejects_non_question_headers():
    """normalize_question_id giữ đúng mã câu hợp lệ và từ chối Học kỳ 1, Lớp 7A, Đề 1 - Câu 2, Câu 1 tính."""
    from backend.app.services.folder_reassembler import normalize_question_id

    assert normalize_question_id("Câu 1")[1] == "Câu 1"
    assert normalize_question_id("Bài 4")[1] == "Câu 4"
    assert normalize_question_id("2a")[1] == "Câu 2a"
    assert normalize_question_id("1.a")[1] == "Câu 1a"
    assert normalize_question_id("Q3")[1] == "Câu 3"

    assert normalize_question_id("Học kỳ 1")[1] == "Học kỳ 1"
    assert normalize_question_id("Lớp 7A")[1] == "Lớp 7A"
    assert normalize_question_id("Đề 1 - Câu 2")[1] != "Câu 1c"
    assert normalize_question_id("Câu 1 tính")[1] == "Câu 1"
    assert normalize_question_id("Câu 1 bài tập")[1] == "Câu 1"


def test_v12_13_gradebook_safe_token_match_formula_escape_and_lock():
    """Gradebook: 'An' không ghi đè 'Trần Minh Quân', escape công thức Excel (=, +, -, @), có _GRADEBOOK_LOCK."""
    import openpyxl
    from backend.app.core.database import db
    from backend.app.models.schemas import SubmissionGradingRecord, SubmissionStatus
    from backend.app.services import gradebook

    assert hasattr(gradebook, "_GRADEBOOK_LOCK")

    gb = gradebook.create_gradebook(
        name="Lớp Test Safe Match",
        exam_id="TOAN9_01",
        student_names=["Trần Minh Quân"],
    )
    gb_id = gb["gradebook_id"]

    rec_an = SubmissionGradingRecord(
        submission_id="sub_an_safe_01",
        exam_id="TOAN9_01",
        student_name="An",
        status=SubmissionStatus.GRADED_DRAFT,
        ai_total_score=7.5,
        final_score=7.5,
        teacher_note="Làm bài ổn",
    )
    filled_an = gradebook.fill_submission_into_gradebook(gb_id, rec_an)
    assert filled_an["match_mode"] == "appended"
    assert filled_an["filled_row_index"] == 3  # Hàng 2 là Trần Minh Quân, hàng 3 mới là An

    # Kiểm tra Excel Formula Injection escape trên tên và nhận xét, giữ nguyên điểm dạng số
    rec_inj = SubmissionGradingRecord(
        submission_id="sub_inj_01",
        exam_id="TOAN9_01",
        student_name="=CMD|' /C calc'!A0",
        status=SubmissionStatus.GRADED_DRAFT,
        ai_total_score=8.5,
        final_score=8.5,
        teacher_note="+SUM(A1:A5)",
    )
    filled_inj = gradebook.fill_submission_into_gradebook(gb_id, rec_inj)
    meta = db.get_gradebook(gb_id)
    wb = openpyxl.load_workbook(meta["file_path"])
    ws = wb.active
    # Trần Minh Quân (hàng 2) phải còn nguyên chưa bị ghi đè điểm
    assert ws.cell(row=2, column=meta["name_col"]).value == "Trần Minh Quân"
    assert ws.cell(row=2, column=meta["score_col"]).value in (None, "")
    # Dòng injection bị escape bằng dấu nháy đơn ', còn điểm vẫn là float 8.5
    inj_row = filled_inj["filled_row_index"]
    assert ws.cell(row=inj_row, column=meta["name_col"]).value == "'=CMD|' /C calc'!A0"
    assert ws.cell(row=inj_row, column=meta["note_col"]).value == "'+SUM(A1:A5)"
    assert isinstance(ws.cell(row=inj_row, column=meta["score_col"]).value, (int, float))
    assert float(ws.cell(row=inj_row, column=meta["score_col"]).value) == 8.5


def test_v12_14_student_clusterer_keeps_same_name_two_page_question_together():
    """Cùng học sinh (trùng Họ tên) viết tiếp Câu 4 sang trang 2 không bị tách thành 2 học sinh."""
    from backend.app.models.schemas import ImageQualityReport
    from backend.app.services.student_clusterer import PageProfile, cluster_pages_into_students

    def _mk(idx: int, fname: str, qids: list[str], name: str) -> PageProfile:
        return PageProfile(
            page_index=idx,
            filename=fname,
            raw_bytes=b"x",
            proc_bytes=b"x",
            saved_filename=fname,
            saved_disk_path=fname,
            quality=ImageQualityReport(),
            questions=[
                ExtractedQuestion(
                    question_id=qid,
                    student_name_detected=name,
                    lines=[ExtractedLine(line_no=1, raw_text=f"{qid} trang {idx}", latex=f"x = {idx}")],
                )
                for qid in qids
            ],
            student_name=name,
        )

    pages = [
        _mk(1, "p1.jpg", ["Câu 3", "Câu 4"], "Nguyễn Văn An"),
        _mk(2, "p2.jpg", ["Câu 4"], "Nguyễn Văn An"),
    ]
    clusters = cluster_pages_into_students(pages)
    assert len(clusters) == 1
    assert len(clusters[0][2]) == 2


def test_v12_15_regrade_submission_persists_pass34_edits_and_preserves_approved_override():
    """regrade_submission_question đồng bộ chỉnh sửa Pass 3/4 vào extracted_questions (SQLite + SymPy)
    và bảo toàn final_score đã duyệt nếu giáo viên từng ghi đè thủ công."""
    from fastapi.testclient import TestClient
    from backend.app.core.database import db
    from backend.app.main import app
    from backend.app.models.schemas import ExamRubric, SubmissionGradingRecord, SubmissionStatus

    client = TestClient(app)
    exam = ExamRubric(
        exam_id="EXAM_PASS4_TEST",
        title="Đề kiểm tra Pass 4",
        total_points=4.0,
        questions=[
            QuestionRubric(
                question_id="Câu 4a",
                question_text="Giải 2x = 6",
                max_score=2.0,
                total_points=2.0,
                criteria=[
                    RubricCriterion(criterion_id="C4A_1", name="Biến đổi", max_score=1.0, required_logic="2x = 6 <=> x = 3"),
                    RubricCriterion(criterion_id="C4A_2", name="Kết luận", max_score=1.0, required_logic="x = 3 thỏa mãn"),
                ],
            ),
            QuestionRubric(
                question_id="Câu 4b",
                question_text="Giải x + 1 = 5",
                max_score=2.0,
                total_points=2.0,
                criteria=[RubricCriterion(criterion_id="C4B_1", name="Giải đúng", max_score=2.0, required_logic="x = 4")],
            ),
        ],
    )
    db.save_exam(exam)

    # OCR chỉ gom chung câu cha 'Câu 4' (chưa có 'Câu 4a' trong extracted_questions -> Pass 4)
    rec = SubmissionGradingRecord(
        submission_id="sub_pass4_persist_01",
        exam_id="EXAM_PASS4_TEST",
        student_name="Lê Thị Mai",
        status=SubmissionStatus.GRADED_DRAFT,
        extracted_questions=[
            ExtractedQuestion(
                question_id="Câu 4",
                lines=[
                    ExtractedLine(line_no=1, raw_text="a) 2x = 8", latex="2x = 8", line_type=LineType.EQUATION),
                    ExtractedLine(line_no=2, raw_text="b) x + 1 = 5 => x = 4", latex="x + 1 = 5 \\Rightarrow x = 4", line_type=LineType.EQUATION),
                ],
            )
        ],
        question_results=[
            QuestionGradingResult(question_id="Câu 4a", suggested_score=0.5, earned_points=0.5, max_score=2.0, total_points=2.0),
            QuestionGradingResult(question_id="Câu 4b", suggested_score=2.0, earned_points=2.0, max_score=2.0, total_points=2.0),
        ],
        ai_total_score=2.5,
        total_points=4.0,
        final_score=2.5,
    )
    db.save_submission(rec)

    res = client.post(
        "/api/v1/submissions/sub_pass4_persist_01/regrade-question",
        json={
            "question_id": "Câu 4a",
            "edited_lines": [
                {"line_no": 1, "raw_text": "2x = 6 <=> x = 3", "latex": "2x = 6 \\Leftrightarrow x = 3", "line_type": "equation"},
                {"line_no": 2, "raw_text": "x = 3 thỏa mãn, S = {3}", "latex": "S = \\{3\\}", "line_type": "conclusion"},
            ],
            "run_reread_ocr": False,
        },
    )
    assert res.status_code == 200
    reloaded = db.get_submission("sub_pass4_persist_01")
    assert reloaded is not None
    q4a = next((q for q in reloaded.extracted_questions if q.question_id == "Câu 4a"), None)
    assert q4a is not None
    assert any("2x = 6" in ln.latex for ln in q4a.lines)
    assert reloaded.math_verification is not None
    assert reloaded.math_verification.equations_checked >= 2
    assert reloaded.ai_total_score == 4.0
    assert reloaded.final_score == 4.0

    # Giáo viên duyệt và ghi đè điểm thủ công final_score = 3.5 (khác ai_total_score = 4.0)
    reloaded.status = SubmissionStatus.APPROVED
    reloaded.final_score = 3.5
    db.save_submission(reloaded)

    res2 = client.post(
        "/api/v1/submissions/sub_pass4_persist_01/regrade-question",
        json={
            "question_id": "Câu 4a",
            "edited_lines": [
                {"line_no": 1, "raw_text": "2x = 8", "latex": "2x = 8", "line_type": "equation"},
            ],
            "run_reread_ocr": False,
        },
    )
    assert res2.status_code == 200
    after_approved = db.get_submission("sub_pass4_persist_01")
    assert after_approved.ai_total_score != 4.0
    assert after_approved.final_score == 3.5  # điểm duyệt thủ công được bảo toàn!
