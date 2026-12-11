from pathlib import Path

import openpyxl
from pypdf import PdfReader
from pypdf.errors import PyPdfError


ENCODING_MSG = "텍스트 파일은 UTF-8 또는 CP949만 지원합니다"


class UnsupportedFileError(Exception):
    pass


class ScannedPdfError(Exception):
    pass


def file_to_text(path: Path) -> str:
    path = Path(path)
    ext = path.suffix.lower()
    if ext == ".pdf":
        try:
            text = "\n".join(p.extract_text() or "" for p in PdfReader(path).pages)
        except (PyPdfError, ValueError, OSError, KeyError, TypeError, AttributeError) as e:
            raise UnsupportedFileError("PDF 파일을 읽을 수 없습니다 (손상되었거나 암호화됨)") from e
        if not text.strip():
            raise ScannedPdfError("스캔 PDF는 아직 지원하지 않습니다")
        return text
    if ext == ".xlsx":
        wb = openpyxl.load_workbook(path, data_only=True)
        return "\n".join("\t".join("" if c is None else str(c) for c in row)
                         for ws in wb for row in ws.iter_rows(values_only=True))
    if ext in (".txt", ".eml"):
        raw = path.read_bytes()
        for enc in ("utf-8-sig", "cp949"):
            try:
                return raw.decode(enc)
            except UnicodeDecodeError:
                pass
        raise UnsupportedFileError(ENCODING_MSG)
    raise UnsupportedFileError(f"지원하지 않는 형식입니다: {ext}")


def _pdf_flags_visitor(path: Path) -> set[str]:
    flags: set[str] = set()
    st = {"white": False, "tr": 0}
    stack: list[tuple[bool, int]] = []

    def op_before(op, args, cm, tm):
        op = op.decode() if isinstance(op, bytes) else op
        a = [float(x) for x in args if isinstance(x, (int, float))] if op in ("rg", "g", "k") else []
        if op == "q":
            stack.append((st["white"], st["tr"]))
        elif op == "Q" and stack:
            st["white"], st["tr"] = stack.pop()
        elif op == "rg" and len(a) == 3:
            st["white"] = all(x >= 0.95 for x in a)
        elif op == "g" and len(a) == 1:
            st["white"] = a[0] >= 0.95
        elif op == "k" and len(a) == 4:
            st["white"] = all(x <= 0.05 for x in a)
        elif op == "Tr" and args:
            st["tr"] = int(args[0])

    def on_text(text, cm, tm, font, size):
        if text.strip():
            if st["white"]:
                flags.add("hidden:white_text")
            if st["tr"] in (3, 7):
                flags.add("hidden:invisible_text")

    # shortcut: not detected - PDF: sc/scn/ICC colours, tiny fonts, off-page coordinates; xlsx: white-font cells,
    # zero-width columns / zero-height rows without hidden flag, far-away cells. Add if seen in real attachments
    for page in PdfReader(path).pages:
        st["white"], st["tr"] = False, 0
        stack.clear()
        page.extract_text(visitor_operand_before=op_before, visitor_text=on_text)
    return flags


def _xlsx_flags(path: Path) -> set[str]:
    wb = openpyxl.load_workbook(path, data_only=True)
    flags = {f"hidden:sheet:{ws.title}" for ws in wb if ws.sheet_state != "visible"}
    if any(d.hidden for ws in wb for d in (*ws.row_dimensions.values(), *ws.column_dimensions.values())):
        flags.add("hidden:rows")
    return flags


def file_to_text_flags(path: Path) -> tuple[str, list[str]]:
    """file_to_text + 숨김 위험 신호. 검사 실패는 'hidden:unchecked'로 닫는다(fail closed)."""
    path = Path(path)
    text = file_to_text(path)
    ext = path.suffix.lower()
    try:
        flags = _pdf_flags_visitor(path) if ext == ".pdf" else _xlsx_flags(path) if ext == ".xlsx" else set()
    except Exception:
        flags = {"hidden:unchecked"}
    return text, sorted(flags)
