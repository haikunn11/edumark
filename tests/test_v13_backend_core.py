"""v1.3.0 — Comprehensive Backend Core Test Suite (3-Way Consensus Locked P0 Spec).

Covers:
1. Truncated-root JSON salvage (metadata + all complete questions + partial tail + ocr_warnings) & finish_reason detection.
2. Multi-page per-page parallel OCR + merge_multipage_questions (__CONT__, Câu chưa đánh số, bare a..f, same-ID merge, colliding generic QIDs).
3. 3-Layer Student Name guarantee (L1 prompt, L2 0-token regex, L3 oriented pre-warp top-28% header crop, blank/default name preference).
4. Agent 2 Grader >8Q chunked scale integrity (sum==10.0) + missing-Q coverage recovery + pipeline fixed-rubric switching.
5. True Stateless Mode (`persist=false`): 0 SQLite writes, 0 SUBMISSION_DB writes, 0 uploads/outputs files, 0 shared RAM cache writes,
   deterministic page_files & pages mapping, rubric_json override, 2-pass OCR cap in smart-upload.
6. Dual-shape POST /api/v1/exports/excel-stateless + Excel formula injection sanitization + size caps.
7. Concurrency-safe AIRequestContext across threads + zero global mutation + no silent server fallback + secret redaction + DNS-resolving SSRF guard.
8. Dual-secret Stateless Mobile OAuth (start -> reused callback 302 -> 403 wrong secret without popping -> 200 right secret -> 404 replay + 5-fail eviction + ?error= + test + refresh + 20/60s rate limit, 0 SQLite writes).
9. GET /api/v1/access/check additive enrichment + ?register=false 0 SQLite writes + Cache-Control on /app & /mobile + version 1.3.0.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
import socket
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient
import openpyxl
from PIL import Image, ImageDraw
import pytest

from backend.app.api import routes
from backend.app.core.cache import cache
from backend.app.core.config import settings
from backend.app.core.database import db
from backend.app.main import app
from backend.app.models.schemas import (
    ExamRubric,
    ExtractedLine,
    ExtractedQuestion,
    LineType,
    QuestionRubric,
    RubricCriterion,
)
from backend.app.services import agent1_ocr, agent2_grader, provider_auth
from backend.app.services.agent1_ocr import (
    VisionOcrAgent,
    extract_student_name_l2,
    merge_multipage_questions,
    parse_and_validate_ocr_json,
    prepare_oriented_header_crop_bytes,
    vision_agent,
)
from backend.app.services.agent2_grader import reasoning_agent
from backend.app.services.pipeline import grading_pipeline

client = TestClient(app)


@pytest.fixture(autouse=True)
def clean_v13_state():
    provider_auth.clear_mobile_auth_rate_limits()
    provider_auth.clear_stateless_oauth_stores()
    cache.clear()
    db.reset_access_control_for_test()
    yield
    provider_auth.clear_mobile_auth_rate_limits()
    provider_auth.clear_stateless_oauth_stores()
    cache.clear()
    db.reset_access_control_for_test()


def _make_jpeg(width: int = 400, height: int = 600, color=(248, 248, 248), label: str = "x = 3") -> bytes:
    img = Image.new("RGB", (width, height), color=color)
    draw = ImageDraw.Draw(img)
    draw.text((24, 30), label, fill=(20, 20, 40))
    draw.line([(20, 120), (width - 20, 120)], fill=(30, 30, 120), width=3)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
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
    counts: dict[str, int] = {}
    with db._connect() as conn:
        for tbl in tables:
            counts[tbl] = int(conn.execute(f"SELECT COUNT(*) AS c FROM {tbl}").fetchone()["c"])
    return counts


def _list_tree_files(root_dir: str) -> set[str]:
    if not os.path.isdir(root_dir):
        return set()
    found: set[str] = set()
    for dirpath, _, filenames in os.walk(root_dir):
        for fn in filenames:
            found.add(os.path.relpath(os.path.join(dirpath, fn), root_dir))
    return found


# ==============================================================================
# 1. Truncated-Root JSON Salvage + finish_reason truncation detection
# ==============================================================================
def test_v13_01_truncated_root_salvage_preserves_metadata_and_siblings():
    truncated_raw = (
        '{\n'
        '  "student_name_detected": "Nguyễn Hoàng Nam",\n'
        '  "student_class_detected": "9A1",\n'
        '  "paper_brand_detected": "HAI TIEN",\n'
        '  "orientation_deg": 90,\n'
        '  "title": "Kiểm tra giữa kì I",\n'
        '  "questions": [\n'
        '    {"question_id": "Câu 1", "lines": [{"line_no": 1, "raw_text": "2x = 6", "latex": "2x = 6", "line_type": "equation", "confidence": 0.95}]},\n'
        '    {"question_id": "Câu 2", "lines": [{"line_no": 1, "raw_text": "x - 1 = 4", "latex": "x - 1 = 4", "line_type": "equation", "confidence": 0.94}]},\n'
        '    {"question_id": "Câu 3", "lines": [{"line_no": 1, "raw_text": "3x = 12", "latex": "3x = 12", "line_type": "equation", "confidence": 0.92}, {"line_no": 2, "raw_text": "x = 4'
    )
    qs = parse_and_validate_ocr_json(truncated_raw)
    assert [q.question_id for q in qs] == ["Câu 1", "Câu 2", "Câu 3"]
    # Root metadata PHẢI được bảo toàn (không rơi về 1 object inner!)
    assert qs[0].student_name_detected == "Nguyễn Hoàng Nam"
    assert qs[0].student_class_detected == "9A1"
    assert qs[0].paper_brand_detected == "HAI TIEN"
    assert qs[0].orientation_deg == 90
    assert "Kiểm tra giữa kì I" in qs[0].question_text
    assert any("cắt ngắn" in w.lower() for w in qs[0].ocr_warnings)
    assert len(qs[2].lines) >= 1
    assert qs[2].lines[0].latex == "3x = 12"

    # finish_reason truncation hint thêm cảnh báo ngay cả khi JSON hợp lệ
    valid_with_hint = parse_and_validate_ocr_json(
        '{"questions": [{"question_id": "Câu 1", "lines": [{"line_no": 1, "raw_text": "x = 1", "latex": "x = 1"}]}]}',
        truncated_hint=True,
    )
    assert any("cắt ngắn" in w.lower() for w in valid_with_hint[0].ocr_warnings)


# ==============================================================================
# 2. Multi-Page Parallel OCR + merge_multipage_questions
# ==============================================================================
def test_v13_02_merge_multipage_questions_and_parallel_per_page_ocr(monkeypatch):
    p1 = [
        ExtractedQuestion(
            question_id="Câu 1",
            student_name_detected="Lê Thị Hương",
            student_class_detected="7A2",
            orientation_deg=0,
            lines=[ExtractedLine(line_no=1, page_no=1, raw_text="x + 2 = 5", latex="x + 2 = 5")],
        ),
        ExtractedQuestion(
            question_id="Bài 2a",
            lines=[ExtractedLine(line_no=1, page_no=1, raw_text="2x - 1 = 3", latex="2x - 1 = 3")],
        ),
    ]
    p2 = [
        ExtractedQuestion(
            question_id="__CONT__",
            lines=[ExtractedLine(line_no=1, page_no=2, raw_text="=> x = 2", latex="\\Rightarrow x = 2")],
        ),
        ExtractedQuestion(
            question_id="b)",
            lines=[ExtractedLine(line_no=1, page_no=2, raw_text="3x = 9 => x = 3", latex="3x = 9 \\Rightarrow x = 3")],
        ),
        ExtractedQuestion(
            question_id="Câu 3",
            lines=[ExtractedLine(line_no=1, page_no=2, raw_text="y + 4 = 10", latex="y + 4 = 10")],
        ),
    ]
    p3 = [
        ExtractedQuestion(
            question_id="Câu chưa đánh số",
            lines=[ExtractedLine(line_no=1, page_no=3, raw_text="=> y = 6", latex="\\Rightarrow y = 6")],
        ),
        ExtractedQuestion(
            question_id="Q1",  # generic colliding Q1 trên trang 3 sau Câu 3 -> KHÔNG ghi đè Câu 1!
            lines=[ExtractedLine(line_no=1, page_no=3, raw_text="z = 99", latex="z = 99")],
        ),
    ]

    merged = merge_multipage_questions(
        [
            (1, "p01.jpg", p1),
            (2, "p02.jpg", p2),
            (3, "p03.jpg", p3),
        ]
    )
    qids = [q.question_id for q in merged]
    assert qids == ["Câu 1", "Câu 2a", "Câu 2b", "Câu 3", "Câu 4"]
    assert merged[0].student_name_detected == "Lê Thị Hương"
    assert len(merged[0].lines) == 1 and merged[0].lines[0].latex == "x + 2 = 5"
    # Câu 2a đã nối __CONT__ từ trang 2
    assert len(merged[1].lines) == 2
    assert merged[1].lines[0].page_no == 1 and merged[1].lines[1].page_no == 2
    assert merged[1].source_files == ["p01.jpg", "p02.jpg"]
    # b) nâng thành Câu 2b
    assert merged[2].question_id == "Câu 2b" and merged[2].source_files == ["p02.jpg"]
    # Câu 3 đã nối Câu chưa đánh số từ trang 3
    assert len(merged[3].lines) == 2 and merged[3].source_files == ["p02.jpg", "p03.jpg"]
    # Colliding Q1 được đổi mã sang Câu 4, không mất dòng z = 99
    assert merged[4].lines[0].latex == "z = 99"

    # Kiểm thử parallel per-page OCR trong VisionOcrAgent.extract_latex_multipage với AIRequestContext
    seen_calls: list[dict] = []

    def fake_gemini_client(api_key="", oauth_credentials=None, account_id="", **kw):
        def _gen(model, contents, config):
            prompt_str = " ".join(c for c in contents if isinstance(c, str))
            page_num = 1 if "TRANG 1/3" in prompt_str else (2 if "TRANG 2/3" in prompt_str else 3)
            seen_calls.append(
                {
                    "api_key": api_key,
                    "model": model,
                    "max_output_tokens": getattr(config, "max_output_tokens", None),
                    "page_num": page_num,
                }
            )
            payloads = {
                1: '{"student_name_detected": "Phạm An", "questions": [{"question_id": "Câu 1", "lines": [{"line_no": 1, "raw_text": "a=1", "latex": "a=1"}]}]}',
                2: '{"questions": [{"question_id": "__CONT__", "lines": [{"line_no": 1, "raw_text": "b=2", "latex": "b=2"}]}, {"question_id": "b", "lines": [{"line_no": 1, "raw_text": "c=3", "latex": "c=3"}]}]}',
                3: '{"questions": [{"question_id": "Câu 2", "lines": [{"line_no": 1, "raw_text": "d=4", "latex": "d=4"}]}]}',
            }
            return SimpleNamespace(
                text=payloads[page_num],
                candidates=[SimpleNamespace(finish_reason="STOP")],
                usage_metadata=SimpleNamespace(
                    prompt_token_count=100,
                    candidates_token_count=50,
                    thoughts_token_count=0,
                    total_token_count=150,
                ),
            )

        return SimpleNamespace(models=SimpleNamespace(generate_content=_gen))

    monkeypatch.setattr(provider_auth, "build_gemini_client", fake_gemini_client)
    cfg = provider_auth.AIProviderConfig(
        provider="gemini",
        protocol="gemini",
        auth_type="api_key",
        api_key="AIzaParallelTestKey00001111",
        vision_model="gemini-3.1-flash-lite",
        reasoning_model="gemini-3-flash-preview",
    )
    pages = [_make_jpeg(label=f"P{i}") for i in range(1, 4)]
    with provider_auth.ai_request_scope(cfg) as ctx:
        qs_mp = vision_agent.extract_latex_multipage(pages, page_filenames=["p01.jpg", "p02.jpg", "p03.jpg"])
        snap = ctx.snapshot_ocr_usage()

    assert len(seen_calls) == 3
    assert {c["page_num"] for c in seen_calls} == {1, 2, 3}
    assert all(c["api_key"] == "AIzaParallelTestKey00001111" for c in seen_calls)
    assert all(c["max_output_tokens"] == 16384 for c in seen_calls)
    assert [q.question_id for q in qs_mp] == ["Câu 1", "Câu 1b", "Câu 2"]
    assert qs_mp[0].student_name_detected == "Phạm An"
    assert snap["total_tokens"] == 450
    # Global singleton không bị biến đổi
    assert vision_agent.api_key == ""


# ==============================================================================
# 3. 3-Layer Student Name Extraction (L2 Regex + L3 Pre-Warp Oriented Header Crop)
# ==============================================================================
def test_v13_03_student_name_three_layer_guarantee(monkeypatch):
    # L2 (0-token regex fallback) từ title & 5 dòng đầu khi L1 để trống
    raw_l2 = json.dumps(
        {
            "student_name_detected": "",
            "title": "Họ và tên: Trần Thị Mai Anh - Lớp 8A3",
            "questions": [
                {
                    "question_id": "Câu 1",
                    "lines": [{"line_no": 1, "raw_text": "2x = 6 => x = 3", "latex": "2x = 6 \\Rightarrow x = 3"}],
                }
            ],
        },
        ensure_ascii=False,
    )
    qs_l2 = parse_and_validate_ocr_json(raw_l2)
    assert qs_l2[0].student_name_detected == "Trần Thị Mai Anh"
    assert qs_l2[0].student_class_detected == "8A3"

    # L2 từ dòng đầu bài làm ("HS: Đỗ Quang Minh")
    name_l2, cls_l2 = extract_student_name_l2(
        title="",
        lines=[
            ExtractedLine(line_no=1, raw_text="HS: Đỗ Quang Minh | Lớp: 9C"),
            ExtractedLine(line_no=2, raw_text="Câu 1: x + 1 = 2"),
        ],
    )
    assert name_l2 == "Đỗ Quang Minh"
    assert cls_l2 == "9C"

    # Kiểm tra crop 28% đầu trang giữ hướng xoay (pre-warp oriented crop)
    raw_tall = _make_jpeg(width=500, height=1000, label="HEADER")
    cropped_bytes = prepare_oriented_header_crop_bytes(raw_tall, ocr_orientation_deg=0)
    cropped_img = Image.open(io.BytesIO(cropped_bytes))
    assert cropped_img.size[0] == 500
    assert 260 <= cropped_img.size[1] <= 290  # ~28% của 1000px

    # Ảnh nằm ngang với ocr_orientation_deg=90 -> xoay đứng 600x1000 trước rồi mới cắt 28%
    raw_landscape = _make_jpeg(width=1000, height=600, label="SIDEWAYS")
    cropped_rot_bytes = prepare_oriented_header_crop_bytes(raw_landscape, ocr_orientation_deg=90)
    cropped_rot_img = Image.open(io.BytesIO(cropped_rot_bytes))
    assert cropped_rot_img.size[0] == 600
    assert 260 <= cropped_rot_img.size[1] <= 290

    # L3 trigger trong pipeline CHỈ khi L1+L2 trống + caller gửi ""/"Học sinh ẩn danh" + is_live
    l3_calls: list[dict] = []

    def fake_extract_header(raw_bytes, ocr_orientation_deg=0):
        l3_calls.append({"len": len(raw_bytes), "orient": ocr_orientation_deg})
        return "Vũ Ngọc Bảo", "7B", {"provider": "gemini", "model": "gemini-3.1-flash-lite", "input_tokens": 50, "output_tokens": 12, "thinking_tokens": 0, "total_tokens": 62}

    monkeypatch.setattr(vision_agent, "api_key", "AIzaFakeLiveForL300001")
    monkeypatch.setattr(
        vision_agent,
        "extract_latex",
        lambda *a, **kw: [
            ExtractedQuestion(
                question_id="Câu 1",
                student_name_detected="",
                orientation_deg=90,
                lines=[ExtractedLine(line_no=1, raw_text="x + 1 = 2", latex="x + 1 = 2")],
            )
        ],
    )
    monkeypatch.setattr(vision_agent, "extract_student_name_from_header", fake_extract_header)

    # Caller gửi "" -> kích hoạt L3 & ưu tiên tên AI đọc
    rec_blank = grading_pipeline.process_submission(
        raw_tall,
        routes.get_auto_rubric(),
        student_name="",
        persist=False,
    )
    assert len(l3_calls) == 1
    assert l3_calls[0]["orient"] == 90
    assert rec_blank.detected_student_name == "Vũ Ngọc Bảo"
    assert rec_blank.student_name == "Vũ Ngọc Bảo"

    # Caller gửi tên cụ thể -> KHÔNG gọi L3 và giữ nguyên tên giáo viên nhập
    l3_calls.clear()
    rec_named = grading_pipeline.process_submission(
        raw_tall,
        routes.get_auto_rubric(),
        student_name="Lê Minh Hiếu",
        persist=False,
    )
    assert len(l3_calls) == 0
    assert rec_named.student_name == "Lê Minh Hiếu"


# ==============================================================================
# 4. Agent 2 Grader: <=12Q single call + >12Q chunk scale (10.0 in 0.25 steps) + missing-Q coverage + fixed-rubric
# ==============================================================================
def test_v13_04_agent2_chunking_scale_missing_q_recovery_and_fixed_rubric(monkeypatch):
    # A1. 10 câu hỏi (<=12): chấm gọn trong 1 lần gọi LLM duy nhất (không bị tách chunk)
    fourteen_qs = [
        ExtractedQuestion(
            question_id=f"Câu {i}",
            lines=[ExtractedLine(line_no=1, raw_text=f"x + {i} = {i + 2}", latex=f"x + {i} = {i + 2}")],
        )
        for i in range(1, 15)
    ]
    ten_qs = fourteen_qs[:10]

    chunk_prompts: list[str] = []

    def fake_gemini_multi(prompt: str):
        chunk_prompts.append(prompt)
        # Cố tình trả về thang 10.0 cho MỖI chunk để kiểm chứng backend tự quy đổi về chunk_max (0.25đ)!
        import re as _re
        qids_in_prompt = _re.findall(r"=== (Câu \d+):", prompt)
        per = round(10.0 / max(1, len(qids_in_prompt)), 2)
        return {
            "detected_exam_title": f"Đề {len(qids_in_prompt)} câu",
            "questions": [
                {
                    "question_id": qid,
                    "total_points": per,
                    "suggested_score": per,
                    "confidence": 0.95,
                    "teacher_summary_comment": "Đúng",
                    "criteria_evaluations": [
                        {"criterion_id": f"{qid}_C1", "name": "Giải đúng", "score": per, "max_score": per, "status": "passed"}
                    ],
                }
                for qid in qids_in_prompt
            ],
        }

    monkeypatch.setattr(reasoning_agent, "api_key", "AIzaFakeGraderLive0001")
    monkeypatch.setattr(reasoning_agent, "_generate_gemini_json", fake_gemini_multi)

    _, res_10 = reasoning_agent.grade_auto_rubric_multi(ten_qs)
    assert len(chunk_prompts) == 1  # <= 12 câu: 1 call duy nhất!
    assert len(res_10) == 10
    assert [r.question_id for r in res_10] == [f"Câu {i}" for i in range(1, 11)]

    # A2. 14 câu hỏi (>12): chia 2 chunk <=8 ([8, 6]) với bội số 0.25đ và tổng max_score PHẢI bằng đúng 10.0!
    chunk_prompts.clear()
    _, res_14 = reasoning_agent.grade_auto_rubric_multi(fourteen_qs)
    assert len(chunk_prompts) == 2  # 8 + 6
    assert len(res_14) == 14
    assert [r.question_id for r in res_14] == [f"Câu {i}" for i in range(1, 15)]
    total_max_14 = round(sum(r.total_points for r in res_14), 2)
    assert total_max_14 == pytest.approx(10.0, abs=0.01)
    for r in res_14:
        assert abs(r.total_points * 4 - round(r.total_points * 4)) < 1e-6, f"Not 0.25 step: {r.total_points}"

    # B. Missing-Q coverage audit: 4 câu nhưng lần gọi đầu bỏ sót Câu 4 (chia hết 10.0 cho Câu 1..3)
    four_qs = ten_qs[:4]
    call_count = {"n": 0}

    def fake_gemini_drop_q4(prompt: str):
        call_count["n"] += 1
        if call_count["n"] == 1:
            return {
                "detected_exam_title": "Đề 4 câu",
                "questions": [
                    {
                        "question_id": f"Câu {i}",
                        "total_points": 3.33 if i < 3 else 3.34,
                        "suggested_score": 3.0,
                        "confidence": 0.95,
                        "criteria_evaluations": [
                            {"criterion_id": f"C{i}", "name": "Đúng", "score": 3.0, "max_score": 3.33 if i < 3 else 3.34, "status": "passed"}
                        ],
                    }
                    for i in (1, 2, 3)
                ],
            }
        # Follow-up chấm riêng Câu 4 trả thang 10.0 -> PHẢI được fit_result_to_max về ~2.5đ!
        return {
            "detected_exam_title": "Câu 4",
            "total_points": 10.0,
            "suggested_score": 8.0,
            "confidence": 0.94,
            "criteria_evaluations": [
                {"criterion_id": "C4_1", "name": "Giải đúng", "score": 8.0, "max_score": 10.0, "status": "passed"}
            ],
        }

    monkeypatch.setattr(reasoning_agent, "_generate_gemini_json", fake_gemini_drop_q4)
    _, res_4 = reasoning_agent.grade_auto_rubric_multi(four_qs)
    assert call_count["n"] == 2
    assert [r.question_id for r in res_4] == ["Câu 1", "Câu 2", "Câu 3", "Câu 4"]
    total_max_4 = round(sum(r.total_points for r in res_4), 2)
    assert total_max_4 <= 10.05
    q4_res = res_4[3]
    assert q4_res.total_points <= 3.0  # Đã quy đổi từ 10.0 xuống ~2.5
    assert q4_res.suggested_score <= q4_res.total_points

    # C. Fixed-rubric branch trong pipeline.py dùng match_student_questions_to_rubric + grade_with_exam_rubric
    monkeypatch.setattr(reasoning_agent, "api_key", "")  # chạy rule-based deterministic
    fixed_rubric = ExamRubric(
        exam_id="EXAM_FIXED_V13",
        title="Đề cố định v13",
        total_points=5.0,
        questions=[
            QuestionRubric(
                question_id="Câu 2a",
                question_text="2x = 6",
                max_score=2.0,
                criteria=[RubricCriterion(criterion_id="C2A_BIEN_DOI", name="Biến đổi", max_score=2.0, required_logic="2x = 6 <=> x = 3")],
            ),
            QuestionRubric(
                question_id="Câu 3",
                question_text="Câu không làm",
                max_score=3.0,
                criteria=[RubricCriterion(criterion_id="C3_1", name="Giải", max_score=3.0)],
            ),
        ],
    )
    monkeypatch.setattr(
        vision_agent,
        "extract_latex",
        lambda *a, **kw: [
            ExtractedQuestion(
                question_id="a",  # viết tắt -> chỉ matcher mới khớp vào Câu 2a!
                lines=[ExtractedLine(line_no=1, raw_text="2x = 6 <=> x = 3", latex="2x = 6 \\Leftrightarrow x = 3")],
            )
        ],
    )
    rec_fixed = grading_pipeline.process_submission(_make_jpeg(), fixed_rubric, student_name="HS Fixed", persist=False)
    by_qid = {qr.question_id: qr for qr in rec_fixed.question_results}
    assert set(by_qid.keys()) == {"Câu 2a", "Câu 3"}
    assert by_qid["Câu 2a"].suggested_score == 2.0
    assert by_qid["Câu 3"].suggested_score == 0.0
    assert rec_fixed.total_points == 5.0


# ==============================================================================
# 5. True Stateless Mode (`persist=false`): ZERO SQLite / Disk / RAM-cache writes
# ==============================================================================
def test_v13_05_stateless_persist_false_zero_sqlite_disk_cache(monkeypatch):
    data_dir = os.path.dirname(os.path.abspath(settings.UPLOAD_DIR))
    outputs_dir = os.path.join(data_dir, "outputs")

    before_db = _snapshot_sqlite_counts()
    before_sub_mem = set(routes.SUBMISSION_DB.keys())
    before_uploads = _list_tree_files(settings.UPLOAD_DIR)
    before_outputs = _list_tree_files(outputs_dir)
    cache.clear()

    img1 = _make_jpeg(label="Page 1")
    img2 = _make_jpeg(label="Page 2")

    # 5a. /submissions/grade với persist=false & custom rubric_json
    custom_rubric = ExamRubric(
        exam_id="LOCAL_CUSTOM_01",
        title="Đề local mobile",
        total_points=2.0,
        questions=[
            QuestionRubric(
                question_id="Q1",
                question_text="Giải PT",
                max_score=2.0,
                criteria=[RubricCriterion(criterion_id="Q1_C1_BIEN_DOI", name="Biến đổi", max_score=2.0, required_logic="2x = 6")],
            )
        ],
    )
    r_single = client.post(
        "/api/v1/submissions/grade",
        files={"file": ("p01.jpg", img1, "image/jpeg")},
        data={
            "exam_id": "LOCAL_CUSTOM_01",
            "student_name": "",
            "persist": "false",
            "rubric_json": custom_rubric.model_dump_json(),
        },
    )
    assert r_single.status_code == 200, r_single.text
    d_single = r_single.json()
    assert d_single["exam_id"] == "LOCAL_CUSTOM_01"
    assert d_single["page_files"] == ["p01.jpg"]
    assert len(d_single["pages"]) == 1
    assert d_single["pages"][0]["source_file"] == "p01.jpg"
    assert d_single["pages"][0]["page_no"] == 1

    # 5b. /submissions/grade-multipage với persist=false
    r_mp = client.post(
        "/api/v1/submissions/grade-multipage",
        files=[
            ("files", ("p01.jpg", img1, "image/jpeg")),
            ("files", ("p02.jpg", img2, "image/jpeg")),
        ],
        data={"exam_id": "AUTO", "student_name": "", "persist": "false"},
    )
    assert r_mp.status_code == 200, r_mp.text
    d_mp = r_mp.json()
    assert d_mp["page_files"] == ["p01.jpg", "p02.jpg"]
    assert [p["source_file"] for p in d_mp["pages"]] == ["p01.jpg", "p02.jpg"]

    # 5c. /submissions/grade-folder-upload với persist=false
    r_fld = client.post(
        "/api/v1/submissions/grade-folder-upload",
        files=[
            ("files", ("p01.jpg", img1, "image/jpeg")),
            ("files", ("p02.jpg", img2, "image/jpeg")),
        ],
        data={"exam_id": "AUTO", "student_name": "", "persist": "false"},
    )
    assert r_fld.status_code == 200, r_fld.text
    d_fld = r_fld.json()
    assert d_fld["page_files"] == ["p01.jpg", "p02.jpg"]
    assert len(d_fld["pages"]) == 2
    assert d_fld["folder_reassembly"]["output_folder_path"] == ""

    # 5d. /submissions/grade-folder-smart-upload với persist=false (2 học sinh khác nhau -> map đúng trang từng em!)
    call_idx = {"n": 0}

    def fake_extract_two_students(proc_bytes, applied_transforms=None, **kw):
        call_idx["n"] += 1
        name = "Nguyễn Văn A" if call_idx["n"] == 1 else "Trần Thị B"
        return (
            [
                ExtractedQuestion(
                    question_id="Câu 1",
                    student_name_detected=name,
                    lines=[ExtractedLine(line_no=1, raw_text="2x = 6", latex="2x = 6")],
                )
            ],
            {"provider": "mock", "model": "mock", "input_tokens": 0, "output_tokens": 0, "thinking_tokens": 0, "total_tokens": 0},
        )

    monkeypatch.setattr(vision_agent, "extract_latex_with_usage", fake_extract_two_students)
    r_smart = client.post(
        "/api/v1/submissions/grade-folder-smart-upload",
        files=[
            ("files", ("p01.jpg", img1, "image/jpeg")),
            ("files", ("p02.jpg", img2, "image/jpeg")),
        ],
        data={"exam_id": "AUTO", "persist": "false"},
    )
    assert r_smart.status_code == 200, r_smart.text
    d_smart = r_smart.json()
    assert d_smart["total_students_detected"] == 2
    assert d_smart["output_root_folder"] == ""
    assert d_smart["excel_file_path"] == ""
    # Mỗi học sinh chỉ map tới đúng ảnh của riêng mình
    all_student_files = [st["page_files"] for st in d_smart["students"]]
    assert all(len(pf) == 1 for pf in all_student_files)
    assert {pf[0] for pf in all_student_files} == {"p01.jpg", "p02.jpg"}
    for st in d_smart["students"]:
        assert len(st["pages"]) == 1
        assert st["pages"][0]["source_file"] == st["page_files"][0]

    # KIỂM CHỨNG TUYỆT ĐỐI: 0 SQLite writes, 0 SUBMISSION_DB, 0 uploads/outputs, 0 shared RAM cache!
    assert _snapshot_sqlite_counts() == before_db
    assert set(routes.SUBMISSION_DB.keys()) == before_sub_mem
    assert _list_tree_files(settings.UPLOAD_DIR) == before_uploads
    assert _list_tree_files(outputs_dir) == before_outputs
    assert len(cache._store) == 0


# ==============================================================================
# 6. Dual-Shape POST /api/v1/exports/excel-stateless + Formula Injection Escape
# ==============================================================================
def test_v13_06_excel_stateless_dual_shape_and_formula_escape():
    before_db = _snapshot_sqlite_counts()

    # Shape A: records
    res_a = client.post(
        "/api/v1/exports/excel-stateless",
        json={
            "exam_id": "TOAN9_01",
            "format_type": "standard",
            "title": "Lớp 9A1",
            "records": [
                {
                    "submission_id": "local_01",
                    "exam_id": "TOAN9_01",
                    "student_name": "=CMD|' /C calc'!A0",
                    "ai_total_score": 8.5,
                    "final_score": 8.5,
                    "teacher_note": "+SUM(A1:A5)",
                    "status": "APPROVED",
                    "question_results": [
                        {
                            "question_id": "Câu 1",
                            "suggested_score": 8.5,
                            "max_score": 10.0,
                            "teacher_summary_comment": "-2+3",
                        }
                    ],
                }
            ],
        },
    )
    assert res_a.status_code == 200
    assert "spreadsheetml" in res_a.headers["content-type"]
    wb_a = openpyxl.load_workbook(io.BytesIO(res_a.content))
    ws_a = wb_a.active
    vals_a = [cell.value for row in ws_a.iter_rows() for cell in row]
    assert "'=CMD|' /C calc'!A0" in vals_a
    assert not any(isinstance(v, str) and v.startswith("=CMD") for v in vals_a)

    # Shape B: custom columns/rows + formula escape + giữ nguyên số
    res_b = client.post(
        "/api/v1/exports/excel-stateless",
        json={
            "title": "Sổ điểm 7A",
            "columns": ["STT", "Họ tên", "Điểm", "Ghi chú"],
            "rows": [
                [1, "=HYPERLINK(\"http://evil\")", 9.5, "@evil"],
                [2, "+Trần An", 7.25, "-trừ điểm"],
            ],
        },
    )
    assert res_b.status_code == 200
    wb_b = openpyxl.load_workbook(io.BytesIO(res_b.content))
    ws_b = wb_b.active
    assert ws_b.cell(row=2, column=2).value == '\'=HYPERLINK("http://evil")'
    assert ws_b.cell(row=2, column=3).value == 9.5
    assert isinstance(ws_b.cell(row=2, column=3).value, (int, float))
    assert ws_b.cell(row=2, column=4).value == "'@evil"
    assert ws_b.cell(row=3, column=2).value == "'+Trần An"
    assert ws_b.cell(row=3, column=4).value == "'-trừ điểm"

    # Giới hạn kích thước (>200 records / >500 rows / >50 cols -> 400)
    assert client.post("/api/v1/exports/excel-stateless", json={"records": [{} for _ in range(201)]}).status_code == 400
    assert client.post("/api/v1/exports/excel-stateless", json={"columns": ["A"], "rows": [[1] for _ in range(501)]}).status_code == 400
    assert client.post("/api/v1/exports/excel-stateless", json={"columns": [f"C{i}" for i in range(51)], "rows": []}).status_code == 400
    assert _snapshot_sqlite_counts() == before_db


# ==============================================================================
# 7. Concurrent AIRequestContext Isolation + Redaction + DNS-Resolving SSRF
# ==============================================================================
def test_v13_07_concurrent_ai_context_redaction_and_dns_ssrf(monkeypatch):
    # A. Cô lập 2 request song song khác key/provider qua ThreadPoolExecutor
    observed_keys: dict[str, list[str]] = {"openai": [], "gemini": []}

    def fake_oai(api_key="", base_url="", extra_headers=None, timeout=45.0):
        def _create(**kwargs):
            time.sleep(0.05)
            observed_keys["openai"].append(api_key)
            msgs = kwargs.get("messages", [])
            is_ocr = any(isinstance(m.get("content"), list) for m in msgs)
            content = (
                '{"student_name_detected": "HS Alpha", "questions": [{"question_id": "Câu 1", "lines": [{"line_no": 1, "raw_text": "x=1", "latex": "x=1"}]}]}'
                if is_ocr
                else '{"detected_exam_title": "Alpha", "total_points": 10.0, "suggested_score": 9.0, "criteria_evaluations": [{"criterion_id": "C1", "name": "Đúng", "score": 9.0, "max_score": 10.0, "status": "passed"}]}'
            )
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=content), finish_reason="stop")],
                usage=SimpleNamespace(prompt_tokens=111, completion_tokens=22, total_tokens=133),
            )

        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=_create)))

    def fake_gem(api_key="", oauth_credentials=None, account_id="", **kw):
        def _gen(model, contents, config):
            time.sleep(0.05)
            observed_keys["gemini"].append(api_key)
            is_ocr = any(not isinstance(c, str) for c in contents)
            txt = (
                '{"student_name_detected": "HS Beta", "questions": [{"question_id": "Câu 1", "lines": [{"line_no": 1, "raw_text": "y=2", "latex": "y=2"}]}]}'
                if is_ocr
                else '{"detected_exam_title": "Beta", "total_points": 10.0, "suggested_score": 8.0, "criteria_evaluations": [{"criterion_id": "C1", "name": "Đúng", "score": 8.0, "max_score": 10.0, "status": "passed"}]}'
            )
            return SimpleNamespace(
                text=txt,
                candidates=[SimpleNamespace(finish_reason="STOP")],
                usage_metadata=SimpleNamespace(prompt_token_count=222, candidates_token_count=33, thoughts_token_count=0, total_token_count=255),
            )

        return SimpleNamespace(models=SimpleNamespace(generate_content=_gen))

    monkeypatch.setattr(provider_auth, "build_openai_client", fake_oai)
    monkeypatch.setattr(provider_auth, "build_gemini_client", fake_gem)

    img_a = _make_jpeg(label="Alpha")
    img_b = _make_jpeg(label="Beta")

    def _req_alpha():
        return client.post(
            "/api/v1/submissions/grade-multipage",
            files=[("files", ("p01.jpg", img_a, "image/jpeg")), ("files", ("p02.jpg", img_a, "image/jpeg"))],
            data={"exam_id": "AUTO", "student_name": "", "persist": "false"},
            headers={
                "X-User-AI-Provider": "openai",
                "X-User-AI-Auth-Type": "api_key",
                "X-User-AI-Key": "sk-user-alpha-secret999999",
                "X-User-AI-Vision-Model": "gpt-4o-mini",
                "X-User-AI-Reasoning-Model": "gpt-4o-mini",
            },
        )

    def _req_beta():
        return client.post(
            "/api/v1/submissions/grade-multipage",
            files=[("files", ("p01.jpg", img_b, "image/jpeg")), ("files", ("p02.jpg", img_b, "image/jpeg"))],
            data={"exam_id": "AUTO", "student_name": "", "persist": "false"},
            headers={
                "X-User-AI-Provider": "gemini",
                "X-User-AI-Auth-Type": "api_key",
                "X-User-AI-Key": "AIzaUserBetaSecret88888888",
                "X-User-AI-Vision-Model": "gemini-3.1-flash-lite",
                "X-User-AI-Reasoning-Model": "gemini-3-flash-preview",
            },
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_a = pool.submit(_req_alpha)
        f_b = pool.submit(_req_beta)
        res_a = f_a.result()
        res_b = f_b.result()

    assert res_a.status_code == 200, res_a.text
    assert res_b.status_code == 200, res_b.text
    assert all(k == "sk-user-alpha-secret999999" for k in observed_keys["openai"]) and len(observed_keys["openai"]) >= 2
    assert all(k == "AIzaUserBetaSecret88888888" for k in observed_keys["gemini"]) and len(observed_keys["gemini"]) >= 2
    assert res_a.json()["student_name"] == "HS Alpha"
    assert res_b.json()["student_name"] == "HS Beta"
    # Telemetry riêng biệt không bị trộn lẫn
    assert res_a.json()["telemetry"]["ocr_total_tokens"] == 266  # 2 trang x 133
    assert res_b.json()["telemetry"]["ocr_total_tokens"] == 510  # 2 trang x 255
    # Global singletons hoàn toàn nguyên vẹn
    assert vision_agent.api_key == ""
    assert vision_agent.openai_api_key == ""
    assert reasoning_agent.api_key == ""
    assert reasoning_agent.openai_api_key == ""

    # B. Gửi header cá nhân nhưng thiếu key -> 400 (CẤM rơi về server key!)
    monkeypatch.setattr(vision_agent, "api_key", "AIzaServerDefaultShouldNotBeUsed")
    bad_hdr = client.post(
        "/api/v1/submissions/grade",
        files={"file": ("p01.jpg", img_a, "image/jpeg")},
        data={"exam_id": "AUTO", "persist": "false"},
        headers={"X-User-AI-Provider": "gemini", "X-User-AI-Key": ""},
    )
    assert bad_hdr.status_code == 400
    monkeypatch.setattr(vision_agent, "api_key", "")

    # C. Secret Redaction khi provider báo lỗi chứa raw key
    def fake_gem_err(api_key="", **kw):
        def _boom(**kwargs):
            raise RuntimeError(f"401 API_KEY_INVALID for key {api_key} and Bearer ya29.secret_tok_999999")

        return SimpleNamespace(models=SimpleNamespace(generate_content=_boom))

    monkeypatch.setattr(provider_auth, "build_gemini_client", fake_gem_err)
    err_res = client.post(
        "/api/v1/submissions/grade",
        files={"file": ("p01.jpg", img_a, "image/jpeg")},
        data={"exam_id": "AUTO", "persist": "false"},
        headers={"X-User-AI-Provider": "gemini", "X-User-AI-Key": "AIzaTopSecretNeverLeak99999"},
    )
    assert err_res.status_code == 503
    assert "AIzaTopSecretNeverLeak99999" not in err_res.text
    assert "ya29.secret_tok_999999" not in err_res.text
    assert "[REDACTED]" in err_res.text

    # D. DNS-Resolving Anti-SSRF trong môi trường non-local + whitelist preset domain
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    assert provider_auth._validate_provider_base_url("https://openrouter.ai/api/v1", "openrouter") == "https://openrouter.ai/api/v1"

    monkeypatch.setattr(
        provider_auth.socket,
        "getaddrinfo",
        lambda host, port, *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 0))],
    )
    with pytest.raises(ValueError):
        provider_auth._validate_provider_base_url("https://rebind.evil.test/v1", "custom")

    monkeypatch.setattr(
        provider_auth.socket,
        "getaddrinfo",
        lambda host, port, *a, **kw: [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::ffff:127.0.0.1", 0, 0, 0))],
    )
    with pytest.raises(ValueError):
        provider_auth._validate_provider_base_url("https://v6-loopback.evil.test/v1", "custom")

    monkeypatch.setattr(settings, "ENVIRONMENT", "local")
    assert provider_auth._validate_provider_base_url("http://localhost:11434/v1", "custom") == "http://localhost:11434/v1"


# ==============================================================================
# 8. Dual-Secret Stateless Mobile OAuth + Test + Refresh + Rate Limit (0 SQLite)
# ==============================================================================
def test_v13_08_stateless_mobile_oauth_dual_secret_and_rate_limit(monkeypatch):
    before_db = _snapshot_sqlite_counts()

    # 8a. Start OpenRouter stateless mobile OAuth
    st = client.post(
        "/api/v1/auth/mobile/oauth/start",
        json={"provider": "openrouter"},
        headers={"X-Forwarded-Proto": "https", "X-Forwarded-Host": "edumark.example.ts.net"},
    )
    assert st.status_code == 200, st.text
    assert st.headers.get("cache-control") == "no-store"
    sdata = st.json()
    assert sdata["provider"] == "openrouter"
    assert sdata["flow_id"] and sdata["claim_secret"]
    assert sdata["expires_in"] == 600
    assert sdata["redirect_uri"] == "https://edumark.example.ts.net/api/v1/auth/providers/openrouter/callback"

    cb_url_param = parse_qs(urlparse(sdata["auth_url"]).query)["callback_url"][0]
    state = parse_qs(urlparse(cb_url_param).query)["state"][0]

    # 8b. Reused callback -> RAM hit -> 302 tới /app?tab=account#oauth_flow=<flow_id>&provider=openrouter (0 SQLite!)
    monkeypatch.setattr(
        provider_auth.httpx,
        "post",
        lambda url, json=None, data=None, timeout=25.0, **kw: SimpleNamespace(
            status_code=200,
            text='{"key":"sk-or-v1-mobile-secret-777"}',
            json=lambda: {"key": "sk-or-v1-mobile-secret-777", "user_id": "mobile-teacher"},
        ),
    )
    cb = client.get(
        f"/api/v1/auth/providers/openrouter/callback?code=mob_code_1&state={state}",
        follow_redirects=False,
    )
    assert cb.status_code == 302
    loc = cb.headers["location"]
    assert loc.startswith("/app?tab=account#oauth_flow=")
    assert sdata["flow_id"] in loc
    assert "provider=openrouter" in loc
    assert "sk-or-v1-mobile-secret-777" not in loc

    # 8c. Claim sai claim_secret -> 403 KHÔNG xóa slot!
    bad_claim = client.post(
        "/api/v1/auth/mobile/oauth/claim",
        json={"flow_id": sdata["flow_id"], "claim_secret": "wrong-secret"},
    )
    assert bad_claim.status_code == 403
    assert bad_claim.headers.get("cache-control") == "no-store"

    # 8d. Claim đúng claim_secret -> 200 kèm credentials + Cache-Control: no-store
    ok_claim = client.post(
        "/api/v1/auth/mobile/oauth/claim",
        json={"flow_id": sdata["flow_id"], "claim_secret": sdata["claim_secret"]},
    )
    assert ok_claim.status_code == 200
    assert ok_claim.headers.get("cache-control") == "no-store"
    cdata = ok_claim.json()
    assert cdata["provider"] == "openrouter"
    assert cdata["api_key"] == "sk-or-v1-mobile-secret-777"

    # 8e. Replay claim -> 404 (đã pop single-use)
    replay = client.post(
        "/api/v1/auth/mobile/oauth/claim",
        json={"flow_id": sdata["flow_id"], "claim_secret": sdata["claim_secret"]},
    )
    assert replay.status_code == 404

    # 8f. Callback với ?error= trên stateless state -> 302 #oauth_error=... (0 SQLite!)
    st2 = client.post("/api/v1/auth/mobile/oauth/start", json={"provider": "openrouter"}).json()
    state2 = parse_qs(urlparse(parse_qs(urlparse(st2["auth_url"]).query)["callback_url"][0]).query)["state"][0]
    cb_err = client.get(
        f"/api/v1/auth/providers/openrouter/callback?error=access_denied&state={state2}",
        follow_redirects=False,
    )
    assert cb_err.status_code == 302
    assert "#oauth_error=" in cb_err.headers["location"]

    # 8g. 5 lần claim sai liên tiếp -> evict slot -> lần 6 với secret đúng cũng trả 404
    st3 = client.post("/api/v1/auth/mobile/oauth/start", json={"provider": "openrouter"}).json()
    state3 = parse_qs(urlparse(parse_qs(urlparse(st3["auth_url"]).query)["callback_url"][0]).query)["state"][0]
    assert client.get(
        f"/api/v1/auth/providers/openrouter/callback?code=mob_code_3&state={state3}",
        follow_redirects=False,
    ).status_code == 302
    for _ in range(5):
        assert client.post(
            "/api/v1/auth/mobile/oauth/claim",
            json={"flow_id": st3["flow_id"], "claim_secret": "nope"},
        ).status_code == 403
    assert client.post(
        "/api/v1/auth/mobile/oauth/claim",
        json={"flow_id": st3["flow_id"], "claim_secret": st3["claim_secret"]},
    ).status_code == 404

    # 8h. Stateless mobile /test (kèm chặn SSRF) và /refresh (0 SQLite!)
    ssrf_test = client.post(
        "/api/v1/auth/mobile/test",
        json={"provider": "custom", "base_url": "http://169.254.169.254/latest/meta-data"},
    )
    assert ssrf_test.status_code == 400

    monkeypatch.setattr(settings, "GOOGLE_OAUTH_CLIENT_ID", "mob-cid")
    monkeypatch.setattr(settings, "GOOGLE_OAUTH_CLIENT_SECRET", "mob-csec")
    monkeypatch.setattr(
        provider_auth.httpx,
        "post",
        lambda url, data=None, timeout=20.0, **kw: SimpleNamespace(
            status_code=200,
            text="ok",
            json=lambda: {"access_token": "ya29.stateless_refreshed_1234", "expires_in": 3600},
        ),
    )
    ref_res = client.post("/api/v1/auth/mobile/refresh", json={"refresh_token": "1//client-refresh-tok"})
    assert ref_res.status_code == 200
    assert ref_res.headers.get("cache-control") == "no-store"
    assert ref_res.json()["access_token"] == "ya29.stateless_refreshed_1234"

    # Toàn bộ chuỗi Mobile OAuth + test + refresh KHÔNG ghi bất kỳ dòng nào vào SQLite!
    assert _snapshot_sqlite_counts() == before_db

    # 8i. Per-IP sliding-window rate limit: 20 req / 60s -> request thứ 21 trả 429
    provider_auth.clear_mobile_auth_rate_limits()
    rl_headers = {"X-Forwarded-For": "198.51.100.42"}
    for i in range(20):
        r_rl = client.post(
            "/api/v1/auth/mobile/oauth/claim",
            json={"flow_id": "missing", "claim_secret": "missing"},
            headers=rl_headers,
        )
        assert r_rl.status_code == 404, f"Unexpected status at req {i + 1}: {r_rl.status_code}"
    r_21 = client.post(
        "/api/v1/auth/mobile/oauth/claim",
        json={"flow_id": "missing", "claim_secret": "missing"},
        headers=rl_headers,
    )
    assert r_21.status_code == 429


# ==============================================================================
# 9. GET /api/v1/access/check additive enrichment + /app Cache-Control + v1.3.0
# ==============================================================================
def test_v13_09_access_check_enrichment_cache_control_and_version():
    before_db = _snapshot_sqlite_counts()
    r_chk = client.get("/api/v1/access/check?register=false")
    assert r_chk.status_code == 200
    body = r_chk.json()
    assert body["allowed"] is True
    assert body["access_key_present"] is False
    assert body["access_key_owner"] == ""
    assert body["server_ai_configured"] is False
    assert body["stateless_mode_supported"] is True
    # Server mở + ?register=false -> 0 ghi SQLite
    assert _snapshot_sqlite_counts() == before_db

    # Khi truyền Access Key hợp lệ -> access_key_present=True + access_key_owner đúng tên chủ key
    created_key = db.save_access_key({"code": "EDM-V13-TEST", "owner_name": "Cô Lan Toán 9", "max_devices": 3})
    r_chk_key = client.get(
        "/api/v1/access/check?register=false",
        headers={"X-Access-Key": created_key["code"]},
    )
    assert r_chk_key.status_code == 200
    kb = r_chk_key.json()
    assert kb["access_key_present"] is True
    assert kb["access_key_owner"] == "Cô Lan Toán 9"

    # Cache-Control trên /app & /mobile + version 1.3.0
    for ep in ("/app", "/mobile"):
        r_m = client.get(ep)
        assert r_m.status_code == 200
        cc = (r_m.headers.get("cache-control") or "").lower()
        assert "no-cache" in cc and "must-revalidate" in cc

    assert client.get("/health").json()["version"] == "1.3.2"
    assert client.get("/api/v1/health").json()["version"] == "1.3.2"


# ==============================================================================
# 10. Stateless Smart-Upload 2-Pass OCR Cap (<=1 Q/HS if <=8 pages, skip if >8) + Gemini Mobile OAuth
# ==============================================================================
def test_v13_10_stateless_smart_upload_reread_cap_and_gemini_mobile_oauth(monkeypatch):
    from backend.app.models.schemas import CriterionEvaluation, QuestionGradingResult
    from backend.app.services.student_clusterer import grade_smart_folder_multistudent

    # A. 2-Pass OCR cap khi persist=False
    reread_calls: list[str] = []

    def fake_extract_2q(proc_bytes, applied_transforms=None, **kw):
        return (
            [
                ExtractedQuestion(
                    question_id="Câu 1",
                    student_name_detected="HS Cap Test",
                    lines=[ExtractedLine(line_no=1, raw_text="2x = 8 => x = 4", latex="2x = 8 \\Rightarrow x = 4")],
                ),
                ExtractedQuestion(
                    question_id="Câu 2",
                    student_name_detected="HS Cap Test",
                    lines=[ExtractedLine(line_no=1, raw_text="3x = 9 => x = 2", latex="3x = 9 \\Rightarrow x = 2")],
                ),
            ],
            {"provider": "gemini", "model": "gemini-3.1-flash-lite", "input_tokens": 10, "output_tokens": 10, "thinking_tokens": 0, "total_tokens": 20},
        )

    def fake_reread(image_bytes, question_id, **kw):
        reread_calls.append(question_id)
        return None, {"provider": "gemini", "model": "gemini-3.1-flash-lite", "input_tokens": 0, "output_tokens": 0, "thinking_tokens": 0, "total_tokens": 0}

    def fake_multi_grade(qs, mv_map=None, **kw):
        return "Đề cap", [
            QuestionGradingResult(
                question_id=q.question_id,
                suggested_score=2.0,
                max_score=5.0,
                total_points=5.0,
                criteria_evaluations=[
                    CriterionEvaluation(criterion_id="C1", name="Giải", score=2.0, max_score=5.0, status="partial")
                ],
            )
            for q in qs
        ]

    monkeypatch.setattr(vision_agent, "api_key", "AIzaFakeCapLiveKey0001")
    monkeypatch.setattr(vision_agent, "extract_latex_with_usage", fake_extract_2q)
    monkeypatch.setattr(vision_agent, "reread_question_from_image", fake_reread)
    monkeypatch.setattr(reasoning_agent, "grade_auto_rubric_multi", fake_multi_grade)

    img = _make_jpeg()
    # <= 8 trang (1 trang, 2 câu lỗi) với persist=False -> tối đa 1 câu/HS!
    grade_smart_folder_multistudent([("p01.jpg", img)], routes.get_auto_rubric(), persist=False)
    assert len(reread_calls) == 1

    # > 8 trang (9 trang) với persist=False -> bỏ qua hoàn toàn 2-pass OCR (0 calls)!
    reread_calls.clear()
    nine_files = [(f"p{i:02d}.jpg", img) for i in range(1, 10)]
    grade_smart_folder_multistudent(nine_files, routes.get_auto_rubric(), persist=False)
    assert len(reread_calls) == 0

    # B. Gemini stateless mobile OAuth callback + mobile /test với access_token (0 SQLite!)
    before_db = _snapshot_sqlite_counts()
    monkeypatch.setattr(settings, "GOOGLE_OAUTH_CLIENT_ID", "g-mob-cid")
    monkeypatch.setattr(settings, "GOOGLE_OAUTH_CLIENT_SECRET", "g-mob-csec")
    st_g = client.post("/api/v1/auth/mobile/oauth/start", json={"provider": "gemini"})
    assert st_g.status_code == 200
    g_data = st_g.json()
    g_state = parse_qs(urlparse(g_data["auth_url"]).query)["state"][0]

    monkeypatch.setattr(
        provider_auth.httpx,
        "post",
        lambda url, data=None, timeout=25.0, **kw: SimpleNamespace(
            status_code=200,
            text="ok",
            json=lambda: {
                "access_token": "ya29.gemini_mob_access_01",
                "refresh_token": "1//gemini_mob_refresh_01",
                "expires_in": 3600,
            },
        ),
    )
    monkeypatch.setattr(
        provider_auth.httpx,
        "get",
        lambda url, headers=None, timeout=10.0, **kw: SimpleNamespace(
            status_code=200, json=lambda: {"email": "co_lan@truong.edu.vn"}
        ),
    )
    cb_g = client.get(
        f"/api/v1/auth/providers/gemini/callback?code=g_code_mob&state={g_state}",
        follow_redirects=False,
    )
    assert cb_g.status_code == 302
    assert f"#oauth_flow={g_data['flow_id']}&provider=gemini" in cb_g.headers["location"]

    claim_g = client.post(
        "/api/v1/auth/mobile/oauth/claim",
        json={"flow_id": g_data["flow_id"], "claim_secret": g_data["claim_secret"]},
    )
    assert claim_g.status_code == 200
    cg = claim_g.json()
    assert cg["provider"] == "gemini"
    assert cg["access_token"] == "ya29.gemini_mob_access_01"
    assert cg["refresh_token"] == "1//gemini_mob_refresh_01"
    assert cg["account_email"] == "co_lan@truong.edu.vn"

    # Mobile /test chấp nhận access_token riêng cho Gemini OAuth và trả latency_ms
    monkeypatch.setattr(
        provider_auth,
        "build_gemini_client",
        lambda **kw: SimpleNamespace(models=SimpleNamespace(generate_content=lambda **ckw: SimpleNamespace(text="pong"))),
    )
    t_res = client.post(
        "/api/v1/auth/mobile/test",
        json={"provider": "gemini", "auth_type": "oauth", "api_key": "", "access_token": cg["access_token"]},
    )
    assert t_res.status_code == 200
    assert t_res.json()["ok"] is True
    assert "latency_ms" in t_res.json()
    assert _snapshot_sqlite_counts() == before_db
