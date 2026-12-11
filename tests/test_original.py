import io
from pathlib import Path

import pytest
from PIL import Image
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from sr_validator.original import mail_view, pdf_boxes, render_pdf, xlsx_hits, xlsx_sheets
from sr_validator.view import Target

DEMO = Path(__file__).parent.parent / "data" / "demo"


def T(key, *c, sev="error"):
    return Target(key, key, sev, tuple(c))


def pdf_of(*pages):
    b = io.BytesIO()
    c = canvas.Canvas(b, pagesize=A4)
    for t in pages:
        c.drawString(100, 700, t)
        c.showPage()
    c.save()
    return b.getvalue()


def test_pdf_box_for_booking():
    data = (DEMO / "0001.pdf").read_bytes()
    boxes, missing = pdf_boxes(data, [T("booking_no", "KB9823754"), T("x", "NOPE12345")])
    assert missing == ["x"] and len(boxes) == 1
    b = boxes[0]
    assert b.key == "booking_no" and b.severity == "error"
    assert 0 < b.x0 < b.x1 <= 1 and 0 < b.y0 < b.y1 <= 1
    pages = render_pdf(data)
    assert pages and pages[0].image.size[0] > 100 and pages[0].width_pt > 0


def test_pdf_second_page_and_max_pages():
    data = pdf_of("first page", "VALUE-ON-TWO")
    boxes, _ = pdf_boxes(data, [T("v", "value-on-two")])
    assert boxes[0].page == 1
    boxes, missing = pdf_boxes(data, [T("v", "VALUE-ON-TWO")], max_pages=1)
    assert boxes == [] and missing == ["v"]
    assert len(render_pdf(data, max_pages=1)) == 1


def test_pdf_candidate_order_first_found_wins():
    boxes, missing = pdf_boxes(pdf_of("1,127 CARTONS"), [T("p", "1127", "1,127")])
    assert len(boxes) == 1 and not missing


def test_scanned_pdf_no_boxes():
    img = Image.new("RGB", (200, 100), "white")
    b = io.BytesIO()
    c = canvas.Canvas(b, pagesize=A4)
    c.drawImage(ImageReader(img), 50, 500)
    c.save()
    boxes, missing = pdf_boxes(b.getvalue(), [T("a", "KB9823754"), T("b", "ABCDE")])
    assert boxes == [] and missing == ["a", "b"]


def test_xlsx_hits_pol():
    sheets = xlsx_sheets((DEMO / "0003.xlsx").read_bytes())
    assert sheets[0].cells[5][1] == "KRKAN"
    cells, missing = xlsx_hits(sheets, [T("pol", "krkan"), T("z", "ZZZZZ")])
    assert (cells[0].row, cells[0].col, cells[0].key) == (5, 1, "pol") and missing == ["z"]


def test_xlsx_word_boundary_contains():
    sheets = xlsx_sheets((DEMO / "0003.xlsx").read_bytes())
    cells, _ = xlsx_hits(sheets, [T("p", "931")])  # '931 CARTONS' 안의 단어
    assert cells and cells[0].row == 10


def test_mail_txt():
    m = mail_view((DEMO / "0004.txt").read_bytes(), "txt")
    assert m.headers == [] and "BKG: KB4154287" in m.body


def test_mail_eml_html_only():
    eml = (b"From: a@x.com\nTo: b@y.com\nSubject: SR\nDate: Mon, 1 Dec 2026 09:00:00 +0900\n"
           b"MIME-Version: 1.0\nContent-Type: multipart/mixed; boundary=B\n\n"
           b"--B\nContent-Type: text/html; charset=utf-8\n\n"
           b"<html><script>evil()</script><body><p>BKG: <b>KB1</b></p></body></html>\n"
           b"--B\nContent-Type: application/pdf; name=sr.pdf\nContent-Disposition: attachment; filename=sr.pdf\n"
           b"Content-Transfer-Encoding: base64\n\nJVBERg==\n--B--\n")
    m = mail_view(eml, "eml")
    assert "BKG:" in m.body and "KB1" in m.body and "<" not in m.body and "evil" not in m.body
    assert ("Subject", "SR") in m.headers and m.attachments == ["sr.pdf"]


def _ink(page, box):
    im = page.image.convert("L")
    w, h = im.size
    reg = im.crop((int(box.x0 * w), int(box.y0 * h), int(box.x1 * w) + 1, int(box.y1 * h) + 1))
    px = list(reg.tobytes())
    return sum(p < 128 for p in px) / len(px)


def _one(rotate=0, crop=None, size=A4):
    b = io.BytesIO()
    c = canvas.Canvas(b, pagesize=size)
    c.setFont("Helvetica-Bold", 20)
    c.drawString(100, 700, "KB9823754")
    if crop:
        c.setCropBox(crop)
    c.showPage()
    c.save()
    if not rotate:
        return b.getvalue()
    from pypdf import PdfReader, PdfWriter  # reportlab setPageRotation은 MediaBox까지 돌려 버려서 /Rotate는 pypdf로
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(b.getvalue())))
    w.pages[0].rotate(rotate)
    o = io.BytesIO()
    w.write(o)
    return o.getvalue()



@pytest.mark.parametrize("rotate,crop", [(0, None), (90, None), (180, None), (270, None),
                                         (0, (50, 300, 545, 842)), (90, (50, 300, 545, 842))])
def test_pdf_box_has_ink(rotate, crop):
    data = _one(rotate, crop)
    boxes, missing = pdf_boxes(data, [T("b", "KB9823754")])
    assert not missing and 0 <= boxes[0].x0 < boxes[0].x1 <= 1 and 0 <= boxes[0].y0 < boxes[0].y1 <= 1
    assert _ink(render_pdf(data)[0], boxes[0]) > 0.05


def test_pdf_text_outside_cropbox_is_missing():
    data = _one(0, (300, 0, 595, 300))  # 글자는 크롭 밖
    boxes, missing = pdf_boxes(data, [T("b", "KB9823754")])
    assert boxes == [] and missing == ["b"]


def test_render_caps_long_side():
    p = render_pdf(_one(size=(5000, 4000)))[0]
    assert max(p.image.size) <= 2400


def test_mail_unknown_charset():
    eml = b"Subject: x\nContent-Type: text/plain; charset=x-unknown-cs\n\nhello BKG"
    assert "hello BKG" in mail_view(eml, "eml").body


def test_pdf_outside_hit_on_page1_falls_through_to_page2():
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import RectangleObject
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf_of("KB9823754", "KB9823754"))))
    w.pages[0].cropbox = RectangleObject((300, 0, 595, 300))  # 1쪽만 글자가 크롭 밖
    o = io.BytesIO()
    w.write(o)
    boxes, missing = pdf_boxes(o.getvalue(), [T("b", "KB9823754")])
    assert not missing and boxes[0].page == 1


def test_exact_target_is_case_sensitive_pdf():
    b = io.BytesIO()
    c = canvas.Canvas(b, pagesize=A4)
    c.drawString(100, 700, "Booking No.")
    c.drawString(100, 600, "Dangerous Goods")
    c.drawString(300, 600, "NO")
    c.save()
    boxes, missing = pdf_boxes(b.getvalue(), [Target("dg", "dg", "error", ("NO",), True)])
    assert not missing and boxes[0].y0 > 0.2  # 위쪽(Booking No.)이 아니라 y=600 쪽 값


def test_exact_target_is_case_sensitive_xlsx():
    from sr_validator.original import Sheet
    sh = [Sheet("s", [["Container No", ""], ["Dangerous Goods", "NO"]])]
    cells, missing = xlsx_hits(sh, [Target("dg", "dg", "error", ("NO",), True)])
    assert (cells[0].row, cells[0].col) == (1, 1) and not missing
    assert xlsx_hits([Sheet("s", [["Container No"]])], [Target("dg", "dg", "error", ("NO",), True)])[1] == ["dg"]


def test_exact_highlight_skips_no_dot():
    from sr_validator.view import highlight
    h = highlight("Booking No. 1 / DG NO", {"NO": "error"}, frozenset({"NO"}))
    assert h.count("<mark") == 1 and h.index("<mark") > h.index("DG")


def test_exact_skips_uppercase_labels():
    from sr_validator.original import Sheet
    from sr_validator.view import highlight
    t = [Target("dg", "dg", "error", ("NO",), True)]
    cells, _ = xlsx_hits([Sheet("s", [["CONTAINER NO.", "X"], ["DG", "NO"]])], t)
    assert (cells[0].row, cells[0].col) == (1, 1)
    h = highlight("B/L NO. KB1 / DG: NO", {"NO": "error"}, frozenset({"NO"}))
    assert h.count("<mark") == 1 and h.index("<mark") > h.index("DG")
    b = io.BytesIO()
    c = canvas.Canvas(b, pagesize=A4)
    c.drawString(100, 700, "B/L NO.")
    c.drawString(100, 600, "DG NO")
    c.save()
    boxes, _ = pdf_boxes(b.getvalue(), t)
    assert boxes[0].y0 > 0.2


def test_pdf_page_count_and_clipped_sheets():
    import openpyxl
    from sr_validator.original import pdf_page_count, xlsx_clipped
    assert pdf_page_count(pdf_of(*["p%02d" % i for i in range(12)])) == 12
    wb = openpyxl.Workbook()
    wb.active.title = "Big"
    wb.active.cell(row=201, column=1, value="x")
    wb.create_sheet("Wide").cell(row=1, column=31, value="y")
    wb.create_sheet("Small").cell(row=1, column=1, value="z")
    b = io.BytesIO()
    wb.save(b)
    assert xlsx_clipped(b.getvalue()) == ["Big", "Wide"]
