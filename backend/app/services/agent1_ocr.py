from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
import contextvars
import io
import json
import re
import time
from typing import Callable
from PIL import Image
from backend.app.models.schemas import (
    ExtractedQuestion,
    ExtractedLine,
    LineType,
)
from backend.app.core.config import settings
from backend.app.services.provider_auth import (
    _format_credits_402_hint,
    _is_credits_402_error,
    _redact_secret,
    get_ai_request_context,
)


class OCRLowConfidenceError(Exception):
    """Ảnh quá mờ hoặc chữ viết tay không thể đọc (confidence < 0.5)."""
    pass


class OCRApiError(Exception):
    """Lỗi khi gọi API Vision (OpenAI / Gemini) ở chế độ live."""

    def __init__(self, message: str, error_code: str = "E008") -> None:
        super().__init__(message)
        self.error_code = error_code


class GeminiAPIError(OCRApiError):
    """Lỗi khi gọi API Gemini Vision (hết quota, timeout hoặc mất mạng)."""
    pass


class JSONParseError(Exception):
    """Lỗi khi parse cấu trúc JSON từ Vision API trả về."""
    pass


FULL_PAGE_HANDWRITING_OCR_PROMPT = """Bạn là chuyên gia Thị giác Máy tính & OCR chữ viết tay bài thi học sinh Việt Nam (Toán và các môn tự luận THCS/THPT).

NHIỆM VỤ TỐI THƯỢNG:
Đọc TRỌN VẸN 100% toàn bộ dữ liệu chữ viết tay trên MỌI TRANG ẢNH được cung cấp và chuyển thành cấu trúc JSON chuẩn xác tuyệt đối.

QUY TẮC BẮT BUỘC (KHÔNG ĐƯỢC VI PHẠM):
1. QUÉT TRỌN VẸN TOÀN TRANG (ĐỌC ĐÚNG BỐ CỤC CỘT) & ĐỌC HỌ TÊN HỌC SINH Ở ĐẦU TRANG:
   - Quét kỹ **25% phần đầu trang và các góc trên trái/phải** để đọc chính xác `"student_name_detected"` và `"student_class_detected"` (các mục `Họ và tên`, `Họ tên`, `Tên`, `HS`, `Lớp`, hoặc tên viết tay ở góc giấy). TUYỆT ĐỐI BỎ QUA mực đỏ của giáo viên (điểm số, chữ ký, lời phê đỏ).
   - Đọc từ tiêu đề, đề bài, cho đến dòng cuối cùng của trang và ghi đúng số trang `page_no` (1-based).
   - **BỐ CỤC 2 CỘT (CỰC KỲ QUAN TRỌNG):** Nếu học sinh chia trang giấy làm 2 cột song song (ví dụ cột trái làm ý `a)` / `TH1`, cột phải làm ý `b)` / `TH2`), BẮT BUỘC đọc HẾT toàn bộ CỘT TRÁI từ trên xuống dưới trước, rồi mới đọc HẾT toàn bộ CỘT PHẢI từ trên xuống dưới. TUYỆT ĐỐI KHÔNG đọc ngang trộn lẫn dòng của cột trái và cột phải với nhau!
   - **TÁCH ĐÚNG TỪNG CÂU HỎI & Ý CON:** Nếu trong ảnh có nhiều câu/bài hoặc nhiều ý con (`a)`, `b)`, `c)` dưới 1 tiêu đề `Bài 2` nằm phía trên 2 cột), BẮT BUỘC tách thành từng phần tử riêng trong mảng `"questions"` với `"question_id"` đầy đủ (ví dụ `"Câu 1"`, `"Câu 2a"`, `"Câu 2b"`, `"Câu 3"`). Không gộp chung các câu/ý khác nhau vào 1 `Q1`, và KHÔNG tạo phần tử câu rỗng chỉ có tiêu đề `Bài 2` nếu đã tách `Câu 2a`, `Câu 2b`!
   - **NỐI TRANG (`page_no > 1`):** Nếu đầu trang `k > 1` là phần giải tiếp của câu ở trang trước mà không ghi lại tiêu đề câu, đặt `"question_id": "__CONT__"` (CẤM tự bịa `"Q1"` hay `"Câu 1"`). Nếu chỉ ghi chữ cái ý con như `b)`, `c)`, `d)` mà không lặp lại số câu cha, giữ nguyên chữ cái đơn `"b"`, `"c"`, `"d"` làm `"question_id"`.
2. TRUNG THỰC TUYỆT ĐỐI — CẤM TỰ GIẢI, CẤM TỰ SỬA BÀI HỌC SINH & BỎ QUA MỰC ĐỎ GIÁO VIÊN:
   - NGHIÊM CẤM tự giải toán, tự tính lại, tự suy diễn hay bịa thêm bất kỳ bước biến đổi nào không có trên giấy!
   - Chép LẠI NGUYÊN VĂN chính xác từng ký hiệu toán học mà học sinh thực sự viết trên giấy, KỂ CẢ KHI học sinh tính sai, viết sai dấu hoặc sai khái niệm: phân biệt cực kỹ dấu chia `:` với dấu nhân `·` / `×`, dấu `+` với dấu `-`, giá trị tuyệt đối `|...|`, dấu ngoặc, phân số và số mũ.
   - TUYỆT ĐỐI KHÔNG đọc hoặc tính các dấu tích (`✓`, `đ`), con điểm mực đỏ của giáo viên ở lề giấy vào bài làm của học sinh.
3. PHÁT HIỆN HƯỚNG XOAY ẢNH & DẤU HIỆU NHẬN DẠNG BÀI THI (QUAN TRỌNG ĐỂ TÁCH HỌC SINH):
   - `"orientation_deg"`: góc cần xoay **theo chiều kim đồng hồ** (`0`, `90`, `180`, hoặc `270`) để chữ trên ảnh đứng thẳng đọc bình thường từ trái sang phải, trên xuống dưới. Ví dụ: ảnh đã thẳng đứng = `0`; ảnh chụp bị nằm ngang cần xoay 90° theo chiều kim đồng hồ mới đứng = `90`; cần xoay ngược chiều kim đồng hồ 90° = `270`.
   - `"paper_brand_detected"`: tên nhãn hiệu giấy/vở in ở góc/mép giấy nếu nhìn thấy (vd `"HAI TIEN"`, `"KOKUYO"`, `"KLONG"`, `"ClassMate"`, `"THIEN LONG"`, `"CAMPUS"`, để rỗng `""` nếu không thấy).
   - `"handwriting_style"`: mô tả ngắn 3-6 từ về nét chữ & màu mực (vd `"chữ tròn nhỏ mực xanh đậm"`).
4. PHÁT HIỆN NÉT GẠCH XÓA / HÌNH VẼ HOẶC LỜI GIẢI GHI "BỎ" (`is_strikethrough`):
   - Nếu học sinh gạch chéo, gạch ngang bỏ một dòng, một đoạn lời giải, hoặc khoanh/ghi chữ `"Bỏ"` / `"Gạch bỏ"` cạnh hình vẽ hay đoạn bài làm nhầm: vẫn ghi nhận nhưng BẮT BUỘC đặt `"line_type": "scratch"` và `"is_strikethrough": true`.
5. CHUẨN HÓA CÔNG THỨC TOÁN HỌC LATEX (BẮT BUỘC CHO TRƯỜNG `"latex"`):
   - Trong trường `"latex"`, BẮT BUỘC viết đúng cú pháp LaTeX chuẩn: phân số dùng `\\frac{tử}{mẫu}` (TUYỆT ĐỐI KHÔNG viết thô kiểu `a/b`, `-13/60` trong `"latex"`!), căn bậc hai dùng `\\sqrt{...}` (TUYỆT ĐỐI KHÔNG viết thô `sqrt(2)` hay `sqrt(4/25)`!), phép nhân dùng `\\cdot`, thuộc tập hợp `\\in`, suy ra `\\Rightarrow`, tương đương `\\Leftrightarrow`, khác `\\neq`, nhỏ hơn/lớn hơn hoặc bằng `\\le`, `\\ge`, tam giác `\\triangle ABC`, góc `\\widehat{ABC}`, song song `\\parallel`, vuông góc `\\perp`.
   - Hệ phương trình có dấu ngoặc nhọn BẮT BUỘC dùng `\\begin{cases} pt1 \\\\ pt2 \\end{cases}`. Không dùng `\\{` đơn lẻ chưa đóng ngoặc.
   - Chú ý phân biệt chữ số viết tay dễ nhầm trong ngữ cảnh Toán học (ví dụ số 9 vs g/q, số 5 vs s, số 2 vs z, dấu trừ `-` vs dấu cộng `+`).
6. PHÂN LOẠI `line_type`:
   - `"condition"`: Đặt điều kiện xác định (ĐKXĐ), điều kiện của ẩn.
   - `"equation"`: Phương trình, bất phương trình, biểu thức, bước biến đổi đại số.
   - `"text"`: Lời văn giải thích, gọi ẩn, lập luận.
   - `"conclusion"`: Kết luận nghiệm, tập nghiệm, đáp số cuối cùng.
   - `"scratch"`: Dòng bị học sinh gạch bỏ.
   - `"unknown"`: Nét chữ quá mờ, không thể đọc chắc chắn (`"unclear": true`, `"confidence" < 0.5`).

OUTPUT FORMAT — CHỈ TRẢ VỀ JSON HỢP LỆ:
{
  "student_name_detected": "<Họ tên học sinh đọc ở đầu trang, để rỗng nếu không có>",
  "student_class_detected": "<Lớp học sinh đọc ở đầu trang, để rỗng nếu không có>",
  "paper_brand_detected": "<Tên hãng giấy in trên mép tờ giấy nếu có, vd HAI TIEN, KOKUYO, KLONG, ClassMate, THIEN LONG; để rỗng nếu không thấy>",
  "handwriting_style": "<Mô tả ngắn nét chữ và màu mực>",
  "orientation_deg": 0,
  "grade_level": "<Khối lớp nếu nhận diện được, ví dụ: Toán 7>",
  "title": "<Đề bài đọc từ ảnh nếu có>",
  "questions": [
    {
      "question_id": "Q1",
      "question_text": "<Đề bài câu hỏi nếu có>",
      "grade_level": "<Khối lớp>",
      "confidence": 0.96,
      "lines": [
        {
          "line_index": 0,
          "line_no": 1,
          "page_no": 1,
          "raw_text": "<Văn bản gốc đúng như học sinh viết>",
          "latex": "<Công thức LaTeX chuẩn>",
          "line_type": "equation",
          "confidence": 0.96,
          "unclear": false,
          "is_strikethrough": false
        }
      ]
    }
  ]
}
"""

# Alias giữ tương thích ngược cho các module cũ có import tên cũ
GEMINI_OCR_SYSTEM_PROMPT = FULL_PAGE_HANDWRITING_OCR_PROMPT


_OCR_LATEX_PROTECT_PATTERNS: tuple[re.Pattern, ...] = (
    re.compile(r"https?://[^\s<>\"']+", flags=re.IGNORECASE),
    re.compile(r"\\text\s*\{[^{}]*\}"),
    re.compile(r"\b\d{1,2}/\d{1,2}/\d{2,4}\b"),
    re.compile(r"(?:ngày|ngay|hôm|hom|tháng|thang)\s+\d{1,2}/\d{1,2}\b", flags=re.IGNORECASE),
    re.compile(r"\b\d+(?:[.,]\d+)?\s*/\s*\d+(?:[.,]\d+)?\s*(?:đ|điểm|diem|pt|pts)(?![A-Za-zÀ-ỹ0-9_])", flags=re.IGNORECASE),
    re.compile(r"\b\d+[.,]\d+\s*/\s*\d+(?:[.,]\d+)?\b"),
    re.compile(r"\b\d+\s*/\s*\d+[.,]\d+\b"),
    re.compile(r"(?:trang|câu|cau|bài|bai|ảnh|anh|bước|buoc)\s+\d+\s*/\s*\d+\b", flags=re.IGNORECASE),
    re.compile(r"\b\d+\s*/\s*\d+\s+(?:trang|câu|cau|bài|bai|ảnh|anh|bước|buoc)\b", flags=re.IGNORECASE),
    re.compile(r"(?<![-\w/.])\b(\d+)/\1\b(?![\w/.])"),
    re.compile(r"(?<![A-Za-zÀ-ỹ0-9_])[A-Za-zÀ-ỹ0-9]+(?:/[A-Za-zÀ-ỹ0-9]+){2,}(?![A-Za-zÀ-ỹ0-9_])"),
    re.compile(r"[A-Za-zÀ-ỹ]{2,}/[A-Za-zÀ-ỹ]{2,}"),
)


def _ocr_convert_ascii_sqrt(s: str) -> str:
    """Chuyển `sqrt(...)` cân bằng ngoặc sang `\\sqrt{...}` (hỗ trợ lồng nhau, không bọc `$`)."""
    out: list[str] = []
    n = len(s)
    i = 0
    while i < n:
        m = re.search(r"(?<![\\A-Za-zÀ-ỹ0-9_])sqrt\s*\(", s[i:])
        if not m:
            out.append(s[i:])
            break
        start_abs = i + m.start()
        open_p = i + m.end() - 1
        depth = 0
        close_p = -1
        for j in range(open_p, n):
            ch = s[j]
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    close_p = j
                    break
        if close_p == -1:
            out.append(s[i : open_p + 1])
            i = open_p + 1
            continue
        out.append(s[i:start_abs])
        inner = _ocr_convert_ascii_sqrt(s[open_p + 1 : close_p].strip())
        inner = re.sub(r"(?<![\\A-Za-zÀ-ỹ0-9_/])(?<!\d\.)(\d+)\s*/\s*(\d+)(?![A-Za-zÀ-ỹ0-9_/])(?!\.\d)", r"\\frac{\1}{\2}", inner)
        out.append(f"\\sqrt{{{inner}}}")
        i = close_p + 1
    return "".join(out)


def clean_and_normalize_math_latex(latex_str: str) -> str:
    """
    Hậu xử lý AN TOÀN & TỔNG QUÁT cho công thức LaTeX viết tay (v1.3.2):
    - Chuẩn hóa ký hiệu Unicode (`⇔`, `⇒`, `≠`, `≤`, `≥`, `−`, `∥`, `∈`, `∉`).
    - Chuyển an toàn `sqrt(...)` -> `\\sqrt{...}` và phân số số học `-?\\d+/\\d+` -> `\\frac{...}{...}`
      trong khi bảo vệ tuyệt đối lệnh `\\frac` sẵn có, ngày tháng, điểm số, bộ đếm, URL và văn bản tiếng Việt.
    - Tuyệt đối KHÔNG dùng regex overfit sửa biểu thức theo một bài mẫu cụ thể.
    """
    if not latex_str:
        return ""
    s = latex_str.strip()
    # Chuẩn hóa ký hiệu Unicode phổ biến sang LaTeX chuẩn
    s = (
        s.replace("⇔", "\\Leftrightarrow")
        .replace("⇒", "\\Rightarrow")
        .replace("≠", "\\neq")
        .replace("≤", "\\le")
        .replace("≥", "\\ge")
        .replace("−", "-")
        .replace("∥", "\\parallel")
        .replace("∈", "\\in")
        .replace("∉", "\\notin")
    )

    # Bảo vệ URL, \text{...}, ngày tháng, điểm số, bộ đếm, chuỗi chữ có dấu gạch chéo
    stashed: list[str] = []

    def _stash(m: re.Match) -> str:
        idx = len(stashed)
        stashed.append(m.group(0))
        return f"\x03OCR{idx}\x03"

    for pat in _OCR_LATEX_PROTECT_PATTERNS:
        s = pat.sub(_stash, s)

    # Chuyển sqrt(...) cân bằng ngoặc -> \sqrt{...}
    if "sqrt" in s:
        s = _ocr_convert_ascii_sqrt(s)

    # Chuyển phân số số học độc lập (giữ dấu `-` phía ngoài: -3/4 -> -\frac{3}{4}, x - 3/4 -> x - \frac{3}{4})
    s = re.sub(
        r"(?<![\\A-Za-zÀ-ỹ0-9_/])(?<!\d\.)(\d+)/(\d+)(?![A-Za-zÀ-ỹ0-9_/])(?!\.\d)",
        r"\\frac{\1}{\2}",
        s,
    )

    for idx in range(len(stashed) - 1, -1, -1):
        s = s.replace(f"\x03OCR{idx}\x03", stashed[idx])

    # Loại bỏ khoảng trắng thừa liên tiếp
    s = re.sub(r"[ \t]{2,}", " ", s)
    return s


_LATEX_BS_CMD_PATTERN = (
    r"(?:frac|tfrac|forall|fbox|frown|text(?:style|bf|it|rm|sf|tt)?|times|to|tau|theta|tan|triangle(?:left|right|q)?|therefore|tilde|top|"
    r"neq|nleq|ngeq|nless|ngtr|nmid|nabla|notin|not|begin|beta|boxed|bar|binom|bot|bigl|bigr|big|bmod|bullet|backslash|because|"
    r"right|rightarrow|rho|radical|rangle|rbrace|rfloor|rceil|rvert)"
)
_LATEX_BS_CMD_RE = re.compile(rf"^{_LATEX_BS_CMD_PATTERN}(?![^\W\d_])")
_UNESCAPED_LATEX_JSON_RE = re.compile(rf"(?:^|[^\\])(?:\\\\)*\\{_LATEX_BS_CMD_PATTERN}(?![^\W\d_])")


def _safe_ocr_float(val, default: float = 0.9) -> float:
    if val is None or val == "":
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _extract_balanced_json_object(text: str) -> str | None:
    start = text.find("{")
    if start == -1:
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if esc:
            esc = False
            continue
        if ch == "\\" and in_str:
            esc = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if not in_str:
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return text[start : i + 1]
    return None


def _repair_json_backslashes(s: str) -> str:
    """
    Quét tuyến tính từ trái sang phải (nhận biết chuỗi JSON) để sửa lỗi escape backslash LaTeX từ LLM:
    - Chỉ sửa bên trong chuỗi `"..."`, giữ nguyên cấu trúc JSON bên ngoài.
    - Giữ nguyên mọi cặp escape hợp lệ (\\\\, \\\", \\/, \\uXXXX, \\n, \\t...) — KHÔNG phá \\\\Rightarrow hay xuống dòng tiếng Việt \\n.
    - Tự nhân đôi dấu \\ đơn đứng trước lệnh LaTeX (\\Rightarrow, \\underline, \\frac, \\frac12, \\begin, \\neq, \\text, \\boxed...).
    """
    out: list[str] = []
    i = 0
    n = len(s)
    in_str = False
    while i < n:
        ch = s[i]
        if ch == '"':
            in_str = not in_str
            out.append(ch)
            i += 1
            continue
        if in_str and ch == "\\":
            if i + 1 < n:
                nxt = s[i + 1]
                if nxt in ('"', "\\", "/"):
                    out.append(ch)
                    out.append(nxt)
                    i += 2
                    continue
                if nxt == "u" and i + 5 < n and all(c in "0123456789abcdefABCDEF" for c in s[i + 2 : i + 6]):
                    out.append(s[i : i + 6])
                    i += 6
                    continue
                if nxt in ("b", "f", "n", "r", "t"):
                    if _LATEX_BS_CMD_RE.match(s[i + 1 : i + 24]):
                        out.append("\\\\")
                        i += 1
                        continue
                    out.append(ch)
                    out.append(nxt)
                    i += 2
                    continue
            out.append("\\\\")
            i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _safe_json_loads(s: str):
    """Parse JSON chịu lỗi backslash LaTeX và ký tự điều khiển từ LLM."""
    if _UNESCAPED_LATEX_JSON_RE.search(s):
        repaired = _repair_json_backslashes(s)
        return json.loads(repaired, strict=False)
    try:
        return json.loads(s, strict=False)
    except json.JSONDecodeError:
        repaired = _repair_json_backslashes(s)
        return json.loads(repaired, strict=False)


def _extract_balanced_json(text: str) -> str | None:
    """Quét cân bằng các đối tượng `{...}` hoặc mảng `[...]` JSON hợp lệ trong văn bản.

    Bỏ qua các cặp ngoặc không phải JSON (vd `[Câu 1]` trong
    `'Kết quả [Câu 1]: {"suggested_score": 8.0, "affected_steps": []}'`).
    """
    if not text:
        return None
    n = len(text)
    fallback_list: str | None = None
    pos = 0
    while pos < n:
        ch_start = text[pos]
        if ch_start not in ("{", "["):
            pos += 1
            continue

        peek = pos + 1
        while peek < n and text[peek].isspace():
            peek += 1
        if peek >= n:
            break
        first_inner = text[peek]
        if ch_start == "{" and first_inner not in ('"', "}"):
            pos += 1
            continue
        if ch_start == "[" and first_inner not in (
            "{",
            "[",
            '"',
            "-",
            "0",
            "1",
            "2",
            "3",
            "4",
            "5",
            "6",
            "7",
            "8",
            "9",
            "t",
            "f",
            "n",
            "]",
        ):
            pos += 1
            continue

        stack: list[str] = [ch_start]
        in_str = False
        esc = False
        candidate: str | None = None
        end_idx = pos
        for i in range(pos + 1, n):
            ch = text[i]
            if esc:
                esc = False
                continue
            if ch == "\\" and in_str:
                esc = True
                continue
            if ch == '"':
                in_str = not in_str
                continue
            if not in_str:
                if ch in ("{", "["):
                    stack.append(ch)
                elif ch == "}":
                    if stack and stack[-1] == "{":
                        stack.pop()
                    else:
                        break
                elif ch == "]":
                    if stack and stack[-1] == "[":
                        stack.pop()
                    else:
                        break
                if not stack:
                    candidate = text[pos : i + 1]
                    end_idx = i
                    break

        if candidate is not None:
            try:
                parsed = _safe_json_loads(candidate)
            except Exception:
                parsed = None
            if isinstance(parsed, dict):
                return candidate
            if isinstance(parsed, list):
                if any(isinstance(el, dict) for el in parsed):
                    return candidate
                if fallback_list is None:
                    fallback_list = candidate
                pos = end_idx + 1
                continue

        pos += 1

    return fallback_list


_BLANK_STUDENT_NAMES = frozenset(
    {
        "",
        "học sinh ẩn danh",
        "hoc sinh an danh",
        "ẩn danh",
        "an danh",
        "chưa rõ",
        "chua ro",
        "chưa rõ tên",
        "chua ro ten",
        "không rõ",
        "khong ro",
        "không có",
        "khong co",
        "unknown",
        "none",
        "null",
        "n/a",
        "na",
        "học sinh",
        "hoc sinh",
    }
)

_NON_NAME_WORDS = frozenset(
    {
        "toán",
        "toan",
        "kiểm tra",
        "kiem tra",
        "đề kiểm tra",
        "de kiem tra",
        "đề thi",
        "de thi",
        "bài làm",
        "bai lam",
        "bài thi",
        "bai thi",
        "tự luận",
        "tu luan",
        "môn toán",
        "mon toan",
        "điểm",
        "diem",
        "lớp",
        "lop",
    }
)

_L2_NAME_RE = re.compile(
    r"(?:họ\s*(?:và|&|\+)?\s*tên|họ\s*tên|tên\s*(?:học\s*sinh|thí\s*sinh|hs)|học\s*sinh|(?<![^\W\d_])tên|(?<![^\W\d_])hs)\s*[:.\-–—]?\s*([^\n\r|;,/()\[\]{}]{2,70})",
    flags=re.IGNORECASE,
)
_L2_TRAILING_STOP_RE = re.compile(
    r"\s+(?:lớp|lop|sbd|số\s*báo\s*danh|điểm|diem|ngày|ngay|trường|truong|mã\s*đề|ma\s*de|phòng|phong|môn|mon|thứ|thu|năm\s*học)\b.*$",
    flags=re.IGNORECASE,
)
_L2_CLASS_RE = re.compile(
    r"(?:lớp|lop)\s*[:.\-–—]?\s*([0-9]{1,2}\s*[A-Za-zÀ-ỹ][0-9A-Za-z]{0,4})",
    flags=re.IGNORECASE,
)
_MATH_NOISE_RE = re.compile(r"[=<>+\-*/^\\{}]|\\(?:frac|sqrt|Rightarrow|Leftrightarrow)")


def is_blank_or_default_student_name(name: str | None) -> bool:
    s = re.sub(r"\s+", " ", str(name or "")).strip()
    if not s:
        return True
    stripped_punct = re.sub(r"[\s._\-–—:;,!?*…]+", "", s)
    if not stripped_punct:
        return True
    return s.lower() in _BLANK_STUDENT_NAMES


def _clean_candidate_student_name(raw_name: str) -> str:
    cand = re.sub(r"\s+", " ", str(raw_name or "")).strip()
    cand = _L2_TRAILING_STOP_RE.sub("", cand).strip()
    cand = re.sub(r"^[\s:.\-–—_…]+|[\s:.\-–—_…]+$", "", cand).strip()
    # Loại bỏ phần số phía sau (vd "Nguyễn Văn A 9A1" hoặc điểm số dính liền)
    cand = re.sub(r"\s+\d+[A-Za-zÀ-ỹ0-9]*$", "", cand).strip()
    if not cand or len(cand) < 2 or len(cand) > 60:
        return ""
    if _MATH_NOISE_RE.search(cand) or re.search(r"\d", cand):
        return ""
    letters = [c for c in cand if c.isalpha()]
    if len(letters) < 2:
        return ""
    low = cand.lower()
    if low in _BLANK_STUDENT_NAMES or low in _NON_NAME_WORDS:
        return ""
    return cand


def extract_student_name_l2(
    title: str = "",
    lines: list[ExtractedLine] | None = None,
) -> tuple[str, str]:
    """Tầng 2 (0 token): trích xuất Họ tên & Lớp bằng regex từ title và 5 dòng đầu Trang 1."""
    samples: list[str] = []
    if title and title.strip():
        samples.append(title.strip())
    for ln in (lines or [])[:5]:
        raw = str(getattr(ln, "raw_text", "") or "").strip()
        lat = str(getattr(ln, "latex", "") or "").strip()
        if raw:
            samples.append(raw)
        if lat and lat != raw:
            samples.append(lat)

    found_name = ""
    found_class = ""
    for text in samples:
        if not found_class:
            mc = _L2_CLASS_RE.search(text)
            if mc:
                found_class = re.sub(r"\s+", "", mc.group(1)).upper()
        if not found_name:
            for mn in _L2_NAME_RE.finditer(text):
                cleaned = _clean_candidate_student_name(mn.group(1))
                if cleaned:
                    found_name = cleaned
                    break
        if found_name and found_class:
            break
    return found_name, found_class


def _scan_complete_json_objects(array_body: str) -> tuple[list[dict], str]:
    """Quét toàn bộ object JSON `{...}` hoàn chỉnh bên trong thân mảng và trả về `(objects, trailing_partial)`."""
    objs: list[dict] = []
    n = len(array_body)
    in_str = False
    esc = False
    depth = 0
    obj_start: int | None = None

    for i in range(n):
        ch = array_body[i]
        if esc:
            esc = False
            continue
        if ch == "\\" and in_str:
            esc = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if in_str:
            continue
        if ch == "{":
            if depth == 0:
                obj_start = i
            depth += 1
        elif ch == "}":
            if depth > 0:
                depth -= 1
                if depth == 0 and obj_start is not None:
                    chunk = array_body[obj_start : i + 1]
                    try:
                        parsed = _safe_json_loads(chunk)
                        if isinstance(parsed, dict):
                            objs.append(parsed)
                    except Exception:
                        pass
                    obj_start = None
        elif ch == "]" and depth == 0:
            return objs, ""

    tail = array_body[obj_start:] if obj_start is not None else ""
    return objs, tail


def _extract_json_string_field(prefix: str, key: str) -> str:
    m = re.search(rf'"{re.escape(key)}"\s*:\s*"((?:[^"\\]|\\.)*)"', prefix, flags=re.DOTALL)
    if not m:
        return ""
    raw_val = m.group(1)
    try:
        return str(_safe_json_loads(f'"{raw_val}"'))
    except Exception:
        return raw_val.replace('\\"', '"').replace("\\\\", "\\")


def _salvage_partial_question_tail(tail: str) -> dict | None:
    """Khôi phục câu hỏi cuối cùng bị cắt giữa chừng cùng tất cả các dòng hoàn chỉnh của nó."""
    if not tail or not tail.lstrip().startswith("{"):
        return None
    m_lines = re.search(r'"lines"\s*:\s*\[', tail)
    header = tail[: m_lines.start()] if m_lines else tail

    qid = _extract_json_string_field(header, "question_id")
    q_text = _extract_json_string_field(header, "question_text") or _extract_json_string_field(header, "title")
    grade_level = _extract_json_string_field(header, "grade_level")
    s_name = _extract_json_string_field(header, "student_name_detected")

    lines_list: list[dict] = []
    if m_lines:
        lines_body = tail[m_lines.end() :]
        complete_lines, line_tail = _scan_complete_json_objects(lines_body)
        lines_list.extend(complete_lines)
        if line_tail:
            lt_raw = _extract_json_string_field(line_tail, "raw_text")
            lt_lat = _extract_json_string_field(line_tail, "latex") or _extract_json_string_field(line_tail, "raw_latex")
            if lt_raw or lt_lat:
                lines_list.append(
                    {
                        "line_index": len(lines_list),
                        "line_no": len(lines_list) + 1,
                        "raw_text": lt_raw or lt_lat,
                        "latex": lt_lat or lt_raw,
                        "line_type": _extract_json_string_field(line_tail, "line_type") or "equation",
                        "confidence": 0.75,
                    }
                )

    if not lines_list and not (qid and q_text):
        return None

    return {
        "question_id": qid or "Q1",
        "question_text": q_text,
        "grade_level": grade_level,
        "student_name_detected": s_name,
        "lines": lines_list,
    }


def _salvage_truncated_ocr_root(text: str) -> dict | None:
    """
    Khôi phục JSON gốc bị cắt ngang (truncation):
    - Giữ nguyên metadata ở đầu JSON TRƯỚC `"questions"` (`student_name_detected`, `student_class_detected`,
      `paper_brand_detected`, `orientation_deg`, `title`, `grade_level`, `handwriting_style`).
    - Thu thập TẤT CẢ các object câu hỏi hoàn chỉnh trong `"questions": [...]` + phần đuôi có thể cứu được.
    - TUYỆT ĐỐI không rơi về 1 object câu hỏi đơn lẻ bên trong mà làm mất metadata & các câu khác!
    """
    m_qs = re.search(r'"questions"\s*:\s*\[', text)
    if not m_qs:
        return None

    root_start = text.find("{")
    if root_start == -1 or root_start > m_qs.start():
        return None

    prefix = text[root_start : m_qs.start()]
    root_meta: dict = {}
    # Thử đóng ngoặc nhanh phần prefix trước "questions"
    cleaned_prefix = re.sub(r",\s*$", "", prefix.rstrip())
    try:
        parsed_meta = _safe_json_loads(cleaned_prefix + "}")
        if isinstance(parsed_meta, dict):
            root_meta.update(parsed_meta)
    except Exception:
        pass

    # Fallback regex cho mọi trường metadata gốc
    for field_name in (
        "student_name_detected",
        "student_class_detected",
        "paper_brand_detected",
        "handwriting_style",
        "grade_level",
        "title",
        "question_text",
    ):
        if not root_meta.get(field_name):
            val = _extract_json_string_field(prefix, field_name)
            if val:
                root_meta[field_name] = val
    if "orientation_deg" not in root_meta:
        m_deg = re.search(r'"orientation_deg"\s*:\s*(-?\d+)', prefix)
        if m_deg:
            try:
                root_meta["orientation_deg"] = int(m_deg.group(1))
            except Exception:
                root_meta["orientation_deg"] = 0

    array_body = text[m_qs.end() :]
    complete_qs, partial_tail = _scan_complete_json_objects(array_body)
    salvaged_qs = list(complete_qs)
    partial_q = _salvage_partial_question_tail(partial_tail)
    if partial_q is not None:
        salvaged_qs.append(partial_q)

    if not salvaged_qs:
        return None

    root_meta["questions"] = salvaged_qs
    return root_meta


def parse_and_validate_ocr_json(raw_text: str, *, truncated_hint: bool = False) -> list[ExtractedQuestion]:
    """
    Parser & Validator:
    Làm sạch output thô từ Vision LLM, bóc tách JSON (có khôi phục truncated root giữ nguyên metadata
    & toàn bộ câu hỏi), chạy L2 regex tên HS và validate vào Pydantic V2 schemas.
    """
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
        text = text.strip()

    was_truncated_salvage = False
    try:
        data = _safe_json_loads(text)
    except json.JSONDecodeError:
        m_qs = re.search(r'"questions"\s*:\s*\[', text)
        candidate = _extract_balanced_json(text)
        cand_pos = text.find(candidate) if candidate else -1
        # Nếu candidate nhảy bỏ qua root chưa đóng (nằm sau "questions": [), ưu tiên khôi phục toàn bộ root!
        candidate_skips_root = bool(m_qs and (cand_pos == -1 or cand_pos > m_qs.start()))

        if candidate and not candidate_skips_root:
            try:
                data = _safe_json_loads(candidate)
            except json.JSONDecodeError as exc:
                salvaged = _salvage_truncated_ocr_root(text)
                if salvaged is not None:
                    data = salvaged
                    was_truncated_salvage = True
                else:
                    raise JSONParseError(f"Không thể giải mã JSON OCR: {exc}")
        else:
            salvaged = _salvage_truncated_ocr_root(text)
            if salvaged is not None:
                data = salvaged
                was_truncated_salvage = True
            elif candidate:
                try:
                    data = _safe_json_loads(candidate)
                except json.JSONDecodeError as exc:
                    raise JSONParseError(f"Không thể giải mã JSON OCR: {exc}")
            else:
                raise JSONParseError("Không tìm thấy cấu trúc JSON hợp lệ trong phản hồi OCR.")

    root_grade = ""
    root_text = ""
    root_student_name = ""
    root_student_class = ""
    root_paper_brand = ""
    root_handwriting = ""
    root_orientation = 0
    if not isinstance(data, list):
        if isinstance(data, dict):
            root_grade = str(data.get("grade_level") or "")
            root_text = str(data.get("title") or data.get("question_text") or "")
            root_student_name = str(data.get("student_name_detected") or "")
            root_student_class = str(data.get("student_class_detected") or "")
            root_paper_brand = str(data.get("paper_brand_detected") or "")
            root_handwriting = str(data.get("handwriting_style") or "")
            try:
                deg = int(data.get("orientation_deg") or 0)
                root_orientation = deg if deg in (0, 90, 180, 270) else 0
            except Exception:
                root_orientation = 0
            data = data.get("questions", [data])
        else:
            raise JSONParseError("Kết quả OCR phải là danh sách câu hỏi (JSON array).")

    extracted_questions: list[ExtractedQuestion] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        q_id = str(item.get("question_id", "Q1"))
        lines_data = item.get("lines", [])
        if not isinstance(lines_data, list):
            lines_data = []

        # Chuẩn hóa hệ phương trình nếu AI trả về dấu ngoặc nhọn \{ bị tách thành 2 dòng
        normalized_lines_data: list[dict] = []
        i = 0
        while i < len(lines_data):
            if not isinstance(lines_data[i], dict):
                i += 1
                continue
            curr_l = dict(lines_data[i])
            curr_latex = str(curr_l.get("latex") or curr_l.get("raw_latex") or curr_l.get("raw_text") or "").strip()

            m_brace = re.search(r"^(.*?\\Rightarrow\s*)?(?:\\\{|\{)\s*(.+)$", curr_latex)
            if m_brace and "\\begin{cases}" not in curr_latex and i + 1 < len(lines_data) and isinstance(lines_data[i + 1], dict):
                prefix = m_brace.group(1) or ""
                eq1 = m_brace.group(2).strip()
                next_l = dict(lines_data[i + 1])
                next_latex = str(next_l.get("latex") or next_l.get("raw_latex") or next_l.get("raw_text") or "").strip()
                if ("=" in next_latex) and not next_latex.startswith("\\Rightarrow"):
                    eq2 = next_latex.lstrip("\\{").lstrip("{").strip()
                    full_cases = f"{prefix}\\begin{{cases}} {eq1} \\\\ {eq2} \\end{{cases}}"
                    curr_l["latex"] = full_cases
                    curr_l["raw_latex"] = full_cases
                    curr_l["raw_text"] = full_cases
                    normalized_lines_data.append(curr_l)
                    i += 2
                    continue

            normalized_lines_data.append(curr_l)
            i += 1

        parsed_lines: list[ExtractedLine] = []
        for idx, line in enumerate(normalized_lines_data):
            lt_str = str(line.get("line_type", "equation")).lower()
            try:
                line_type = LineType(lt_str)
            except ValueError:
                line_type = LineType.EQUATION

            conf = _safe_ocr_float(line.get("confidence"), 0.9)
            conf = max(0.0, min(1.0, conf))

            latex_str = str(line.get("latex") or line.get("raw_latex") or line.get("raw_text") or "")
            latex_str = clean_and_normalize_math_latex(latex_str)
            is_strike = bool(line.get("is_strikethrough", False)) or line_type == LineType.SCRATCH
            is_unclear = bool(line.get("unclear", False)) or conf < 0.5 or line_type == LineType.UNKNOWN

            parsed_line = ExtractedLine(
                line_index=int(line.get("line_index", idx)),
                line_no=int(line.get("line_no", idx + 1)),
                page_no=int(line.get("page_no", 1)),
                raw_text=clean_and_normalize_math_latex(str(line.get("raw_text", latex_str))),
                latex=latex_str,
                raw_latex=latex_str,
                confidence=conf,
                line_type=LineType.SCRATCH if is_strike else line_type,
                unclear=is_unclear,
                is_strikethrough=is_strike,
            )
            parsed_lines.append(parsed_line)

        active_lines = [l for l in parsed_lines if not l.is_strikethrough] or parsed_lines
        q_conf = _safe_ocr_float(item.get("confidence"), 0.9)
        if active_lines:
            q_conf = round(sum(l.confidence for l in active_lines) / len(active_lines), 2)

        has_unclear = any(l.unclear and not l.is_strikethrough for l in parsed_lines) or bool(item.get("has_unclear", False))
        q_warnings: list[str] = []
        if was_truncated_salvage or truncated_hint:
            q_warnings.append("Phản hồi OCR bị cắt ngắn giữa chừng; đã tự động khôi phục các câu và metadata đọc được.")

        raw_item_name = str(item.get("student_name_detected") or root_student_name or "").strip()
        if is_blank_or_default_student_name(raw_item_name):
            raw_item_name = ""

        q_obj = ExtractedQuestion(
            question_id=q_id,
            question_text=str(item.get("question_text") or item.get("title") or root_text or ""),
            grade_level=str(item.get("grade_level") or root_grade or ""),
            student_name_detected=raw_item_name,
            student_class_detected=str(item.get("student_class_detected") or root_student_class or ""),
            paper_brand_detected=str(item.get("paper_brand_detected") or root_paper_brand or ""),
            handwriting_style=str(item.get("handwriting_style") or root_handwriting or ""),
            orientation_deg=root_orientation,
            confidence=q_conf,
            overall_confidence=q_conf,
            has_unclear=has_unclear,
            syntax_valid=bool(item.get("syntax_valid", True)),
            ocr_warnings=q_warnings,
            lines=parsed_lines,
        )
        extracted_questions.append(q_obj)

    if not extracted_questions:
        raise OCRLowConfidenceError("Không tìm thấy nội dung bài làm hợp lệ trong ảnh.")

    # Tầng 2 (0 token): nếu L1 bỏ trống tên HS -> tự quét regex trên title & 5 dòng đầu Trang 1
    has_l1_name = any(not is_blank_or_default_student_name(q.student_name_detected) for q in extracted_questions)
    if not has_l1_name:
        first_five_lines: list[ExtractedLine] = []
        for q in extracted_questions:
            for ln in q.lines:
                if ln.page_no <= 1:
                    first_five_lines.append(ln)
                if len(first_five_lines) >= 5:
                    break
            if len(first_five_lines) >= 5:
                break
        l2_title = root_text or (extracted_questions[0].question_text if extracted_questions else "")
        l2_name, l2_class = extract_student_name_l2(l2_title, first_five_lines)
        if l2_name:
            for q in extracted_questions:
                if is_blank_or_default_student_name(q.student_name_detected):
                    q.student_name_detected = l2_name
        if l2_class:
            for q in extracted_questions:
                if not q.student_class_detected:
                    q.student_class_detected = l2_class

    return extracted_questions


def prepare_oriented_page_bytes(
    raw_page_bytes: bytes,
    ocr_orientation_deg: int = 0,
    max_side: int = 2400,
) -> bytes:
    """
    Chuẩn bị ảnh trang gốc TRƯỚC KHI perspective-warp (đã xoay đúng hướng theo EXIF + OpenCV sideways
    + fallback `orientation_deg` từ OCR, resize `max_side=2400` JPEG độ nét cao) cho 2-Pass Forensic OCR.
    """
    from backend.app.services.preprocessor import detect_sideways_orientation_cw, normalize_exif

    img = Image.open(io.BytesIO(raw_page_bytes))
    img.load()
    img, _ = normalize_exif(img)
    sideways_deg = detect_sideways_orientation_cw(img)
    if sideways_deg in (90, 270):
        img = img.rotate(-sideways_deg, expand=True)
    elif ocr_orientation_deg in (90, 180, 270):
        img = img.rotate(-ocr_orientation_deg, expand=True)

    rgb = img.convert("RGB")
    if max_side and max(rgb.size) > max_side:
        rgb.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    rgb.save(buf, format="JPEG", quality=92, optimize=True)
    return buf.getvalue()


def prepare_oriented_header_crop_bytes(raw_page1_bytes: bytes, ocr_orientation_deg: int = 0) -> bytes:
    """
    Tầng 3 Header Crop: giữ ảnh gốc TRƯỚC KHI perspective-warp, chuẩn hóa EXIF + hướng xoay ngang
    (OpenCV `detect_sideways_orientation_cw` + fallback `orientation_deg` từ OCR trang 1),
    sau đó cắt 28% phần đầu trang chứa vùng Họ và tên học sinh.
    """
    from backend.app.services.preprocessor import detect_sideways_orientation_cw, normalize_exif

    img = Image.open(io.BytesIO(raw_page1_bytes))
    img.load()
    img, _ = normalize_exif(img)
    sideways_deg = detect_sideways_orientation_cw(img)
    if sideways_deg in (90, 270):
        img = img.rotate(-sideways_deg, expand=True)
    elif ocr_orientation_deg in (90, 180, 270):
        img = img.rotate(-ocr_orientation_deg, expand=True)

    w, h = img.size
    crop_h = max(1, int(round(h * 0.28)))
    cropped = img.crop((0, 0, w, crop_h)).convert("RGB")
    if max(cropped.size) > 1400:
        cropped.thumbnail((1400, 1400), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    cropped.save(buf, format="JPEG", quality=88, optimize=True)
    return buf.getvalue()


_CONT_QID_TOKENS = frozenset({"__CONT__", "CONT", "CONTINUATION", "TIẾP THEO", "TIEP THEO", "CÂU CHƯA ĐÁNH SỐ"})
_BARE_SUBLETTER_RE = re.compile(r"^(?:ý\s*)?([a-f])\s*[).:\-]?$", flags=re.IGNORECASE)
_PARENT_NUM_RE = re.compile(r"^(?:câu|cau|bài|bai|question|q)\s*\.?\s*0*(\d+)", flags=re.IGNORECASE)
_PURE_HEADING_LINE_RE = re.compile(
    r"^\s*(?:(?:phần|phan|mục|muc|[ivx]+)\s*[.:\-)]*\s*)?"
    r"(?:(?:bài|bai|câu|cau|question|q)\s*\.?\s*\d+\s*[a-f]?\s*(?:[.:,\-–—)]*\s*(?:\(\s*\d+(?:[.,]\d+)?\s*(?:đ|điểm|diem|pt|pts?)?\s*\))?)*"
    r"|\(?\s*\d+(?:[.,]\d+)?\s*(?:đ|điểm|diem)\s*\)?"
    r"|(?:phần|phan)?\s*[ivx]+\s*[.:,\-–—)]*\s*(?:tự\s*luận|tu\s*luan|trắc\s*nghiệm|trac\s*nghiem))\s*[.:,\-–—]*\s*$",
    flags=re.IGNORECASE,
)
_DIRECTIVE_HEADING_RE = re.compile(
    r"^\s*(?:bài|bai|câu|cau)\s*\.?\s*\d+\s*[.:,\-–—)\s]*(?:\(\s*\d+(?:[.,]\d+)?\s*(?:đ|điểm|diem)\s*\)\s*[.:,\-–—]?\s*)?"
    r"(?:tìm\s+x|thực\s+hiện\s+phép\s+tính|tính|rút\s+gọn|giải\s+(?:phương\s+trình|bất\s+phương\s+trình|toán|hệ)|chứng\s+minh|cho\s+(?:biểu\s+thức|hình|tam\s+giác))[^=<>]{0,36}:?\s*$",
    flags=re.IGNORECASE,
)
_WORK_SIGNAL_RE = re.compile(
    r"[=<>|]|\\(?:frac|sqrt|Rightarrow|Leftrightarrow|neq|le|ge|times|cdot)|\b(?:ta\s+có|vì|nên|suy\s+ra|vậy|xét|đặt|gọi|thay|đkxđ|đáp\s+số)\b",
    flags=re.IGNORECASE,
)


def _extract_parent_num(qid: str) -> int | None:
    m = _PARENT_NUM_RE.match((qid or "").strip())
    return int(m.group(1)) if m else None


def _is_continuation_qid(raw_qid: str, canon_id: str) -> bool:
    raw_up = (raw_qid or "").strip().upper()
    return (not raw_up) or (raw_up in _CONT_QID_TOKENS) or (canon_id == "Câu chưa đánh số")


def _is_title_only_stub(q: ExtractedQuestion) -> bool:
    """Phát hiện phần tử câu 'ảo' chỉ chứa dòng tiêu đề/điểm số (vd `Bài 3`, `Câu 3 (2đ):`) không có lời giải."""
    active = [l for l in (q.lines or []) if not l.is_strikethrough and l.line_type != LineType.SCRATCH]
    if not active:
        return True
    if len(active) > 2:
        return False
    for ln in active:
        txt = re.sub(r"\s+", " ", (ln.raw_text or ln.latex or "").strip())
        if not txt:
            continue
        if _WORK_SIGNAL_RE.search(txt):
            return False
        if _PURE_HEADING_LINE_RE.match(txt):
            continue
        if ln.line_type == LineType.TEXT and len(txt) <= 52 and _DIRECTIVE_HEADING_RE.match(txt):
            continue
        return False
    return True


def merge_multipage_questions(
    per_page_results: list[tuple[int, str, list[ExtractedQuestion]]] | list[list[ExtractedQuestion]],
) -> list[ExtractedQuestion]:
    """
    Ghép kết quả OCR từng trang theo đúng thứ tự trang `[1..N]`:
    - `__CONT__` / `Câu chưa đánh số` trên trang `k > 1` -> nối vào câu cuối cùng của trang `k - 1`.
    - Chữ cái ý con đơn lẻ `^[a-f]$` (vd `a)`, `b)`, `c)`) trên MỌI trang (kể cả Trang 1 sau `Bài 2`) -> nâng thành `Câu <last_parent_num><letter>`.
    - Các mảnh cùng mã câu (vd `Câu 2` ở trang 1 và trang 2) -> nối dòng theo thứ tự trang (KHÔNG ghi đè).
    - Lọc bỏ phần tử tiêu đề rỗng ảo (`Bài 3` chỉ có tiêu đề không có lời giải) SAU KHI ghép xong mọi trang
      (để `__CONT__` vẫn nối được vào `Câu 3`, còn `a)`/`b)` nâng thành `Câu 3a`/`Câu 3b` và bỏ `Câu 3` rỗng).
    - Không bao giờ ghi đè hay làm rơi câu khi mã chung chung (`Q1` / `Câu chưa đánh số`) bị trùng giữa các câu khác nhau.
    """
    from backend.app.services.folder_reassembler import normalize_question_id

    normalized_pages: list[tuple[int, str, list[ExtractedQuestion]]] = []
    for idx, entry in enumerate(per_page_results, start=1):
        if isinstance(entry, tuple) and len(entry) == 3:
            p_no, src_file, qs = entry
            normalized_pages.append((int(p_no), str(src_file or f"p{int(p_no):02d}.jpg"), list(qs or [])))
        else:
            normalized_pages.append((idx, f"p{idx:02d}.jpg", list(entry or [])))
    normalized_pages.sort(key=lambda item: item[0])

    merged: list[ExtractedQuestion] = []
    by_id: dict[str, ExtractedQuestion] = {}
    q_origin_page: dict[str, int] = {}
    last_question: ExtractedQuestion | None = None
    last_parent_num: int | None = None

    # Metadata trang 1
    p1_name = ""
    p1_class = ""
    p1_brand = ""
    p1_hw = ""
    p1_grade = ""
    p1_orient = 0

    def _append_lines_to(target: ExtractedQuestion, src_q: ExtractedQuestion, page_no: int, src_file: str) -> None:
        if src_file and src_file not in target.source_files:
            target.source_files.append(src_file)
        for sf in src_q.source_files or []:
            if sf and sf not in target.source_files:
                target.source_files.append(sf)
        if src_q.question_text and src_q.question_text not in (target.question_text or ""):
            target.question_text = (
                f"{target.question_text} | {src_q.question_text}".strip(" |")
                if target.question_text
                else src_q.question_text
            )
        for w in src_q.ocr_warnings or []:
            if w and w not in target.ocr_warnings:
                target.ocr_warnings.append(w)
        for ln in src_q.lines:
            target.lines.append(
                ln.model_copy(
                    update={
                        "page_no": page_no,
                        "source_file": ln.source_file or src_file,
                    }
                )
            )

    def _next_unique_qid(base_num: int | None, page_no: int) -> str:
        n_cand = (base_num + 1) if base_num is not None else (len(merged) + 1)
        while f"Câu {n_cand}" in by_id:
            n_cand += 1
        return f"Câu {n_cand}"

    for page_no, src_file, page_qs in normalized_pages:
        for q in page_qs:
            if page_no == 1:
                if not p1_name and not is_blank_or_default_student_name(q.student_name_detected):
                    p1_name = q.student_name_detected.strip()
                if not p1_class and q.student_class_detected.strip():
                    p1_class = q.student_class_detected.strip()
                if not p1_brand and q.paper_brand_detected.strip():
                    p1_brand = q.paper_brand_detected.strip()
                if not p1_hw and q.handwriting_style.strip():
                    p1_hw = q.handwriting_style.strip()
                if not p1_grade and q.grade_level.strip():
                    p1_grade = q.grade_level.strip()
                if not p1_orient and q.orientation_deg in (90, 180, 270):
                    p1_orient = q.orientation_deg

            raw_qid = (q.question_id or "").strip()
            _, norm_canon = normalize_question_id(raw_qid)

            # 1. Nối tiếp không tiêu đề (`__CONT__` / `Câu chưa đánh số`) ở trang k > 1
            if page_no > 1 and _is_continuation_qid(raw_qid, norm_canon) and last_question is not None:
                _append_lines_to(last_question, q, page_no, src_file)
                continue

            # 2. Ý con chữ cái đơn lẻ (`a)`, `b)`, `c)`) -> nâng thành `Câu <last_parent_num><letter>` (kể cả Trang 1!)
            m_bare = _BARE_SUBLETTER_RE.fullmatch(raw_qid)
            if m_bare and last_parent_num is not None:
                target_qid = f"Câu {last_parent_num}{m_bare.group(1).lower()}"
            else:
                target_qid = norm_canon if norm_canon != "Câu chưa đánh số" else (raw_qid or "Câu chưa đánh số")

            # 3. Tránh ghi đè/rơi câu khi mã chung chung (`Q1` hoặc `Câu chưa đánh số`) bị lặp sai
            is_generic_q1 = raw_qid.upper() in ("Q1", "QUESTION 1", "QUESTION1")
            is_generic_unnumbered = _is_continuation_qid(raw_qid, norm_canon)

            if target_qid in by_id:
                existing = by_id[target_qid]
                same_page_collision = q_origin_page.get(target_qid) == page_no
                if (is_generic_q1 or is_generic_unnumbered) and (
                    same_page_collision or (last_question is not None and last_question.question_id != target_qid)
                ):
                    target_qid = _next_unique_qid(last_parent_num, page_no)
                else:
                    _append_lines_to(existing, q, page_no, src_file)
                    last_question = existing
                    p_num = _extract_parent_num(target_qid)
                    if p_num is not None:
                        last_parent_num = p_num
                    continue

            new_lines: list[ExtractedLine] = []
            for ln in q.lines:
                new_lines.append(
                    ln.model_copy(
                        update={
                            "page_no": page_no,
                            "source_file": ln.source_file or src_file,
                        }
                    )
                )
            src_list = list(q.source_files or [])
            if src_file and src_file not in src_list:
                src_list.append(src_file)

            new_q = ExtractedQuestion(
                question_id=target_qid,
                question_text=q.question_text,
                grade_level=q.grade_level or p1_grade,
                student_name_detected=q.student_name_detected if not is_blank_or_default_student_name(q.student_name_detected) else "",
                student_class_detected=q.student_class_detected,
                paper_brand_detected=q.paper_brand_detected,
                handwriting_style=q.handwriting_style,
                orientation_deg=q.orientation_deg,
                source_files=src_list,
                confidence=q.confidence,
                overall_confidence=q.overall_confidence,
                has_unclear=q.has_unclear,
                syntax_valid=q.syntax_valid,
                ocr_warnings=list(q.ocr_warnings or []),
                lines=new_lines,
            )
            merged.append(new_q)
            by_id[target_qid] = new_q
            q_origin_page[target_qid] = page_no
            last_question = new_q
            p_num = _extract_parent_num(target_qid)
            if p_num is not None:
                last_parent_num = p_num

    # Lọc bỏ các phần tử tiêu đề rỗng ảo (`Bài 3`, `Câu 3 (2đ):`) SAU KHI ghép xong mọi trang
    # Bảo vệ: không bao giờ xóa hết nếu toàn bộ bài chỉ có duy nhất 1 khối rỗng (giấy trắng).
    non_stubs = [q for q in merged if not _is_title_only_stub(q)]
    if non_stubs:
        merged = non_stubs

    # Chuẩn hóa lại số dòng & truyền metadata Trang 1 lên câu đầu tiên còn sống
    for q in merged:
        reindexed: list[ExtractedLine] = []
        for idx, ln in enumerate(q.lines):
            reindexed.append(ln.model_copy(update={"line_index": idx, "line_no": idx + 1}))
        q.lines = reindexed
        active = [l for l in reindexed if not l.is_strikethrough] or reindexed
        if active:
            mean_c = round(sum(l.confidence for l in active) / len(active), 2)
            q.confidence = mean_c
            q.overall_confidence = mean_c
            q.has_unclear = any(l.unclear and not l.is_strikethrough for l in reindexed)

    if merged:
        if p1_name and is_blank_or_default_student_name(merged[0].student_name_detected):
            merged[0].student_name_detected = p1_name
        if p1_class and not merged[0].student_class_detected:
            merged[0].student_class_detected = p1_class
        if p1_brand and not merged[0].paper_brand_detected:
            merged[0].paper_brand_detected = p1_brand
        if p1_hw and not merged[0].handwriting_style:
            merged[0].handwriting_style = p1_hw
        if p1_orient and not merged[0].orientation_deg:
            merged[0].orientation_deg = p1_orient

    return merged


def _resize_for_vision_api(image_bytes: bytes, max_side: int = 1800) -> bytes:
    """Tối ưu dung lượng ảnh trước khi gửi Vision API nhưng vẫn giữ nét chữ viết tay sắc."""
    try:
        pil_img = Image.open(io.BytesIO(image_bytes))
        if max(pil_img.size) > max_side:
            pil_img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            pil_img.convert("RGB").save(buf, format="JPEG", quality=90)
            return buf.getvalue()
    except Exception:
        pass
    return image_bytes


class VisionOcrAgent:
    """Agent 1: Nhận diện toàn trang chữ viết tay & công thức Toán học (hỗ trợ 1 hoặc nhiều trang)."""

    def __init__(self, api_key: str | None = None) -> None:
        self.api_key = api_key or settings.GEMINI_API_KEY
        self.openai_api_key = settings.OPENAI_API_KEY
        self.openai_base_url: str = ""
        self.openai_extra_headers: dict[str, str] = {}
        self.active_provider_name: str = ""
        self.active_account_id: str = ""
        self.gemini_oauth_credentials: dict | None = None
        self.model_name = settings.DEFAULT_VISION_MODEL
        self.openai_model = settings.DEFAULT_OPENAI_MODEL
        self.last_usage: dict = {
            "provider": "mock",
            "model": "mock",
            "input_tokens": 0,
            "output_tokens": 0,
            "thinking_tokens": 0,
            "total_tokens": 0,
        }

    def _resolve_runtime(self) -> dict:
        """Lấy cấu hình provider theo đúng ưu tiên: AIRequestContext (per-request) > cấu hình global."""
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
                "vision_model": cfg.vision_model or self.model_name,
                "openai_model": cfg.vision_model or self.openai_model,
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
            "vision_model": self.model_name,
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

    def _record_usage(self, usage: dict, rt: dict, usage_sink: dict | None = None) -> None:
        if usage_sink is not None:
            usage_sink.update(usage)
        ctx = get_ai_request_context()
        if ctx is not None:
            ctx.record_ocr_usage(usage)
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

    def _openai_chat_json(
        self,
        client,
        messages: list[dict],
        max_tokens: int | None = None,
        model_override: str = "",
    ):
        kwargs: dict = {
            "model": model_override or self.openai_model,
            "messages": messages,
            "response_format": {"type": "json_object"},
            "temperature": 0.0,
        }
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        try:
            return client.chat.completions.create(**kwargs)
        except Exception as exc:
            err_s = str(exc).lower()
            if "response_format" in err_s or "400" in err_s or "json_object" in err_s:
                kwargs.pop("response_format", None)
                return client.chat.completions.create(**kwargs)
            raise

    @staticmethod
    def _build_page_instruction(page_no: int, total_pages: int) -> str:
        layout_rule = (
            "Nếu trang chia 2 cột song song (vd `a)` cột trái / `b)` cột phải hoặc `TH1` / `TH2`), "
            "đọc HẾT cột trái từ trên xuống dưới trước rồi mới đọc HẾT cột phải, KHÔNG trộn ngang hai cột; "
            "luôn tách rõ các ý con (`Câu 2a`, `Câu 2b`) kể cả khi `Bài 2` nằm trên cả 2 cột. "
            "Chép ĐÚNG ký hiệu học sinh viết (`:` vs `·`/`×`, `+` vs `-`, `|...|`), CẤM tự giải/bịa bước; "
            "gắn `is_strikethrough=true` cho dòng gạch xóa hoặc hình/lời giải ghi `\"Bỏ\"`."
        )
        if total_pages <= 1:
            return (
                "Đây là trang bài làm viết tay của học sinh (Trang 1/1). "
                "Hãy quét kỹ 25% đầu trang & góc trên để đọc `student_name_detected` và `student_class_detected` "
                "(BỎ QUA mực đỏ giáo viên). "
                f"{layout_rule} Trả về JSON."
            )
        if page_no == 1:
            return (
                f"Đây là TRANG {page_no}/{total_pages} của bài làm học sinh. "
                "Quét thật kỹ 25% đầu trang & các góc trên để điền `student_name_detected` và `student_class_detected` "
                "(bỏ qua mực đỏ giáo viên). Đặt `page_no = 1` cho mọi dòng. "
                f"{layout_rule} Không bỏ sót câu nào, trả về JSON."
            )
        return (
            f"Đây là TRANG {page_no}/{total_pages} của cùng bài làm học sinh. "
            f"Đặt `page_no = {page_no}` cho mọi dòng. "
            "QUY TẮC NỐI TRANG BẮT BUỘC: "
            "(1) CẤM tự bịa nhãn giả `Q1` hoặc `Câu 1` cho đoạn mở đầu trang này nếu không có tiêu đề câu trên giấy — "
            "nếu phần đầu trang là tiếp nối câu từ trang trước, BẮT BUỘC dùng `\"question_id\": \"__CONT__\"`. "
            "(2) Nếu ý con chỉ ghi chữ cái đơn lẻ `a)`, `b)`, `c)`, `d)` mà không lặp số câu cha, giữ nguyên chữ cái đơn (`\"a\"`, `\"b\"`, `\"c\"`...) làm `question_id`. "
            f"(3) Bỏ qua mực đỏ giáo viên. {layout_rule} Trả về JSON."
        )

    def extract_latex(
        self,
        image_bytes: bytes,
        applied_transforms: list[str] | None = None,
        scenario: str = "default",
    ) -> list[ExtractedQuestion]:
        """Trích xuất toàn bộ bài làm từ 1 ảnh."""
        return self.extract_latex_multipage([image_bytes], applied_transforms=applied_transforms, scenario=scenario)

    def extract_latex_with_usage(
        self,
        image_bytes: bytes,
        applied_transforms: list[str] | None = None,
        scenario: str = "default",
        page_no: int = 1,
        total_pages: int = 1,
    ) -> tuple[list[ExtractedQuestion], dict]:
        """Phiên bản thread-safe trả về đồng thời (questions, usage_dict) cho xử lý song song."""
        rt = self._resolve_runtime()
        provider = self._active_provider()
        usage_out: dict = {
            "provider": provider,
            "model": "mock",
            "input_tokens": 0,
            "output_tokens": 0,
            "thinking_tokens": 0,
            "total_tokens": 0,
        }
        if provider == "openai":
            qs = self._call_openai_vision_with_retry(
                [image_bytes],
                usage_sink=usage_out,
                page_no=page_no,
                total_pages=total_pages,
            )
            return qs, usage_out
        if provider == "gemini":
            qs = self._call_gemini_vision_with_retry(
                [image_bytes],
                usage_sink=usage_out,
                page_no=page_no,
                total_pages=total_pages,
            )
            return qs, usage_out
        qs = self._mock_extraction(scenario=scenario)
        self._record_usage(usage_out, rt, None)
        return qs, usage_out

    def extract_student_name_from_header(
        self,
        raw_page1_bytes: bytes,
        ocr_orientation_deg: int = 0,
    ) -> tuple[str, str, dict]:
        """
        Tầng 3: Cắt 28% đầu trang từ ảnh gốc trước-warp (đã xoay đúng hướng) và gọi Vision siêu nhẹ
        (`max_output_tokens=256`, `thinking_budget=0`) chỉ để đọc Họ tên + Lớp học sinh.
        """
        rt = self._resolve_runtime()
        provider = self._active_provider()
        usage_out: dict = {
            "provider": provider,
            "model": "mock",
            "input_tokens": 0,
            "output_tokens": 0,
            "thinking_tokens": 0,
            "total_tokens": 0,
        }
        if provider == "mock" or not raw_page1_bytes:
            return "", "", usage_out

        try:
            header_crop = prepare_oriented_header_crop_bytes(raw_page1_bytes, ocr_orientation_deg=ocr_orientation_deg)
        except Exception:
            header_crop = _resize_for_vision_api(raw_page1_bytes, max_side=1200)

        prompt = (
            "Ảnh này là 28% phần ĐẦU TRANG của bài kiểm tra học sinh Việt Nam. "
            "Hãy đọc CHÍNH XÁC Họ và tên học sinh và Lớp (nếu có) ở vùng tiêu đề/góc trên trái/phải. "
            "TUYỆT ĐỐI BỎ QUA mực đỏ, điểm số, lời phê và chữ ký của giáo viên. "
            "Nếu thực sự không có tên học sinh trên ảnh, trả về chuỗi rỗng \"\".\n"
            'CHỈ trả về JSON hợp lệ: {"student_name_detected": "", "student_class_detected": ""}'
        )

        raw_text = ""
        try:
            if provider == "gemini":
                from google.genai import types
                from backend.app.services.provider_auth import build_gemini_client

                client = build_gemini_client(
                    api_key=rt["api_key"],
                    oauth_credentials=rt["oauth_credentials"],
                    account_id=rt["account_id"],
                    timeout_ms=65_000,
                )
                l3_candidates: list[str] = []
                for m in (
                    rt["vision_model"] or self.model_name,
                    "gemini-3-flash-preview",
                    "gemini-2.5-flash",
                    "gemini-3.1-flash-lite",
                    "gemini-3.1-flash-lite-preview",
                    "gemini-flash-lite-latest",
                ):
                    if m and m not in l3_candidates:
                        l3_candidates.append(m)

                for model_id in l3_candidates:
                    cfg_kwargs: dict = {
                        "response_mime_type": "application/json",
                        "temperature": 0.0,
                        "max_output_tokens": 256,
                    }
                    try:
                        cfg_kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=0)
                    except Exception:
                        pass
                    try:
                        try:
                            resp = client.models.generate_content(
                                model=model_id,
                                contents=[prompt, types.Part.from_bytes(data=header_crop, mime_type="image/jpeg")],
                                config=types.GenerateContentConfig(**cfg_kwargs),
                            )
                        except Exception as tc_err:
                            if any(k in str(tc_err).lower() for k in ("thinking", "invalid_argument", "400")) and "thinking_config" in cfg_kwargs:
                                cfg_kwargs.pop("thinking_config", None)
                                resp = client.models.generate_content(
                                    model=model_id,
                                    contents=[prompt, types.Part.from_bytes(data=header_crop, mime_type="image/jpeg")],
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
                            u = {
                                "provider": "gemini",
                                "model": model_id,
                                "input_tokens": in_t,
                                "output_tokens": out_t,
                                "thinking_tokens": th_t,
                                "total_tokens": tot_t,
                            }
                            usage_out.update(u)
                            self._record_usage(u, rt)
                        raw_text = resp.text or ""
                        if raw_text:
                            break
                    except Exception as l3_err:
                        err_s = _redact_secret(str(l3_err), rt.get("secret", ""))
                        if any(code in err_s for code in ("401", "403", "API_KEY_INVALID", "PERMISSION_DENIED")):
                            raise
                        continue
            elif provider == "openai":
                from backend.app.services.provider_auth import build_openai_client

                client = build_openai_client(
                    api_key=rt["openai_api_key"],
                    base_url=rt["openai_base_url"],
                    extra_headers=rt["openai_extra_headers"],
                    timeout=25.0,
                )
                b64 = base64.b64encode(header_crop).decode("utf-8")
                resp = self._openai_chat_json(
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
                    max_tokens=256,
                    model_override=rt["openai_model"],
                )
                u_meta = getattr(resp, "usage", None)
                if u_meta:
                    in_t = int(getattr(u_meta, "prompt_tokens", 0) or 0)
                    out_t = int(getattr(u_meta, "completion_tokens", 0) or 0)
                    u = {
                        "provider": rt["provider_name"] or "openai",
                        "model": rt["openai_model"],
                        "input_tokens": in_t,
                        "output_tokens": out_t,
                        "thinking_tokens": 0,
                        "total_tokens": in_t + out_t,
                    }
                    usage_out.update(u)
                    self._record_usage(u, rt)
                raw_text = resp.choices[0].message.content or ""
        except Exception as exc:
            print(f"[Agent 1 L3 Header Name Warning] {_redact_secret(str(exc), rt.get('secret', ''))}")
            return "", "", usage_out

        if not raw_text:
            return "", "", usage_out
        try:
            cleaned = raw_text.strip()
            if cleaned.startswith("```"):
                cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
                cleaned = re.sub(r"\s*```$", "", cleaned).strip()
            parsed = _safe_json_loads(cleaned)
            if not isinstance(parsed, dict):
                cand = _extract_balanced_json(cleaned)
                parsed = _safe_json_loads(cand) if cand else {}
            if not isinstance(parsed, dict):
                return "", "", usage_out
            cand_name = _clean_candidate_student_name(str(parsed.get("student_name_detected") or ""))
            cand_class = str(parsed.get("student_class_detected") or "").strip()[:24]
            return cand_name, cand_class, usage_out
        except Exception:
            return "", "", usage_out

    def reread_question_from_image(
        self,
        image_bytes: bytes,
        question_id: str,
        expected_prompt: str = "",
        previous_lines: list[str] | None = None,
        suspected_issue: str = "",
    ) -> tuple[ExtractedQuestion | None, dict]:
        """
        2-Pass Targeted OCR Verification (v0.4.0):
        Soi lại thật kỹ ảnh gốc độ phân giải cao cho RIÊNG 1 câu bị nghi lỗi/điểm thấp
        để phát hiện các lỗi OCR vi mô (sót `= 1`, nhầm `2 . 250.000` thành `2.250.000`, dấu âm `-`, số mũ).
        CẤM tự bịa cho đúng nếu học sinh thực sự viết sai!
        """
        rt = self._resolve_runtime()
        provider = self._active_provider()
        usage_out: dict = {
            "provider": provider,
            "model": "mock",
            "input_tokens": 0,
            "output_tokens": 0,
            "thinking_tokens": 0,
            "total_tokens": 0,
        }
        if provider == "mock":
            return None, usage_out

        prev_block = "\n".join(f"  - {ln}" for ln in (previous_lines or [])) or "  (Chưa có)"
        prompt = f"""Bạn đang thực hiện KIỂM TRA LẠI ẢNH GỐC (2-PASS FORENSIC OCR) cho RIÊNG câu `{question_id}`.
- Đề bài chuẩn (nếu có): {expected_prompt or '(Không cung cấp)'}
- Bản OCR lần 1 đọc được:
{prev_block}
- Nghi vấn cần soi lại thật kỹ trên ảnh gốc: {suspected_issue or 'Kiểm tra lại từng dấu phép tính và số liệu.'}

QUY TẮC SỐNG CÒN:
1. Chỉ trích xuất RIÊNG bài làm của câu `{question_id}` trên ảnh này.
2. Soi cực kỹ: dấu bằng cuối dòng (vd `= 1`, `= 0`), dấu chấm nhân (vd `2 . 250.000` tức `2 \\times 250000` khác với `2.250.000`), dấu âm `-`, phân số, số mũ, dấu ngoặc.
3. TUYỆT ĐỐI TRUNG THỰC: Chỉ sửa lại nếu ảnh gốc THỰC SỰ viết khác bản OCR lần 1. Nếu học sinh thực sự viết sai trên giấy, PHẢI giữ nguyên đúng cái sai của học sinh!
4. Bỏ qua các dấu tích/số điểm màu ĐỎ của giáo viên.
5. Trong JSON, mọi dấu `\\` của LaTeX PHẢI viết thành `\\\\`.

TRẢ VỀ JSON OBJECT HỢP LỆ:
{{
  "questions": [
    {{
      "question_id": "{question_id}",
      "question_text": "{expected_prompt}",
      "lines": [
        {{"line_no": 1, "raw_text": "...", "latex": "...", "line_type": "equation", "confidence": 0.96, "is_strikethrough": false, "unclear": false}}
      ]
    }}
  ]
}}
"""
        hi_res = _resize_for_vision_api(image_bytes, max_side=2400)
        try:
            if provider == "gemini":
                from google.genai import types
                from backend.app.services.provider_auth import build_gemini_client

                client = build_gemini_client(
                    api_key=rt["api_key"],
                    oauth_credentials=rt["oauth_credentials"],
                    account_id=rt["account_id"],
                    timeout_ms=65_000,
                )
                candidates = []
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

                raw_text = ""
                for model_id in candidates:
                    try:
                        cfg_kwargs: dict = {
                            "response_mime_type": "application/json",
                            "temperature": 0.0,
                            "max_output_tokens": 4096,
                        }
                        try:
                            cfg_kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=0)
                        except Exception:
                            pass
                        try:
                            resp = client.models.generate_content(
                                model=model_id,
                                contents=[prompt, types.Part.from_bytes(data=hi_res, mime_type="image/jpeg")],
                                config=types.GenerateContentConfig(**cfg_kwargs),
                            )
                        except Exception as tc_err:
                            if any(k in str(tc_err).lower() for k in ("thinking", "invalid_argument", "400")) and "thinking_config" in cfg_kwargs:
                                cfg_kwargs.pop("thinking_config", None)
                                resp = client.models.generate_content(
                                    model=model_id,
                                    contents=[prompt, types.Part.from_bytes(data=hi_res, mime_type="image/jpeg")],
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
                            usage_out.update(
                                {
                                    "provider": "gemini",
                                    "model": model_id,
                                    "input_tokens": in_t,
                                    "output_tokens": out_t,
                                    "thinking_tokens": th_t,
                                    "total_tokens": tot_t,
                                }
                            )
                            self._record_usage(usage_out, rt)
                        raw_text = resp.text or ""
                        break
                    except Exception as exc:
                        err_s = _redact_secret(str(exc), rt.get("secret", ""))
                        if any(code in err_s for code in ("401", "403", "API_KEY_INVALID", "PERMISSION_DENIED")):
                            raise GeminiAPIError(
                                f"Gemini API Key không hợp lệ khi soi lại {question_id}: {err_s}",
                                error_code="E008",
                            )
                        continue
                if not raw_text:
                    return None, usage_out
                parsed = parse_and_validate_ocr_json(raw_text)
                return (parsed[0] if parsed else None), usage_out

            if provider == "openai":
                from backend.app.services.provider_auth import build_openai_client

                client = build_openai_client(
                    api_key=rt["openai_api_key"],
                    base_url=rt["openai_base_url"],
                    extra_headers=rt["openai_extra_headers"],
                    timeout=45.0,
                )
                b64 = base64.b64encode(hi_res).decode("utf-8")
                resp = self._openai_chat_json(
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
                    max_tokens=4096,
                    model_override=rt["openai_model"],
                )
                u = getattr(resp, "usage", None)
                if u:
                    in_t = int(getattr(u, "prompt_tokens", 0) or 0)
                    out_t = int(getattr(u, "completion_tokens", 0) or 0)
                    usage_out.update(
                        {
                            "provider": rt["provider_name"] or "openai",
                            "model": rt["openai_model"],
                            "input_tokens": in_t,
                            "output_tokens": out_t,
                            "thinking_tokens": 0,
                            "total_tokens": in_t + out_t,
                        }
                    )
                    self._record_usage(usage_out, rt)
                parsed = parse_and_validate_ocr_json(resp.choices[0].message.content or "")
                return (parsed[0] if parsed else None), usage_out
        except GeminiAPIError:
            raise
        except Exception as exc:
            print(f"[Agent 1 2-Pass Warning] Không thể soi lại {question_id}: {_redact_secret(str(exc), rt.get('secret', ''))}")
        return None, usage_out

    def extract_latex_multipage(
        self,
        pages_bytes: list[bytes],
        applied_transforms: list[str] | None = None,
        scenario: str = "default",
        page_filenames: list[str] | None = None,
        progress_callback: Callable[[int, int], None] | None = None,
    ) -> list[ExtractedQuestion]:
        """
        Trích xuất trọn vẹn chữ viết tay từ 1 hoặc nhiều trang ảnh bài làm của cùng 1 học sinh:
        - Trang đơn: gọi trực tiếp 1 lượt Vision OCR.
        - Đa trang (>= 2 trang) ở chế độ Live: OCR SONG SONG TỪNG TRANG (`max_workers=min(3, N)`, giãn nhịp 0.4s,
          sao chép `contextvars.copy_context()` cho mỗi worker) rồi ghép theo thứ tự trang bằng `merge_multipage_questions`.
        - Nếu ở chế độ offline/mock (chưa cài API Key): trả về dữ liệu mock để test.
        - Nếu ĐÃ cài Live API Key mà API lỗi: NÉM OCRApiError tường minh (CẤM âm thầm trả bài mẫu giả!).
        """
        rt = self._resolve_runtime()
        provider = self._active_provider()
        zero_usage = {
            "provider": provider,
            "model": "mock",
            "input_tokens": 0,
            "output_tokens": 0,
            "thinking_tokens": 0,
            "total_tokens": 0,
        }
        if not rt.get("is_user_override"):
            self.last_usage = dict(zero_usage)

        def _notify_progress(done_pages: int, tot_pages: int) -> None:
            if progress_callback is not None:
                try:
                    progress_callback(done_pages, tot_pages)
                except Exception:
                    pass

        total_pages = len(pages_bytes)
        if provider == "mock":
            qs_mock = self._mock_extraction(scenario=scenario)
            _notify_progress(max(1, total_pages), max(1, total_pages))
            return qs_mock

        names = [
            (page_filenames[i] if page_filenames and i < len(page_filenames) else f"p{i + 1:02d}.jpg")
            for i in range(total_pages)
        ]

        if total_pages == 1:
            if provider == "openai":
                qs = self._call_openai_vision_with_retry(pages_bytes, page_no=1, total_pages=1)
            else:
                qs = self._call_gemini_vision_with_retry(pages_bytes, page_no=1, total_pages=1)
            src_name = names[0]
            for q in qs:
                if src_name and src_name not in q.source_files:
                    q.source_files.append(src_name)
                for ln in q.lines:
                    ln.page_no = 1
                    if not ln.source_file:
                        ln.source_file = src_name
            _notify_progress(1, 1)
            return merge_multipage_questions([(1, src_name, qs)]) if len(qs) > 1 else qs

        # Đa trang song song từng trang với contextvars isolation!
        max_workers = min(3, total_pages)

        def _ocr_single_page(p_no: int, p_bytes: bytes, src_file: str) -> tuple[int, str, list[ExtractedQuestion], dict]:
            if p_no > 1:
                time.sleep(0.4 * ((p_no - 1) % max_workers))
            page_usage: dict = {
                "provider": provider,
                "model": "mock",
                "input_tokens": 0,
                "output_tokens": 0,
                "thinking_tokens": 0,
                "total_tokens": 0,
            }
            if provider == "openai":
                qs_p = self._call_openai_vision_with_retry(
                    [p_bytes],
                    usage_sink=page_usage,
                    page_no=p_no,
                    total_pages=total_pages,
                )
            else:
                qs_p = self._call_gemini_vision_with_retry(
                    [p_bytes],
                    usage_sink=page_usage,
                    page_no=p_no,
                    total_pages=total_pages,
                )
            for q in qs_p:
                if src_file and src_file not in q.source_files:
                    q.source_files.append(src_file)
                for ln in q.lines:
                    ln.page_no = p_no
                    ln.source_file = src_file
            return p_no, src_file, qs_p, page_usage

        page_outputs: list[tuple[int, str, list[ExtractedQuestion], dict]] = []
        completed_count = 0
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            future_map = {}
            for p_idx, (p_bytes, src_file) in enumerate(zip(pages_bytes, names), start=1):
                worker_ctx = contextvars.copy_context()
                fut = pool.submit(worker_ctx.run, _ocr_single_page, p_idx, p_bytes, src_file)
                future_map[fut] = p_idx
            for fut in as_completed(future_map):
                page_outputs.append(fut.result())
                completed_count += 1
                _notify_progress(completed_count, total_pages)

        page_outputs.sort(key=lambda item: item[0])
        if not rt.get("is_user_override"):
            agg_in = sum(int(item[3].get("input_tokens", 0) or 0) for item in page_outputs)
            agg_out = sum(int(item[3].get("output_tokens", 0) or 0) for item in page_outputs)
            agg_th = sum(int(item[3].get("thinking_tokens", 0) or 0) for item in page_outputs)
            agg_tot = sum(int(item[3].get("total_tokens", 0) or 0) for item in page_outputs)
            mod = next((str(item[3].get("model", "")) for item in page_outputs if item[3].get("model") not in ("", "mock")), "mock")
            prov = next((str(item[3].get("provider", "")) for item in page_outputs if item[3].get("provider") not in ("", "mock")), provider)
            self.last_usage = {
                "provider": prov,
                "model": mod,
                "input_tokens": agg_in,
                "output_tokens": agg_out,
                "thinking_tokens": agg_th,
                "total_tokens": agg_tot,
            }

        per_page_for_merge = [(p_no, src_file, qs_p) for p_no, src_file, qs_p, _ in page_outputs]
        return merge_multipage_questions(per_page_for_merge)

    def _call_openai_vision_with_retry(
        self,
        pages_bytes: list[bytes],
        max_retries: int = 3,
        usage_sink: dict | None = None,
        page_no: int = 1,
        total_pages: int = 1,
    ) -> list[ExtractedQuestion]:
        """Gọi OpenAI / OpenAI-compatible Vision API cho 1 hoặc nhiều trang kèm exponential backoff."""
        from backend.app.services.provider_auth import build_openai_client

        rt = self._resolve_runtime()
        client = build_openai_client(
            api_key=rt["openai_api_key"],
            base_url=rt["openai_base_url"],
            extra_headers=rt["openai_extra_headers"],
            timeout=45.0,
        )
        user_content: list[dict] = [
            {
                "type": "text",
                "text": self._build_page_instruction(page_no, max(total_pages, len(pages_bytes))),
            }
        ]
        for page_bytes in pages_bytes:
            opt_bytes = _resize_for_vision_api(page_bytes)
            b64_img = base64.b64encode(opt_bytes).decode("utf-8")
            user_content.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/jpeg;base64,{b64_img}", "detail": "high"},
                }
            )

        delay = 1.0
        last_exc: Exception | None = None
        for attempt in range(1, max_retries + 1):
            try:
                resp = self._openai_chat_json(
                    client,
                    messages=[
                        {"role": "system", "content": FULL_PAGE_HANDWRITING_OCR_PROMPT},
                        {"role": "user", "content": user_content},
                    ],
                    max_tokens=8192,
                    model_override=rt["openai_model"],
                )
                choice0 = resp.choices[0]
                raw_content = choice0.message.content or ""
                finish_reason = str(getattr(choice0, "finish_reason", "") or "").lower()
                is_truncated = finish_reason in ("length", "max_tokens")
                usage = getattr(resp, "usage", None)
                if usage:
                    in_t = int(getattr(usage, "prompt_tokens", 0) or 0)
                    out_t = int(getattr(usage, "completion_tokens", 0) or 0)
                    tot_t = int(getattr(usage, "total_tokens", in_t + out_t) or (in_t + out_t))
                    u = {
                        "provider": rt["provider_name"] or "openai",
                        "model": rt["openai_model"],
                        "input_tokens": in_t,
                        "output_tokens": out_t,
                        "thinking_tokens": 0,
                        "total_tokens": tot_t,
                    }
                    self._record_usage(u, rt, usage_sink)
                return parse_and_validate_ocr_json(raw_content, truncated_hint=is_truncated)
            except OCRLowConfidenceError:
                raise
            except Exception as e:
                last_exc = e
                err_s = _redact_secret(str(e), rt.get("secret", ""))
                # Lỗi 400/401/402/403/404 không thể tự hết khi retry -> báo lỗi ngay
                if _is_credits_402_error(err_s) or any(
                    code in err_s for code in ("404", "400", "401", "402", "403", "NOT_FOUND", "INVALID_ARGUMENT")
                ):
                    break
                if attempt == max_retries:
                    break
                time.sleep(delay)
                delay *= 2.0

        err_msg = _redact_secret(str(last_exc or "Unknown OpenAI Vision error"), rt.get("secret", ""))
        if _is_credits_402_error(err_msg):
            raise OCRApiError(
                _format_credits_402_hint(rt["provider_name"] or "openrouter"),
                error_code="E_CREDITS_402",
            )
        err_code = "E006" if ("429" in err_msg or "rate" in err_msg.lower() or "quota" in err_msg.lower()) else "E008"
        raise OCRApiError(f"OpenAI Vision OCR thất bại sau {max_retries} lần thử: {err_msg}", error_code=err_code)

    def _call_gemini_vision_with_retry(
        self,
        pages_bytes: list[bytes],
        max_retries: int = 2,
        usage_sink: dict | None = None,
        page_no: int = 1,
        total_pages: int = 1,
    ) -> list[ExtractedQuestion]:
        """Gọi Gemini Vision API kèm fallback tự động giữa các model khi gặp 503/429/404."""
        from google.genai import types
        from backend.app.services.provider_auth import build_gemini_client

        rt = self._resolve_runtime()
        client = build_gemini_client(
            api_key=rt["api_key"],
            oauth_credentials=rt["oauth_credentials"],
            account_id=rt["account_id"],
            timeout_ms=65_000,
        )
        eff_total = max(total_pages, len(pages_bytes))
        contents: list = [self._build_page_instruction(page_no, eff_total)]
        for idx, page_bytes in enumerate(pages_bytes, start=page_no):
            opt_bytes = _resize_for_vision_api(page_bytes)
            contents.append(f"Trang {idx}/{eff_total}:")
            contents.append(types.Part.from_bytes(data=opt_bytes, mime_type="image/jpeg"))
        contents.append(FULL_PAGE_HANDWRITING_OCR_PROMPT)

        # Chuỗi fallback chỉ gồm các model có quota thật (ưu tiên chất lượng OCR chữ viết tay cao nhất)
        candidate_models: list[str] = []
        for m in (
            rt["vision_model"],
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
            delay = 1.5
            for attempt in range(1, max_retries + 1):
                try:
                    # Tắt thinking budget cho bước OCR thuần để giảm độ trễ từ ~15s xuống ~3-5s
                    cfg_kwargs: dict = {
                        "response_mime_type": "application/json",
                        "temperature": 0.0,
                        "max_output_tokens": 16384,
                    }
                    try:
                        cfg_kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=0)
                    except Exception:
                        pass

                    try:
                        response = client.models.generate_content(
                            model=model_id,
                            contents=contents,
                            config=types.GenerateContentConfig(**cfg_kwargs),
                        )
                    except Exception as tc_err:
                        if any(k in str(tc_err).lower() for k in ("thinking", "invalid_argument", "400")) and "thinking_config" in cfg_kwargs:
                            cfg_kwargs.pop("thinking_config", None)
                            response = client.models.generate_content(
                                model=model_id,
                                contents=contents,
                                config=types.GenerateContentConfig(**cfg_kwargs),
                            )
                        else:
                            raise

                    if not response.text:
                        raise GeminiAPIError("Gemini API trả về nội dung rỗng.", error_code="E008")
                    cands = getattr(response, "candidates", None) or []
                    fr_str = str(getattr(cands[0], "finish_reason", "") or "").upper() if cands else ""
                    is_truncated = "MAX_TOKENS" in fr_str or "LENGTH" in fr_str
                    um = getattr(response, "usage_metadata", None)
                    if um:
                        in_t = int(getattr(um, "prompt_token_count", 0) or 0)
                        out_t = int(getattr(um, "candidates_token_count", 0) or 0)
                        th_t = int(getattr(um, "thoughts_token_count", 0) or 0)
                        tot_t = int(getattr(um, "total_token_count", in_t + out_t + th_t) or (in_t + out_t + th_t))
                        u = {
                            "provider": "gemini",
                            "model": model_id,
                            "input_tokens": in_t,
                            "output_tokens": out_t,
                            "thinking_tokens": th_t,
                            "total_tokens": tot_t,
                        }
                        self._record_usage(u, rt, usage_sink)
                    return parse_and_validate_ocr_json(response.text, truncated_hint=is_truncated)
                except OCRLowConfidenceError:
                    raise
                except Exception as e:
                    last_exc = e
                    err_s = _redact_secret(str(e), rt.get("secret", ""))
                    # Lỗi xác thực key (401/403) -> dừng ngay
                    if any(code in err_s for code in ("401", "403", "API_KEY_INVALID", "PERMISSION_DENIED")):
                        raise GeminiAPIError(f"Gemini API Key không hợp lệ: {err_s}", error_code="E008")
                    # Model 404 hoặc 429 hết quota -> chuyển NGAY sang model dự phòng kế tiếp (không lãng phí sleep)
                    if any(code in err_s for code in ("404", "NOT_FOUND", "429", "RESOURCE_EXHAUSTED", "limit: 0")):
                        print(f"[Agent 1 Fallback] Model {model_id} hết quota/không khả dụng, chuyển ngay sang model kế tiếp...")
                        break
                    # 503 tạm thời: thử lại 1 lần sau delay ngắn, nếu vẫn lỗi thì chuyển model kế tiếp
                    if attempt < max_retries:
                        print(f"[Agent 1 Retry] Model {model_id} gặp lỗi tạm ({err_s[:80]}), thử lại sau {delay}s...")
                        time.sleep(delay)
                        delay *= 2.0
                    else:
                        print(f"[Agent 1 Fallback] Model {model_id} quá tải, chuyển model dự phòng kế tiếp...")
                        break

        err_msg = _redact_secret(str(last_exc or "Unknown Gemini Vision error"), rt.get("secret", ""))
        err_code = "E006" if ("429" in err_msg or "quota" in err_msg.lower() or "resource" in err_msg.lower()) else "E008"
        raise GeminiAPIError(f"Gemini Vision OCR thất bại trên toàn bộ các model dự phòng: {err_msg}", error_code=err_code)

    def _mock_extraction(self, scenario: str = "default") -> list[ExtractedQuestion]:
        """Mock engine dùng cho unit test & demo offline khi chưa cấu hình API key."""
        if scenario == "perfect_solution":
            return [
                ExtractedQuestion(
                    question_id="Q1",
                    confidence=0.96,
                    overall_confidence=0.96,
                    has_unclear=False,
                    syntax_valid=True,
                    lines=[
                        ExtractedLine(
                            line_index=0, line_no=1,
                            raw_text="ĐKXĐ: x \\neq 2",
                            latex="x \\neq 2", raw_latex="x \\neq 2",
                            confidence=0.97, line_type=LineType.CONDITION,
                        ),
                        ExtractedLine(
                            line_index=1, line_no=2,
                            raw_text="\\frac{x}{x-2} + 1 = \\frac{4}{x-2}",
                            latex="\\frac{x}{x-2} + 1 = \\frac{4}{x-2}",
                            raw_latex="\\frac{x}{x-2} + 1 = \\frac{4}{x-2}",
                            confidence=0.96, line_type=LineType.EQUATION,
                        ),
                        ExtractedLine(
                            line_index=2, line_no=3,
                            raw_text="\\Leftrightarrow x + (x - 2) = 4 \\Leftrightarrow 2x = 6 \\Leftrightarrow x = 3",
                            latex="x + (x - 2) = 4 \\Leftrightarrow 2x = 6 \\Leftrightarrow x = 3",
                            raw_latex="x + (x - 2) = 4 \\Leftrightarrow 2x = 6 \\Leftrightarrow x = 3",
                            confidence=0.95, line_type=LineType.EQUATION,
                        ),
                        ExtractedLine(
                            line_index=3, line_no=4,
                            raw_text="Đối chiếu ĐKXĐ: x = 3 thỏa mãn. Vậy S = \\{3\\}",
                            latex="S = \\{3\\}", raw_latex="S = \\{3\\}",
                            confidence=0.96, line_type=LineType.CONCLUSION,
                        ),
                    ],
                )
            ]

        # Default / missing_condition scenario
        return [
            ExtractedQuestion(
                question_id="Q1",
                confidence=0.94,
                overall_confidence=0.94,
                has_unclear=False,
                syntax_valid=True,
                lines=[
                    ExtractedLine(
                        line_index=0, line_no=1,
                        raw_text="\\frac{x}{x-2} + 1 = \\frac{4}{x-2}",
                        latex="\\frac{x}{x-2} + 1 = \\frac{4}{x-2}",
                        raw_latex="\\frac{x}{x-2} + 1 = \\frac{4}{x-2}",
                        confidence=0.95, line_type=LineType.EQUATION,
                    ),
                    ExtractedLine(
                        line_index=1, line_no=2,
                        raw_text="\\Leftrightarrow x + (x - 2) = 4",
                        latex="\\Leftrightarrow x + (x - 2) = 4",
                        raw_latex="\\Leftrightarrow x + (x - 2) = 4",
                        confidence=0.94, line_type=LineType.EQUATION,
                    ),
                    ExtractedLine(
                        line_index=2, line_no=3,
                        raw_text="\\Leftrightarrow 2x - 2 = 4 \\Leftrightarrow 2x = 6",
                        latex="\\Leftrightarrow 2x - 2 = 4 \\Leftrightarrow 2x = 6",
                        raw_latex="\\Leftrightarrow 2x - 2 = 4 \\Leftrightarrow 2x = 6",
                        confidence=0.92, line_type=LineType.EQUATION,
                    ),
                    ExtractedLine(
                        line_index=3, line_no=4,
                        raw_text="\\Leftrightarrow x = 3",
                        latex="\\Leftrightarrow x = 3",
                        raw_latex="\\Leftrightarrow x = 3",
                        confidence=0.95, line_type=LineType.EQUATION,
                    ),
                    ExtractedLine(
                        line_index=4, line_no=5,
                        raw_text="\\text{Vậy tập nghiệm } S = \\{3\\}",
                        latex="\\text{Vậy tập nghiệm } S = \\{3\\}",
                        raw_latex="\\text{Vậy tập nghiệm } S = \\{3\\}",
                        confidence=0.93, line_type=LineType.CONCLUSION,
                    ),
                ],
            )
        ]


vision_agent = VisionOcrAgent()
