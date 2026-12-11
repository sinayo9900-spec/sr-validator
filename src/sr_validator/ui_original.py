"""원본 칸 HTML 문자열(Streamlit 없음). 서류에서 온 글자는 전부 escape, 스크립트는 고정 상수."""
import base64
import hashlib
import io
import re
from html import escape

from sr_validator.original import Box, Cell, Mail, PdfPage, Sheet
from sr_validator.view import Target, highlight, word_re

_COL = {"error": "#d33", "warning": "#e8901a", "fixed": "#2a8a3a"}
_SEL = "#3567d6"
_JS = "document.getElementById('sel')?.scrollIntoView({block:'center'})"
_SCRIPT = f"<script>{_JS}</script>"
_HASH = base64.b64encode(hashlib.sha256(_JS.encode()).digest()).decode()
_CSP = f"default-src 'none'; img-src data:; style-src 'unsafe-inline'; script-src 'sha256-{_HASH}'"
_RANK = {"error": 3, "warning": 2, "fixed": 1, "ok": 0}
_CSS = ("body{font-family:system-ui,'Malgun Gothic',sans-serif;margin:8px;font-size:12px;color:#222}"
        ".pg{position:relative;width:100%;margin:4px 0 12px;box-shadow:0 1px 4px rgba(0,0,0,.25)}"
        ".pg img{width:100%;display:block}.pg .b{position:absolute;box-sizing:border-box}"
        ".n{color:#777;font-size:11px}table{border-collapse:collapse;margin-bottom:12px}"
        "td,th{border:1px solid #ddd;padding:2px 6px;white-space:pre-wrap;vertical-align:top}"
        "th{background:#f2f2f2;color:#777;font-weight:400}"
        "dl{margin:0 0 8px}dt{float:left;clear:left;width:60px;color:#777}dd{margin:0 0 2px 64px}"
        ".body{white-space:pre-wrap;background:#fff;border:1px solid #ddd;padding:8px}")


def _doc(body: str) -> str:
    return (f'<!DOCTYPE html><html><head><meta charset="utf-8">'
            f'<meta http-equiv="Content-Security-Policy" content="{_CSP}">'
            f"<style>{_CSS}</style></head><body>{body}{_SCRIPT}</body></html>")


def _png(img) -> str:
    """img: PIL 이미지 또는 이미 PNG로 인코딩된 bytes(캐시된 쪽을 다시 인코딩하지 않게)."""
    if isinstance(img, bytes):
        return "data:image/png;base64," + base64.b64encode(img).decode()
    b = io.BytesIO()
    img.save(b, "PNG")
    return "data:image/png;base64," + base64.b64encode(b.getvalue()).decode()


def _letters(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def pdf_html(pages: list[PdfPage], boxes: list[Box], selected: str | None) -> str:
    out = []
    for i, p in enumerate(pages):
        bs = []
        for b in boxes:
            sel = b.key == selected
            if b.page != i or (b.severity == "ok" and not sel):
                continue
            c = _SEL if sel else _COL[b.severity]
            bg = "rgba(53,103,214,.18)" if sel else "transparent"
            bs.append(f'<div class="b"{" id=\"sel\"" if sel else ""} title="{escape(b.key, quote=True)}" '
                      f'style="left:{b.x0 * 100:.1f}%;top:{b.y0 * 100:.1f}%;width:{(b.x1 - b.x0) * 100:.1f}%;'
                      f'height:{(b.y1 - b.y0) * 100:.1f}%;outline:{3 if sel else 2}px solid {c};background:{bg}"></div>')
        out.append(f'<div class="n">{i + 1} / {len(pages)}쪽</div><div class="pg"><img src="{_png(p.image)}">{"".join(bs)}</div>')
    return _doc("".join(out))


def xlsx_html(sheets: list[Sheet], cells: list[Cell], selected: str | None) -> str:
    at: dict = {}
    for c in cells:
        at.setdefault((c.sheet, c.row, c.col), []).append(c)
    out = []
    for si, sh in enumerate(sheets):
        ncol = max((len(r) for r in sh.cells), default=0)
        rows = ["<tr><th></th>" + "".join(f"<th>{_letters(c)}</th>" for c in range(ncol)) + "</tr>"]
        for r, row in enumerate(sh.cells):
            tds = []
            for c, text in enumerate(row):
                hs, sty, badge = at.get((si, r, c), []), "", ""
                h = next((x for x in hs if x.key == selected), None)
                if h:
                    sty = f' id="sel" style="outline:3px solid {_SEL};background:rgba(53,103,214,.18)"'
                else:
                    h = max(hs, key=lambda x: _RANK[x.severity], default=None)
                    if h and h.severity != "ok":
                        sty = f' style="outline:2px solid {_COL[h.severity]}"'
                if len(hs) > 1:
                    badge = f' <span class="n">({len(hs)})</span>'
                tds.append(f"<td{sty}>{escape(text, quote=True)}{badge}</td>")
            rows.append(f"<tr><th>{r + 1}</th>{''.join(tds)}</tr>")
        out.append(f"<h4>{escape(sh.name, quote=True)}</h4><table>{''.join(rows)}</table>")
    return _doc("".join(out))


def mail_html(mail: Mail, targets: list[Target], selected: str | None) -> str:
    marks = {c: t.severity for t in targets if t.severity != "ok" for c in t.candidates}
    exact = frozenset(c for t in targets if t.exact for c in t.candidates)
    body, sel = mail.body, next((t for t in targets if t.key == selected), None)
    m = None
    if sel:
        for c in sel.candidates:
            m = re.search(word_re(c, sel.exact), body, re.I)
            if m:
                break
    if m:
        body_h = (highlight(body[:m.start()], marks, exact)
                  + f'<mark id="sel" style="background:rgba(53,103,214,.3);outline:2px solid {_SEL}">'
                  + escape(m.group(0), quote=True) + "</mark>" + highlight(body[m.end():], marks, exact))
    else:
        body_h = highlight(body, marks, exact)
    hd = "".join(f"<dt>{escape(k, quote=True)}</dt><dd>{escape(v, quote=True)}</dd>" for k, v in mail.headers)
    att = ("<div class=\"n\">첨부: " + ", ".join(escape(a, quote=True) for a in mail.attachments) + "</div>"
           if mail.attachments else "")
    return _doc(f'<dl>{hd}</dl><div class="body">{body_h}</div>{att}')
