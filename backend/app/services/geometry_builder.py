from __future__ import annotations

import base64
import json
import math
import re
from typing import Any

from backend.app.models.schemas import (
    ExtractedQuestion,
    GeometryAngleArc,
    GeometryCircle,
    GeometryDiagramSpec,
    GeometryParallelMark,
    GeometryPoint,
    GeometryRightAngle,
    GeometrySegment,
    LineType,
)
from backend.app.services.agent1_ocr import (
    OCRApiError,
    _extract_balanced_json,
    _extract_parent_num,
    _resize_for_vision_api,
    _safe_json_loads,
    prepare_oriented_page_bytes,
    vision_agent,
)
from backend.app.services.provider_auth import (
    _format_credits_402_hint,
    _is_credits_402_error,
    _redact_secret,
    get_ai_request_context,
)

# Hard safety caps locked in v1.4.0 consensus (#38)
MAX_GEOM_POINTS = 24
MAX_GEOM_SEGMENTS = 40
MAX_GEOM_CIRCLES = 8
MAX_GEOM_RIGHT_ANGLES = 12
MAX_GEOM_ANGLE_ARCS = 12
MAX_GEOM_PARALLEL_MARKS = 12

_VALID_POINT_ID_RE = re.compile(r"^[A-Za-z0-9_'′]{1,6}$")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")
_ALLOWED_STYLES = frozenset({"solid", "dashed", "dotted"})

_GEOMETRY_CUE_RE = re.compile(
    r"(?:"
    r"tam\s+giác|\\triangle|Δ\s*[A-Z]{2,3}|"
    r"hình\s+(?:thang|bình\s+hành|chữ\s+nhật|vuông|thoi)|"
    r"tứ\s+giác|đường\s+tròn|tâm\s+[A-Z]\b|bán\s+kính|"
    r"trung\s+điểm|vuông\s+góc|\\perp|⊥|"
    r"song\s+song|\\parallel|∥|\b[A-Z]{2}\s*//\s*[A-Z]{2}\b|"
    r"tia\s+phân\s+giác|đường\s+cao|đường\s+trung\s+(?:tuyến|trực)|"
    r"\\widehat|\\angle|góc\s+vuông|cắt\s+nhau\s+tại|tia\s+đối|"
    r"cạnh\s+huyền|đối\s+đỉnh|so\s+le\s+trong|đồng\s+vị"
    r")",
    flags=re.IGNORECASE,
)

_DISCARDED_LINE_RE = re.compile(r"(?:^|\b)(?:bỏ|gạch\s*bỏ|hình\s*sai)(?:\b|$)", flags=re.IGNORECASE)

_MIDPOINT_CUE_PATTERNS: tuple[re.Pattern, ...] = (
    re.compile(
        r"\b([A-Z][0-9'′]?)\s+là\s+trung\s+điểm(?:\s+(?:của\s+)?(?:đoạn\s+thẳng\s+|đoạn\s+|cạnh\s+)?)?\s*([A-Z][0-9'′]?)\s*([A-Z][0-9'′]?)\b"
    ),
    re.compile(
        r"trung\s+điểm\s+([A-Z][0-9'′]?)\s+của(?:\s+(?:đoạn\s+thẳng\s+|đoạn\s+|cạnh\s+))?\s*([A-Z][0-9'′]?)\s*([A-Z][0-9'′]?)\b",
        flags=re.IGNORECASE,
    ),
)

_OPPOSITE_RAY_RE = re.compile(
    r"tia\s+đối(?:\s+của)?(?:\s+tia)?\s+([A-Z][0-9'′]?)\s*([A-Z][0-9'′]?)[^.;\n]{0,60}?"
    r"(?:lấy|chọn|vẽ)(?:\s+điểm)?\s+([A-Z][0-9'′]?)[^.;\n]{0,60}?"
    r"sao\s+cho\s+([A-Z][0-9'′]?)\s*([A-Z][0-9'′]?)\s*=\s*([A-Z][0-9'′]?)\s*([A-Z][0-9'′]?)",
    flags=re.IGNORECASE,
)


def _clean_geom_text(value: Any, max_len: int = 120) -> str:
    """Làm sạch mọi chuỗi nhãn hình học (zero-XSS: loại bỏ `<`, `>`, ký tự điều khiển)."""
    s = str(value or "")
    s = _CONTROL_CHARS_RE.sub(" ", s)
    s = s.replace("<", "").replace(">", "")
    s = re.sub(r"\s+", " ", s).strip()
    return s[:max_len]


def _safe_finite_float(val: Any) -> float | None:
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    if math.isnan(f) or math.isinf(f):
        return None
    return f


def _active_question_text(question: ExtractedQuestion) -> str:
    parts: list[str] = []
    if question.question_text and not _DISCARDED_LINE_RE.search(question.question_text):
        parts.append(question.question_text)
    for ln in question.lines or []:
        if ln.is_strikethrough or ln.line_type == LineType.SCRATCH:
            continue
        txt = f"{ln.raw_text or ''} {ln.latex or ''}".strip()
        if not txt or _DISCARDED_LINE_RE.fullmatch(txt.strip(" .:()[]")):
            continue
        parts.append(txt)
    return "\n".join(parts)


def has_geometry_cues(question: ExtractedQuestion) -> bool:
    """Bộ phát hiện 0-token xem câu hỏi có nội dung Hình học cần dựng lại hình vẽ không (bỏ qua dòng gạch bỏ)."""
    return bool(_GEOMETRY_CUE_RE.search(_active_question_text(question)))


def select_primary_geometry_candidate(
    extracted_questions: list[ExtractedQuestion],
) -> tuple[ExtractedQuestion, int, str] | None:
    """
    Chọn tối đa 1 câu Hình học chính trong bài làm (gom ngữ cảnh từ các ý con cùng câu cha như `Câu 4a/4b/4c`
    để chỉ gọi Vision 1 lần duy nhất cho cả hình vẽ chung).
    Trả về `(primary_question, page_no, combined_context_text)` hoặc `None`.
    """
    geom_qs = [q for q in (extracted_questions or []) if has_geometry_cues(q)]
    if not geom_qs:
        return None

    primary_q = geom_qs[0]
    parent_num = _extract_parent_num(primary_q.question_id)

    # Xác định số trang chứa câu hình học chính
    active_pages = [
        ln.page_no
        for ln in (primary_q.lines or [])
        if not ln.is_strikethrough and ln.line_type != LineType.SCRATCH and ln.page_no >= 1
    ]
    page_no = active_pages[0] if active_pages else 1

    # Gom toàn bộ giả thiết hình học từ các ý con cùng câu cha (vd 4a + 4b + 4c)
    ctx_parts: list[str] = []
    for q in extracted_questions:
        same_family = (
            q is primary_q
            or (parent_num is not None and _extract_parent_num(q.question_id) == parent_num)
        )
        if same_family:
            txt = _active_question_text(q)
            if txt:
                ctx_parts.append(f"[{q.question_id}] {txt}")

    return primary_q, page_no, "\n".join(ctx_parts)


def _apply_symbolic_geometric_snaps(
    pts_by_id: dict[str, dict[str, float]],
    context_text: str,
) -> None:
    """
    Bước A (CHẠY TRƯỚC KHI FIT [12..88]!):
    Khớp chính xác tọa độ toán học cho các giả thiết Hình học THCS phổ biến:
    1. `M là trung điểm của BC` -> snap `M = (B + C) / 2` nếu nằm trong sai số 18%.
    2. `Trên tia đối của tia MA lấy D sao cho MD = MA` -> snap `D = 2M - A` nếu nằm đúng phía đối diện.
    """
    if not context_text or len(pts_by_id) < 3:
        return

    xs = [p["x"] for p in pts_by_id.values()]
    ys = [p["y"] for p in pts_by_id.values()]
    span = max(max(xs) - min(xs), max(ys) - min(ys), 1.0)

    # 1. Midpoint snap
    for pat in _MIDPOINT_CUE_PATTERNS:
        for m in pat.finditer(context_text):
            mid_id, b_id, c_id = m.group(1), m.group(2), m.group(3)
            if mid_id in pts_by_id and b_id in pts_by_id and c_id in pts_by_id and len({mid_id, b_id, c_id}) == 3:
                pb, pc, pm = pts_by_id[b_id], pts_by_id[c_id], pts_by_id[mid_id]
                tx = 0.5 * (pb["x"] + pc["x"])
                ty = 0.5 * (pb["y"] + pc["y"])
                dist = math.hypot(pm["x"] - tx, pm["y"] - ty)
                if dist <= 0.18 * span:
                    pm["x"] = tx
                    pm["y"] = ty

    # 2. Opposite-ray equal-length snap (e.g. "trên tia đối của tia MA lấy D sao cho MD = MA")
    for m in _OPPOSITE_RAY_RE.finditer(context_text):
        origin_id, ref_id, new_id = m.group(1), m.group(2), m.group(3)
        seg1 = {m.group(4), m.group(5)}
        seg2 = {m.group(6), m.group(7)}
        expected_pair_1 = {origin_id, new_id}
        expected_pair_2 = {origin_id, ref_id}
        if not ((seg1 == expected_pair_1 and seg2 == expected_pair_2) or (seg1 == expected_pair_2 and seg2 == expected_pair_1)):
            continue
        if origin_id in pts_by_id and ref_id in pts_by_id and new_id in pts_by_id and len({origin_id, ref_id, new_id}) == 3:
            pm, pa, pd = pts_by_id[origin_id], pts_by_id[ref_id], pts_by_id[new_id]
            vx_a, vy_a = pa["x"] - pm["x"], pa["y"] - pm["y"]
            vx_d, vy_d = pd["x"] - pm["x"], pd["y"] - pm["y"]
            norm_a = math.hypot(vx_a, vy_a)
            norm_d = math.hypot(vx_d, vy_d)
            if norm_a < 1e-4:
                continue
            target_x = 2.0 * pm["x"] - pa["x"]
            target_y = 2.0 * pm["y"] - pa["y"]
            dist_to_target = math.hypot(pd["x"] - target_x, pd["y"] - target_y)
            cos_sim = ((vx_a * vx_d + vy_a * vy_d) / (norm_a * norm_d)) if norm_d > 1e-4 else -1.0
            if cos_sim <= 0.25 or dist_to_target <= 0.45 * span:
                pd["x"] = target_x
                pd["y"] = target_y


def sanitize_and_snap_geometry_spec(
    raw_spec: dict | GeometryDiagramSpec | None,
    context_text: str = "",
) -> GeometryDiagramSpec | None:
    """
    Bộ kiểm định, chống XSS và hiệu chuẩn hình học cho `GeometryDiagramSpec`:
    1. Chặt chẽ schema: bỏ raw `<svg>`, strip `<`/`>`/control chars, kiểm regex point ID `^[A-Za-z0-9_'′]{1,6}$`,
       áp trần cứng (`points<=24`, `segments<=40`, `circles<=8`, `right_angles<=12`, `angle_arcs<=12`, `parallel_marks<=12`),
       ép `style` về `solid|dashed|dotted` (lạ -> `solid`), kiểm toàn vẹn tham chiếu.
    2. Chạy Symbolic Midpoint & Opposite-Ray Snap TRƯỚC KHI fit khung hình (bảo đảm `D = 2M - A` không bị tràn biên!).
    3. Fit đẳng hướng (isotropic aspect-preserving) toàn bộ điểm + đường tròn vào `[12..88] × [12..88]` (`viewBox="0 0 100 100"`),
       bảo toàn chính xác góc vuông 90° và tỉ lệ độ dài.
    4. Đặt nhãn `(label_dx, label_dy)` hướng ra ngoài cạnh kề + đẩy tránh chồng nhãn (`min_dist = 7.0`).
    """
    if raw_spec is None:
        return None
    if isinstance(raw_spec, GeometryDiagramSpec):
        data = raw_spec.model_dump()
    elif isinstance(raw_spec, dict):
        data = raw_spec
    else:
        return None

    if data.get("has_diagram") is False:
        return None
    if isinstance(data.get("diagram"), dict):
        data = data["diagram"]

    # 1. Lọc và kiểm chuẩn danh sách điểm
    raw_points = data.get("points") or []
    if not isinstance(raw_points, list):
        return None
    pts_by_id: dict[str, dict[str, float]] = {}
    point_order: list[str] = []
    for item in raw_points:
        if len(point_order) >= MAX_GEOM_POINTS:
            break
        if not isinstance(item, dict):
            continue
        pid = str(item.get("id") or "").strip()
        if not pid or not _VALID_POINT_ID_RE.fullmatch(pid) or pid in pts_by_id:
            continue
        fx = _safe_finite_float(item.get("x"))
        fy = _safe_finite_float(item.get("y"))
        if fx is None or fy is None:
            continue
        pts_by_id[pid] = {"x": fx, "y": fy}
        point_order.append(pid)

    if len(point_order) < 2:
        return None

    # 2. Lọc segments, circles, right_angles, angle_arcs, parallel_marks theo referential integrity + hard caps
    valid_ids = set(point_order)

    clean_segments: list[dict[str, Any]] = []
    seen_seg_keys: dict[tuple[str, str], int] = {}
    for seg in (data.get("segments") or []):
        if len(clean_segments) >= MAX_GEOM_SEGMENTS:
            break
        if not isinstance(seg, dict):
            continue
        p1 = str(seg.get("p1") or "").strip()
        p2 = str(seg.get("p2") or "").strip()
        if p1 not in valid_ids or p2 not in valid_ids or p1 == p2:
            continue
        style_raw = str(seg.get("style") or "solid").strip().lower()
        style = style_raw if style_raw in _ALLOWED_STYLES else "solid"
        try:
            ticks = max(0, min(3, int(seg.get("tick_marks") or 0)))
        except (TypeError, ValueError):
            ticks = 0
        lbl = _clean_geom_text(seg.get("label"), max_len=24)
        key = (p1, p2) if p1 < p2 else (p2, p1)
        if key in seen_seg_keys:
            existing = clean_segments[seen_seg_keys[key]]
            if ticks > existing["tick_marks"]:
                existing["tick_marks"] = ticks
            if lbl and not existing["label"]:
                existing["label"] = lbl
            continue
        seen_seg_keys[key] = len(clean_segments)
        clean_segments.append({"p1": p1, "p2": p2, "style": style, "tick_marks": ticks, "label": lbl})

    clean_circles: list[dict[str, Any]] = []
    for circ in (data.get("circles") or []):
        if len(clean_circles) >= MAX_GEOM_CIRCLES:
            break
        if not isinstance(circ, dict):
            continue
        center = str(circ.get("center") or "").strip()
        radius = _safe_finite_float(circ.get("radius"))
        if center not in valid_ids or radius is None or radius <= 0.0:
            continue
        clean_circles.append(
            {
                "center": center,
                "radius": radius,
                "label": _clean_geom_text(circ.get("label"), max_len=24),
            }
        )

    if not clean_segments and not clean_circles:
        return None

    clean_right_angles: list[GeometryRightAngle] = []
    for ra in (data.get("right_angles") or []):
        if len(clean_right_angles) >= MAX_GEOM_RIGHT_ANGLES:
            break
        if not isinstance(ra, dict):
            continue
        v = str(ra.get("vertex") or "").strip()
        p1 = str(ra.get("p1") or "").strip()
        p2 = str(ra.get("p2") or "").strip()
        if v in valid_ids and p1 in valid_ids and p2 in valid_ids and len({v, p1, p2}) == 3:
            clean_right_angles.append(GeometryRightAngle(vertex=v, p1=p1, p2=p2))

    clean_angle_arcs: list[GeometryAngleArc] = []
    for aa in (data.get("angle_arcs") or []):
        if len(clean_angle_arcs) >= MAX_GEOM_ANGLE_ARCS:
            break
        if not isinstance(aa, dict):
            continue
        v = str(aa.get("vertex") or "").strip()
        p1 = str(aa.get("p1") or "").strip()
        p2 = str(aa.get("p2") or "").strip()
        if v not in valid_ids or p1 not in valid_ids or p2 not in valid_ids or len({v, p1, p2}) < 3:
            continue
        try:
            arcs = max(1, min(3, int(aa.get("arcs") or 1)))
        except (TypeError, ValueError):
            arcs = 1
        clean_angle_arcs.append(
            GeometryAngleArc(
                vertex=v,
                p1=p1,
                p2=p2,
                label=_clean_geom_text(aa.get("label"), max_len=24),
                arcs=arcs,
            )
        )

    clean_parallel_marks: list[GeometryParallelMark] = []
    for pm in (data.get("parallel_marks") or []):
        if len(clean_parallel_marks) >= MAX_GEOM_PARALLEL_MARKS:
            break
        if not isinstance(pm, dict):
            continue
        p1 = str(pm.get("p1") or "").strip()
        p2 = str(pm.get("p2") or "").strip()
        if p1 not in valid_ids or p2 not in valid_ids or p1 == p2:
            continue
        try:
            cnt = max(1, min(3, int(pm.get("count") or 1)))
        except (TypeError, ValueError):
            cnt = 1
        clean_parallel_marks.append(GeometryParallelMark(p1=p1, p2=p2, count=cnt))

    # 3. Symbolic Midpoint & Opposite-Ray Snapping (CHẠY TRƯỚC isotropic fit!)
    _apply_symbolic_geometric_snaps(pts_by_id, context_text)

    # 4. Isotropic Aspect-Preserving Fit vào [12..88] × [12..88] (tính cả bán kính đường tròn!)
    min_x = min(p["x"] for p in pts_by_id.values())
    max_x = max(p["x"] for p in pts_by_id.values())
    min_y = min(p["y"] for p in pts_by_id.values())
    max_y = max(p["y"] for p in pts_by_id.values())
    for circ in clean_circles:
        cp = pts_by_id[circ["center"]]
        r = circ["radius"]
        min_x = min(min_x, cp["x"] - r)
        max_x = max(max_x, cp["x"] + r)
        min_y = min(min_y, cp["y"] - r)
        max_y = max(max_y, cp["y"] + r)

    span = max(max_x - min_x, max_y - min_y)
    cx_src = 0.5 * (min_x + max_x)
    cy_src = 0.5 * (min_y + max_y)
    if span < 1e-6:
        scale = 1.0
    else:
        scale = 76.0 / span

    for pid in point_order:
        p = pts_by_id[pid]
        p["x"] = round(max(12.0, min(88.0, 50.0 + (p["x"] - cx_src) * scale)), 2)
        p["y"] = round(max(12.0, min(88.0, 50.0 + (p["y"] - cy_src) * scale)), 2)

    final_circles: list[GeometryCircle] = []
    for circ in clean_circles:
        r_scaled = round(max(1.5, min(38.0, circ["radius"] * scale)), 2)
        final_circles.append(GeometryCircle(center=circ["center"], radius=r_scaled, label=circ["label"]))

    # 5. Tính vị trí nhãn (label_dx, label_dy) hướng ra ngoài cạnh kề + đẩy chống chồng nhãn (min_dist = 7.0)
    adj: dict[str, list[str]] = {pid: [] for pid in point_order}
    for seg in clean_segments:
        adj[seg["p1"]].append(seg["p2"])
        adj[seg["p2"]].append(seg["p1"])

    mean_x = sum(pts_by_id[pid]["x"] for pid in point_order) / len(point_order)
    mean_y = sum(pts_by_id[pid]["y"] for pid in point_order) / len(point_order)

    label_pos: dict[str, list[float]] = {}
    for pid in point_order:
        px, py = pts_by_id[pid]["x"], pts_by_id[pid]["y"]
        neighbors = adj.get(pid) or []
        vx, vy = 0.0, 0.0
        for nb in neighbors:
            nx, ny = pts_by_id[nb]["x"], pts_by_id[nb]["y"]
            dx, dy = nx - px, ny - py
            d = math.hypot(dx, dy)
            if d > 1e-4:
                vx += dx / d
                vy += dy / d
        if math.hypot(vx, vy) > 1e-3:
            # Đẩy ngược chiều tổng vector các cạnh kề (hướng ra ngoài hình)
            ox, oy = -vx, -vy
        else:
            ox, oy = px - mean_x, py - mean_y
            if math.hypot(ox, oy) < 1e-3:
                ox, oy = 0.0, -1.0
        olen = math.hypot(ox, oy) or 1.0
        dx_init = (ox / olen) * 4.5
        dy_init = (oy / olen) * 4.5
        label_pos[pid] = [
            max(4.0, min(96.0, px + dx_init)),
            max(4.0, min(96.0, py + dy_init)),
        ]

    # 3-pass label repulsion (min_dist = 7.0)
    min_label_dist = 7.0
    for _ in range(3):
        for i in range(len(point_order)):
            pid_i = point_order[i]
            for j in range(i + 1, len(point_order)):
                pid_j = point_order[j]
                lx_i, ly_i = label_pos[pid_i]
                lx_j, ly_j = label_pos[pid_j]
                dx = lx_j - lx_i
                dy = ly_j - ly_i
                dist = math.hypot(dx, dy)
                if dist < min_label_dist:
                    if dist < 1e-4:
                        ux, uy = 1.0, 0.0
                    else:
                        ux, uy = dx / dist, dy / dist
                    push = 0.5 * (min_label_dist - dist) + 0.1
                    label_pos[pid_i][0] = max(4.0, min(96.0, lx_i - ux * push))
                    label_pos[pid_i][1] = max(4.0, min(96.0, ly_i - uy * push))
                    label_pos[pid_j][0] = max(4.0, min(96.0, lx_j + ux * push))
                    label_pos[pid_j][1] = max(4.0, min(96.0, ly_j + uy * push))

    final_points: list[GeometryPoint] = []
    for pid in point_order:
        px, py = pts_by_id[pid]["x"], pts_by_id[pid]["y"]
        lx, ly = label_pos[pid]
        dx = max(-12.0, min(12.0, lx - px))
        dy = max(-12.0, min(12.0, ly - py))
        final_points.append(
            GeometryPoint(
                id=pid,
                x=px,
                y=py,
                label_dx=round(dx, 2),
                label_dy=round(dy, 2),
            )
        )

    final_segments = [GeometrySegment(**seg) for seg in clean_segments]
    title = _clean_geom_text(data.get("title"), max_len=120)
    notes = _clean_geom_text(data.get("notes"), max_len=240)

    return GeometryDiagramSpec(
        title=title,
        view_box="0 0 100 100",
        points=final_points,
        segments=final_segments,
        circles=final_circles,
        right_angles=clean_right_angles,
        angle_arcs=clean_angle_arcs,
        parallel_marks=clean_parallel_marks,
        notes=notes,
    )


def _build_geometry_extraction_prompt(question_id: str, context_text: str) -> str:
    ctx_snippet = (context_text or "").strip()[:1600]
    return f"""Bạn là chuyên gia Hình học THCS/THPT Việt Nam. Hãy quan sát ảnh bài làm viết tay và trích xuất HÌNH VẼ HÌNH HỌC của câu `{question_id}` thành đặc tả tọa độ JSON chính xác để hệ thống vẽ lại bằng vector SVG sắc nét.

NGỮ CẢNH LỜI GIẢI / GIẢ THIẾT (để đối chiếu đúng tên đỉnh, trung điểm, góc vuông, song song):
{ctx_snippet or "(Không có ngữ cảnh chữ; chỉ đọc trực tiếp từ hình vẽ trong ảnh)"}

QUY TẮC BẮT BUỘC:
1. **BỎ QUA HÌNH BỊ GẠCH BỎ:** Nếu học sinh vẽ nhầm, gạch chéo hoặc ghi chữ `"Bỏ"` / `"Sai"` cạnh một hình phác thảo -> TUYỆT ĐỐI BỎ QUA hình đó, CHỈ dựng lại hình vẽ chính thức được giữ lại!
2. Nếu trên ảnh KHÔNG có hình vẽ hình học rõ ràng (chỉ có chữ/đại số), trả về `{{"has_diagram": false}}`.
3. **KHÔNG TRẢ VỀ HTML/SVG:** Tuyệt đối không viết thẻ `<svg>` hay HTML. Chỉ trả về tọa độ hình học trong hệ trục `0..100` (`x` tăng từ trái sang phải, `y` tăng từ trên xuống dưới).
4. **CHÍNH XÁC HÌNH HỌC:**
   - Góc vuông phải đặt đúng tọa độ 90° và ghi rõ trong `right_angles`.
   - Trung điểm `M` của `BC` phải đặt đúng ở chính giữa `(B+C)/2` và gắn `tick_marks` bằng nhau trên `BM`, `MC`.
   - Hai đoạn bằng nhau khác nhóm dùng `tick_marks` khác số gạch (`1`, `2`, `3`); hai đường song song ghi vào `parallel_marks`; đường phụ/nét đứt đặt `"style": "dashed"`.
   - Tên điểm chỉ dùng 1-6 ký tự chuẩn (`A`, `B`, `C`, `M`, `D`, `O`, `H`, `I`, `A'`).
   - Giới hạn an toàn: tối đa 24 điểm, 40 đoạn thẳng, 8 đường tròn.

TRẢ VỀ JSON HỢP LỆ (KHÔNG markdown fence):
{{
  "has_diagram": true,
  "title": "<Tên ngắn hình vẽ, vd: Tam giác ABC với trung tuyến AM kéo dài đến D>",
  "view_box": "0 0 100 100",
  "points": [
    {{"id": "A", "x": 45, "y": 15, "label_dx": 0, "label_dy": -4}},
    {{"id": "B", "x": 18, "y": 55, "label_dx": -4, "label_dy": 2}},
    {{"id": "C", "x": 80, "y": 55, "label_dx": 4, "label_dy": 2}}
  ],
  "segments": [
    {{"p1": "A", "p2": "B", "style": "solid", "tick_marks": 0, "label": ""}},
    {{"p1": "B", "p2": "C", "style": "solid", "tick_marks": 0, "label": ""}},
    {{"p1": "A", "p2": "C", "style": "solid", "tick_marks": 0, "label": ""}}
  ],
  "circles": [],
  "right_angles": [],
  "angle_arcs": [],
  "parallel_marks": [],
  "notes": "<Ghi chú ngắn gọn giả thiết trên hình nếu cần>"
}}
"""


def extract_geometry_diagram_from_image(
    image_bytes: bytes,
    question_id: str = "Câu 1",
    context_text: str = "",
    ocr_orientation_deg: int = 0,
) -> tuple[GeometryDiagramSpec | None, dict]:
    """
    Trích xuất đặc tả vector `GeometryDiagramSpec` từ ảnh bài làm viết tay bằng Vision API nhẹ
    (`max_output_tokens=2048`, `thinking_budget=0`, `timeout_ms=45_000`, oriented pre-warp `max_side=1800`)
    và chạy qua bộ kiểm định + snap tọa độ `sanitize_and_snap_geometry_spec`.
    Thread-safe: ghi nhận usage qua `AIRequestContext.record_ocr_usage()` thay vì mutate global `vision_agent.last_usage`.
    """
    rt = vision_agent._resolve_runtime()
    provider = vision_agent._active_provider()
    usage_out: dict[str, Any] = {
        "provider": provider,
        "model": "mock",
        "input_tokens": 0,
        "output_tokens": 0,
        "thinking_tokens": 0,
        "total_tokens": 0,
    }
    if provider == "mock" or not image_bytes:
        return None, usage_out

    try:
        img_for_vision = prepare_oriented_page_bytes(
            image_bytes,
            ocr_orientation_deg=ocr_orientation_deg,
            max_side=1800,
        )
    except Exception:
        img_for_vision = _resize_for_vision_api(image_bytes, max_side=1800)

    prompt = _build_geometry_extraction_prompt(question_id=question_id, context_text=context_text)
    raw_text = ""

    def _record_usage_threadsafe(u: dict[str, Any]) -> None:
        usage_out.update(u)
        ctx = get_ai_request_context()
        if ctx is not None:
            ctx.record_ocr_usage(u)

    if provider == "gemini":
        from google.genai import types
        from backend.app.services.provider_auth import build_gemini_client

        client = build_gemini_client(
            api_key=rt["api_key"],
            oauth_credentials=rt["oauth_credentials"],
            account_id=rt["account_id"],
            timeout_ms=45_000,
        )
        candidates: list[str] = []
        for m in (
            rt["vision_model"],
            "gemini-3-flash-preview",
            "gemini-2.5-flash",
            "gemini-3.1-flash-lite",
            "gemini-3.1-flash-lite-preview",
            "gemini-flash-lite-latest",
        ):
            if m and m not in candidates:
                candidates.append(m)

        last_exc: Exception | None = None
        for model_id in candidates:
            cfg_kwargs: dict[str, Any] = {
                "response_mime_type": "application/json",
                "temperature": 0.0,
                "max_output_tokens": 2048,
            }
            try:
                cfg_kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=0)
            except Exception:
                pass
            try:
                try:
                    resp = client.models.generate_content(
                        model=model_id,
                        contents=[prompt, types.Part.from_bytes(data=img_for_vision, mime_type="image/jpeg")],
                        config=types.GenerateContentConfig(**cfg_kwargs),
                    )
                except Exception as tc_err:
                    if (
                        any(k in str(tc_err).lower() for k in ("thinking", "invalid_argument", "400"))
                        and "thinking_config" in cfg_kwargs
                    ):
                        cfg_kwargs.pop("thinking_config", None)
                        resp = client.models.generate_content(
                            model=model_id,
                            contents=[prompt, types.Part.from_bytes(data=img_for_vision, mime_type="image/jpeg")],
                            config=types.GenerateContentConfig(**cfg_kwargs),
                        )
                    else:
                        raise

                um = getattr(resp, "usage_metadata", None)
                if um:
                    in_t = int(getattr(um, "prompt_token_count", 0) or 0)
                    out_t = int(getattr(um, "candidates_token_count", 0) or 0)
                    th_t = int(getattr(um, "thoughts_token_count", 0) or 0)
                    tot_t = int(getattr(um, "total_token_count", in_t + out_t + th_t) or (in_t + out_t + th_t))
                    _record_usage_threadsafe(
                        {
                            "provider": "gemini",
                            "model": model_id,
                            "input_tokens": in_t,
                            "output_tokens": out_t,
                            "thinking_tokens": th_t,
                            "total_tokens": tot_t,
                        }
                    )
                raw_text = resp.text or ""
                if raw_text:
                    break
            except Exception as exc:
                last_exc = exc
                err_s = _redact_secret(str(exc), rt.get("secret", ""))
                if any(code in err_s for code in ("401", "403", "API_KEY_INVALID", "PERMISSION_DENIED")):
                    raise OCRApiError(f"Gemini API Key không hợp lệ khi dựng lại hình: {err_s}", error_code="E008")
                continue
        if not raw_text and last_exc is not None:
            err_msg = _redact_secret(str(last_exc), rt.get("secret", ""))
            err_code = "E006" if ("429" in err_msg or "quota" in err_msg.lower()) else "E008"
            raise OCRApiError(f"Không thể dựng lại hình từ Gemini Vision: {err_msg}", error_code=err_code)

    elif provider == "openai":
        from backend.app.services.provider_auth import build_openai_client

        client = build_openai_client(
            api_key=rt["openai_api_key"],
            base_url=rt["openai_base_url"],
            extra_headers=rt["openai_extra_headers"],
            timeout=45.0,
        )
        b64 = base64.b64encode(img_for_vision).decode("utf-8")
        try:
            resp = vision_agent._openai_chat_json(
                client,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}", "detail": "high"}},
                        ],
                    }
                ],
                max_tokens=2048,
                model_override=rt["openai_model"],
            )
        except Exception as exc:
            err_msg = _redact_secret(str(exc), rt.get("secret", ""))
            if _is_credits_402_error(err_msg):
                raise OCRApiError(_format_credits_402_hint(rt["provider_name"] or "openrouter"), error_code="E_CREDITS_402")
            err_code = "E006" if ("429" in err_msg or "quota" in err_msg.lower() or "rate" in err_msg.lower()) else "E008"
            raise OCRApiError(f"Không thể dựng lại hình: {err_msg}", error_code=err_code)

        u = getattr(resp, "usage", None)
        if u:
            in_t = int(getattr(u, "prompt_tokens", 0) or 0)
            out_t = int(getattr(u, "completion_tokens", 0) or 0)
            _record_usage_threadsafe(
                {
                    "provider": rt["provider_name"] or "openai",
                    "model": rt["openai_model"],
                    "input_tokens": in_t,
                    "output_tokens": out_t,
                    "thinking_tokens": 0,
                    "total_tokens": in_t + out_t,
                }
            )
        raw_text = resp.choices[0].message.content or ""

    if not raw_text:
        return None, usage_out

    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()

    try:
        parsed = _safe_json_loads(cleaned)
    except json.JSONDecodeError:
        cand = _extract_balanced_json(cleaned)
        if not cand:
            return None, usage_out
        try:
            parsed = _safe_json_loads(cand)
        except Exception:
            return None, usage_out

    if not isinstance(parsed, dict):
        return None, usage_out

    spec = sanitize_and_snap_geometry_spec(parsed, context_text=context_text)
    return spec, usage_out
