import copy
import csv
import re
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Literal

_TYPES = ("20GP", "40GP", "40HC")


@dataclass
class Container:
    no: str | None = None
    type: str | None = None
    seal_no: str | None = None
    packages: int | None = None
    gross_weight_kg: float | None = None
    vgm_kg: float | None = None


@dataclass
class ShippingRequest:
    booking_no: str | None = None
    vessel_voyage: str | None = None
    shipper: str | None = None
    consignee: str | None = None
    notify: str | None = None
    pol: str | None = None
    pod: str | None = None
    place_of_delivery: str | None = None
    containers: list[Container] = field(default_factory=list)
    package_unit: str | None = None
    total_packages: int | None = None
    description: str | None = None
    hs_code: str | None = None
    total_gross_weight_kg: float | None = None
    measurement_cbm: float | None = None
    dangerous_goods: bool = False
    un_number: str | None = None
    freight_term: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "ShippingRequest":
        known = {f.name for f in fields(cls)}
        kw = {k: v for k, v in d.items() if k in known and k != "containers"}
        cn = {f.name for f in fields(Container)}
        kw["containers"] = [Container(**{k: v for k, v in c.items() if k in cn})
                            for c in d.get("containers") or []]
        return cls(**kw)


@dataclass
class Booking:
    booking_no: str
    vessel_voyage: str
    shipper: str
    pol: str
    pod: str
    containers: dict[str, int]  # 타입 -> 수량
    si_cutoff: str  # ISO 8601 YYYY-MM-DDTHH:MM


@dataclass
class Issue:
    code: str
    severity: Literal["error", "warning"]
    field: str
    message: str


_COLS = ["booking_no", "vessel_voyage", "shipper", "pol", "pod",
         "cntr_20gp", "cntr_40gp", "cntr_40hc", "si_cutoff"]


def save_bookings(bookings: list[Booking], path: Path) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(_COLS)
        for b in bookings:
            w.writerow([b.booking_no, b.vessel_voyage, b.shipper, b.pol, b.pod,
                        *(b.containers.get(t, 0) for t in _TYPES), b.si_cutoff])


def load_bookings(path: Path) -> dict[str, Booking]:
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    return {r["booking_no"]: Booking(
        r["booking_no"], r["vessel_voyage"], r["shipper"], r["pol"], r["pod"],
        {t: int(r[f"cntr_{t.lower()}"] or 0) for t in _TYPES}, r["si_cutoff"]) for r in rows}


def _tokens(path: str) -> list[str | int]:
    out: list[str | int] = []
    for key, idx in re.findall(r"([^.\[\]]+)|\[(\d+)\]", path):
        out.append(int(idx) if idx else key)
    return out


def get_path(d: dict, path: str):
    for t in _tokens(path):
        d = d[t]
    return d


def set_path(d: dict, path: str, value) -> dict:
    new = copy.deepcopy(d)
    cur = new
    toks = _tokens(path)
    for t in toks[:-1]:
        cur = cur[t]
    cur[toks[-1]] = value
    return new
