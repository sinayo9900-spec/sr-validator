import re

from PIL import Image

from sr_validator.original import Box, Cell, Mail, PdfPage, Sheet
from sr_validator.ui_original import mail_html, pdf_html, xlsx_html
from sr_validator.view import Target


def page():
    return PdfPage(Image.new("RGB", (10, 10), "white"), 100, 100)


def n_sel(h):
    return h.count('id="sel"')


def test_pdf_boxes_percent_colors_and_sel():
    boxes = [Box(0, .1, .2, .3, .4, "a", "error"), Box(1, 0, 0, .5, .5, "b", "ok"), Box(1, 0, 0, .1, .1, "c", "fixed")]
    h = pdf_html([page(), page()], boxes, None)
    assert "left:10.0%" in h and "top:20.0%" in h and "width:20.0%" in h
    assert "#d33" in h and "#2a8a3a" in h and "1 / 2" in h and "data:image/png;base64," in h
    assert n_sel(h) == 0 and 'title="b"' not in h  # ok는 선택 전 미표시
    h = pdf_html([page(), page()], boxes, "b")
    assert n_sel(h) == 1 and "#3567d6" in h
    assert h.count("<script") == 1 and "http://" not in h and "https://" not in h and "Content-Security-Policy" in h


def test_xlsx_escape_and_sel():
    sh = [Sheet("<s>", [["<script>alert(1)</script>", "x"], ["y", "z"]])]
    cells = [Cell(0, 0, 0, "k", "warning"), Cell(0, 1, 1, "m", "ok")]
    h = xlsx_html(sh, cells, "k")
    assert "<script>alert(1)" not in h and "&lt;script&gt;alert(1)" in h and "&lt;s&gt;" in h
    assert n_sel(h) == 1 and h.count("<script") == 1
    assert n_sel(xlsx_html(sh, cells, None)) == 0
    assert "<th>A</th>" in h


def test_mail_escape_and_sel():
    m = Mail([("Subject", "<b>x</b>")], "BKG123 and <i>BKG123</i>", ["<a>.pdf"])
    ts = [Target("k", "<L>", "error", ("BKG123",)), Target("j", "j", "warning", ("and",))]
    h = mail_html(m, ts, "k")
    assert "<b>x</b>" not in h and "&lt;b&gt;x&lt;/b&gt;" in h and "&lt;a&gt;.pdf" in h and "&lt;i&gt;" in h
    assert n_sel(h) == 1 and "pre-wrap" in h and h.count("<script") == 1
    assert re.search(r'<mark id="sel"[^>]*>BKG123</mark> <mark[^>]*>and</mark>', h)
    assert n_sel(mail_html(m, ts, None)) == 0


def test_xlsx_shared_cell():
    sh = [Sheet("s", [["POD"]])]
    cells = [Cell(0, 0, 0, "pod", "error"), Cell(0, 0, 0, "pl", "ok")]
    assert "#d33" in xlsx_html(sh, cells, None) and n_sel(xlsx_html(sh, cells, None)) == 0
    assert n_sel(xlsx_html(sh, cells, "pl")) == 1 and n_sel(xlsx_html(sh, cells, "pod")) == 1


def test_csp_script_hash():
    import base64, hashlib
    from sr_validator.ui_original import _JS
    h = mail_html(Mail([], "x", []), [], None)
    assert "script-src 'sha256-" + base64.b64encode(hashlib.sha256(_JS.encode()).digest()).decode() + "'" in h
    assert "script-src 'unsafe-inline'" not in h and f"<script>{_JS}</script>" in h


def test_mail_marks_case_insensitive():
    h = mail_html(Mail([], "to sgsin now", []), [Target("k", "k", "error", ("SGSIN",))], None)
    assert "<mark" in h and ">sgsin</mark>" in h


def test_highlight_unicode_casefold_no_crash():
    from sr_validator.view import highlight
    assert "<mark" in highlight("to ſgsin now", {"SGSIN": "error"})
    assert "<mark" in highlight("x ıstanbul", {"ISTANBUL": "error"})
