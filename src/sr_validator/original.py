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
from sr_validator.view import Target, word_re


@dataclass
class PdfPage:
    image: Image.Image | bytes  # bytes면 PNG로 인코딩된 것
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
                sc = min(scale, 2400 / max(w, h))  # 쪽이 아주 커도 이미지는 긴 변 2400px 이하
                out.append(PdfPage(page.render(scale=sc).to_pil(), w, h))
            finally:
                page.close()
        return out
    finally:
        doc.close()


def pdf_page_count(data: bytes) -> int:
    doc = pdfium.PdfDocument(data)
    try:
        return len(doc)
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
                try:
                    pages.append((i, page, page.get_textpage()))
                except Exception:
                    page.close()
                    raise
            for t in targets:
                box = next(filter(None, (_find(pages, c, t) for c in t.candidates)), None)
                if box:
                    boxes.append(box)
                else:
                    missing.append(t.key)
        finally:
            for _, page, tp in pages:
                tp.close()
                page.close()
    finally:
        doc.close()
    return boxes, missing


def _find(pages, cand: str, t: Target) -> Box | None:
    # shortcut: 점 없는 대문자 라벨(NO OF PKGS 등)에 먼저 걸릴 수 있음, 실서류에서 보이면 라벨 인접 검사로
    whole = cand[0].isalnum() and cand[-1].isalnum()
    for i, page, tp in pages:
        s = tp.search(cand, match_case=t.exact, match_whole_word=whole)
        try:
            while r := s.get_next():
                a, n = r
                if t.exact and tp.get_text_range(a + n, 1) in (".", ":", "#"):
                    continue  # 라벨(NO. / NO:)이지 값이 아님
                cl, cb, cr, ct = page.get_cropbox()
                pts = [((x - cl) / (cr - cl), (ct - y) / (ct - cb)) for x, y in _corners(tp, a, a + n - 1)]
                rot = page.get_rotation() % 360  # 시계 방향, 렌더된 이미지 기준
                pts = [{0: (x, y), 90: (1 - y, x), 180: (1 - x, 1 - y), 270: (y, 1 - x)}[rot] for x, y in pts]
                xs, ys = [p[0] for p in pts], [p[1] for p in pts]
                if min(xs + ys) < 0 or max(xs + ys) > 1:
                    continue  # 쪽 밖이면 가짜 상자를 그리지 않고 다음 일치로
                return Box(i, min(xs), min(ys), max(xs), max(ys), t.key, t.severity)
        finally:
            s.close()
    return None


def _corners(tp, first: int, last: int):
    l1, b1, r1, t1 = tp.get_charbox(first)
    l2, b2, r2, t2 = tp.get_charbox(last)
    return [(min(l1, l2), min(b1, b2)), (max(r1, r2), max(t1, t2))]


@dataclass
class Sheet:
    name: str
    cells: list[list[str]]


def xlsx_sheets(data: bytes, *, max_rows: int = 200, max_cols: int = 30) -> list[Sheet]:
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        return [Sheet(ws.title, [["" if c is None else str(c) for c in row]
                                 for row in ws.iter_rows(max_row=max_rows, max_col=max_cols, values_only=True)])
                for ws in wb]
    finally:
        wb.close()


def xlsx_clipped(data: bytes, *, max_rows: int = 200, max_cols: int = 30) -> list[str]:
    """보이는 범위(앞 200행×30열)를 넘는 시트 이름들."""
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        return [ws.title for ws in wb if (ws.max_row or 0) > max_rows or (ws.max_column or 0) > max_cols]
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


def _cell_matches(text: str, cand: str, exact: bool = False) -> bool:
    if not exact and _norm(text) == _norm(cand):
        return True
    return re.search(word_re(cand, exact), text, re.I) is not None


def xlsx_hits(sheets: list[Sheet], targets: list[Target]) -> tuple[list[Cell], list[str]]:
    hits, missing = [], []
    for t in targets:
        found = next((Cell(si, r, c, t.key, t.severity)
                      for cand in t.candidates
                      for si, sh in enumerate(sheets) for r, row in enumerate(sh.cells)
                      for c, text in enumerate(row) if text and _cell_matches(text, cand, t.exact)), None)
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
        part = plain or html_
        body = ""
        if part:
            try:
                body = part.get_content()
            except (LookupError, UnicodeError):  # 모르는 charset
                body = (part.get_payload(decode=True) or b"").decode("utf-8", "replace")
            if not plain:
                body = _html_text(body)
        return Mail(headers, body, [a.get_filename() or "" for a in msg.iter_attachments()])
    for enc in ("utf-8-sig", "cp949"):
        try:
            return Mail([], data.decode(enc), [])
        except UnicodeDecodeError:
            pass
    raise UnsupportedFileError(ENCODING_MSG)
