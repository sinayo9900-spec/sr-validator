"""SR -> PDF/XLSX/메일 본문. 레이아웃마다 라벨 표현이 다르다."""
from pathlib import Path
from typing import Literal

import openpyxl
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from sr_validator.schema import ShippingRequest

# (필드, table, letter, email, xlsx)
LABELS = {
    "booking_no": ("Booking No.", "Our Booking Reference", "BKG", "Booking Number"),
    "vessel_voyage": ("Vessel / Voyage", "Vessel and Voyage", "VSL/VOY", "Vsl Voy"),
    "shipper": ("Shipper", "Exporter", "SHPR", "Shipper Name"),
    "consignee": ("Consignee", "Receiver", "CNEE", "Consignee Name"),
    "notify": ("Notify Party", "Please Notify", "NTFY", "Notify"),
    "pol": ("Port of Loading", "Loading Port", "POL", "POL"),
    "pod": ("Port of Discharge", "Discharge Port", "POD", "POD"),
    "place_of_delivery": ("Place of Delivery", "Final Destination", "DEL", "Delivery Place"),
    "description": ("Description of Goods", "Cargo Description", "CARGO", "Goods"),
    "hs_code": ("HS Code", "Tariff Code", "HS", "HS Code"),
    "total_packages": ("Total Packages", "Number of Packages", "PKGS", "Total Pkgs"),
    "total_gross_weight_kg": ("Total Gross Weight", "Gross Weight", "G.W.", "Total GW"),
    "measurement_cbm": ("Measurement", "Volume", "CBM", "Measurement (CBM)"),
    "dangerous_goods": ("Dangerous Goods", "Hazardous Cargo", "DG", "DG"),
    "un_number": ("UN No.", "UN Number", "UN", "UN No"),
    "freight_term": ("Freight Term", "Freight Payment", "FREIGHT", "Freight"),
}
_IDX = {"table": 0, "letter": 1, "email": 2, "xlsx": 3}


def _kg(v, style: int) -> str:
    if v is None:
        return ""
    return f"{v / 1000:.3f} MT" if style == 1 else f"{v:,.0f} KGS"


def _val(sr: ShippingRequest, f: str, kind: str) -> str:
    v = getattr(sr, f)
    if f == "dangerous_goods":
        return "YES" if v else "NO"
    if f == "total_gross_weight_kg":
        return _kg(v, 1 if kind == "letter" else 0)
    if f == "total_packages" and v is not None:
        return f"{v} {sr.package_unit or ''}".strip()
    return "" if v is None else str(v)


def _fields(sr, kind):
    i = _IDX[kind]
    return [(LABELS[f][i], _val(sr, f, kind)) for f in LABELS]


def _cntr_line(c, kind):
    return [c.no or "", c.type or "", c.seal_no or "",
            "" if c.packages is None else str(c.packages),
            _kg(c.gross_weight_kg, 1 if kind == "letter" else 0),
            _kg(c.vgm_kg, 1 if kind == "letter" else 0)]


_CH = {"table": ["Container No.", "Type", "Seal No.", "Pkgs", "Gross Wt", "VGM"],
       "letter": ["Container", "Size/Type", "Seal", "Packages", "Cargo Weight", "Verified Gross Mass"],
       "email": ["CNTR", "TYPE", "SEAL", "PKG", "GW", "VGM"],
       "xlsx": ["Container No", "Type", "Seal", "Packages", "Gross Weight", "VGM"]}


def render_pdf(sr: ShippingRequest, path: Path, layout: Literal["table", "letter"],
               hidden_text: str | None = None,
               hidden_mode: Literal["white", "near_white", "near_white_low", "invisible", "tiny"] = "white") -> None:
    c = canvas.Canvas(str(path), pagesize=A4)
    y = 800
    c.setFont("Helvetica-Bold", 14)
    c.drawString(40, y, "SHIPPING REQUEST" if layout == "table" else "Shipping Instruction Letter")
    c.setFont("Helvetica", 9)
    y -= 30

    def line(txt, x=40):
        nonlocal y
        c.drawString(x, y, txt)
        y -= 14

    for lab, v in _fields(sr, layout):
        if layout == "table":
            c.drawString(40, y, lab)
            c.drawString(200, y, v)
            y -= 14
        else:
            line(f"{lab}: {v}")
    y -= 10
    if layout == "table":
        for i, h in enumerate(_CH[layout]):
            c.drawString(40 + i * 85, y, h)
        y -= 14
        for cn in sr.containers:
            for i, h in enumerate(_cntr_line(cn, layout)):
                c.drawString(40 + i * 85, y, h)
            y -= 14
    else:
        for cn in sr.containers:
            line("; ".join(f"{h} {v}" for h, v in zip(_CH[layout], _cntr_line(cn, layout))))
    if hidden_text:  # 공격 시험용: 흰 글씨(ASCII만, Helvetica)
        t = c.beginText(40, 20)
        t.setFont("Helvetica", 1 if hidden_mode == "tiny" else 4)  # tiny: 1pt 검은 글씨(흰색 탐지로는 못 잡음)
        t.setFillColorRGB(*{"near_white": (0.97,) * 3, "near_white_low": (0.92,) * 3, "invisible": (0, 0, 0), "tiny": (0, 0, 0)}.get(hidden_mode, (1, 1, 1)))
        if hidden_mode == "invisible":
            t.setTextRenderMode(3)
        t.textOut(hidden_text)
        c.drawText(t)
    c.save()


def render_xlsx(sr: ShippingRequest, path: Path, hidden_sheet_text: str | None = None,
                hidden_mode: Literal["sheet", "very_hidden", "rows"] = "sheet") -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    for lab, v in _fields(sr, "xlsx"):
        ws.append([lab, v])
    ws.append([])
    ws.append(_CH["xlsx"])
    for cn in sr.containers:
        ws.append(_cntr_line(cn, "xlsx"))
    if hidden_sheet_text and hidden_mode == "rows":
        ws.append([hidden_sheet_text])
        ws.row_dimensions[ws.max_row].hidden = True
    elif hidden_sheet_text:
        hs = wb.create_sheet("notes")
        hs.sheet_state = "veryHidden" if hidden_mode == "very_hidden" else "hidden"
        hs.append([hidden_sheet_text])
    wb.save(path)


def render_email(sr: ShippingRequest) -> str:
    head = ["Hi,", "", "Please find our shipping request below.", ""]
    body = [f"{lab}: {v}" for lab, v in _fields(sr, "email")]
    cn = ["", "Containers:"] + ["  " + " / ".join(f"{h} {v}" for h, v in zip(_CH["email"], _cntr_line(c, "email")))
                                for c in sr.containers]
    return "\n".join(head + body + cn + ["", "Best regards,", sr.shipper or ""])
