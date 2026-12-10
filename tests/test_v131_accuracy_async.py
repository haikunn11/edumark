from __future__ import annotations

import io
import os
import sqlite3
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from backend.app.api import routes
from backend.app.core.cache import cache
from backend.app.core.config import settings
from backend.app.core.database import db
from backend.app.main import app
from backend.app.models.schemas import (
    CriterionEvaluation,
    ExamRubric,
    ExtractedLine,
    ExtractedQuestion,
    LineType,
    QuestionGradingResult,
    QuestionRubric,
    RubricCriterion,
)
from backend.app.services import provider_auth
from backend.app.services.agent1_ocr import (
    FULL_PAGE_HANDWRITING_OCR_PROMPT,
    OCRApiError,
    VisionOcrAgent,
    _is_title_only_stub,
    merge_multipage_questions,
    vision_agent,
)
from backend.app.services.agent2_grader import _allocate_quarter_points, reasoning_agent
from backend.app.services.pipeline import grading_pipeline

client = TestClient(app)


def _make_jpeg(w: int = 800, h: int = 1100, label: str = "EduMark v1.3.1") -> bytes:
    img = Image.new("RGB", (w, h), color=(250, 250, 250))
    draw = ImageDraw.Draw(img)
    draw.rectangle([30, 30, w - 30, h - 30], outline=(35, 35, 35), width=2)
    draw.text((60, 60), label, fill=(15, 15, 15))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=88)
    return buf.getvalue()


def _snapshot_sqlite_counts() -> dict[str, int]:
    tables = (
        "exams",
        "submissions",
        "batch_jobs",
        "gradebooks",
        "provider_accounts",
        "provider_auth_logs",
        "oauth_states",
        "ip_rules",
        "access_keys",
        "registered_devices",
        "access_audit_logs",
    )
    out: dict[str, int] = {}
    with db._connect() as conn:
        for t in tables:
            row = conn.execute(f"SELECT COUNT(*) AS c FROM {t}").fetchone()
            out[t] = int(row["c"]) if row else 0
    return out


def _list_tree_files(root: str) -> set[str]:
    if not os.path.isdir(root):
        return set()
    found: set[str] = set()
    for dirpath, _, filenames in os.walk(root):
        for fn in filenames:
            found.add(os.path.relpath(os.path.join(dirpath, fn), root))
    return found


@pytest.fixture(autouse=True)
def _clean_v131_state(monkeypatch):
    monkeypatch.setattr(vision_agent, "api_key", "")
    monkeypatch.setattr(vision_agent, "openai_api_key", "")
    monkeypatch.setattr(vision_agent, "openai_base_url", "")
    monkeypatch.setattr(vision_agent, "active_provider_name", "")
    monkeypatch.setattr(vision_agent, "gemini_oauth_credentials", None)
    monkeypatch.setattr(reasoning_agent, "api_key", "")
    monkeypatch.setattr(reasoning_agent, "openai_api_key", "")
    monkeypatch.setattr(reasoning_agent, "openai_base_url", "")
    monkeypatch.setattr(reasoning_agent, "active_provider_name", "")
    monkeypatch.setattr(reasoning_agent, "gemini_oauth_credentials", None)
    routes.clear_stateless_grade_jobs()
    provider_auth.clear_mobile_auth_rate_limits()
    cache.clear()
    yield
    routes.clear_stateless_grade_jobs()


# ==============================================================================
# 1. Version, Vision Model Defaults, Timeout 65s vs 45s Default & Fallback Order
# ==============================================================================
def test_v131_01_vision_defaults_timeout_fallback_and_prompt_rules(monkeypatch):
    assert settings.VERSION == "1.4.0"
    assert provider_auth.PROVIDER_PRESETS["gemini"]["default_vision_model"] == "gemini-3-flash-preview"
    assert client.get("/health").json()["version"] == "1.4.0"

    # Prompt tăng cường chống ảo giác, đọc 2 cột tách biệt, và bỏ hình/lời giải ghi "Bỏ"
    assert "2 CỘT" in FULL_PAGE_HANDWRITING_OCR_PROMPT.upper()
    assert "CỘT TRÁI" in FULL_PAGE_HANDWRITING_OCR_PROMPT.upper()
    assert "CỘT PHẢI" in FULL_PAGE_HANDWRITING_OCR_PROMPT.upper()
    assert "NGHIÊM CẤM" in FULL_PAGE_HANDWRITING_OCR_PROMPT.upper()
    assert '"Bỏ"' in FULL_PAGE_HANDWRITING_OCR_PROMPT

    p2_inst = VisionOcrAgent._build_page_instruction(2, 4)
    assert "2 cột" in p2_inst.lower()
    assert "__CONT__" in p2_inst

    # Kiểm tra timeout_ms mặc định (45_000) của build_gemini_client giữ nguyên,
    # còn caller Agent 1 (OCR, 2-Pass, L3) & Agent 2 truyền timeout_ms=65_000
    seen_timeouts: list[int | None] = []
    seen_models_ocr: list[str] = []

    def fake_build_gemini(**kw):
        seen_timeouts.append(kw.get("timeout_ms"))

        def _gen(model, contents, config):
            seen_models_ocr.append(model)
            if model == "gemini-3-flash-preview":
                raise RuntimeError("429 RESOURCE_EXHAUSTED")
            return SimpleNamespace(
                text='{"student_name_detected": "HS Test", "questions": [{"question_id": "Câu 1", "lines": [{"line_no": 1, "raw_text": "x=1", "latex": "x=1"}]}]}',
                candidates=[SimpleNamespace(finish_reason="STOP")],
                usage_metadata=SimpleNamespace(prompt_token_count=10, candidates_token_count=5, thoughts_token_count=0, total_token_count=15),
            )

        return SimpleNamespace(models=SimpleNamespace(generate_content=_gen))

    monkeypatch.setattr(provider_auth, "build_gemini_client", fake_build_gemini)
    monkeypatch.setattr(vision_agent, "api_key", "AIzaTestV131Vision0001")
    monkeypatch.setattr(vision_agent, "model_name", "gemini-3-flash-preview")

    img = _make_jpeg()
    qs = vision_agent.extract_latex(img)
    assert len(qs) == 1
    # Agent 1 fallback: gemini-3-flash-preview -> gemini-2.5-flash (KHÔNG rơi ngay xuống flash-lite!)
    assert seen_models_ocr[:2] == ["gemini-3-flash-preview", "gemini-2.5-flash"]
    assert seen_timeouts[-1] == 65_000

    # 2-Pass reread cũng dùng timeout_ms=65_000 và fallback sang gemini-2.5-flash thứ 2
    seen_models_ocr.clear()
    seen_timeouts.clear()
    reread_q, _ = vision_agent.reread_question_from_image(img, "Câu 1")
    assert reread_q is not None
    assert seen_models_ocr[:2] == ["gemini-3-flash-preview", "gemini-2.5-flash"]
    assert seen_timeouts[-1] == 65_000

    # L3 Header cũng dùng timeout_ms=65_000 và fallback sang gemini-2.5-flash thứ 2
    seen_models_ocr.clear()
    seen_timeouts.clear()
    l3_name, _, _ = vision_agent.extract_student_name_from_header(img)
    assert l3_name == "HS Test"
    assert seen_models_ocr[:2] == ["gemini-3-flash-preview", "gemini-2.5-flash"]
    assert seen_timeouts[-1] == 65_000

    # Agent 2 Reasoning cũng truyền timeout_ms=65_000 (nhưng vẫn giữ gemini-2.5-flash cuối cùng!)
    seen_timeouts.clear()
    seen_models_agent2: list[str] = []

    def fake_build_gemini_a2(**kw):
        seen_timeouts.append(kw.get("timeout_ms"))

        def _gen(model, contents, config):
            seen_models_agent2.append(model)
            if model != "gemini-2.5-flash":
                raise RuntimeError("503 overloaded")
            return SimpleNamespace(text='{"ok": true}', usage_metadata=None)

        return SimpleNamespace(models=SimpleNamespace(generate_content=_gen))

    monkeypatch.setattr(provider_auth, "build_gemini_client", fake_build_gemini_a2)
    monkeypatch.setattr(reasoning_agent, "api_key", "AIzaTestV131Grader0001")
    res_a2 = reasoning_agent._generate_gemini_json("test")
    assert res_a2 == {"ok": True}
    assert seen_timeouts[-1] == 65_000
    assert seen_models_agent2[-1] == "gemini-2.5-flash"


# ==============================================================================
# 2. Same-Page Bare a)/b) Promotion + Phantom Title-Only Stub Pruning
# ==============================================================================
def test_v131_02_same_page_subletter_promotion_and_phantom_stub_pruning():
    # A. Trang 1: "Bài 2" (stub chỉ có tiêu đề) đứng trên 2 cột bare "a" và "b"
    p1_qs = [
        ExtractedQuestion(
            question_id="Bài 2",
            student_name_detected="Nguyễn Minh Khôi",
            student_class_detected="7A1",
            lines=[ExtractedLine(line_no=1, raw_text="Bài 2 (2đ):", latex="Bài 2 (2đ):", line_type=LineType.TEXT)],
        ),
        ExtractedQuestion(
            question_id="a",
            lines=[ExtractedLine(line_no=1, raw_text="2x + 1 = 5", latex="2x + 1 = 5")],
        ),
        ExtractedQuestion(
            question_id="b",
            lines=[ExtractedLine(line_no=1, raw_text="3x - 2 = 7", latex="3x - 2 = 7")],
        ),
    ]
    merged_p1 = merge_multipage_questions([(1, "p01.jpg", p1_qs)])
    assert [q.question_id for q in merged_p1] == ["Câu 2a", "Câu 2b"]
    # Metadata Trang 1 từ stub đã xóa PHẢI được giữ lại trên câu sống đầu tiên
    assert merged_p1[0].student_name_detected == "Nguyễn Minh Khôi"
    assert merged_p1[0].student_class_detected == "7A1"

    # B. Trang 3 cuối trang ghi "Bài 3" (stub), Trang 4 sang đầu trang làm bare a) và b)
    p3 = [
        ExtractedQuestion(
            question_id="Câu 2",
            lines=[ExtractedLine(line_no=1, raw_text="x = 4", latex="x = 4")],
        ),
        ExtractedQuestion(
            question_id="Bài 3",
            lines=[ExtractedLine(line_no=1, raw_text="Bài 3", latex="Bài 3", line_type=LineType.TEXT)],
        ),
    ]
    p4 = [
        ExtractedQuestion(
            question_id="a)",
            lines=[ExtractedLine(line_no=1, raw_text="y + 1 = 2", latex="y + 1 = 2")],
        ),
        ExtractedQuestion(
            question_id="b)",
            lines=[ExtractedLine(line_no=1, raw_text="y - 3 = 0", latex="y - 3 = 0")],
        ),
    ]
    merged_cross = merge_multipage_questions([(1, "p03.jpg", p3), (2, "p04.jpg", p4)])
    assert [q.question_id for q in merged_cross] == ["Câu 2", "Câu 3a", "Câu 3b"]

    # C. Trang 3 ghi "Bài 3" (stub), nhưng Trang 4 là __CONT__ chứa lời giải -> nối vào Câu 3 và KHÔNG bị xóa!
    p4_cont = [
        ExtractedQuestion(
            question_id="__CONT__",
            lines=[
                ExtractedLine(line_no=1, raw_text="2x = 6", latex="2x = 6"),
                ExtractedLine(line_no=2, raw_text="x = 3", latex="x = 3"),
            ],
        )
    ]
    merged_cont = merge_multipage_questions([(1, "p03.jpg", p3), (2, "p04.jpg", p4_cont)])
    assert [q.question_id for q in merged_cont] == ["Câu 2", "Câu 3"]
    assert len(merged_cont[1].lines) == 3

    # D. Giấy trắng chỉ có đúng 1 khối "Bài 1" -> KHÔNG xóa sạch thành []
    sole_stub = [
        ExtractedQuestion(
            question_id="Bài 1",
            lines=[ExtractedLine(line_no=1, raw_text="Bài 1", latex="Bài 1", line_type=LineType.TEXT)],
        )
    ]
    merged_sole = merge_multipage_questions([(1, "p01.jpg", sole_stub)])
    assert len(merged_sole) == 1 and merged_sole[0].question_id == "Câu 1"

    # E. Lời chứng minh hình học thuần văn bản KHÔNG bị nhầm là stub tiêu đề
    geo_proof = ExtractedQuestion(
        question_id="Câu 4",
        lines=[
            ExtractedLine(line_no=1, raw_text="Ta có tam giác ABC cân tại A", latex="", line_type=LineType.TEXT),
            ExtractedLine(line_no=2, raw_text="Suy ra góc B bằng góc C", latex="", line_type=LineType.TEXT),
        ],
    )
    assert _is_title_only_stub(geo_proof) is False


# ==============================================================================
# 3. 2-Pass Forensic OCR in pipeline.py (priority, <=2 cap, >8 skip, guards, safety)
# ==============================================================================
def test_v131_03_pipeline_2pass_forensic_ocr_priority_guards_and_safety(monkeypatch):
    monkeypatch.setattr(vision_agent, "api_key", "AIzaLivePipeline2Pass01")
    monkeypatch.setattr(reasoning_agent, "api_key", "AIzaLivePipeline2Pass01")

    img1 = _make_jpeg(label="Page 1")
    img2 = _make_jpeg(label="Page 2")

    # 4 câu đủ điều kiện:
    # - Câu 1: cross-page (p01 + p02) -> PHẢI bị bỏ qua!
    # - Câu 2a: SymPy invalid_transitions > 0 (Priority 1) -> ĐƯỢC CHỌN #1
    # - Câu 2b: điểm thấp (< 50%) có >= 2 dòng PT (Priority 2) -> ĐƯỢC CHỌN #2 (bản 2-Pass trả bản cụt -> bị từ chối!)
    # - Câu 3: has_unclear=True (Priority 3) -> vượt trần cap <=2 -> KHÔNG gọi!
    def fake_extract_mp(pages_bytes, **kw):
        cb = kw.get("progress_callback")
        if cb:
            cb(1, 2)
            cb(2, 2)
        return [
            ExtractedQuestion(
                question_id="Câu 1",
                student_name_detected="Trần Gia Huy",
                source_files=["p01.jpg", "p02.jpg"],
                has_unclear=True,
                lines=[
                    ExtractedLine(line_no=1, page_no=1, source_file="p01.jpg", raw_text="2x = 6", latex="2x = 6"),
                    ExtractedLine(line_no=2, page_no=2, source_file="p02.jpg", raw_text="x = 99", latex="x = 99"),
                ],
            ),
            ExtractedQuestion(
                question_id="Câu 2a",
                source_files=["p01.jpg"],
                lines=[
                    ExtractedLine(line_no=1, page_no=1, source_file="p01.jpg", raw_text="x + 2 = 5", latex="x + 2 = 5"),
                    ExtractedLine(line_no=2, page_no=1, source_file="p01.jpg", raw_text="x = 7", latex="x = 7"),
                ],
            ),
            ExtractedQuestion(
                question_id="Câu 2b",
                source_files=["p02.jpg"],
                lines=[
                    ExtractedLine(line_no=1, page_no=2, source_file="p02.jpg", raw_text="3x = 12", latex="3x = 12"),
                    ExtractedLine(line_no=2, page_no=2, source_file="p02.jpg", raw_text="x = 4", latex="x = 4"),
                    ExtractedLine(line_no=3, page_no=2, source_file="p02.jpg", raw_text="Vậy x = 4", latex="x = 4", line_type=LineType.CONCLUSION),
                ],
            ),
            ExtractedQuestion(
                question_id="Câu 3",
                source_files=["p02.jpg"],
                has_unclear=True,
                confidence=0.65,
                lines=[
                    ExtractedLine(line_no=1, page_no=2, source_file="p02.jpg", raw_text="y = 1", latex="y = 1", unclear=True, confidence=0.65),
                ],
            ),
        ]

    def fake_multi_grade(qs, mv_map=None, **kw):
        return "Đề 2-pass", [
            QuestionGradingResult(
                question_id="Câu 1",
                suggested_score=0.5,
                max_score=2.5,
                total_points=2.5,
                criteria_evaluations=[CriterionEvaluation(criterion_id="C1", name="G", score=0.5, max_score=2.5, status="partial")],
            ),
            QuestionGradingResult(
                question_id="Câu 2a",
                suggested_score=0.5,
                max_score=2.5,
                total_points=2.5,
                criteria_evaluations=[CriterionEvaluation(criterion_id="C2A", name="G", score=0.5, max_score=2.5, status="partial")],
            ),
            QuestionGradingResult(
                question_id="Câu 2b",
                suggested_score=0.5,
                max_score=2.5,
                total_points=2.5,
                criteria_evaluations=[CriterionEvaluation(criterion_id="C2B", name="G", score=0.5, max_score=2.5, status="partial")],
            ),
            QuestionGradingResult(
                question_id="Câu 3",
                suggested_score=2.0,
                max_score=2.5,
                total_points=2.5,
                criteria_evaluations=[CriterionEvaluation(criterion_id="C3", name="G", score=2.0, max_score=2.5, status="passed")],
            ),
        ]

    reread_seen: list[str] = []

    def fake_reread(image_bytes, question_id, **kw):
        reread_seen.append(question_id)
        if question_id == "Câu 2a":
            # Sửa lại OCR từ x = 7 thành x = 3 (đủ dòng) -> PHẢI chấm lại và nâng điểm!
            return (
                ExtractedQuestion(
                    question_id="Câu 2a",
                    lines=[
                        ExtractedLine(line_no=1, raw_text="x + 2 = 5", latex="x + 2 = 5"),
                        ExtractedLine(line_no=2, raw_text="x = 3", latex="x = 3"),
                    ],
                ),
                {"provider": "gemini", "model": "gemini-3-flash-preview", "input_tokens": 50, "output_tokens": 20, "thinking_tokens": 0, "total_tokens": 70},
            )
        if question_id == "Câu 2b":
            # Cố tình trả bản cụt chỉ 1/3 dòng (< len//2 = 1 -> wait 3//2 = 1 so return 0 lines? Let's test 4 lines -> 1 line < 2)
            return None, {"provider": "gemini", "model": "gemini-3-flash-preview", "input_tokens": 20, "output_tokens": 5, "thinking_tokens": 0, "total_tokens": 25}
        return None, {}

    regraded_qids: list[str] = []

    def fake_single_auto_regrade(q, math_verification=None):
        regraded_qids.append(q.question_id)
        # Trả thang 10.0 -> pipeline PHẢI fit_result_to_max về 2.5đ!
        return "Đề 2-pass", QuestionGradingResult(
            question_id=q.question_id,
            suggested_score=10.0,
            max_score=10.0,
            total_points=10.0,
            criteria_evaluations=[CriterionEvaluation(criterion_id="R1", name="Đúng hoàn toàn", score=10.0, max_score=10.0, status="passed")],
        )

    monkeypatch.setattr(vision_agent, "extract_latex_multipage", fake_extract_mp)
    monkeypatch.setattr(vision_agent, "reread_question_from_image", fake_reread)
    monkeypatch.setattr(reasoning_agent, "grade_auto_rubric_multi", fake_multi_grade)
    monkeypatch.setattr(reasoning_agent, "grade_auto_rubric", fake_single_auto_regrade)

    stages_seen: list[str] = []
    rec = grading_pipeline.process_multipage_submission(
        [img1, img2],
        routes.get_auto_rubric(),
        student_name="",
        persist=False,
        page_filenames=["p01.jpg", "p02.jpg"],
        progress_callback=lambda st, pct, det, dp, tp: stages_seen.append(st),
    )

    assert sorted(reread_seen) == ["Câu 2a", "Câu 2b"]  # Câu 1 (cross-page) & Câu 3 (>cap 2) bị bỏ qua!
    assert regraded_qids == ["Câu 2a"]
    by_qid = {qr.question_id: qr for qr in rec.question_results}
    assert by_qid["Câu 2a"].total_points == 2.5
    assert by_qid["Câu 2a"].suggested_score == 2.5  # fit_result_to_max từ 10.0 về 2.5!
    assert rec.ai_total_score == 5.5  # 0.5 + 2.5 + 0.5 + 2.0
    q2a = next(q for q in rec.extracted_questions if q.question_id == "Câu 2a")
    assert q2a.lines[1].latex == "x = 3"
    assert any("2-pass OCR" in w for w in q2a.ocr_warnings)
    assert "forensic_pass2" in stages_seen and stages_seen[-1] == "done"

    # Kiểm chứng guard chống bản cụt (< old_lines // 2) & chống crash khi 2-pass ném exception
    def fake_extract_4lines(pages_bytes, **kw):
        return [
            ExtractedQuestion(
                question_id="Câu 1",
                source_files=["p01.jpg"],
                lines=[
                    ExtractedLine(line_no=i, page_no=1, source_file="p01.jpg", raw_text=f"x + {i} = {i+1}", latex=f"x + {i} = {i+1}")
                    for i in range(1, 5)
                ],
            )
        ]

    monkeypatch.setattr(vision_agent, "extract_latex", lambda *a, **kw: fake_extract_4lines(None))
    monkeypatch.setattr(
        reasoning_agent,
        "grade_auto_rubric",
        lambda q, math_verification=None: (
            "Đề 1 câu",
            QuestionGradingResult(
                question_id="Câu 1",
                suggested_score=2.0,
                max_score=10.0,
                total_points=10.0,
                criteria_evaluations=[CriterionEvaluation(criterion_id="C1", name="G", score=2.0, max_score=10.0, status="partial")],
            ),
        ),
    )
    # 2-Pass trả chỉ 1 dòng (< 4 // 2 = 2) -> PHẢI giữ nguyên 4 dòng gốc!
    monkeypatch.setattr(
        vision_agent,
        "reread_question_from_image",
        lambda **kw: (
            ExtractedQuestion(question_id="Câu 1", lines=[ExtractedLine(line_no=1, raw_text="x = 9", latex="x = 9")]),
            {},
        ),
    )
    rec_trunc = grading_pipeline.process_submission(img1, routes.get_auto_rubric(), student_name="HS Guard", persist=False)
    assert len(rec_trunc.extracted_questions[0].lines) == 4

    # 2-Pass ném lỗi đột ngột -> submission VẪN hoàn tất bình thường!
    monkeypatch.setattr(vision_agent, "reread_question_from_image", lambda **kw: (_ for _ in ()).throw(RuntimeError("2pass timeout")))
    rec_safe = grading_pipeline.process_submission(img1, routes.get_auto_rubric(), student_name="HS Safe", persist=False)
    assert rec_safe.ai_total_score == 2.0

    # > 8 trang -> bỏ qua hoàn toàn 2-Pass OCR
    reread_over8: list[str] = []
    monkeypatch.setattr(vision_agent, "reread_question_from_image", lambda **kw: (reread_over8.append("hit"), (None, {}))[1])
    monkeypatch.setattr(vision_agent, "extract_latex_multipage", fake_extract_mp)
    grading_pipeline.process_multipage_submission([img1] * 9, routes.get_auto_rubric(), student_name="HS 9P", persist=False)
    assert reread_over8 == []


# ==============================================================================
# 4. Agent 2 Quarter-Point (0.25đ) Allocation, <=12 Single-Call & Prompt Rules
# ==============================================================================
def test_v131_04_agent2_quarter_point_allocation_12q_and_prompts(monkeypatch):
    # Hamilton integer quarter-point allocation: exact sum & zero ugly .33/.67 fractions
    assert _allocate_quarter_points([8.0, 6.0], 10.0) == [5.75, 4.25]
    assert _allocate_quarter_points([1.0, 1.0, 1.0], 10.0) == [3.5, 3.25, 3.25]
    alloc14 = _allocate_quarter_points([1.0] * 14, 10.0)
    assert round(sum(alloc14), 2) == 10.0
    assert all(abs(x * 4 - round(x * 4)) < 1e-6 for x in alloc14)

    # Kiểm tra grade_with_exam_rubric dùng ngưỡng <=12 (1 call) và >12 (chunk_size=8)
    prompts_seen: list[str] = []

    def fake_gemini_rubric(prompt: str):
        prompts_seen.append(prompt)
        import re as _re
        qids = _re.findall(r"=== (Câu \d+) \(Tối đa:", prompt)
        return {
            "questions": [
                {
                    "question_id": qid,
                    "total_points": 0.5,
                    "suggested_score": 0.5,
                    "confidence": 0.95,
                    "criteria_evaluations": [
                        {"criterion_id": f"{qid}_C1", "name": "Đúng", "score": 0.5, "max_score": 0.5, "status": "passed"}
                    ],
                }
                for qid in qids
            ]
        }

    monkeypatch.setattr(reasoning_agent, "api_key", "AIzaFakeGraderRubric12Q")
    monkeypatch.setattr(reasoning_agent, "_generate_gemini_json", fake_gemini_rubric)

    def _make_rubric_and_qs(n: int):
        rqs = [
            QuestionRubric(
                question_id=f"Câu {i}",
                question_text=f"Giải câu {i}",
                max_score=0.5,
                criteria=[RubricCriterion(criterion_id=f"Câu {i}_C1", name="Giải", max_score=0.5)],
            )
            for i in range(1, n + 1)
        ]
        sqs = [
            ExtractedQuestion(
                question_id=f"Câu {i}",
                lines=[ExtractedLine(line_no=1, raw_text=f"x = {i}", latex=f"x = {i}")],
            )
            for i in range(1, n + 1)
        ]
        return ExamRubric(exam_id=f"E{n}", title=f"Đề {n}", total_points=0.5 * n, questions=rqs), sqs

    rub12, sqs12 = _make_rubric_and_qs(12)
    res12, _ = reasoning_agent.grade_with_exam_rubric(sqs12, rub12)
    assert len(prompts_seen) == 1
    assert len(res12) == 12
    assert "0.25" in prompts_seen[0]
    assert "|A| = -k" in prompts_seen[0]
    assert '"Bỏ"' in prompts_seen[0]

    prompts_seen.clear()
    rub14, sqs14 = _make_rubric_and_qs(14)
    res14, _ = reasoning_agent.grade_with_exam_rubric(sqs14, rub14)
    assert len(prompts_seen) == 2  # 8 + 6
    assert len(res14) == 14


# ==============================================================================
# 5. OpenRouter 402 Credits Error -> E_CREDITS_402 + Actionable Vietnamese Hint
# ==============================================================================
def test_v131_05_openrouter_402_friendly_error_and_probe(monkeypatch):
    before_db = _snapshot_sqlite_counts()

    def fake_oai_402(**kw):
        def _boom(**ckw):
            raise RuntimeError("Error code: 402 - {'error': {'message': 'Insufficient credits. This account never purchased credits.'}}")

        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=_boom)))

    monkeypatch.setattr(provider_auth, "build_openai_client", fake_oai_402)

    r_test = client.post(
        "/api/v1/auth/mobile/test",
        json={
            "provider": "openrouter",
            "auth_type": "api_key",
            "api_key": "sk-or-v1-zero-credit-secret-9999",
            "vision_model": "google/gemini-2.5-flash",
        },
    )
    assert r_test.status_code == 200
    body = r_test.json()
    assert body["ok"] is False
    assert body["error_code"] == "E_CREDITS_402"
    assert ":free" in body["message"]
    assert "Google AI Studio" in body["message"]
    assert "sk-or-v1-zero-credit-secret-9999" not in body["message"]
    assert _snapshot_sqlite_counts() == before_db

    # OCR gọi OpenRouter 402 phải fail-fast (1 lần, không retry 3 lần) với error_code == E_CREDITS_402
    call_count = {"n": 0}

    def fake_oai_402_count(**kw):
        def _boom(**ckw):
            call_count["n"] += 1
            raise RuntimeError("402 This request requires more credits")

        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=_boom)))

    monkeypatch.setattr(provider_auth, "build_openai_client", fake_oai_402_count)
    cfg = provider_auth.AIProviderConfig(
        provider="openrouter",
        protocol="openai_compatible",
        auth_type="api_key",
        api_key="sk-or-v1-test-ocr-402",
        base_url="https://openrouter.ai/api/v1",
        vision_model="google/gemini-2.5-flash",
        reasoning_model="google/gemini-2.5-flash",
    )
    with provider_auth.ai_request_scope(cfg):
        with pytest.raises(OCRApiError) as exc_info:
            vision_agent.extract_latex(_make_jpeg())
    assert exc_info.value.error_code == "E_CREDITS_402"
    assert call_count["n"] == 1


# ==============================================================================
# 6. Stateless RAM Async Grading Jobs: Lifecycle, Auth, Cancel, ContextVar & 0 I/O
# ==============================================================================
def test_v131_06_async_grading_jobs_full_lifecycle_and_zero_io(monkeypatch):
    data_dir = os.path.dirname(os.path.abspath(settings.UPLOAD_DIR))
    outputs_dir = os.path.join(data_dir, "outputs")
    before_db = _snapshot_sqlite_counts()
    before_sub_mem = set(routes.SUBMISSION_DB.keys())
    before_uploads = _list_tree_files(settings.UPLOAD_DIR)
    before_outputs = _list_tree_files(outputs_dir)

    gate_enter = threading.Event()
    gate_release = threading.Event()
    observed_ctx_keys: list[str] = []

    def fake_gemini_gated(api_key="", **kw):
        def _gen(model, contents, config):
            observed_ctx_keys.append(api_key)
            is_ocr = any(not isinstance(c, str) for c in contents)
            if is_ocr:
                gate_enter.set()
                gate_release.wait(timeout=5.0)
                txt = '{"student_name_detected": "Lê Thảo My", "questions": [{"question_id": "Câu 1", "lines": [{"line_no": 1, "raw_text": "2x = 6", "latex": "2x = 6"}, {"line_no": 2, "raw_text": "x = 3", "latex": "x = 3"}]}]}'
            else:
                txt = '{"detected_exam_title": "Đề Async", "total_points": 10.0, "suggested_score": 10.0, "confidence": 0.96, "criteria_evaluations": [{"criterion_id": "C1", "name": "Đúng", "score": 10.0, "max_score": 10.0, "status": "passed"}]}'
            return SimpleNamespace(
                text=txt,
                candidates=[SimpleNamespace(finish_reason="STOP")],
                usage_metadata=SimpleNamespace(prompt_token_count=40, candidates_token_count=20, thoughts_token_count=0, total_token_count=60),
            )

        return SimpleNamespace(models=SimpleNamespace(generate_content=_gen))

    monkeypatch.setattr(provider_auth, "build_gemini_client", fake_gemini_gated)

    img1 = _make_jpeg(label="Async P1")
    img2 = _make_jpeg(label="Async P2")
    user_secret = "AIzaAsyncBgWorkerSecret123456"

    # A. POST /submissions/grade-multipage-async -> HTTP 202
    r_start = client.post(
        "/api/v1/submissions/grade-multipage-async",
        files=[
            ("files", ("p01.jpg", img1, "image/jpeg")),
            ("files", ("p02.jpg", img2, "image/jpeg")),
        ],
        data={"exam_id": "AUTO", "student_name": "", "persist": "false"},
        headers={
            "X-User-AI-Provider": "gemini",
            "X-User-AI-Auth-Type": "api_key",
            "X-User-AI-Key": user_secret,
            "X-User-AI-Vision-Model": "gemini-3-flash-preview",
            "X-User-AI-Reasoning-Model": "gemini-3-flash-preview",
        },
    )
    assert r_start.status_code == 202, r_start.text
    assert r_start.headers.get("cache-control") == "no-store"
    sdata = r_start.json()
    job_id = sdata["job_id"]
    job_secret = sdata["job_secret"]
    assert job_id.startswith("job_")
    assert len(job_secret) >= 16
    assert sdata["mode"] == "single"
    assert sdata["eta_seconds"] >= 2
    assert sdata["total_pages"] == 2
    # Đảm bảo secret thô & ảnh thô KHÔNG lưu trực tiếp trong dict RAM job
    raw_entry = routes._STATELESS_GRADE_JOBS[job_id]
    assert raw_entry["secret_hash"] != job_secret
    assert "job_secret" not in raw_entry
    assert "pages_bytes" not in raw_entry

    # Đợi worker vào bước OCR để kiểm tra trạng thái đang chạy
    assert gate_enter.wait(timeout=5.0), "Background async worker did not start OCR"

    # Sai X-Job-Secret -> 403 KHÔNG xóa job (tối đa 4 lần sai vẫn còn sống)
    r_bad = client.get(f"/api/v1/submissions/jobs/{job_id}", headers={"X-Job-Secret": "wrong-secret"})
    assert r_bad.status_code == 403
    assert job_id in routes._STATELESS_GRADE_JOBS

    # Poll đúng X-Job-Secret khi đang chạy -> 200 với eta_seconds >= 2
    r_poll = client.get(f"/api/v1/submissions/jobs/{job_id}", headers={"X-Job-Secret": job_secret})
    assert r_poll.status_code == 200
    pdata = r_poll.json()
    assert pdata["status"] in ("queued", "running")
    assert pdata["eta_seconds"] >= 2
    assert pdata["total_pages"] == 2

    # Claim khi đang chạy -> 202 (KHÔNG pop!)
    r_early = client.post(f"/api/v1/submissions/jobs/{job_id}/claim", json={"job_secret": job_secret})
    assert r_early.status_code == 202
    assert job_id in routes._STATELESS_GRADE_JOBS

    # Cho phép worker hoàn tất
    gate_release.set()
    final_poll = None
    for _ in range(80):
        rp = client.get(f"/api/v1/submissions/jobs/{job_id}", headers={"X-Job-Secret": job_secret})
        assert rp.status_code == 200
        if rp.json()["status"] == "completed":
            final_poll = rp.json()
            break
        time.sleep(0.05)
    assert final_poll is not None, "Async single job did not complete in time"
    assert final_poll["progress_pct"] == 100
    assert final_poll["eta_seconds"] == 0

    # Claim thành công -> 200 + Cache-Control: no-store + pop ngay -> gọi lại 404!
    r_claim = client.post(f"/api/v1/submissions/jobs/{job_id}/claim", json={"job_secret": job_secret})
    assert r_claim.status_code == 200
    assert r_claim.headers.get("cache-control") == "no-store"
    cdata = r_claim.json()
    assert cdata["status"] == "completed"
    assert cdata["mode"] == "single"
    assert cdata["result"]["student_name"] == "Lê Thảo My"
    assert cdata["result"]["ai_total_score"] == 10.0
    assert cdata["result"]["page_files"] == ["p01.jpg", "p02.jpg"]
    assert client.post(f"/api/v1/submissions/jobs/{job_id}/claim", json={"job_secret": job_secret}).status_code == 404

    # ContextVar từ X-User-AI-Key ĐÃ được bảo toàn sang worker thread sau khi 202 trả về, global không đổi
    assert observed_ctx_keys and all(k == user_secret for k in observed_ctx_keys)
    assert vision_agent.api_key == ""
    assert reasoning_agent.api_key == ""

    # B. POST /submissions/grade-folder-smart-upload-async (Chế độ Cả lớp) -> 202 -> completed -> claim
    monkeypatch.setattr(provider_auth, "build_gemini_client", lambda **kw: (_ for _ in ()).throw(AssertionError("should not call gemini in mock")))
    r_cls = client.post(
        "/api/v1/submissions/grade-folder-smart-upload-async",
        files=[
            ("files", ("c01.jpg", img1, "image/jpeg")),
            ("files", ("c02.jpg", img2, "image/jpeg")),
        ],
        data={"exam_id": "AUTO", "persist": "false"},
    )
    assert r_cls.status_code == 202, r_cls.text
    cls_start = r_cls.json()
    assert cls_start["mode"] == "class"
    cls_jid, cls_sec = cls_start["job_id"], cls_start["job_secret"]
    for _ in range(80):
        rp = client.get(f"/api/v1/submissions/jobs/{cls_jid}", headers={"X-Job-Secret": cls_sec})
        if rp.status_code == 200 and rp.json()["status"] == "completed":
            break
        time.sleep(0.05)
    r_cls_claim = client.post(f"/api/v1/submissions/jobs/{cls_jid}/claim", json={"job_secret": cls_sec})
    assert r_cls_claim.status_code == 200
    assert r_cls_claim.json()["status"] == "completed"
    assert r_cls_claim.json()["mode"] == "class"
    assert r_cls_claim.json()["result"]["total_images_scanned"] == 2

    # C. Brute-force 5 lần sai secret -> tự hủy slot (lần 6 trả 404) & DELETE cancel
    r_bf = client.post(
        "/api/v1/submissions/grade-multipage-async",
        files=[("files", ("p01.jpg", img1, "image/jpeg"))],
        data={"exam_id": "AUTO", "persist": "false"},
    )
    bf_jid = r_bf.json()["job_id"]
    for _ in range(5):
        assert client.get(f"/api/v1/submissions/jobs/{bf_jid}", headers={"X-Job-Secret": "bad"}).status_code == 403
    assert client.get(f"/api/v1/submissions/jobs/{bf_jid}", headers={"X-Job-Secret": "bad"}).status_code == 404

    r_del_start = client.post(
        "/api/v1/submissions/grade-multipage-async",
        files=[("files", ("p01.jpg", img1, "image/jpeg"))],
        data={"exam_id": "AUTO", "persist": "false"},
    )
    del_jid, del_sec = r_del_start.json()["job_id"], r_del_start.json()["job_secret"]
    r_del = client.delete(f"/api/v1/submissions/jobs/{del_jid}", headers={"X-Job-Secret": del_sec})
    assert r_del.status_code == 200
    assert client.get(f"/api/v1/submissions/jobs/{del_jid}", headers={"X-Job-Secret": del_sec}).status_code == 404

    # D. Lỗi provider trong async worker -> redact raw API key & trả E_CREDITS_402 khi gặp 402
    leak_secret = "sk-or-v1-LEAK-CHECK-SECRET-99999"

    def fake_oai_leak(**kw):
        def _boom(**ckw):
            raise RuntimeError(f"402 Insufficient credits for key {leak_secret}")

        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=_boom)))

    monkeypatch.setattr(provider_auth, "build_openai_client", fake_oai_leak)
    r_err_start = client.post(
        "/api/v1/submissions/grade-multipage-async",
        files=[("files", ("p01.jpg", img1, "image/jpeg"))],
        data={"exam_id": "AUTO", "persist": "false"},
        headers={
            "X-User-AI-Provider": "openrouter",
            "X-User-AI-Auth-Type": "api_key",
            "X-User-AI-Key": leak_secret,
            "X-User-AI-Vision-Model": "google/gemini-2.5-flash",
        },
    )
    assert r_err_start.status_code == 202
    ejid, esec = r_err_start.json()["job_id"], r_err_start.json()["job_secret"]
    for _ in range(80):
        rp = client.get(f"/api/v1/submissions/jobs/{ejid}", headers={"X-Job-Secret": esec})
        if rp.status_code == 200 and rp.json()["status"] == "failed":
            break
        time.sleep(0.05)
    r_err_claim = client.post(f"/api/v1/submissions/jobs/{ejid}/claim", json={"job_secret": esec})
    assert r_err_claim.status_code == 200
    ec = r_err_claim.json()
    assert ec["status"] == "failed"
    assert ec["error_code"] == "E_CREDITS_402"
    assert leak_secret not in ec["message"]
    assert ":free" in ec["message"]

    # KIỂM CHỨNG TUYỆT ĐỐI: 0 SQLite writes, 0 SUBMISSION_DB, 0 uploads/outputs disk writes!
    assert _snapshot_sqlite_counts() == before_db
    assert set(routes.SUBMISSION_DB.keys()) == before_sub_mem
    assert _list_tree_files(settings.UPLOAD_DIR) == before_uploads
    assert _list_tree_files(outputs_dir) == before_outputs


def test_v131_08_async_persist_true_and_desktop_progress_eta():
    import re
    import shutil
    import subprocess

    created_sub_ids: list[str] = []
    img1 = _make_jpeg(label="DeskPersist P1")
    try:
        # 1. Async single/multipage with persist="true" saves to DB & SUBMISSION_DB
        r_start = client.post(
            "/api/v1/submissions/grade-multipage-async",
            files=[("files", ("desk_p01.jpg", img1, "image/jpeg"))],
            data={"exam_id": "AUTO", "student_name": "Desktop Persist Test", "persist": "true"},
        )
        assert r_start.status_code == 202, r_start.text
        jid = r_start.json()["job_id"]
        jsec = r_start.json()["job_secret"]

        status_data = None
        for _ in range(80):
            rp = client.get(f"/api/v1/submissions/jobs/{jid}", headers={"X-Job-Secret": jsec})
            assert rp.status_code == 200
            status_data = rp.json()
            if status_data["status"] == "completed":
                break
            time.sleep(0.05)
        assert status_data and status_data["status"] == "completed"
        assert status_data["progress_pct"] == 100
        assert status_data["eta_seconds"] == 0

        r_claim = client.post(f"/api/v1/submissions/jobs/{jid}/claim", json={"job_secret": jsec})
        assert r_claim.status_code == 200
        sub = r_claim.json()["result"]
        sub_id = sub["submission_id"]
        created_sub_ids.append(sub_id)
        assert sub_id in routes.SUBMISSION_DB
        assert client.get(f"/api/v1/submissions/{sub_id}").status_code == 200

        # 2. Desktop index.html renders Live Progress & ETA card + XHR/async wiring
        idx_res = client.get("/")
        assert idx_res.status_code == 200
        html = idx_res.text
        for marker in (
            'id="desktop-grade-progress-card"',
            'id="desk-grade-progress-bar"',
            'id="desk-grade-eta"',
            'id="desk-grade-elapsed"',
            'id="desk-grade-stepper"',
            "/api/v1/submissions/grade-multipage-async",
            "/api/v1/submissions/grade-folder-smart-upload-async",
            "function uploadDesktopFormWithProgress(",
            "function cancelDesktopGradeJob(",
            "function formatDesktopEtaLabel(",
        ):
            assert marker in html, f"Desktop index.html missing progress/ETA marker: {marker}"

        if shutil.which("node") is not None:
            scripts = re.findall(r"<script\b[^>]*>([\s\S]*?)</script>", html, flags=re.IGNORECASE)
            joined_js = "\n;\n".join(s for s in scripts if s.strip())
            chk = subprocess.run(["node", "--check", "-"], input=joined_js, text=True, capture_output=True, encoding="utf-8")
            assert chk.returncode == 0, f"index.html inline JS syntax error: {chk.stderr}"

            s_eta = html.index("function formatDesktopEtaLabel(")
            e_eta = html.index("function formatDesktopElapsedLabel(", s_eta)
            eta_fn = html[s_eta:e_eta]
            eta_test_js = eta_fn + """
if (formatDesktopEtaLabel(18, 40, 'ocr') !== 'Dự kiến còn: ~18s') throw new Error('bad 18s');
if (formatDesktopEtaLabel(75, 25, 'ocr') !== 'Dự kiến còn: ~1p15s') throw new Error('bad 1p15s');
if (formatDesktopEtaLabel(2, 95, 'forensic_pass2') !== 'Đang hoàn tất bước cuối...') throw new Error('bad final');
if (formatDesktopEtaLabel(0, 100, 'done') !== 'Đang nhận kết quả...') throw new Error('bad done');
console.log('OK');
"""
            proc = subprocess.run(["node", "-e", eta_test_js], text=True, capture_output=True, encoding="utf-8")
            assert proc.returncode == 0, f"formatDesktopEtaLabel failed: {proc.stderr}"
            assert proc.stdout.strip() == "OK"
    finally:
        for sid in created_sub_ids:
            routes.SUBMISSION_DB.pop(sid, None)
            try:
                db.delete_submission(sid)
            except Exception:
                pass

