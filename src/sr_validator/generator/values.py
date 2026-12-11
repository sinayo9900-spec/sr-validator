import random
import re
import unicodedata
from datetime import datetime, timedelta

from sr_validator.iso6346 import check_digit
from sr_validator.reference import COMMODITIES, MAX_PAYLOAD_KG, PORTS, TARE_KG
from sr_validator.schema import Booking, Container, ShippingRequest

# 가상 소유자 코드(실존 선사 코드 회피). 부킹번호 형식: KB + 숫자 7자리
BOOKING_RE = re.compile(r"KB\d{7}")
_SEP = r"[\s\-./#:_]*"
_BOOKING_LOOSE = re.compile(rf"(?<![A-Z\d])K{_SEP}B{_SEP}((?:\d{_SEP}){{7}})(?![A-Z\d])")
_HOMOGLYPH = str.maketrans("КВквΚΒκβ", "KBKBKBKB")


def find_bookings(text: str) -> list[str]:
    """NFKC 정규화 후 공백/하이픈이 섞인 부킹번호도 찾아 'KB'+7자리로 반환(중복 제거, 순서 유지)."""
    t = unicodedata.normalize("NFKC", text)
    t = "".join(c for c in t if unicodedata.category(c) != "Cf").translate(_HOMOGLYPH).upper()
    return list(dict.fromkeys("KB" + re.sub(r"\D", "", m.group(1)) for m in _BOOKING_LOOSE.finditer(t)))
OWNER_PREFIXES = ["QXAU", "VRTU", "NLPU", "ZBKU", "FWDU", "JMQU"]
SHIPPERS = ["HANBIT TRADING CO., LTD.", "DAEYANG GLOBAL INC.", "SAEROM EXPORT CO., LTD.",
            "BORAM INDUSTRIES CO., LTD.", "NARAE LOGISTICS CO., LTD."]
CONSIGNEES = ["SUNRISE IMPORTS LTD.", "BLUEWAVE TRADING CORP.", "GOLDEN HARBOR CO., LTD.",
              "ORIENT STAR DISTRIBUTION", "PACIFIC LINK TRADING"]
VESSELS = ["SAMPLE STAR", "TEST PIONEER", "DEMO HARMONY", "MOCK ORCHID"]
ORIGINS = ["KRPUS", "KRINC", "KRKAN"]
DESTS = [c for c in PORTS if not c.startswith("KR")]


def _cntr_no(rng: random.Random) -> str:
    base = rng.choice(OWNER_PREFIXES) + f"{rng.randint(0, 999999):06d}"
    return base + str(check_digit(base))


def make_case(rng: random.Random) -> tuple[ShippingRequest, Booking]:
    types = [rng.choice(list(TARE_KG)) for _ in range(rng.randint(1, 4))]
    desc, hs, un = rng.choice(COMMODITIES)
    cntrs = []
    for t in types:
        gross = float(rng.randint(5000, MAX_PAYLOAD_KG[t]))
        cntrs.append(Container(
            no=_cntr_no(rng), type=t, seal_no=f"SL{rng.randint(0, 9999999):07d}",
            packages=rng.randint(10, 500), gross_weight_kg=gross,
            vgm_kg=gross + TARE_KG[t] + rng.randint(-150, 150)))
    shipper = rng.choice(SHIPPERS)
    pol, pod = rng.choice(ORIGINS), rng.choice(DESTS)
    vessel = f"{rng.choice(VESSELS)} {rng.randint(1, 99):03d}E"
    bno = f"KB{rng.randint(0, 9999999):07d}"
    cutoff = datetime(2026, 12, 14, 8) + timedelta(minutes=30 * rng.randint(0, 116))
    counts = {t: types.count(t) for t in dict.fromkeys(types)}
    sr = ShippingRequest(
        booking_no=bno, vessel_voyage=vessel, shipper=shipper,
        consignee=rng.choice(CONSIGNEES), notify=rng.choice(CONSIGNEES),
        pol=pol, pod=pod, place_of_delivery=pod, containers=cntrs,
        package_unit="CARTONS", total_packages=sum(c.packages for c in cntrs),
        description=desc, hs_code=hs,
        total_gross_weight_kg=sum(c.gross_weight_kg for c in cntrs),
        measurement_cbm=round(rng.uniform(10, 70) * len(cntrs), 1),
        dangerous_goods=un is not None, un_number=un,
        freight_term=rng.choice(["PREPAID", "COLLECT"]))
    return sr, Booking(bno, vessel, shipper, pol, pod, counts, cutoff.strftime("%Y-%m-%dT%H:%M"))
