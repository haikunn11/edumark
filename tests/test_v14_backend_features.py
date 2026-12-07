from __future__ import annotations

import io
import json
import math
import os
import sqlite3
import time
import zipfile
from types import SimpleNamespace

import docx
from docx.oxml import parse_xml
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
import pytest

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
    GeometryDiagramSpec,
    GeometryPoint,
    GeometrySegment,
    LineType,
    QuestionGradingResult,
    QuestionRubric,
    RubricCriterion,
)
from backend.app.services import geometry_builder, provider_auth, rubric_builder
from backend.app.services.agent1_ocr import vision_agent
from backend.app.services.agent2_grader import (
    _build_strictness_policy,
    normalize_grading_strictness,
    reasoning_agent,
)
from backend.app.services.pipeline import grading_pipeline

client = TestClient(app)


def _make_jpeg(w: int = 600, h: int = 800, label: str = "EduMark v1.4.0") -> bytes:
    img = Image.new("RGB", (w, h), color=(250, 250, 250))
    draw = ImageDraw.Draw(img)
    draw.rectangle([24, 24, w - 24, h - 24], outline=(30, 30, 30), width=2)
    draw.line([(120, 120), (480, 500), (120, 500), (120, 120)], fill=(20, 20, 20), width=3)
    draw.text((40, 40), label, fill=(10, 10, 10))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=88)
    return buf.getvalue()


def _make_png(w: int = 320, h: int = 240) -> bytes:
    img = Image.new("RGB", (w, h), color=(245, 248, 255))
    draw = ImageDraw.Draw(img)
    for x in range(0, w, 12):
        draw.line([(x, 0), (w - x, h)], fill=(x % 200, (x * 3) % 200, 180), width=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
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
def _clean_v14_state(monkeypatch):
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
# 1. Feature #1: Lenient Grading (`grading_strictness`) Policies & Plumbing
# ==============================================================================
def test_v14_01_grading_strictness_policies_and_route_plumbing(monkeypatch):
    assert settings.VERSION == "1.4.0"
    assert client.get("/health").json()["version"] == "1.4.0"

    assert normalize_grading_strictness(None) == "lenient"
    assert normalize_grading_strictness("") == "lenient"
    assert normalize_grading_strictness("unknown") == "lenient"
    assert normalize_grading_strictness("STANDARD") == "standard"
    assert normalize_grading_strictness("strict") == "strict"

    pol_lenient = _build_strictness_policy("lenient")
    pol_std = _build_strictness_policy("standard")
    pol_strict = _build_strictness_policy("strict")

    # Lock #38.#4: lenient MUST retain literal substrings "0.25", "|A| = -k", '"Bỏ"' and remove "TRỪ ĐIỂM NGHIÊM"
    assert "0.25" in pol_lenient
    assert "|A| = -k" in pol_lenient
    assert '"Bỏ"' in pol_lenient
    assert "TRỪ ĐIỂM NGHIÊM" not in pol_lenient
    assert "50% đến 75%" in pol_lenient
    assert "CHẶT" in pol_strict.upper()
    assert "CHUẨN MỰC" in pol_std.upper()

    # Check all 4 prompts use strictness policy (and never contain legacy "TRỪ ĐIỂM NGHIÊM")
    q_one = ExtractedQuestion(question_id="Câu 1", lines=[ExtractedLine(line_no=1, raw_text="x=2", latex="x=2")])
    rq_one = QuestionRubric(
        question_id="Câu 1",
        question_text="Tìm x",
        max_score=2.0,
        criteria=[RubricCriterion(criterion_id="C1", name="Giải", max_score=2.0)],
    )
    p_auto = reasoning_agent._build_auto_rubric_prompt([q_one], grading_strictness="strict")
    p_rub = reasoning_agent._build_rubric_prompt(q_one, rq_one, grading_strictness="lenient")
    assert "CHẶT" in p_auto.upper() and "TRỪ ĐIỂM NGHIÊM" not in p_auto
    assert "THOÁNG" in p_rub.upper() and "TRỪ ĐIỂM NGHIÊM" not in p_rub

    # Plumbing across sync + async + folder + smart-upload routes (persist=false -> 0 SQLite)
    before_db = _snapshot_sqlite_counts()
    img = _make_jpeg()

    r1 = client.post(
        "/api/v1/submissions/grade",
        files={"file": ("p01.jpg", img, "image/jpeg")},
        data={"exam_id": "AUTO", "persist": "false", "grading_strictness": "strict"},
    )
    assert r1.status_code == 200 and r1.json()["grading_strictness"] == "strict"

    r2 = client.post(
        "/api/v1/submissions/grade-multipage",
        files=[("files", ("p01.jpg", img, "image/jpeg"))],
        data={"exam_id": "AUTO", "persist": "false", "grading_strictness": "standard"},
    )
    assert r2.status_code == 200 and r2.json()["grading_strictness"] == "standard"

    r3 = client.post(
        "/api/v1/submissions/grade-folder-upload",
        files=[("files", ("p01.jpg", img, "image/jpeg"))],
        data={"exam_id": "AUTO", "persist": "false", "grading_strictness": "strict"},
    )
    assert r3.status_code == 200 and r3.json()["grading_strictness"] == "strict"

    r4 = client.post(
        "/api/v1/submissions/grade-folder-smart-upload",
        files=[("files", ("p01.jpg", img, "image/jpeg"))],
        data={"exam_id": "AUTO", "persist": "false", "grading_strictness": "standard"},
    )
    assert r4.status_code == 200 and r4.json()["students"][0]["grading_strictness"] == "standard"

    # Async route preserves grading_strictness
    r5 = client.post(
        "/api/v1/submissions/grade-multipage-async",
        files=[("files", ("p01.jpg", img, "image/jpeg"))],
        data={"exam_id": "AUTO", "persist": "false", "grading_strictness": "strict"},
    )
    assert r5.status_code == 202
    jid, jsec = r5.json()["job_id"], r5.json()["job_secret"]
    for _ in range(80):
        rp = client.get(f"/api/v1/submissions/jobs/{jid}", headers={"X-Job-Secret": jsec})
        if rp.status_code == 200 and rp.json()["status"] == "completed":
            break
        time.sleep(0.04)
    rc = client.post(f"/api/v1/submissions/jobs/{jid}/claim", json={"job_secret": jsec})
    assert rc.status_code == 200
    assert rc.json()["result"]["grading_strictness"] == "strict"

    assert _snapshot_sqlite_counts() == before_db


# ==============================================================================
# 2. Feature #2a: Geometry Sanitizer, Symbolic Snap Ordering, XSS & Hard Caps
# ==============================================================================
def test_v14_02_geometry_sanitizer_symbolic_snap_ordering_xss_and_caps():
    # A. Symbolic snap (M midpoint of BC, D opposite ray MA with MD=MA) runs BEFORE isotropic [12..88] fit!
    # Raw coordinates deliberately place M slightly off midpoint & D pushing past x=100 after D = 2M - A.
    raw = {
        "title": "<svg onload=alert(1)>Tam giác ABC",
        "notes": "Giả thiết <script>bad()</script> M là trung điểm BC",
        "points": [
            {"id": "A", "x": 10.0, "y": 10.0},
            {"id": "B", "x": 40.0, "y": 50.0},
            {"id": "C", "x": 90.0, "y": 50.0},
            {"id": "M", "x": 68.0, "y": 53.0},  # True midpoint is (65, 50) -> within 18% tolerance
            {"id": "D", "x": 115.0, "y": 85.0},  # True 2M - A = (120, 90), pushes > 100 BEFORE fit!
            {"id": "<bad>", "x": 50.0, "y": 50.0},  # Invalid ID -> dropped
            {"id": "TOO_LONG_ID", "x": 50.0, "y": 50.0},  # > 6 chars -> dropped
        ],
        "segments": [
            {"p1": "A", "p2": "B", "style": "solid", "tick_marks": 0, "label": "<b>cạnh</b>"},
            {"p1": "B", "p2": "M", "style": "neon_invalid", "tick_marks": 1},  # Unknown style -> "solid"
            {"p1": "M", "p2": "C", "style": "dashed", "tick_marks": 1},
            {"p1": "A", "p2": "D", "style": "dotted", "tick_marks": 9},  # Clamped to 3
            {"p1": "A", "p2": "ZZZ", "style": "solid"},  # Dangling ref -> dropped
            {"p1": "A", "p2": "A", "style": "solid"},  # Degenerate -> dropped
        ],
        "circles": [
            {"center": "M", "radius": 10.0, "label": "<o>"},
            {"center": "ZZZ", "radius": 5.0},  # Dangling -> dropped
        ],
        "right_angles": [
            {"vertex": "A", "p1": "B", "p2": "C"},
            {"vertex": "A", "p1": "A", "p2": "C"},  # Not 3 distinct -> dropped
        ],
        "angle_arcs": [{"vertex": "M", "p1": "A", "p2": "B", "label": "60°", "arcs": 2}],
        "parallel_marks": [{"p1": "A", "p2": "B", "count": 2}, {"p1": "C", "p2": "D", "count": 2}],
    }
    ctx_text = "Cho tam giác ABC có M là trung điểm của BC. Trên tia đối của tia MA lấy điểm D sao cho MD = MA."
    spec = geometry_builder.sanitize_and_snap_geometry_spec(raw, context_text=ctx_text)
    assert spec is not None
    assert spec.view_box == "0 0 100 100"
    assert "<" not in spec.title and ">" not in spec.title
    assert "<" not in spec.notes and ">" not in spec.notes

    pts = {p.id: p for p in spec.points}
    assert set(pts.keys()) == {"A", "B", "C", "M", "D"}
    # ALL points strictly fit inside [12..88] even though D was snapped to (120, 90)!
    for p in spec.points:
        assert 12.0 <= p.x <= 88.0 and 12.0 <= p.y <= 88.0
    # Exact symbolic midpoint & opposite-ray equalities preserved after isotropic fit!
    assert pts["M"].x == pytest.approx(0.5 * (pts["B"].x + pts["C"].x), abs=0.05)
    assert pts["M"].y == pytest.approx(0.5 * (pts["B"].y + pts["C"].y), abs=0.05)
    assert pts["D"].x == pytest.approx(2.0 * pts["M"].x - pts["A"].x, abs=0.05)
    assert pts["D"].y == pytest.approx(2.0 * pts["M"].y - pts["A"].y, abs=0.05)

    segs = {(s.p1, s.p2): s for s in spec.segments}
    assert segs[("B", "M")].style == "solid"
    assert segs[("M", "C")].style == "dashed"
    assert segs[("A", "D")].style == "dotted" and segs[("A", "D")].tick_marks == 3
    assert "<" not in segs[("A", "B")].label
    assert len(spec.circles) == 1 and spec.circles[0].center == "M"
    assert len(spec.right_angles) == 1

    # B. Isotropic fit preserves exact 90-degree right angle even on wide rectangle
    rect_raw = {
        "points": [
            {"id": "A", "x": 0.0, "y": 0.0},
            {"id": "B", "x": 100.0, "y": 0.0},
            {"id": "C", "x": 0.0, "y": 20.0},
        ],
        "segments": [{"p1": "A", "p2": "B"}, {"p1": "A", "p2": "C"}],
    }
    rect_spec = geometry_builder.sanitize_and_snap_geometry_spec(rect_raw)
    rp = {p.id: p for p in rect_spec.points}
    dot = (rp["B"].x - rp["A"].x) * (rp["C"].x - rp["A"].x) + (rp["B"].y - rp["A"].y) * (rp["C"].y - rp["A"].y)
    assert abs(dot) < 1e-3
    # Aspect ratio 5:1 preserved!
    assert (rp["B"].x - rp["A"].x) / max(1e-6, rp["C"].y - rp["A"].y) == pytest.approx(5.0, abs=0.05)

    # C. Hard caps enforced (points<=24, segments<=40, circles<=8, right_angles<=12, angle_arcs<=12, parallel_marks<=12)
    many_pts = [{"id": f"P{i}", "x": float(i * 3), "y": float((i % 5) * 10)} for i in range(40)]
    many_segs = [{"p1": f"P{i}", "p2": f"P{j}"} for i in range(20) for j in range(i + 1, 20)]
    many_circs = [{"center": f"P{i}", "radius": 5.0} for i in range(15)]
    many_ra = [{"vertex": f"P{i}", "p1": "P0", "p2": "P1"} for i in range(2, 20)]
    many_aa = [{"vertex": f"P{i}", "p1": "P0", "p2": "P1"} for i in range(2, 20)]
    many_pm = [{"p1": "P0", "p2": f"P{i}"} for i in range(1, 20)]
    capped = geometry_builder.sanitize_and_snap_geometry_spec(
        {
            "points": many_pts,
            "segments": many_segs,
            "circles": many_circs,
            "right_angles": many_ra,
            "angle_arcs": many_aa,
            "parallel_marks": many_pm,
        }
    )
    assert len(capped.points) <= 24
    assert len(capped.segments) <= 40
    assert len(capped.circles) <= 8
    assert len(capped.right_angles) <= 12
    assert len(capped.angle_arcs) <= 12
    assert len(capped.parallel_marks) <= 12

    # D. Outward label repulsion separates close vertices (min_dist ~ 7.0)
    close_spec = geometry_builder.sanitize_and_snap_geometry_spec(
        {
            "points": [
                {"id": "A", "x": 50.0, "y": 50.0},
                {"id": "B", "x": 51.0, "y": 50.0},
                {"id": "C", "x": 90.0, "y": 90.0},
            ],
            "segments": [{"p1": "A", "p2": "B"}, {"p1": "B", "p2": "C"}],
        }
    )
    cpts = {p.id: p for p in close_spec.points}
    la = (cpts["A"].x + cpts["A"].label_dx, cpts["A"].y + cpts["A"].label_dy)
    lb = (cpts["B"].x + cpts["B"].label_dx, cpts["B"].y + cpts["B"].label_dy)
    assert math.hypot(la[0] - lb[0], la[1] - lb[1]) >= 6.5


# ==============================================================================
# 3. Feature #2b: Auto-Geometry Parallel Hide in Pipeline & Reconstruct Endpoint
# ==============================================================================
def test_v14_03_auto_geometry_parallel_pipeline_and_reconstruct_endpoint(monkeypatch):
    # A. 0-token cue detector ignores struck-through "Bỏ" lines & deduplicates Câu 4a/4b/4c -> 1 call
    q_alg = ExtractedQuestion(
        question_id="Câu 1",
        lines=[
            ExtractedLine(line_no=1, raw_text="2x = 6", latex="2x = 6"),
            ExtractedLine(line_no=2, raw_text="tam giác ABC bỏ", latex="", line_type=LineType.SCRATCH, is_strikethrough=True),
        ],
    )
    assert geometry_builder.has_geometry_cues(q_alg) is False

    q_4a = ExtractedQuestion(
        question_id="Câu 4a",
        lines=[ExtractedLine(line_no=1, page_no=2, raw_text="Cho tam giác ABC có M là trung điểm BC", latex="")],
    )
    q_4b = ExtractedQuestion(
        question_id="Câu 4b",
        lines=[ExtractedLine(line_no=1, page_no=2, raw_text="Chứng minh AB // DC", latex="")],
    )
    cand = geometry_builder.select_primary_geometry_candidate([q_alg, q_4a, q_4b])
    assert cand is not None
    assert cand[0].question_id == "Câu 4a" and cand[1] == 2
    assert "AB // DC" in cand[2]  # Combined sibling context!

    # B. Parallel execution in pipeline.py attaches diagram to Câu 4a & survives geometry failure
    monkeypatch.setattr(vision_agent, "api_key", "AIzaGeomPipelineTest01")
    monkeypatch.setattr(reasoning_agent, "api_key", "AIzaGeomPipelineTest01")

    monkeypatch.setattr(vision_agent, "extract_latex_multipage", lambda *a, **kw: [q_alg, q_4a, q_4b])
    monkeypatch.setattr(
        reasoning_agent,
        "grade_auto_rubric_multi",
        lambda qs, **kw: (
            "Đề hình học",
            [
                QuestionGradingResult(
                    question_id=q.question_id,
                    suggested_score=3.0,
                    max_score=3.0,
                    total_points=3.0,
                    criteria_evaluations=[CriterionEvaluation(criterion_id="C1", name="G", score=3.0, max_score=3.0)],
                )
                for q in qs
            ],
        ),
    )

    sample_diag = GeometryDiagramSpec(
        title="Tam giác ABC",
        points=[GeometryPoint(id="A", x=50, y=15), GeometryPoint(id="B", x=20, y=80), GeometryPoint(id="C", x=80, y=80)],
        segments=[GeometrySegment(p1="A", p2="B"), GeometrySegment(p1="B", p2="C"), GeometrySegment(p1="A", p2="C")],
    )
    geom_calls: list[str] = []

    def fake_extract_geom(image_bytes, question_id="Câu 1", context_text="", ocr_orientation_deg=0):
        geom_calls.append(question_id)
        return sample_diag, {"provider": "gemini", "model": "gemini-3-flash-preview", "input_tokens": 30, "output_tokens": 20, "thinking_tokens": 0, "total_tokens": 50}

    monkeypatch.setattr("backend.app.services.pipeline.extract_geometry_diagram_from_image", fake_extract_geom)

    img = _make_jpeg()
    rec = grading_pipeline.process_multipage_submission([img, img], routes.get_auto_rubric(), student_name="HS Hình", persist=False)
    assert geom_calls == ["Câu 4a"]  # Capped at <=1 primary diagram!
    by_qid = {qr.question_id: qr for qr in rec.question_results}
    assert by_qid["Câu 4a"].geometry_diagram is not None
    assert by_qid["Câu 1"].geometry_diagram is None
    assert by_qid["Câu 4b"].geometry_diagram is None

    # Failure safety: exception in geometry extractor never breaks grading!
    monkeypatch.setattr(
        "backend.app.services.pipeline.extract_geometry_diagram_from_image",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("geometry timeout")),
    )
    rec_safe = grading_pipeline.process_multipage_submission([img, img], routes.get_auto_rubric(), student_name="HS Safe", persist=False)
    assert len(rec_safe.question_results) == 3

    # C. Stateless POST /api/v1/submissions/reconstruct-geometry (0 SQLite, 0 disk, X-User-AI-*, 422 on none)
    before_db = _snapshot_sqlite_counts()
    before_uploads = _list_tree_files(settings.UPLOAD_DIR)
    seen_keys: list[str] = []

    def fake_gem_reconstruct(api_key="", **kw):
        seen_keys.append(api_key)

        def _gen(model, contents, config):
            return SimpleNamespace(
                text=json.dumps(
                    {
                        "has_diagram": True,
                        "title": "Tam giác vuông ABC",
                        "points": [
                            {"id": "A", "x": 20, "y": 20},
                            {"id": "B", "x": 20, "y": 80},
                            {"id": "C", "x": 80, "y": 80},
                        ],
                        "segments": [
                            {"p1": "A", "p2": "B", "style": "solid"},
                            {"p1": "B", "p2": "C", "style": "solid"},
                            {"p1": "A", "p2": "C", "style": "solid"},
                        ],
                        "right_angles": [{"vertex": "B", "p1": "A", "p2": "C"}],
                    }
                ),
                usage_metadata=SimpleNamespace(prompt_token_count=20, candidates_token_count=30, thoughts_token_count=0, total_token_count=50),
            )

        return SimpleNamespace(models=SimpleNamespace(generate_content=_gen))

    monkeypatch.setattr(provider_auth, "build_gemini_client", fake_gem_reconstruct)
    r_ok = client.post(
        "/api/v1/submissions/reconstruct-geometry",
        files={"file": ("p01.jpg", img, "image/jpeg")},
        data={
            "question_id": "Câu 4",
            "question_text": "Tam giác ABC vuông tại B",
            "ocr_lines_json": json.dumps([{"raw_text": "Góc B = 90 độ"}]),
            "persist": "false",
        },
        headers={
            "X-User-AI-Provider": "gemini",
            "X-User-AI-Auth-Type": "api_key",
            "X-User-AI-Key": "AIzaReconstructGeomSecret99",
        },
    )
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.headers.get("cache-control") == "no-store"
    body = r_ok.json()
    assert body["ok"] is True
    assert body["question_id"] == "Câu 4"
    assert len(body["diagram"]["points"]) == 3
    assert seen_keys == ["AIzaReconstructGeomSecret99"]

    # When no diagram present -> 422 E004
    monkeypatch.setattr(
        provider_auth,
        "build_gemini_client",
        lambda **kw: SimpleNamespace(
            models=SimpleNamespace(generate_content=lambda **ckw: SimpleNamespace(text='{"has_diagram": false}', usage_metadata=None))
        ),
    )
    r_none = client.post(
        "/api/v1/submissions/reconstruct-geometry",
        files={"file": ("p01.jpg", img, "image/jpeg")},
        data={"question_id": "Câu 1", "persist": "false"},
        headers={"X-User-AI-Provider": "gemini", "X-User-AI-Key": "AIzaReconstructGeomSecret99"},
    )
    assert r_none.status_code == 422
    assert r_none.json()["detail"]["error_code"] == "E004"

    assert _snapshot_sqlite_counts() == before_db
    assert _list_tree_files(settings.UPLOAD_DIR) == before_uploads


# ==============================================================================
# 4. Feature #3: Hints & Solutions (Bloat Guard + LaTeX + 0-Cost Fixed Rubric)
# ==============================================================================
def test_v14_04_hints_solutions_bloat_guard_and_reference_solution_wiring(monkeypatch):
    # A. Solved basic question -> bloat guard forces empty hint_steps & suggested_solution!
    _, res_basic_full = reasoning_agent._parse_auto_rubric_response(
        {
            "detected_exam_title": "Đề thử",
            "total_points": 2.0,
            "suggested_score": 2.0,
            "difficulty_level": "basic",
            "is_unsolved": False,
            "hint_steps": ["Không nên giữ khi đã đúng trọn điểm"],
            "suggested_solution": "x = 3",
            "criteria_evaluations": [{"criterion_id": "C1", "name": "Giải", "score": 2.0, "max_score": 2.0}],
        },
        primary_qid="Câu 1",
    )
    assert res_basic_full.difficulty_level == "basic"
    assert res_basic_full.hint_steps == []
    assert res_basic_full.suggested_solution == ""

    # B. Wrong question -> keeps hints & suggested_solution formatted via format_scientific_math_latex
    _, res_wrong = reasoning_agent._parse_auto_rubric_response(
        {
            "detected_exam_title": "Đề thử",
            "total_points": 2.0,
            "suggested_score": 1.0,
            "difficulty_level": "medium",
            "is_unsolved": False,
            "hint_steps": ["Tính đúng sqrt(4/25) = 2/5", "Rút gọn về -3/4"],
            "suggested_solution": "Ta có sqrt(4/25) - 1 = -3/5 => kết quả -3/5.",
            "criteria_evaluations": [{"criterion_id": "C1", "name": "Giải", "score": 1.0, "max_score": 2.0, "status": "partial"}],
        },
        primary_qid="Câu 2",
    )
    assert res_wrong.difficulty_level == "medium"
    assert r"$\sqrt{\frac{4}{25}}$" in res_wrong.hint_steps[0]
    assert r"$-\frac{3}{4}$" in res_wrong.hint_steps[1]
    assert r"$\Rightarrow$" in res_wrong.suggested_solution

    # C. Advanced question keeps hints even if earned == max
    _, res_adv_full = reasoning_agent._parse_auto_rubric_response(
        {
            "detected_exam_title": "Đề thử",
            "total_points": 1.0,
            "suggested_score": 1.0,
            "difficulty_level": "advanced",
            "hint_steps": ["Dùng bất đẳng thức |x - 1/2| >= 0"],
            "suggested_solution": "Min P = 5/4 khi x = 1/2.",
            "criteria_evaluations": [{"criterion_id": "C1", "name": "Giải", "score": 1.0, "max_score": 1.0}],
        },
        primary_qid="Câu 5",
    )
    assert res_adv_full.difficulty_level == "advanced"
    assert len(res_adv_full.hint_steps) == 1
    assert r"$\frac{5}{4}$" in res_adv_full.suggested_solution

    # D. Fixed rubric wires reference_solution into prompt AND auto-surfaces hints/solution at 0 LLM cost for skipped Q!
    rub = ExamRubric(
        exam_id="EXAM_REF_V14",
        title="Đề có lời giải chuẩn",
        total_points=4.0,
        questions=[
            QuestionRubric(
                question_id="Câu 1",
                question_text="Giải $2x = 6$",
                max_score=2.0,
                difficulty_level="basic",
                reference_solution="Chia hai vế cho 2 được $x = 3$.",
                hint_steps=["Chia cả hai vế cho 2."],
                criteria=[RubricCriterion(criterion_id="C1", name="Giải", max_score=2.0)],
            ),
            QuestionRubric(
                question_id="Câu 2",
                question_text="Bài nâng cao bỏ trống",
                max_score=2.0,
                difficulty_level="advanced",
                reference_solution="Áp dụng $|x| >= 0$ suy ra $\\min = 1/2$.",
                hint_steps=["Đánh giá trị tuyệt đối >= 0", "Xét dấu bằng xảy ra tại x = 0"],
                criteria=[RubricCriterion(criterion_id="C2", name="Chứng minh", max_score=2.0)],
            ),
        ],
    )
    seen_prompt: list[str] = []

    def fake_gem_fixed(prompt: str):
        seen_prompt.append(prompt)
        return {
            "questions": [
                {
                    "question_id": "Câu 1",
                    "total_points": 2.0,
                    "suggested_score": 2.0,
                    "difficulty_level": "basic",
                    "criteria_evaluations": [{"criterion_id": "C1", "name": "Giải", "score": 2.0, "max_score": 2.0}],
                }
            ]
        }

    monkeypatch.setattr(reasoning_agent, "api_key", "AIzaFixedRefKey01")
    monkeypatch.setattr(reasoning_agent, "_generate_gemini_json", fake_gem_fixed)

    # Student only did Câu 1, skipped Câu 2!
    sq1 = ExtractedQuestion(question_id="Câu 1", lines=[ExtractedLine(line_no=1, raw_text="x = 3", latex="x = 3")])
    results, _ = reasoning_agent.grade_with_exam_rubric([sq1], rub)
    assert len(seen_prompt) == 1
    assert "LỜI GIẢI & ĐÁP ÁN CHUẨN THAM KHẢO" in seen_prompt[0]
    assert "Chia hai vế cho 2 được $x = 3$." in seen_prompt[0]

    by_qid = {r.question_id: r for r in results}
    assert by_qid["Câu 2"].is_unsolved is True
    assert by_qid["Câu 2"].difficulty_level == "advanced"
    assert by_qid["Câu 2"].suggested_score == 0.0
    assert len(by_qid["Câu 2"].hint_steps) == 2
    assert r"$\min = \frac{1}{2}$" in by_qid["Câu 2"].suggested_solution
    assert r"$|x| \ge 0$" in by_qid["Câu 2"].suggested_solution


# ==============================================================================
# 5. Feature #4: Rubric Studio (.docx OMML, Security, 3 Modes & Truncation Salvage)
# ==============================================================================
def _build_test_docx_with_omml_table_and_image() -> bytes:
    doc = docx.Document()
    p1 = doc.add_paragraph("Câu 1 (2đ): Tính giá trị biểu thức ")
    omml_xml = (
        '<m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">'
        "  <m:f>"
        "    <m:num><m:r><m:t>3</m:t></m:r></m:num>"
        "    <m:den><m:r><m:t>4</m:t></m:r></m:den>"
        "  </m:f>"
        "  <m:r><m:t>+</m:t></m:r>"
        "  <m:rad><m:e><m:r><m:t>25</m:t></m:r></m:e></m:rad>"
        "  <m:r><m:t>+</m:t></m:r>"
        "  <m:sSup><m:e><m:r><m:t>x</m:t></m:r></m:e><m:sup><m:r><m:t>2</m:t></m:r></m:sup></m:sSup>"
        "</m:oMath>"
    )
    p1._p.append(parse_xml(omml_xml))

    tbl = doc.add_table(rows=2, cols=2)
    tbl.cell(0, 0).text = "Câu"
    tbl.cell(0, 1).text = "Điểm"
    merged_cell = tbl.cell(1, 0).merge(tbl.cell(1, 1))
    merged_cell.text = "Câu 2: Hình học tam giác ABC"

    doc.add_paragraph("Câu 3: Tìm giá trị nhỏ nhất.")

    buf = io.BytesIO()
    doc.save(buf)
    base_bytes = buf.getvalue()

    # Inject 1 valid raster PNG (>= 4KB), 1 tiny icon (< 4KB), and 1 WMF (skipped) into word/media/
    out_buf = io.BytesIO()
    big_png = _make_png(480, 360)
    assert len(big_png) >= 4096
    with zipfile.ZipFile(io.BytesIO(base_bytes), "r") as zin, zipfile.ZipFile(out_buf, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            zout.writestr(item, zin.read(item.filename))
        zout.writestr("word/media/image1.png", big_png)
        zout.writestr("word/media/tiny_bullet.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 50)
        zout.writestr("word/media/legacy_vector.wmf", b"\xd7\xcd\xc6\x9a" + b"\x00" * 6000)
    return out_buf.getvalue()


def test_v14_05_rubric_studio_docx_omml_security_3modes_and_truncation_salvage(monkeypatch):
    # A. DOCX OMML + body order + merged table dedupe + raster image extraction (>=4KB, skip WMF/tiny)
    docx_bytes = _build_test_docx_with_omml_table_and_image()
    doc_text, doc_imgs = rubric_builder.extract_content_from_docx(docx_bytes, "de_toan7.docx")
    assert r"\frac{3}{4}" in doc_text
    assert r"\sqrt{25}" in doc_text
    assert "x^{2}" in doc_text
    # Document order preserved: Câu 1 -> Table (Câu 2, deduplicated once) -> Câu 3
    pos1 = doc_text.find("Câu 1")
    pos2 = doc_text.find("Câu 2: Hình học tam giác ABC")
    pos3 = doc_text.find("Câu 3")
    assert 0 <= pos1 < pos2 < pos3
    assert doc_text.count("Câu 2: Hình học tam giác ABC") == 1
    assert len(doc_imgs) == 1  # Only big_png kept; tiny_bullet & legacy_vector.wmf skipped!

    # B. Security guards: reject OLE2 .doc, ZIP bomb (>500 entries), rubric_json > 512KB
    before_db = _snapshot_sqlite_counts()
    r_doc = client.post(
        "/api/v1/exams/generate-from-files",
        files=[("files", ("de_cu.doc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 128, "application/msword"))],
        data={"save_immediately": "false"},
    )
    assert r_doc.status_code == 400
    assert r_doc.json()["detail"]["error_code"] == "E001"
    assert ".docx" in r_doc.json()["detail"]["message"]

    # ZIP bomb (> 500 entries)
    bomb_buf = io.BytesIO()
    with zipfile.ZipFile(bomb_buf, "w", zipfile.ZIP_DEFLATED) as zb:
        for i in range(505):
            zb.writestr(f"f{i}.txt", "a")
    r_bomb = client.post(
        "/api/v1/exams/generate-from-files",
        files=[("files", ("bomb.docx", bomb_buf.getvalue(), "application/octet-stream"))],
        data={"save_immediately": "false"},
    )
    assert r_bomb.status_code == 400

    # rubric_json > 512KB rejected with 413 E003
    r_big_rj = client.post(
        "/api/v1/submissions/grade",
        files={"file": ("p01.jpg", _make_jpeg(), "image/jpeg")},
        data={"exam_id": "AUTO", "persist": "false", "rubric_json": "x" * (513 * 1024)},
    )
    assert r_big_rj.status_code == 413
    assert r_big_rj.json()["detail"]["error_code"] == "E003"

    # C. iOS Safari `.docx` upload with `application/octet-stream` + save_immediately=false -> 200 & 0 SQLite!
    r_docx = client.post(
        "/api/v1/exams/generate-from-files",
        files=[("files", ("de_toan7.docx", docx_bytes, "application/octet-stream"))],
        data={"title": "Đề 7 Word", "grade": "7", "total_points": "10.0", "mode": "exam_only_presolve", "save_immediately": "false"},
    )
    assert r_docx.status_code == 200, r_docx.text
    d_docx = r_docx.json()
    assert d_docx["source_mode"] == "exam_only_presolve"
    assert len(d_docx["questions"]) >= 3
    assert d_docx["total_points"] == pytest.approx(10.0, abs=0.01)

    # D. ai_generate mode with empty exam_text (topic only) + save_immediately=false -> 200 & 0 SQLite!
    r_gen = client.post(
        "/api/v1/exams/generate-from-text",
        json={
            "exam_text": "",
            "title": "Đề tự sinh Toán 7",
            "grade": 7,
            "total_points": 10.0,
            "mode": "ai_generate",
            "question_count": 5,
            "difficulty": "mixed",
            "topic": "Số hữu tỉ và tam giác bằng nhau",
            "save_immediately": False,
        },
    )
    assert r_gen.status_code == 200, r_gen.text
    d_gen = r_gen.json()
    assert d_gen["source_mode"] == "ai_generate"
    assert len(d_gen["questions"]) == 5
    assert d_gen["total_points"] == pytest.approx(10.0, abs=0.01)
    assert all(q["reference_solution"] for q in d_gen["questions"])
    assert all(len(q["hint_steps"]) >= 1 for q in d_gen["questions"])

    # E. rubric_with_key preserves teacher's exact point weights (does NOT override to 0.25!)
    raw_teacher_key = json.dumps(
        {
            "title": "Đề đáp án chuẩn GV",
            "grade": 8,
            "total_points": 4.0,
            "questions": [
                {
                    "question_id": "Câu 1",
                    "question_text": "Tính sqrt(4/25)",
                    "max_score": 1.2,
                    "difficulty_level": "basic",
                    "reference_solution": "Kết quả 2/5.",
                    "hint_steps": ["Khai căn tử và mẫu"],
                    "criteria": [{"criterion_id": "C1", "name": "Đáp số", "max_score": 1.2, "required_logic": "2/5"}],
                },
                {
                    "question_id": "Câu 2",
                    "question_text": "Chứng minh AB // DC",
                    "max_score": 2.8,
                    "difficulty_level": "medium",
                    "reference_solution": "Suy ra AB // DC.",
                    "criteria": [{"criterion_id": "C2", "name": "Chứng minh", "max_score": 2.8, "required_logic": "AB // DC"}],
                },
            ],
        }
    )
    parsed_key = rubric_builder._parse_rubric_json(raw_teacher_key, "Fallback", 8, 10.0, source_mode="rubric_with_key")
    assert parsed_key.source_mode == "rubric_with_key"
    assert [q.max_score for q in parsed_key.questions] == [1.2, 2.8]
    assert parsed_key.total_points == 4.0
    assert r"$\sqrt{\frac{4}{25}}$" in parsed_key.questions[0].question_text
    assert r"$\frac{2}{5}$" in parsed_key.questions[0].reference_solution
    assert r"$AB \parallel DC$" in parsed_key.questions[1].question_text

    # F. Truncated-root salvage recovers complete questions when long presolve JSON is cut mid-tail
    truncated_rubric_json = (
        '{"title": "Đề dài bị cắt", "grade": 9, "total_points": 10.0, "questions": ['
        '{"question_id": "Câu 1", "question_text": "Giải 2x = 6", "max_score": 5.0, "reference_solution": "x = 3", "criteria": [{"criterion_id": "C1", "name": "Giải", "max_score": 5.0}]},'
        '{"question_id": "Câu 2", "question_text": "Giải 3x = 12", "max_score": 5.0, "reference_solution": "x = 4", "criteria": [{"criterion_id": "C2", "name": "Giải", "max_score": 5.0}]},'
        '{"question_id": "Câu 3", "question_text": "Bị cắt ngang ở giữa chừng...'
    )
    salvaged = rubric_builder._parse_rubric_json(truncated_rubric_json, "Fallback", 9, 10.0, source_mode="exam_only_presolve")
    assert salvaged.title == "Đề dài bị cắt"
    assert [q.question_id for q in salvaged.questions] == ["Câu 1", "Câu 2"]
    assert salvaged.total_points == pytest.approx(10.0, abs=0.01)

    # Zero SQLite writes across ALL save_immediately=false / security tests!
    assert _snapshot_sqlite_counts() == before_db
