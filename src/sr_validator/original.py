"""원본 파일 보기(Streamlit 없음): PDF 쪽 이미지·값 위치, 엑셀 격자, 메일 본문."""
import io
import re
from dataclasses import dataclass
from email import policy
from email.parser import BytesParser
from html.parser import HTMLParser

import openpyxl
import pypdfium2 as pdfium
from PIL import Image

from sr_validator.extract.text import ENCODING_MSG, UnsupportedFileError
from sr_validator.view import Target


@dataclass
class PdfPage:
    image: Image.Image
    width_pt: float
    height_pt: float


@dataclass
class Box:
    page: int
    x0: float
    y0: float
    x1: float
    y1: float
    key: str
    severity: str


def render_pdf(data: bytes, *, scale: float = 2.0, max_pages: int = 10) -> list[PdfPage]:
    doc = pdfium.PdfDocument(data)
    try:
        out = []
        for i in range(min(len(doc), max_pages)):
            page = doc[i]
            try:
                w, h = page.get_size()
                out.append(PdfPage(page.render(scale=scale).to_pil(), w, h))
            finally:
                page.close()
        return out
    finally:
        doc.close()


def pdf_boxes(data: bytes, targets: list[Target], *, max_pages: int = 10) -> tuple[list[Box], list[str]]:
    doc = pdfium.PdfDocument(data)
    boxes, missing = [], []
    try:
        pages = []  # (쪽 번호, textpage, 폭, 높이)
        try:
            for i in range(min(len(doc), max_pages)):
                page = doc[i]
                pages.append((i, page, page.get_textpage(), *page.get_size()))
            for t in targets:
                box = next(filter(None, (_find(pages, c, t) for c in t.candidates)), None)
                if box:
                    boxes.append(box)
                else:
                    missing.append(t.key)
        finally:
            for _, page, tp, *_ in pages:
                tp.close()
                page.close()
    finally:
        doc.close()
    return boxes, missing


def _find(pages, cand: str, t: Target) -> Box | None:
    whole = cand[0].isalnum() and cand[-1].isalnum()
    for i, _, tp, w, h in pages:
        s = tp.search(cand, match_case=False, match_whole_word=whole)
        r = s.get_next()
        if not r:
            continue
        a, n = r
        l1, b1, r1, t1 = tp.get_charbox(a)
        l2, b2, r2, t2 = tp.get_charbox(a + n - 1)
        return Box(i, min(l1, l2) / w, 1 - max(t1, t2) / h, max(r1, r2) / w, 1 - min(b1, b2) / h,
                   t.key, t.severity)
    return None


@dataclass
class Sheet:
    name: str
    cells: list[list[str]]


def xlsx_sheets(data: bytes, *, max_rows: int = 200, max_cols: int = 30) -> list[Sheet]:
    wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
    try:
        return [Sheet(ws.title, [["" if c is None else str(c) for c in row]
                                 for row in ws.iter_rows(max_row=max_rows, max_col=max_cols, values_only=True)])
                for ws in wb]
    finally:
        wb.close()


@dataclass
class Cell:
    sheet: int
    row: int
    col: int
    key: str
    severity: str


def _norm(s: str) -> str:
    return "".join(s.split()).lower()


def _cell_matches(text: str, cand: str) -> bool:
    if _norm(text) == _norm(cand):
        return True
    pat = (r"\b" if cand[0].isalnum() else "") + re.escape(cand) + (r"\b" if cand[-1].isalnum() else "")
    return re.search(pat, text, re.I) is not None


def xlsx_hits(sheets: list[Sheet], targets: list[Target]) -> tuple[list[Cell], list[str]]:
    hits, missing = [], []
    for t in targets:
        found = next((Cell(si, r, c, t.key, t.severity)
                      for cand in t.candidates
                      for si, sh in enumerate(sheets) for r, row in enumerate(sh.cells)
                      for c, text in enumerate(row) if text and _cell_matches(text, cand)), None)
        if found:
            hits.append(found)
        else:
            missing.append(t.key)
    return hits, missing


@dataclass
class Mail:
    headers: list[tuple[str, str]]
    body: str
    attachments: list[str]


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        elif tag in ("br", "p", "div", "tr", "li"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = max(0, self.skip - 1)

    def handle_data(self, d):
        if not self.skip:
            self.parts.append(d)


def _html_text(h: str) -> str:
    p = _Text()
    p.feed(h)
    p.close()
    return re.sub(r"\n\s*\n+", "\n", "".join(p.parts)).strip()


def mail_view(data: bytes, fmt: str) -> Mail:
    if fmt == "eml":
        msg = BytesParser(policy=policy.default).parsebytes(data)
        headers = [(h, str(msg[h])) for h in ("From", "To", "Subject", "Date") if msg[h]]
        plain, html_ = msg.get_body(("plain",)), msg.get_body(("html",))
        if plain:
            body = plain.get_content()
        else:
            body = _html_text(html_.get_content()) if html_ else ""
        return Mail(headers, body, [a.get_filename() or "" for a in msg.iter_attachments()])
    for enc in ("utf-8-sig", "cp949"):
        try:
            return Mail([], data.decode(enc), [])
        except UnicodeDecodeError:
            pass
    raise UnsupportedFileError(ENCODING_MSG)
