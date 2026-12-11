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
