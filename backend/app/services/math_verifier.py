from __future__ import annotations

import re
from typing import Any

import sympy as sp
from sympy.parsing.sympy_parser import (
    parse_expr,
    standard_transformations,
    implicit_multiplication_application,
    convert_xor,
)

from backend.app.models.schemas import ExtractedQuestion, LineType, MathVerificationSummary

_TRANSFORMS = standard_transformations + (implicit_multiplication_application, convert_xor)


def _extract_braced_group(s: str, start: int) -> tuple[str, int] | None:
    """Đọc một nhóm `{...}` cân bằng ngoặc bắt đầu tại hoặc sau `start` (bỏ qua khoảng trắng)."""
    n = len(s)
    pos = start
    while pos < n and s[pos].isspace():
        pos += 1
    if pos >= n or s[pos] != "{":
        return None
    depth = 0
    for i in range(pos, n):
        ch = s[i]
        if ch in ("{", "}") and i > 0 and s[i - 1] == "\\":
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return s[pos + 1 : i], i + 1
    return None


_FRAC_CMD_RE = re.compile(r"\\[dt]?frac(?![a-zA-Z])")
_FRAC_SHORT_DIGIT_RE = re.compile(r"\\[dt]?frac([0-9])([0-9])(?![0-9])")
_FRAC_SHORT_ALPHA_RE = re.compile(r"\\[dt]?frac\s*([a-zA-Z])\s*([a-zA-Z])(?![a-zA-Z])")
_SQRT_CMD_RE = re.compile(r"\\sqrt(?![a-zA-Z])")
_CASE_BRANCH_RE = re.compile(
    r"(?:\bth\s*\d*\b|trường\s*hợp|truong\s*hop|\bhoặc\b|\bhoac\b|\bvới\b|\bvoi\b|\bnếu\b|\bneu\b|\bkhi\b)",
    re.IGNORECASE,
)


def _latex_frac_to_ascii(expr: str) -> str:
    """Chuyển \\frac/\\dfrac/\\tfrac (hỗ trợ ngoặc lồng nhau như \\frac{\\sqrt{4}}{2}, \\frac{x^{2}-1}{x-1} & \\frac12) thành ((a)/(b))."""
    cur = expr
    for _ in range(8):
        out: list[str] = []
        pos = 0
        changed = False
        while pos < len(cur):
            m = _FRAC_CMD_RE.search(cur, pos)
            if not m:
                out.append(cur[pos:])
                break
            g1 = _extract_braced_group(cur, m.end())
            if g1 is not None:
                num, after_num = g1
                g2 = _extract_braced_group(cur, after_num)
                if g2 is not None:
                    den, after_den = g2
                    out.append(cur[pos : m.start()])
                    out.append(f"(({num})/({den}))")
                    pos = after_den
                    changed = True
                    continue
            out.append(cur[pos : m.end()])
            pos = m.end()
        nxt = "".join(out)
        if not changed or nxt == cur:
            cur = nxt
            break
        cur = nxt

    cur = _FRAC_SHORT_DIGIT_RE.sub(r"((\1)/(\2))", cur)
    cur = _FRAC_SHORT_ALPHA_RE.sub(r"((\1)/(\2))", cur)
    return cur


def _latex_sqrt_to_ascii(expr: str) -> str:
    """Chuyển \\sqrt{...} (hỗ trợ ngoặc lồng nhau như \\sqrt{x^{2}+1}, \\sqrt{7+\\sqrt{4}}) thành sqrt(...)."""
    cur = expr
    for _ in range(8):
        out: list[str] = []
        pos = 0
        changed = False
        while pos < len(cur):
            m = _SQRT_CMD_RE.search(cur, pos)
            if not m:
                out.append(cur[pos:])
                break
            g = _extract_braced_group(cur, m.end())
            if g is not None:
                inner, after_g = g
                out.append(cur[pos : m.start()])
                out.append(f"sqrt({inner})")
                pos = after_g
                changed = True
                continue
            out.append(cur[pos : m.end()])
            pos = m.end()
        nxt = "".join(out)
        if not changed or nxt == cur:
            cur = nxt
            break
        cur = nxt
    return cur


def _latex_pow_braces_to_parens(expr: str) -> str:
    """Chuyển số mũ LaTeX `^{...}` (cân bằng ngoặc) sang `^(...)` để SymPy parse được `x^{2}`."""
    cur = expr
    for _ in range(8):
        out: list[str] = []
        pos = 0
        changed = False
        while pos < len(cur):
            caret = cur.find("^", pos)
            if caret == -1:
                out.append(cur[pos:])
                break
            g = _extract_braced_group(cur, caret + 1)
            if g is not None:
                inner, after_g = g
                out.append(cur[pos:caret])
                out.append(f"^({inner})")
                pos = after_g
                changed = True
                continue
            out.append(cur[pos : caret + 1])
            pos = caret + 1
        nxt = "".join(out)
        if not changed or nxt == cur:
            cur = nxt
            break
        cur = nxt
    return cur


def _expand_latex_math_ops(expr: str) -> str:
    """Chạy xen kẽ `_latex_frac_to_ascii` & `_latex_sqrt_to_ascii` (tối đa 4 vòng) rồi chuẩn hóa mũ `^{...}`."""
    cur = expr
    for _ in range(4):
        nxt = _latex_sqrt_to_ascii(_latex_frac_to_ascii(cur))
        if nxt == cur:
            break
        cur = nxt
    return _latex_pow_braces_to_parens(cur)


def _normalize_math_fragment(raw: str) -> str:
    """Chuẩn hóa một mảnh phương trình LaTeX/text sang chuỗi SymPy parse được."""
    s = raw.strip()
    if not s:
        return ""
    s = s.replace("$", "")
    s = re.sub(r"\\text\{[^}]*\}", " ", s)
    s = re.sub(r"\\left|\\right|\\,|\\;|\\:|\\!", "", s)
    s = _expand_latex_math_ops(s)
    s = s.replace("\\cdot", "*").replace("\\times", "*").replace("×", "*")
    s = s.replace("\\div", "/").replace("÷", "/")
    s = s.replace("−", "-").replace("–", "-")
    # Loại bỏ các lời dẫn tiếng Việt phổ biến trước biểu thức
    s = re.sub(
        r"^(?:ta có|suy ra|vậy|tương đương|khi đó|do đó|giải|đkxđ|điều kiện|kết luận|cách\s*\d+|c\d+)\s*[:.]?\s*",
        "",
        s,
        flags=re.IGNORECASE,
    )
    # Loại bỏ phần chú thích tiếng Việt trong ngoặc cuối dòng, ví dụ "(thỏa mãn)", "(tinh sai)"
    s = re.sub(r"\([^)]*[àáảãạăắằẳẵặâấầẩẫậèéẻẽẹêếềểễệìíỉĩịòóỏõọôốồổỗộơớờởỡợùúủũụưứừửữựỳýỷỹỵđ][^)]*\)", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\((?:thoa man|tinh sai|tm|loai|nhan|dkxd)[^)]*\)", "", s, flags=re.IGNORECASE)
    s = s.strip(" .,;:")
    return s


def _parse_single_equation(eq_text: str) -> tuple[sp.Eq, set[sp.Symbol]] | None:
    """Parse một phương trình 'LHS = RHS' thành SymPy Eq. Trả về None nếu không parse được."""
    cleaned = _normalize_math_fragment(eq_text)
    if "=" not in cleaned:
        return None
    # Bỏ qua tập nghiệm S = {3}, bất đẳng thức !=, <=, >=
    if any(tok in cleaned for tok in ("!=", "\\neq", "≠", "<=", ">=", "{", "}", "\\{")):
        return None
    parts = cleaned.split("=")
    if len(parts) != 2:
        return None
    lhs_s, rhs_s = parts[0].strip(), parts[1].strip()
    if not lhs_s or not rhs_s:
        return None
    # Chỉ nhận biểu thức toán học sạch (ký tự biến ASCII, số, toán tử, hàm sqrt)
    allowed = re.compile(r"^[0-9a-zA-Z\s\+\-\*/\^\(\)\.]+$")
    if not (allowed.match(lhs_s) and allowed.match(rhs_s)):
        return None
    try:
        local_dict: dict[str, Any] = {
            "x": sp.Symbol("x"),
            "y": sp.Symbol("y"),
            "z": sp.Symbol("z"),
            "t": sp.Symbol("t"),
            "m": sp.Symbol("m"),
            "k": sp.Symbol("k"),
            "sqrt": sp.sqrt,
        }
        lhs = parse_expr(lhs_s, local_dict=local_dict, transformations=_TRANSFORMS)
        rhs = parse_expr(rhs_s, local_dict=local_dict, transformations=_TRANSFORMS)
        eq = sp.Eq(lhs, rhs)
        syms = eq.free_symbols
        if not syms or len(syms) > 2:
            return None
        return eq, syms
    except Exception:
        return None


def _extract_equations_from_line(text: str) -> list[tuple[str, sp.Eq, set[sp.Symbol]]]:
    """Tách các bước phương trình trên cùng 1 dòng ngăn bởi <=> hoặc =>."""
    chunks = re.split(r"\\Leftrightarrow|\\Rightarrow|<=>|=>|⇔|⇒", text)
    parsed: list[tuple[str, sp.Eq, set[sp.Symbol]]] = []
    for chunk in chunks:
        res = _parse_single_equation(chunk)
        if res is not None:
            eq, syms = res
            parsed.append((chunk.strip(), eq, syms))
    return parsed


def _solve_univariate(eq: sp.Eq, sym: sp.Symbol) -> set[sp.Expr] | None:
    """Giải phương trình 1 ẩn trả về tập nghiệm chuẩn hóa."""
    try:
        sols = sp.solve(eq, sym)
        return {sp.simplify(s) for s in sols if s.is_real is not False}
    except Exception:
        return None


def _normalize_numeric_expr(raw: str, strip_vn_thousands: bool = False) -> str:
    """Chuẩn hóa biểu thức số học, tiền tệ, phần trăm (20%) và góc hình học (180° - 70°)."""
    s = (raw or "").strip()
    if not s:
        return ""
    # Nếu có lời dẫn kiểu "Số tiền còn lại: 700.000 - 640.000" -> lấy phần sau dấu hai chấm cuối
    if ":" in s:
        left_c, right_c = s.rsplit(":", 1)
        if re.search(r"[a-zA-Zà-ỹÀ-Ỹ]", left_c) and re.search(r"\d", right_c):
            s = right_c.strip()

    s = s.replace("$", "")
    s = re.sub(r"\\text\{[^}]*\}", " ", s)
    s = re.sub(r"\\left|\\right|\\,|\\;|\\:|\\!", "", s)
    # Bỏ ký hiệu độ của góc trước khi chuẩn hóa số mũ (180^\circ -> 180, 70° -> 70)
    s = re.sub(r"\^\{?\s*\\circ\s*\}?|\\circ|°", "", s)
    s = _expand_latex_math_ops(s)
    s = s.replace("\\cdot", "*").replace("\\times", "*").replace("×", "*")
    s = s.replace("\\div", "/").replace("÷", "/")
    s = s.replace("−", "-").replace("–", "-")
    # Bỏ đơn vị phổ biến tiếng Việt (đồng, đ, VND, cm, m...)
    s = re.sub(r"\((?:đồng|đ|vnd|cm|mm|dm|m|km|g|kg)\)", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"\b(?:đồng|vnd|cm|mm|dm|km|kg)\b", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"(?<=\d)\s*đ\b", "", s, flags=re.IGNORECASE)
    # Luôn gom dấu phân cách hàng nghìn nhiều nhóm (1.250.000) và phân cách khoảng trắng (500 000)
    s = re.sub(r"(?<!\d)(\d{1,3}(?:\.\d{3}){2,})(?!\d)", lambda m: m.group(1).replace(".", ""), s)
    s = re.sub(r"(?<!\d)(\d{1,3}(?:\s+\d{3})+)(?!\d)", lambda m: re.sub(r"\s+", "", m.group(1)), s)
    # Chỉ bỏ dấu chấm hàng nghìn 1 nhóm (250.000 -> 250000) khi ở chế độ VN thousands
    if strip_vn_thousands:
        s = re.sub(r"(?<!\d)(\d{1,3}(?:\.\d{3})+)(?!\d)", lambda m: m.group(1).replace(".", ""), s)
    # Dấu chấm viết tay trước phần trăm hoặc sau ngoặc đóng: "(800000).20%" -> "(800000)*20%"
    s = re.sub(r"\)\s*\.\s*(?=\d|\()", ")*", s)
    # Chuyển phần trăm 20% -> (20/100)
    s = re.sub(r"(\d+(?:\.\d+)?)\s*%", r"(\1/100)", s)
    s = s.strip(" .,;:")
    return s


def _eval_numeric_pair(expr_a: str, expr_b: str) -> tuple[bool, float, float] | None:
    if not expr_a or not expr_b:
        return None
    has_op = any(op in (expr_a + expr_b) for op in ("+", "-", "*", "/", "^", "sqrt"))
    if not has_op and expr_a.strip() == expr_b.strip():
        return None
    try:
        local_dict: dict[str, Any] = {"sqrt": sp.sqrt}
        va = complex(sp.N(parse_expr(expr_a, local_dict=local_dict, transformations=_TRANSFORMS)))
        vb = complex(sp.N(parse_expr(expr_b, local_dict=local_dict, transformations=_TRANSFORMS)))
        if abs(va.imag) > 1e-6 or abs(vb.imag) > 1e-6:
            return None
        return (abs(va.real - vb.real) <= 1e-4, va.real, vb.real)
    except Exception:
        return None


_VN_THOUSANDS_HINT_RE = re.compile(
    r"\d{1,3}(?:\.\d{3}){2,}(?!\d)|\d{1,3}\.000(?!\d)|(?:đồng|vnd)\b|(?<=\d)\s*đ\b",
    re.IGNORECASE,
)


def _check_arithmetic_line(text: str) -> list[tuple[str, bool, str]]:
    """
    Kiểm chứng tính đúng/sai của các phép tính số học, căn bậc hai, tiền tệ, phần trăm và số đo góc
    (ví dụ: `1.125 * 8 = 9`, `\\sqrt{9} + \\sqrt{16} = 7`, `250.000 * 2 = 500.000 đ`, `180° - 70° = 110°`).
    Trả về list[(expr_desc, is_valid, issue_msg)].
    """
    results: list[tuple[str, bool, str]] = []
    pure_num_re = re.compile(r"^(?:sqrt|[0-9\s\+\-\*/\^\(\)\.])+$")
    chunks = re.split(r"\\Leftrightarrow|\\Rightarrow|<=>|=>|⇔|⇒", text or "")

    for chunk in chunks:
        if "=" not in chunk:
            continue
        if any(tok in chunk for tok in ("!=", "\\neq", "≠", "<=", ">=", "\\{", "\\}")) or re.search(r"s\s*=\s*\{", chunk, re.IGNORECASE):
            continue
        segs = chunk.split("=")
        kept_segs: list[tuple[str, str, str]] = []
        for seg in segs:
            ns_dec = _normalize_numeric_expr(seg, strip_vn_thousands=False)
            ns_vn = _normalize_numeric_expr(seg, strip_vn_thousands=True)
            dec_ok = bool(ns_dec and pure_num_re.match(ns_dec) and re.search(r"\d", ns_dec))
            vn_ok = bool(ns_vn and pure_num_re.match(ns_vn) and re.search(r"\d", ns_vn))
            if dec_ok or vn_ok:
                kept_segs.append((seg.strip(), ns_dec if dec_ok else "", ns_vn if vn_ok else ""))

        for i in range(len(kept_segs) - 1):
            raw_a, dec_a, vn_a = kept_segs[i]
            raw_b, dec_b, vn_b = kept_segs[i + 1]
            dec_res = _eval_numeric_pair(dec_a, dec_b)
            vn_res = _eval_numeric_pair(vn_a, vn_b) if (vn_a != dec_a or vn_b != dec_b) else dec_res
            if dec_res is None and vn_res is None:
                continue

            looks_vn = bool(_VN_THOUSANDS_HINT_RE.search(f"{raw_a} {raw_b}"))
            chosen_err: tuple[float, float] | None = None
            if looks_vn:
                if (vn_res and vn_res[0]) or (dec_res and dec_res[0]):
                    results.append((f"{raw_a} = {raw_b}", True, ""))
                    continue
                chosen = vn_res or dec_res
                chosen_err = (chosen[1], chosen[2]) if chosen else None
            else:
                if (dec_res and dec_res[0]) or (vn_res and vn_res[0]):
                    results.append((f"{raw_a} = {raw_b}", True, ""))
                    continue
                chosen = dec_res or vn_res
                chosen_err = (chosen[1], chosen[2]) if chosen else None

            if chosen_err is not None:
                va_r, vb_r = chosen_err
                exp_fmt = int(round(va_r)) if abs(va_r - round(va_r)) < 1e-6 else round(va_r, 4)
                got_fmt = int(round(vb_r)) if abs(vb_r - round(vb_r)) < 1e-6 else round(vb_r, 4)
                results.append(
                    (
                        f"{raw_a} = {raw_b}",
                        False,
                        f"Tính toán sai ('{raw_a} = {raw_b}'): giá trị đúng là {exp_fmt}, nhưng bài viết ra {got_fmt}.",
                    )
                )

    return results


def verify_question_math(question: ExtractedQuestion) -> MathVerificationSummary:
    """
    Kiểm chứng toán học tất định bằng SymPy cho toàn bộ các dòng lời giải:
    - Đại số (phương trình 1 ẩn tương đương qua từng dòng; cảnh báo mất nghiệm nếu không phân nhánh TH)
    - Số học, căn bậc hai, tiền tệ, phần trăm (số thập phân `1.125`, hàng nghìn `250.000`, `20%`)
    - Góc hình học (`180° - 70° = 110°`)
    (tự động bỏ qua các dòng học sinh đã gạch bỏ `is_strikethrough` / `SCRATCH`).
    """
    active_lines = [
        line for line in question.lines
        if not line.is_strikethrough and line.line_type != LineType.SCRATCH
    ]

    steps: list[tuple[int, str, sp.Eq, set[sp.Symbol], bool, bool]] = []
    arith_checks: list[tuple[int, str, bool, str]] = []
    pending_branch_reset = False
    for line in active_lines:
        candidate = line.latex or line.raw_latex or line.raw_text
        if not candidate:
            continue
        ln_no = line.line_no or (line.line_index + 1)
        line_meta_text = f"{line.raw_text or ''} {line.latex or ''} {line.raw_latex or ''}"
        line_has_branch = bool(_CASE_BRANCH_RE.search(line_meta_text))
        eq_hits = _extract_equations_from_line(candidate)
        if eq_hits:
            for chunk_idx, (raw_chunk, eq, syms) in enumerate(eq_hits):
                reset_branch = (
                    (chunk_idx == 0 and (line_has_branch or pending_branch_reset))
                    or bool(_CASE_BRANCH_RE.search(raw_chunk))
                )
                steps.append((ln_no, raw_chunk, eq, syms, reset_branch, line_has_branch))
            pending_branch_reset = False
        else:
            pending_branch_reset = line_has_branch
            for desc, ok, msg in _check_arithmetic_line(candidate):
                arith_checks.append((ln_no, desc, ok, msg))

    if not steps and not arith_checks:
        return MathVerificationSummary(
            equations_checked=0,
            summary="Chưa trích xuất được phương trình đại số đơn giản để SymPy kiểm chứng tự động.",
        )

    valid_transitions = 0
    invalid_transitions = 0
    issues: list[str] = []
    detected_roots: list[str] = []

    prev_sols: set[sp.Expr] | None = None
    prev_sym: sp.Symbol | None = None
    prev_line_no: int | None = None
    prev_had_branch = False

    for line_no, raw_chunk, eq, syms, reset_branch, line_has_branch in steps:
        if len(syms) != 1:
            continue
        sym = next(iter(syms))
        sols = _solve_univariate(eq, sym)
        if sols is None:
            continue

        if reset_branch:
            prev_sols = None
            prev_sym = None
            prev_line_no = None

        if eq.lhs == sym and not eq.rhs.free_symbols:
            detected_roots.append(f"{sym} = {sp.simplify(eq.rhs)}")

        if prev_sols is not None and prev_sym == sym:
            if sols == prev_sols or (prev_had_branch and sols and sols.issubset(prev_sols)):
                valid_transitions += 1
            else:
                invalid_transitions += 1
                prev_str = ", ".join(str(s) for s in sorted(prev_sols, key=str)) or "∅"
                curr_str = ", ".join(str(s) for s in sorted(sols, key=str)) or "∅"
                issues.append(
                    f"Dòng {line_no} ('{raw_chunk}'): Tập nghiệm đổi từ {{{prev_str}}} (dòng {prev_line_no}) sang {{{curr_str}}} — nghi ngờ sai biến đổi/tính toán."
                )

        prev_sols = sols
        prev_sym = sym
        prev_line_no = line_no
        prev_had_branch = line_has_branch

    for line_no, desc, ok, msg in arith_checks:
        if ok:
            valid_transitions += 1
        else:
            invalid_transitions += 1
            issues.append(f"Dòng {line_no}: {msg}")

    total_checked = len(steps) + len(arith_checks)
    if invalid_transitions > 0:
        summary = (
            f"SymPy kiểm tra {total_checked} biểu thức: phát hiện {invalid_transitions} bước biến đổi/tính toán sai. "
            + " ".join(issues[:2])
        )
    elif valid_transitions > 0:
        summary = (
            f"SymPy xác nhận {valid_transitions}/{valid_transitions} bước biến đổi & tính toán chính xác."
        )
    else:
        summary = f"SymPy đã đọc {total_checked} phương trình toán học hợp lệ."

    from backend.app.services.agent2_grader import format_scientific_math_latex

    formatted_issues = [format_scientific_math_latex(iss) for iss in issues]
    formatted_summary = format_scientific_math_latex(summary)

    return MathVerificationSummary(
        equations_checked=total_checked,
        valid_transitions=valid_transitions,
        invalid_transitions=invalid_transitions,
        detected_roots=detected_roots,
        issues=formatted_issues,
        summary=formatted_summary,
    )
