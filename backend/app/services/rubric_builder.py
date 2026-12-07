from __future__ import annotations

import base64
import io
import json
import re
import uuid
import zipfile
from typing import Any

from PIL import Image

from backend.app.core.config import settings
from backend.app.models.schemas import (
    ExamRubric,
    QuestionRubric,
    RubricCriterion,
    SubjectType,
)
from backend.app.services.agent1_ocr import (
    _extract_balanced_json,
    _extract_json_string_field,
    _repair_json_backslashes,
    _resize_for_vision_api,
    _safe_json_loads,
    _scan_complete_json_objects,
)
from backend.app.services.agent2_grader import (
    _SCIENTIFIC_TONE_AND_LATEX_RULES,
    _allocate_quarter_points,
    format_scientific_math_latex,
    reasoning_agent,
)
from backend.app.services.batch import split_pdf_pages
from backend.app.services.folder_reassembler import _slugify_vi, normalize_question_id
from backend.app.services.provider_auth import (
    _format_credits_402_hint,
    _is_credits_402_error,
    _redact_secret,
)

DOCX_MAX_COMPRESSED_BYTES = 25 * 1024 * 1024
DOCX_MAX_UNCOMPRESSED_BYTES = 25 * 1024 * 1024
DOCX_MAX_ZIP_ENTRIES = 500
DOCX_MIN_RASTER_IMAGE_BYTES = 4096
DOCX_MAX_EXTRACTED_IMAGES = 8

_OLE2_MAGIC = b"\xd0\xcf\x11\xe0"
_ZIP_MAGIC = b"PK\x03\x04"
_RASTER_EXTS = (".png", ".jpg", ".jpeg", ".webp")
_VALID_RUBRIC_MODES = frozenset({"exam_only_presolve", "rubric_with_key", "ai_generate"})
_VALID_DIFFICULTIES = frozenset({"basic", "medium", "advanced"})


def normalize_rubric_mode(mode: str | None) -> str:
    m = str(mode or "").strip().lower()
    if m in _VALID_RUBRIC_MODES:
        return m
    return "exam_only_presolve"


def validate_docx_bytes(raw: bytes, filename: str = "document.docx") -> None:
    """
    Kiểm tra an toàn file Word `.docx` trước khi giải nén:
    - Chặn file Word cũ `.doc` (OLE2 magic `\\xd0\\xcf\\x11\\xe0`) kèm hướng dẫn rõ ràng bằng tiếng Việt.
    - Xác thực ZIP magic `PK\\x03\\x04`, giới hạn `<= 25MB` nén, `<= 25MB` giải nén, `<= 500` entries (chống ZIP bomb).
    """
    if not raw:
        raise ValueError(f"File '{filename}' bị rỗng (0 bytes).")
    if raw[:4] == _OLE2_MAGIC:
        raise ValueError(
            "File Word định dạng cũ (.doc) không được hỗ trợ. "
            "Vui lòng mở bằng Microsoft Word / Google Docs, chọn 'Lưu dưới dạng .docx' rồi tải lên lại."
        )
    if raw[:4] != _ZIP_MAGIC:
        raise ValueError(f"File '{filename}' không phải tệp .docx hợp lệ (sai chữ ký ZIP OOXML).")
    if len(raw) > DOCX_MAX_COMPRESSED_BYTES:
        raise ValueError(f"File '{filename}' vượt quá giới hạn 25MB.")

    try:
        with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
            infos = zf.infolist()
            if len(infos) > DOCX_MAX_ZIP_ENTRIES:
                raise ValueError(
                    f"File .docx có quá nhiều thành phần nén ({len(infos)} > {DOCX_MAX_ZIP_ENTRIES}), đã từ chối để bảo vệ bộ nhớ."
                )
            total_uncompressed = 0
            for info in infos:
                if ".." in info.filename or info.filename.startswith(("/", "\\")):
                    raise ValueError("File .docx chứa đường dẫn nén không an toàn.")
                total_uncompressed += max(0, int(info.file_size))
                if total_uncompressed > DOCX_MAX_UNCOMPRESSED_BYTES:
                    raise ValueError(
                        "Dung lượng giải nén của file .docx vượt quá giới hạn an toàn 25MB (nghi ngờ ZIP bomb)."
                    )
    except zipfile.BadZipFile as exc:
        raise ValueError(f"File '{filename}' bị hỏng cấu trúc .docx: {exc}") from exc


def _local_tag(elem) -> str:
    tag = str(getattr(elem, "tag", "") or "")
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _find_child_local(elem, local_name: str):
    for child in elem:
        if _local_tag(child) == local_name:
            return child
    return None


def _find_children_local(elem, local_name: str) -> list:
    return [child for child in elem if _local_tag(child) == local_name]


def _get_omml_val_attr(elem, default: str = "") -> str:
    if elem is None:
        return default
    for k, v in getattr(elem, "attrib", {}).items():
        if k.endswith("}val") or k == "val":
            return str(v)
    return default


def _omml_to_latex(elem) -> str:
    """Chuyển đổi đệ quy cây XML Word Equation OMML (`<m:oMath>`, `<m:oMathPara>`) sang chuỗi LaTeX chuẩn."""
    tag = _local_tag(elem)

    if tag == "t":
        txt = elem.text or ""
        return (
            txt.replace("−", "-")
            .replace("×", "\\times ")
            .replace("·", "\\cdot ")
            .replace("≠", "\\neq ")
            .replace("≤", "\\le ")
            .replace("≥", "\\ge ")
            .replace("⇒", "\\Rightarrow ")
            .replace("⇔", "\\Leftrightarrow ")
            .replace("∈", "\\in ")
            .replace("∉", "\\notin ")
            .replace("⊥", "\\perp ")
            .replace("∥", "\\parallel ")
        )

    if tag == "f":
        num_el = _find_child_local(elem, "num")
        den_el = _find_child_local(elem, "den")
        num_s = _omml_to_latex(num_el).strip() if num_el is not None else ""
        den_s = _omml_to_latex(den_el).strip() if den_el is not None else ""
        return f"\\frac{{{num_s}}}{{{den_s}}}"

    if tag == "rad":
        deg_el = _find_child_local(elem, "deg")
        e_el = _find_child_local(elem, "e")
        deg_s = _omml_to_latex(deg_el).strip() if deg_el is not None else ""
        e_s = _omml_to_latex(e_el).strip() if e_el is not None else ""
        return f"\\sqrt[{deg_s}]{{{e_s}}}" if deg_s else f"\\sqrt{{{e_s}}}"

    if tag == "sSup":
        e_el = _find_child_local(elem, "e")
        sup_el = _find_child_local(elem, "sup")
        e_s = _omml_to_latex(e_el).strip() if e_el is not None else ""
        sup_s = _omml_to_latex(sup_el).strip() if sup_el is not None else ""
        return f"{e_s}^{{{sup_s}}}"

    if tag == "sSub":
        e_el = _find_child_local(elem, "e")
        sub_el = _find_child_local(elem, "sub")
        e_s = _omml_to_latex(e_el).strip() if e_el is not None else ""
        sub_s = _omml_to_latex(sub_el).strip() if sub_el is not None else ""
        return f"{e_s}_{{{sub_s}}}"

    if tag == "sSubSup":
        e_el = _find_child_local(elem, "e")
        sub_el = _find_child_local(elem, "sub")
        sup_el = _find_child_local(elem, "sup")
        e_s = _omml_to_latex(e_el).strip() if e_el is not None else ""
        sub_s = _omml_to_latex(sub_el).strip() if sub_el is not None else ""
        sup_s = _omml_to_latex(sup_el).strip() if sup_el is not None else ""
        return f"{e_s}_{{{sub_s}}}^{{{sup_s}}}"

    if tag == "d":
        dpr = _find_child_local(elem, "dPr")
        beg = _get_omml_val_attr(_find_child_local(dpr, "begChr"), "(") if dpr is not None else "("
        end = _get_omml_val_attr(_find_child_local(dpr, "endChr"), ")") if dpr is not None else ")"
        sep = _get_omml_val_attr(_find_child_local(dpr, "sepChr"), ", ") if dpr is not None else ", "
        e_children = _find_children_local(elem, "e")
        inner_parts = [_omml_to_latex(ec).strip() for ec in e_children]
        # Hệ phương trình ngoặc nhọn trái (vd `{ pt1 \\ pt2 }`)
        if beg == "{" and end in ("", " "):
            joined = " \\\\ ".join(p for p in inner_parts if p)
            if "\\begin{cases}" in joined:
                return joined
            return f"\\begin{{cases}} {joined} \\end{{cases}}"
        beg_tex = "\\{" if beg == "{" else beg
        end_tex = "\\}" if end == "}" else end
        return f"{beg_tex}{sep.join(inner_parts)}{end_tex}"

    if tag == "m":
        rows = _find_children_local(elem, "mr")
        row_strs: list[str] = []
        max_cols = 1
        for mr in rows:
            cells = [_omml_to_latex(ec).strip() for ec in _find_children_local(mr, "e")]
            max_cols = max(max_cols, len(cells))
            row_strs.append(" & ".join(cells))
        body = " \\\\ ".join(row_strs)
        if max_cols <= 1:
            return f"\\begin{{cases}} {body} \\end{{cases}}"
        return f"\\begin{{matrix}} {body} \\end{{matrix}}"

    if tag == "nary":
        npr = _find_child_local(elem, "naryPr")
        sym_chr = _get_omml_val_attr(_find_child_local(npr, "chr"), "∫") if npr is not None else "∫"
        op_map = {"∑": "\\sum", "∫": "\\int", "∏": "\\prod"}
        op = op_map.get(sym_chr, sym_chr)
        sub_el = _find_child_local(elem, "sub")
        sup_el = _find_child_local(elem, "sup")
        e_el = _find_child_local(elem, "e")
        sub_s = f"_{{{_omml_to_latex(sub_el).strip()}}}" if (sub_el is not None and _omml_to_latex(sub_el).strip()) else ""
        sup_s = f"^{{{_omml_to_latex(sup_el).strip()}}}" if (sup_el is not None and _omml_to_latex(sup_el).strip()) else ""
        e_s = _omml_to_latex(e_el).strip() if e_el is not None else ""
        return f"{op}{sub_s}{sup_s} {e_s}".strip()

    if tag == "acc":
        apr = _find_child_local(elem, "accPr")
        acc_chr = _get_omml_val_attr(_find_child_local(apr, "chr"), "^") if apr is not None else "^"
        e_el = _find_child_local(elem, "e")
        e_s = _omml_to_latex(e_el).strip() if e_el is not None else ""
        if acc_chr in ("^", "\u0302", "̂"):
            return f"\\widehat{{{e_s}}}"
        if acc_chr in ("→", "\u20d7"):
            return f"\\vec{{{e_s}}}"
        return f"\\overline{{{e_s}}}"

    if tag == "bar":
        e_el = _find_child_local(elem, "e")
        e_s = _omml_to_latex(e_el).strip() if e_el is not None else ""
        return f"\\overline{{{e_s}}}"

    if tag in ("fPr", "radPr", "dPr", "mPr", "naryPr", "accPr", "barPr", "rPr", "ctrlPr"):
        return ""

    return "".join(_omml_to_latex(child) for child in elem)


def _extract_paragraph_xml_text(p_elem) -> str:
    """Đọc 1 đoạn `<w:p>` theo đúng thứ tự XML, giữ trọn chữ thường lẫn công thức `<m:oMath>`/`<m:oMathPara>` thành `$...$`."""
    parts: list[str] = []

    def _walk(node) -> None:
        tag = _local_tag(node)
        if tag in ("oMath", "oMathPara"):
            latex = re.sub(r"[ \t]{2,}", " ", _omml_to_latex(node)).strip()
            if latex:
                parts.append(f"${latex}$")
            return
        if tag == "t":
            if node.text:
                parts.append(node.text)
            return
        if tag == "tab":
            parts.append(" ")
            return
        if tag in ("br", "cr"):
            parts.append("\n")
            return
        if tag in ("pPr", "rPr", "drawing", "pict", "bookmarkStart", "bookmarkEnd"):
            return
        for ch in node:
            _walk(ch)

    _walk(p_elem)
    raw = "".join(parts)
    # Gộp khoảng trắng thừa trên từng dòng nhưng giữ xuống dòng có nghĩa
    cleaned_lines = [re.sub(r"[ \t]{2,}", " ", ln).strip() for ln in raw.splitlines()]
    return "\n".join(ln for ln in cleaned_lines if ln)


def _extract_table_xml_lines(tbl_elem) -> list[str]:
    """Đọc bảng `<w:tbl>` theo đúng thứ tự dòng và khử trùng các ô gộp (`<w:gridSpan>` / `<w:vMerge>`)."""
    out_lines: list[str] = []
    for tr in _find_children_local(tbl_elem, "tr"):
        row_cells: list[str] = []
        seen_tc_ids: set[int] = set()
        for tc in _find_children_local(tr, "tc"):
            if id(tc) in seen_tc_ids:
                continue
            seen_tc_ids.add(id(tc))
            # Bỏ ô tiếp nối gộp dọc rỗng (<w:vMerge/> không có val="restart")
            tc_pr = _find_child_local(tc, "tcPr")
            v_merge = _find_child_local(tc_pr, "vMerge") if tc_pr is not None else None
            cell_paras = [_extract_paragraph_xml_text(p) for p in _find_children_local(tc, "p")]
            cell_txt = " ".join(p for p in cell_paras if p).strip()
            if v_merge is not None and _get_omml_val_attr(v_merge, "").lower() != "restart" and not cell_txt:
                continue
            if cell_txt and (not row_cells or cell_txt != row_cells[-1]):
                row_cells.append(cell_txt)
        if row_cells:
            out_lines.append(" | ".join(row_cells))
    return out_lines


def extract_content_from_docx(docx_bytes: bytes, filename: str = "document.docx") -> tuple[str, list[bytes]]:
    """
    Đọc trọn vẹn file Word `.docx` (v1.4.0):
    1. Kiểm tra an toàn ZIP-bomb & từ chối `.doc` cũ (`validate_docx_bytes`).
    2. Duyệt `doc.element.body` đúng thứ tự tài liệu (đan xen `<w:p>` và `<w:tbl>`),
       chuyển đổi công thức Word Equation `<m:oMath>` / `<m:oMathPara>` -> LaTeX `$...$`, khử trùng ô gộp bảng.
    3. Trích xuất ảnh raster nhúng (`word/media/*.{png,jpg,jpeg,webp}`, `>= 4KB`, tối đa 8 ảnh; bỏ qua WMF/EMF an toàn).
    """
    validate_docx_bytes(docx_bytes, filename=filename)

    import docx

    doc = docx.Document(io.BytesIO(docx_bytes))
    text_blocks: list[str] = []

    body = doc.element.body
    for child in body:
        tag = _local_tag(child)
        if tag == "p":
            ptxt = _extract_paragraph_xml_text(child)
            if ptxt:
                text_blocks.append(ptxt)
        elif tag == "tbl":
            tbl_lines = _extract_table_xml_lines(child)
            if tbl_lines:
                text_blocks.append("\n".join(tbl_lines))

    # Trích xuất ảnh raster nhúng trong word/media/ (hình học, ảnh chụp công thức MathType...)
    embedded_images: list[bytes] = []
    with zipfile.ZipFile(io.BytesIO(docx_bytes), "r") as zf:
        media_entries = sorted(
            [
                info
                for info in zf.infolist()
                if info.filename.lower().startswith("word/media/")
                and info.filename.lower().endswith(_RASTER_EXTS)
                and int(info.file_size) >= DOCX_MIN_RASTER_IMAGE_BYTES
            ],
            key=lambda i: i.filename.lower(),
        )
        for info in media_entries:
            if len(embedded_images) >= DOCX_MAX_EXTRACTED_IMAGES:
                break
            try:
                raw_img = zf.read(info.filename)
                if len(raw_img) < DOCX_MIN_RASTER_IMAGE_BYTES:
                    continue
                pil = Image.open(io.BytesIO(raw_img))
                pil.load()
                if min(pil.size) < 40:
                    continue
                buf = io.BytesIO()
                pil.convert("RGB").save(buf, format="JPEG", quality=90)
                embedded_images.append(buf.getvalue())
            except Exception:
                continue

    return "\n".join(text_blocks).strip(), embedded_images


def _build_rubric_extraction_prompt(
    title: str,
    grade: int,
    total_points: float,
    extra_text: str = "",
    mode: str = "exam_only_presolve",
    question_count: int = 5,
    difficulty: str = "mixed",
    topic: str = "",
) -> str:
    norm_mode = normalize_rubric_mode(mode)
    text_section = f"\nNỘI DUNG TÀI LIỆU / ĐỀ THI / ĐÁP ÁN:\n{extra_text}\n" if (extra_text or "").strip() else ""

    if norm_mode == "rubric_with_key":
        mode_instruction = f"""CHẾ ĐỘ: `rubric_with_key` (ĐỌC BAREM + ĐÁP ÁN GIÁO VIÊN CUNG CẤP):
- Đọc TRUNG THỰC 100% cơ cấu điểm từng câu và từng bước trong biểu điểm giáo viên đã soạn (KHÔNG tự ý thay đổi trọng số điểm từng câu mà giáo viên đã ghi!).
- Trích xuất đầy đủ `reference_solution` (lời giải chuẩn từ đáp án giáo viên), `hint_steps` (2-3 gợi ý ngắn gọn cho học sinh khi làm sai/bỏ trống), và `difficulty_level` (`basic` | `medium` | `advanced`) cho từng câu.
- Nếu đáp án giáo viên chỉ ghi đáp số ngắn mà thiếu bước trung gian, trình bày gọn lời giải chuẩn khớp 100% với đáp số đó."""
    elif norm_mode == "ai_generate":
        topic_desc = (topic or title or extra_text or f"Toán lớp {grade} tổng hợp").strip()
        diff_label = {
            "basic": "Cơ bản (ôn tập nền tảng)",
            "medium": "Trung bình - Khá (chuẩn kiểm tra định kỳ)",
            "advanced": "Nâng cao / Ôn thi Học sinh giỏi",
            "mixed": "Phân hóa chuẩn (60% cơ bản/trung bình + 25% vận dụng + 15% nâng cao)",
        }.get((difficulty or "mixed").lower(), "Phân hóa chuẩn")
        mode_instruction = f"""CHẾ ĐỘ: `ai_generate` (AI TỰ SOẠN ĐỀ THI + LỜI GIẢI CHUẨN + BIỂU ĐIỂM):
- Soạn một đề kiểm tra Toán lớp {grade} hoàn chỉnh về chủ đề: **{topic_desc}**.
- Số lượng câu/ý chấm độc lập: khoảng **{max(1, min(15, int(question_count or 5)))}** câu/ý; độ khó: **{diff_label}**.
- BẮT BUỘC tự giải ĐẦY ĐỦ, CHÍNH XÁC 100% mọi câu vào `reference_solution` và viết 2-3 bước gợi ý vào `hint_steps`.
- Phân bổ thang điểm theo bội số đẹp `0.25đ` sao cho tổng điểm toàn bài BẰNG CHÍNH XÁC `{total_points}`."""
    else:
        mode_instruction = f"""CHẾ ĐỘ: `exam_only_presolve` (GIÁO VIÊN CHỈ TẢI ĐỀ THI — AI TỰ GIẢI TRƯỚC TOÀN BỘ + LẬP BAREM):
- Đọc CHÍNH XÁC 100% nội dung mọi câu hỏi và ý nhỏ trong đề thi (giữ nguyên mọi số liệu, phân số, dấu âm, phương trình, hình vẽ).
- BẮT BUỘC TỰ GIẢI HOÀN CHỈNH, CHÍNH XÁC 100% TỪNG CÂU VÀO `reference_solution` TRƯỚC KHI CHIA ĐIỂM (kiểm tra lại kết quả cẩn thận để máy chấm không bao giờ sai đáp án!).
- Viết 2-3 bước gợi ý ngắn gọn vào `hint_steps` và gắn `difficulty_level` (`basic` | `medium` | `advanced`) cho từng câu.
- Nếu đề có ghi sẵn điểm từng câu -> giữ đúng điểm đó; nếu không ghi -> phân bổ theo bội số đẹp `0.25đ` sao cho tổng điểm BẰNG CHÍNH XÁC `{total_points}`."""

    return f"""Bạn là Chuyên gia Khảo thí & Giáo viên Toán giỏi của Bộ GD&ĐT Việt Nam.
Hãy xử lý yêu cầu dưới đây để tạo một **BIỂU ĐIỂM CHUẨN (EXAM RUBRIC)** hoàn chỉnh dùng để chấm bài tự luận viết tay.{text_section}

{mode_instruction}

YÊU CẦU KỸ THUẬT BẮT BUỘC:
1. Tách rõ từng ý nhỏ thành câu độc lập nếu là ý chấm điểm riêng (ví dụ: `"Câu 1"`, `"Câu 2a"`, `"Câu 2b"`, `"Câu 3"`, `"Câu 4a"`, `"Câu 4b"`).
2. Mọi mức điểm câu và tiêu chí dùng bước điểm đẹp `0.25đ` (`0.25, 0.5, 0.75, 1.0, 1.25...`).
3. Mọi công thức Toán trong `question_text`, `reference_solution`, `hint_steps`, `criteria[].name`, `criteria[].required_logic` đặt đúng chuẩn LaTeX trong `$...$` (TUYỆT ĐỐI KHÔNG viết thô `a/b`, `sqrt(2)`, `=>`, `//`).
4. Trong JSON, mọi dấu `\\` của LaTeX PHẢI viết thành `\\\\`.

{_SCIENTIFIC_TONE_AND_LATEX_RULES}

TRẢ VỀ JSON OBJECT HỢP LỆ (KHÔNG markdown fence):
{{
  "title": "{title or '<Tên đề kiểm tra>'}",
  "grade": {grade},
  "total_points": {total_points},
  "questions": [
    {{
      "question_id": "Câu 1a",
      "question_text": "Tìm $x$ biết: $x - \\\\frac{{3}}{{4}} = \\\\frac{{2}}{{5}}$",
      "max_score": 1.0,
      "difficulty_level": "basic",
      "reference_solution": "$x = \\\\frac{{2}}{{5}} + \\\\frac{{3}}{{4}} = \\\\frac{{8}}{{20}} + \\\\frac{{15}}{{20}} = \\\\frac{{23}}{{20}}$. Vậy $x = \\\\frac{{23}}{{20}}$.",
      "hint_steps": [
        "Chuyển $-\\\\frac{{3}}{{4}}$ sang vế phải thành $+\\\\frac{{3}}{{4}}$.",
        "Quy đồng mẫu số chung $20$ và cộng hai phân số."
      ],
      "criteria": [
        {{
          "criterion_id": "C1A_1",
          "name": "Chuyển vế và quy đồng đúng",
          "max_score": 0.5,
          "required_logic": "$x = \\\\frac{{2}}{{5}} + \\\\frac{{3}}{{4}} = \\\\frac{{8}}{{20}} + \\\\frac{{15}}{{20}}$"
        }},
        {{
          "criterion_id": "C1A_2",
          "name": "Tính đúng đáp số cuối cùng",
          "max_score": 0.5,
          "required_logic": "$x = \\\\frac{{23}}{{20}}$"
        }}
      ]
    }}
  ]
}}
"""


def _salvage_truncated_rubric_root(text: str) -> dict | None:
    """Khôi phục JSON biểu điểm bị cắt ngang ở cuối (vd đề dài 10 câu có lời giải đầy đủ)."""
    m_qs = re.search(r'"questions"\s*:\s*\[', text)
    if not m_qs:
        return None
    root_start = text.find("{")
    if root_start == -1 or root_start > m_qs.start():
        return None

    prefix = text[root_start : m_qs.start()]
    root_meta: dict[str, Any] = {}
    cleaned_prefix = re.sub(r",\s*$", "", prefix.rstrip())
    try:
        parsed_meta = _safe_json_loads(cleaned_prefix + "}")
        if isinstance(parsed_meta, dict):
            root_meta.update(parsed_meta)
    except Exception:
        pass

    if not root_meta.get("title"):
        root_meta["title"] = _extract_json_string_field(prefix, "title") or _extract_json_string_field(prefix, "exam_title")
    if "grade" not in root_meta:
        m_gr = re.search(r'"grade"\s*:\s*(\d+)', prefix)
        if m_gr:
            root_meta["grade"] = int(m_gr.group(1))
    if "total_points" not in root_meta:
        m_tp = re.search(r'"total_points"\s*:\s*(\d+(?:\.\d+)?)', prefix)
        if m_tp:
            root_meta["total_points"] = float(m_tp.group(1))

    complete_qs, _ = _scan_complete_json_objects(text[m_qs.end() :])
    if not complete_qs:
        return None
    root_meta["questions"] = complete_qs
    return root_meta


def _normalize_rubric_quarter_points(parsed_qs: list[QuestionRubric], target_total: float) -> None:
    """Chuẩn hóa điểm từng câu & tiêu chí về bội số đẹp 0.25đ sao cho tổng bằng chính xác `target_total`."""
    if not parsed_qs or target_total <= 0:
        return
    weights = [max(0.25, float(q.max_score or q.total_points or 1.0)) for q in parsed_qs]
    q_budgets = _allocate_quarter_points(weights, target_total)
    for q, q_max in zip(parsed_qs, q_budgets):
        q.max_score = q_max
        q.total_points = q_max
        if q.criteria:
            c_weights = [max(0.25, float(c.max_score or c.max_points or 0.5)) for c in q.criteria]
            c_budgets = _allocate_quarter_points(c_weights, q_max)
            for c, c_max in zip(q.criteria, c_budgets):
                c.max_score = c_max
                c.max_points = c_max


def _parse_rubric_json(
    raw_text: str,
    default_title: str,
    grade: int,
    total_points: float,
    source_mode: str = "exam_only_presolve",
) -> ExamRubric:
    norm_mode = normalize_rubric_mode(source_mode)
    cleaned = (raw_text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()

    try:
        data = _safe_json_loads(cleaned)
    except json.JSONDecodeError:
        m_qs = re.search(r'"questions"\s*:\s*\[', cleaned)
        candidate = _extract_balanced_json(cleaned)
        cand_pos = cleaned.find(candidate) if candidate else -1
        candidate_skips_root = bool(m_qs and (cand_pos == -1 or cand_pos > m_qs.start()))

        if candidate and not candidate_skips_root:
            try:
                data = _safe_json_loads(candidate)
            except json.JSONDecodeError:
                salvaged = _salvage_truncated_rubric_root(cleaned)
                if salvaged is not None:
                    data = salvaged
                else:
                    raise ValueError("Không thể phân tích JSON Biểu điểm từ phản hồi AI.")
        else:
            salvaged = _salvage_truncated_rubric_root(cleaned)
            if salvaged is not None:
                data = salvaged
            else:
                repaired = _repair_json_backslashes(cleaned)
                try:
                    data = json.loads(repaired, strict=False)
                except json.JSONDecodeError:
                    cand2 = _extract_balanced_json(repaired)
                    if cand2:
                        data = _safe_json_loads(cand2)
                    else:
                        salv2 = _salvage_truncated_rubric_root(repaired)
                        if salv2 is None:
                            raise ValueError("Không thể phân tích JSON Biểu điểm từ phản hồi AI.")
                        data = salv2

    if isinstance(data, list) and data and isinstance(data[0], dict):
        data = data[0]
    if not isinstance(data, dict):
        raise ValueError("Phản hồi AI không phải đối tượng JSON ExamRubric hợp lệ.")

    final_title = str(data.get("title") or data.get("exam_title") or default_title or "Đề kiểm tra Toán").strip()
    final_grade = int(data.get("grade") or grade or 7)
    raw_qs = data.get("questions", [])
    if not isinstance(raw_qs, list) or not raw_qs:
        raise ValueError("AI không trích xuất được câu hỏi nào từ đề thi.")

    parsed_qs: list[QuestionRubric] = []
    for q_idx, q in enumerate(raw_qs, start=1):
        if not isinstance(q, dict):
            continue
        raw_qid = str(q.get("question_id") or f"Câu {q_idx}").strip()
        _, canon_qid = normalize_question_id(raw_qid)
        q_text = format_scientific_math_latex(str(q.get("question_text") or "").strip())
        q_max = max(0.0, float(q.get("max_score", q.get("total_points", 0.0)) or 0.0))

        raw_diff = str(q.get("difficulty_level") or "basic").strip().lower()
        q_diff = raw_diff if raw_diff in _VALID_DIFFICULTIES else "basic"
        ref_sol = format_scientific_math_latex(str(q.get("reference_solution") or "").strip())
        raw_hints = q.get("hint_steps") or []
        q_hints: list[str] = []
        if isinstance(raw_hints, list):
            for h in raw_hints[:6]:
                hs = str(h or "").strip()
                if hs:
                    q_hints.append(format_scientific_math_latex(hs))
        elif isinstance(raw_hints, str) and raw_hints.strip():
            q_hints.append(format_scientific_math_latex(raw_hints.strip()))

        raw_crits = q.get("criteria", [])
        crits: list[RubricCriterion] = []
        if isinstance(raw_crits, list):
            for c_idx, c in enumerate(raw_crits, start=1):
                if not isinstance(c, dict):
                    continue
                c_max = max(0.0, float(c.get("max_score", c.get("max_points", 0.0)) or 0.0))
                c_name = format_scientific_math_latex(str(c.get("name") or c.get("description") or f"Bước {c_idx}").strip())
                c_desc = format_scientific_math_latex(str(c.get("description") or c.get("name") or "").strip())
                c_logic = format_scientific_math_latex(str(c.get("required_logic") or "").strip())
                crits.append(
                    RubricCriterion(
                        criterion_id=str(c.get("criterion_id") or f"Q{q_idx}_C{c_idx}").strip(),
                        name=c_name,
                        description=c_desc,
                        max_score=c_max,
                        max_points=c_max,
                        required_logic=c_logic,
                    )
                )

        if not crits:
            pts = q_max if q_max > 0 else round(total_points / max(1, len(raw_qs)), 2)
            crits = [
                RubricCriterion(
                    criterion_id=f"Q{q_idx}_C1",
                    name="Lời giải và đáp số chính xác",
                    max_score=pts,
                    max_points=pts,
                    required_logic=ref_sol or q_text,
                )
            ]
        elif q_max <= 0:
            q_max = round(sum(c.max_score for c in crits), 2)

        parsed_qs.append(
            QuestionRubric(
                question_id=canon_qid if canon_qid != "Câu chưa đánh số" else raw_qid,
                question_text=q_text,
                max_score=round(q_max, 2),
                total_points=round(q_max, 2),
                allow_alternative_solutions=True,
                allow_error_propagation=True,
                reference_solution=ref_sol,
                hint_steps=q_hints,
                difficulty_level=q_diff,
                criteria=crits,
            )
        )

    # Trong `exam_only_presolve` & `ai_generate`: chuẩn hóa về bội số 0.25đ đúng tổng target nếu lệch;
    # trong `rubric_with_key`: tôn trọng nguyên vẹn trọng số điểm giáo viên đã soạn!
    computed_total = round(sum(q.max_score for q in parsed_qs), 2)
    target_tp = float(total_points or 10.0)
    if norm_mode in ("exam_only_presolve", "ai_generate") and target_tp > 0:
        has_non_quarter = any(abs(q.max_score * 4 - round(q.max_score * 4)) > 1e-4 for q in parsed_qs)
        if abs(computed_total - target_tp) > 0.05 or has_non_quarter:
            _normalize_rubric_quarter_points(parsed_qs, target_tp)
            computed_total = round(sum(q.max_score for q in parsed_qs), 2)
    if computed_total <= 0:
        computed_total = target_tp

    slug = _slugify_vi(final_title)[:18].upper()
    exam_id = f"EXAM_{slug}_{uuid.uuid4().hex[:4].upper()}"

    return ExamRubric(
        exam_id=exam_id,
        title=final_title,
        exam_title=final_title,
        subject=SubjectType.MATH_HIGH if final_grade >= 10 else SubjectType.MATH_SECONDARY,
        grade=final_grade,
        total_points=computed_total,
        rubric_version=1,
        source_mode=norm_mode,
        questions=parsed_qs,
    )


def _offline_ai_generate_exam(
    topic: str,
    title: str,
    grade: int,
    total_points: float,
    question_count: int = 5,
    difficulty: str = "mixed",
) -> ExamRubric:
    """Sinh đề thi & biểu điểm mẫu ngoại tuyến (0.25đ chuẩn, có lời giải & gợi ý) khi chạy offline/mock."""
    n_qs = max(1, min(12, int(question_count or 5)))
    topic_clean = (topic or title or f"Toán lớp {grade}").strip()
    q_budgets = _allocate_quarter_points([1.0] * n_qs, float(total_points or 10.0))

    templates = [
        (
            "Tính giá trị biểu thức: $A = \\frac{1}{2} + \\frac{3}{4} - \\frac{1}{3}$",
            "$A = \\frac{6}{12} + \\frac{9}{12} - \\frac{4}{12} = \\frac{11}{12}$.",
            ["Tìm mẫu số chung nhỏ nhất là $12$.", "Quy đồng từng phân số rồi cộng trừ tử số."],
            "basic",
        ),
        (
            "Tìm $x$ biết: $2x - \\frac{3}{5} = \\frac{7}{5}$",
            "$2x = \\frac{7}{5} + \\frac{3}{5} = 2 \\Rightarrow x = 1$.",
            ["Chuyển $-\\frac{3}{5}$ sang vế phải.", "Chia hai vế cho $2$ để tìm $x$."],
            "basic",
        ),
        (
            "Tính giá trị biểu thức chứa căn: $B = \\sqrt{\\frac{9}{16}} + \\left(-\\frac{1}{2}\\right)^2$",
            "$B = \\frac{3}{4} + \\frac{1}{4} = 1$.",
            ["Tính riêng $\\sqrt{\\frac{9}{16}} = \\frac{3}{4}$ và $\\left(-\\frac{1}{2}\\right)^2 = \\frac{1}{4}$.", "Cộng hai kết quả."],
            "medium",
        ),
        (
            "Cho $\\triangle ABC$ có $M$ là trung điểm của $BC$. Trên tia đối của tia $MA$ lấy điểm $D$ sao cho $MD = MA$. Chứng minh $AB \\parallel DC$.",
            "Xét $\\triangle AMB$ và $\\triangle DMC$ có $MA = MD$, $\\widehat{AMB} = \\widehat{DMC}$ (đối đỉnh), $MB = MC$ $\\Rightarrow \\triangle AMB = \\triangle DMC$ (c.g.c) $\\Rightarrow \\widehat{ABM} = \\widehat{DCM}$ (so le trong) $\\Rightarrow AB \\parallel DC$.",
            ["Chứng minh $\\triangle AMB = \\triangle DMC$ theo trường hợp c.g.c.", "Suy ra cặp góc so le trong bằng nhau để kết luận $AB \\parallel DC$."],
            "medium",
        ),
        (
            "Tìm giá trị nhỏ nhất của biểu thức $P = |x - \\frac{1}{2}| + \\frac{5}{4}$.",
            "Vì $|x - \\frac{1}{2}| \\ge 0$ với mọi $x$ nên $P \\ge \\frac{5}{4}$. Dấu bằng xảy ra khi $x = \\frac{1}{2}$. Vậy $\\min P = \\frac{5}{4}$ tại $x = \\frac{1}{2}$.",
            ["Sử dụng tính chất không âm của giá trị tuyệt đối $|A| \\ge 0$.", "Chỉ rõ giá trị của $x$ để dấu bằng xảy ra."],
            "advanced",
        ),
    ]

    questions: list[QuestionRubric] = []
    for idx in range(n_qs):
        pts = q_budgets[idx]
        tpl_text, tpl_sol, tpl_hints, tpl_diff = templates[idx % len(templates)]
        diff = difficulty if difficulty in _VALID_DIFFICULTIES else tpl_diff
        c1_pts, c2_pts = _allocate_quarter_points([0.6, 0.4], pts)
        questions.append(
            QuestionRubric(
                question_id=f"Câu {idx + 1}",
                question_text=f"{tpl_text}" if idx < len(templates) else f"[{topic_clean}] {tpl_text}",
                max_score=pts,
                total_points=pts,
                reference_solution=tpl_sol,
                hint_steps=list(tpl_hints),
                difficulty_level=diff,
                criteria=[
                    RubricCriterion(
                        criterion_id=f"Q{idx + 1}_C1",
                        name="Phương pháp và bước biến đổi chính",
                        max_score=c1_pts,
                        max_points=c1_pts,
                        required_logic=tpl_sol,
                    ),
                    RubricCriterion(
                        criterion_id=f"Q{idx + 1}_C2",
                        name="Tính toán và kết luận đáp số",
                        max_score=c2_pts,
                        max_points=c2_pts,
                        required_logic=tpl_sol,
                    ),
                ],
            )
        )

    final_title = (title or f"Đề Toán lớp {grade}: {topic_clean}").strip()
    slug = _slugify_vi(final_title)[:18].upper()
    return ExamRubric(
        exam_id=f"EXAM_{slug}_{uuid.uuid4().hex[:4].upper()}",
        title=final_title,
        exam_title=final_title,
        subject=SubjectType.MATH_HIGH if grade >= 10 else SubjectType.MATH_SECONDARY,
        grade=grade,
        total_points=round(sum(q.max_score for q in questions), 2),
        rubric_version=1,
        source_mode="ai_generate",
        questions=questions,
    )


def _offline_parse_exam_text(
    exam_text: str,
    title: str,
    grade: int,
    total_points: float,
    source_mode: str = "exam_only_presolve",
) -> ExamRubric:
    """Bộ phân tích đề thi ngoại tuyến (khi chưa cấu hình API Key hoặc chạy unit test)."""
    norm_mode = normalize_rubric_mode(source_mode)
    lines = [ln.strip() for ln in (exam_text or "").splitlines() if ln.strip()]
    chunks: list[tuple[str, list[str]]] = []
    q_header_re = re.compile(
        r"^(?:(?:câu|bài|bai|cau)\s*\d+\s*[a-zA-Z]?|[a-zA-Z]\)|q\d+[a-zA-Z]?)\s*[:.\-)]?\s*(.*)$",
        re.IGNORECASE,
    )

    for ln in lines:
        m = q_header_re.match(ln)
        if m:
            raw_prefix = ln[: len(ln) - len(m.group(1))].strip().rstrip(":.-)")
            _, canon = normalize_question_id(raw_prefix)
            qid = canon if canon != "Câu chưa đánh số" else raw_prefix
            rest = m.group(1).strip()
            chunks.append((qid, [rest] if rest else []))
        elif chunks:
            chunks[-1][1].append(ln)
        else:
            chunks.append(("Câu 1", [ln]))

    if not chunks:
        chunks = [("Câu 1", ["Giải bài toán theo đề thi đã tải lên"])]

    q_budgets = _allocate_quarter_points([1.0] * len(chunks), float(total_points or 10.0))
    questions: list[QuestionRubric] = []
    for idx, ((qid, body_lines), pts) in enumerate(zip(chunks, q_budgets), start=1):
        q_text = format_scientific_math_latex(" ".join(body_lines).strip() or f"Nội dung {qid}")
        c1_pts, c2_pts = _allocate_quarter_points([0.6, 0.4], pts)
        questions.append(
            QuestionRubric(
                question_id=qid,
                question_text=q_text,
                max_score=pts,
                total_points=pts,
                reference_solution=q_text if norm_mode == "rubric_with_key" else "",
                hint_steps=[],
                difficulty_level="basic",
                criteria=[
                    RubricCriterion(
                        criterion_id=f"Q{idx}_C1",
                        name="Phương pháp & biến đổi đúng",
                        max_score=c1_pts,
                        max_points=c1_pts,
                        required_logic=q_text,
                    ),
                    RubricCriterion(
                        criterion_id=f"Q{idx}_C2",
                        name="Tính toán & kết luận đáp số",
                        max_score=c2_pts,
                        max_points=c2_pts,
                        required_logic=q_text,
                    ),
                ],
            )
        )

    final_title = title.strip() or "Đề kiểm tra Toán (Tạo từ văn bản)"
    slug = _slugify_vi(final_title)[:18].upper()
    return ExamRubric(
        exam_id=f"EXAM_{slug}_{uuid.uuid4().hex[:4].upper()}",
        title=final_title,
        exam_title=final_title,
        subject=SubjectType.MATH_HIGH if grade >= 10 else SubjectType.MATH_SECONDARY,
        grade=grade,
        total_points=round(sum(q.max_score for q in questions), 2),
        rubric_version=1,
        source_mode=norm_mode,
        questions=questions,
    )


def _active_provider() -> str:
    return reasoning_agent._active_provider()


def _call_gemini_rubric(prompt: str, image_pages: list[bytes]) -> str:
    from google.genai import types
    from backend.app.services.provider_auth import build_gemini_client

    rt = reasoning_agent._resolve_runtime()
    client = build_gemini_client(
        api_key=rt["api_key"],
        oauth_credentials=rt["oauth_credentials"],
        account_id=rt["account_id"],
        timeout_ms=65_000,
    )
    contents: list = [prompt]
    for img_b in image_pages:
        opt_b = _resize_for_vision_api(img_b, max_side=2000)
        contents.append(types.Part.from_bytes(data=opt_b, mime_type="image/jpeg"))

    candidate_models: list[str] = []
    for m in (
        rt["reasoning_model"],
        settings.DEFAULT_REASONING_MODEL,
        "gemini-3-flash-preview",
        "gemini-2.5-flash",
        "gemini-3.1-flash-lite",
        "gemini-3.1-flash-lite-preview",
        "gemini-flash-lite-latest",
    ):
        if m and m not in candidate_models:
            candidate_models.append(m)

    last_exc: Exception | None = None
    for model_id in candidate_models:
        try:
            cfg_kwargs: dict[str, Any] = {
                "response_mime_type": "application/json",
                "temperature": 0.0,
                "max_output_tokens": 16384,
            }
            try:
                cfg_kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=512)
            except Exception:
                pass
            try:
                resp = client.models.generate_content(
                    model=model_id,
                    contents=contents,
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
                        contents=contents,
                        config=types.GenerateContentConfig(**cfg_kwargs),
                    )
                else:
                    raise
            return resp.text or ""
        except Exception as exc:
            last_exc = exc
            err_s = _redact_secret(str(exc), rt.get("secret", ""))
            if any(c in err_s for c in ("401", "403", "API_KEY_INVALID", "PERMISSION_DENIED")):
                raise RuntimeError(err_s) from exc
            continue
    raise RuntimeError(
        _redact_secret(str(last_exc or "Gemini không thể trích xuất biểu điểm từ đề thi."), rt.get("secret", ""))
    )


def _call_openai_rubric(prompt: str, image_pages: list[bytes]) -> str:
    from backend.app.services.provider_auth import build_openai_client

    rt = reasoning_agent._resolve_runtime()
    client = build_openai_client(
        api_key=rt["openai_api_key"],
        base_url=rt["openai_base_url"],
        extra_headers=rt["openai_extra_headers"],
        timeout=75.0,
    )
    content_blocks: list[dict] = [{"type": "text", "text": prompt}]
    for img_b in image_pages:
        b64 = base64.b64encode(_resize_for_vision_api(img_b, max_side=2000)).decode("utf-8")
        content_blocks.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}", "detail": "high"}})

    model = rt["openai_model"] or settings.DEFAULT_OPENAI_MODEL
    kwargs: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": content_blocks}],
        "response_format": {"type": "json_object"},
        "temperature": 0.0,
        "max_tokens": 12000,
    }
    try:
        try:
            resp = client.chat.completions.create(**kwargs)
        except Exception as exc:
            err_s = str(exc).lower()
            if "response_format" in err_s or "400" in err_s or "json_object" in err_s:
                kwargs.pop("response_format", None)
                resp = client.chat.completions.create(**kwargs)
            else:
                raise
    except Exception as exc:
        err_s = _redact_secret(str(exc), rt.get("secret", ""))
        if _is_credits_402_error(err_s):
            raise RuntimeError(_format_credits_402_hint(rt["provider_name"] or "openrouter")) from exc
        raise RuntimeError(err_s) from exc
    return resp.choices[0].message.content or ""


def extract_rubric_from_files(
    files_data: list[tuple[str, bytes]],
    title: str = "",
    grade: int = 7,
    total_points: float = 10.0,
    extra_notes: str = "",
    mode: str = "exam_only_presolve",
) -> ExamRubric:
    """
    Trích xuất Biểu điểm chuẩn (ExamRubric) từ 1 hoặc nhiều ảnh, PDF, hoặc Word `.docx` (hỗ trợ công thức OMML + bảng + ảnh nhúng).
    Hỗ trợ chế độ `exam_only_presolve` (AI tự giải trước toàn bộ đề) và `rubric_with_key` (đọc trung thực barem + đáp án).
    """
    if not files_data:
        raise ValueError("Vui lòng tải lên ít nhất 1 ảnh, file PDF hoặc Word (.docx) đề thi.")

    norm_mode = normalize_rubric_mode(mode)
    image_pages: list[bytes] = []
    extracted_doc_texts: list[str] = []

    for fname, raw in files_data:
        low = (fname or "").lower()
        if low.endswith(".doc") and not low.endswith(".docx"):
            validate_docx_bytes(raw, filename=fname)  # Ném hướng dẫn thân thiện chuyển sang .docx
        elif low.endswith(".docx") or (raw[:4] == _ZIP_MAGIC and not low.endswith((".pdf", ".jpg", ".jpeg", ".png", ".webp"))):
            doc_text, doc_imgs = extract_content_from_docx(raw, filename=fname or "exam.docx")
            if doc_text:
                extracted_doc_texts.append(f"[Nội dung file Word: {fname}]\n{doc_text}")
            if doc_imgs:
                remaining_slots = max(0, DOCX_MAX_EXTRACTED_IMAGES - len(image_pages))
                image_pages.extend(doc_imgs[:remaining_slots])
        elif low.endswith(".pdf") or raw[:4] == b"%PDF":
            pdf_pages = split_pdf_pages(raw, max_pages=20)
            image_pages.extend(img_b for _, img_b in pdf_pages)
        else:
            image_pages.append(raw)

    combined_notes = "\n\n".join(part for part in (extracted_doc_texts + ([extra_notes.strip()] if (extra_notes or "").strip() else [])) if part)

    provider = _active_provider()
    if provider == "mock":
        return _offline_parse_exam_text(
            combined_notes or f"Câu 1: Giải bài toán từ tài liệu {files_data[0][0]}\nCâu 2: Tính toán và kết luận",
            title=title or f"Đề thi từ {files_data[0][0]}",
            grade=grade,
            total_points=total_points,
            source_mode=norm_mode,
        )

    prompt = _build_rubric_extraction_prompt(
        title=title,
        grade=grade,
        total_points=total_points,
        extra_text=combined_notes,
        mode=norm_mode,
    )
    raw_json = _call_gemini_rubric(prompt, image_pages) if provider == "gemini" else _call_openai_rubric(prompt, image_pages)
    return _parse_rubric_json(
        raw_json,
        default_title=title,
        grade=grade,
        total_points=total_points,
        source_mode=norm_mode,
    )


def extract_rubric_from_text(
    exam_text: str = "",
    title: str = "",
    grade: int = 7,
    total_points: float = 10.0,
    mode: str = "exam_only_presolve",
    question_count: int = 5,
    difficulty: str = "mixed",
    topic: str = "",
) -> ExamRubric:
    """
    Tạo Biểu điểm chuẩn (ExamRubric) từ văn bản đề thi/đáp án hoặc sinh đề mới bằng AI (`mode="ai_generate"`).
    """
    norm_mode = normalize_rubric_mode(mode)
    clean_text = (exam_text or "").strip()
    clean_topic = (topic or "").strip()

    if norm_mode == "ai_generate":
        effective_topic = clean_topic or clean_text or (title or "").strip()
        if not effective_topic:
            raise ValueError("Vui lòng nhập chủ đề hoặc nội dung yêu cầu để AI soạn đề.")
    elif not clean_text:
        raise ValueError("Nội dung đề thi không được để trống.")

    provider = _active_provider()
    if provider == "mock":
        if norm_mode == "ai_generate":
            return _offline_ai_generate_exam(
                topic=clean_topic or clean_text or title,
                title=title,
                grade=grade,
                total_points=total_points,
                question_count=question_count,
                difficulty=difficulty,
            )
        return _offline_parse_exam_text(
            clean_text,
            title=title,
            grade=grade,
            total_points=total_points,
            source_mode=norm_mode,
        )

    prompt = _build_rubric_extraction_prompt(
        title=title,
        grade=grade,
        total_points=total_points,
        extra_text=clean_text,
        mode=norm_mode,
        question_count=question_count,
        difficulty=difficulty,
        topic=clean_topic,
    )
    raw_json = _call_gemini_rubric(prompt, []) if provider == "gemini" else _call_openai_rubric(prompt, [])
    return _parse_rubric_json(
        raw_json,
        default_title=title or (f"Đề Toán lớp {grade}: {clean_topic}" if clean_topic else ""),
        grade=grade,
        total_points=total_points,
        source_mode=norm_mode,
    )
