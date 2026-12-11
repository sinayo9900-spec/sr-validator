from pathlib import Path

import openpyxl
from pypdf import PdfReader


class UnsupportedFileError(Exception):
    pass


class ScannedPdfError(Exception):
    pass


def file_to_text(path: Path) -> str:
    path = Path(path)
    ext = path.suffix.lower()
    if ext == ".pdf":
        text = "\n".join(p.extract_text() or "" for p in PdfReader(path).pages)
        if not text.strip():
            raise ScannedPdfError("스캔 PDF는 아직 지원하지 않습니다")
        return text
    if ext == ".xlsx":
        wb = openpyxl.load_workbook(path, data_only=True)
        return "\n".join("\t".join("" if c is None else str(c) for c in row)
                         for ws in wb for row in ws.iter_rows(values_only=True))
    if ext in (".txt", ".eml"):
        return path.read_text(encoding="utf-8")
    raise UnsupportedFileError(f"지원하지 않는 형식입니다: {ext}")
