import re

from .reference import PORT_ALIASES, PORTS
from .schema import Container, ShippingRequest

_LBS = 0.45359237
_UNITS = {"": 1.0, "KG": 1.0, "KGS": 1.0, "MT": 1000.0, "MTS": 1000.0, "TON": 1000.0, "TONS": 1000.0,
          "T": 1000.0, "LB": _LBS, "LBS": _LBS}


def _num(s):
    if isinstance(s, bool) or s is None:
        return None
    if isinstance(s, (int, float)):
        return float(s)
    return None


def weight_kg(s) -> float | None:
    if isinstance(s, (bool, int, float)) or s is None:
        return _num(s)
    m = re.fullmatch(r"\s*(\d[\d,]*(?:\.\d+)?|\.\d+)\s*([A-Za-z]*)\s*", str(s))
    if not m:
        return None
    unit = _UNITS.get(m[2].upper())
    try:
        return float(m[1].replace(",", "")) * unit if unit else None
    except ValueError:
        return None


def port_code(s) -> str | None:
    if s is None or not str(s).strip():
        return None
    u = re.sub(r"\s+", " ", str(s).strip().upper())
    if u in PORTS:
        return u
    return PORT_ALIASES.get(u) or PORT_ALIASES.get(u.replace(" ", "")) or u


def hs_code(s) -> str | None:
    d = re.sub(r"\D", "", "" if s is None else str(s))
    return d or None


def container_no(s) -> str | None:
    c = re.sub(r"[\s-]", "", "" if s is None else str(s)).upper()
    return c or None


def _type(s) -> str | None:
    if s is None or not str(s).strip():
        return None
    u = re.sub(r"[\s'\"’-]", "", str(s).upper())
    u = {"40HQ": "40HC", "40H": "40HC", "20": "20GP", "20DC": "20GP", "20DV": "20GP",
         "40": "40GP", "40DC": "40GP", "40DV": "40GP"}.get(u, u)
    return u


def _int(s) -> int | None:
    if isinstance(s, bool) or s is None:
        return None
    if isinstance(s, (int, float)):
        return int(s)
    m = re.match(r"\s*(\d[\d,]*)(?:\s*[A-Za-z]*)?\s*$", str(s))
    return int(m[1].replace(",", "")) if m else None


def cbm(s) -> float | None:
    if isinstance(s, (bool, int, float)) or s is None:
        return _num(s)
    m = re.fullmatch(r"\s*(\d[\d,]*(?:\.\d+)?|\.\d+)\s*(?:CBM|M3)?\s*", str(s), re.I)
    return float(m[1].replace(",", "")) if m else None


def _text(s) -> str | None:
    s = None if s is None else str(s).strip()
    return s or None


def _bool(s) -> bool:
    return s is True or str(s).strip().upper() in ("Y", "YES", "TRUE")


def to_shipping_request(raw: dict) -> ShippingRequest:
    raw = raw if isinstance(raw, dict) else {}
    cs = raw.get("containers")
    conts = [c if isinstance(c, dict) else {} for c in cs] if isinstance(cs, list) else []
    return ShippingRequest(
        booking_no=_text(raw.get("booking_no")),
        vessel_voyage=_text(raw.get("vessel_voyage")),
        shipper=_text(raw.get("shipper")),
        consignee=_text(raw.get("consignee")),
        notify=_text(raw.get("notify")),
        pol=port_code(raw.get("pol")),
        pod=port_code(raw.get("pod")),
        place_of_delivery=_text(raw.get("place_of_delivery")),
        containers=[Container(
            no=container_no(c.get("no")), type=_type(c.get("type")), seal_no=_text(c.get("seal_no")),
            packages=_int(c.get("packages")), gross_weight_kg=weight_kg(c.get("gross_weight_kg")),
            vgm_kg=weight_kg(c.get("vgm_kg"))) for c in conts],
        package_unit=_text(raw.get("package_unit")),
        total_packages=_int(raw.get("total_packages")),
        description=_text(raw.get("description")),
        hs_code=hs_code(raw.get("hs_code")),
        total_gross_weight_kg=weight_kg(raw.get("total_gross_weight_kg")),
        measurement_cbm=cbm(raw.get("measurement_cbm")),
        dangerous_goods=_bool(raw.get("dangerous_goods")),
        un_number=_text(raw.get("un_number")),
        freight_term=_text(raw.get("freight_term")),
    )
