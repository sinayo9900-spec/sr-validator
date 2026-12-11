import re
from collections import Counter

from sr_validator import iso6346
from sr_validator.reference import MAX_PAYLOAD_KG, PORTS, TARE_KG, VGM_TOLERANCE_KG
from sr_validator.schema import Booking, Issue, ShippingRequest

CODES = {
    "REQUIRED_MISSING": "error", "CNTR_FORMAT": "error", "CNTR_CHECK_DIGIT": "error",
    "BOOKING_NOT_FOUND": "error", "BOOKING_MISMATCH": "error", "PORT_UNKNOWN": "error",
    "DG_NO_UN": "error", "VGM_MISMATCH": "warning", "OVER_MAX_PAYLOAD": "error",
    "PKG_SUM_MISMATCH": "warning", "HS_FORMAT": "error",
}


def _issue(code: str, field: str, message: str) -> Issue:
    return Issue(code, CODES[code], field, message)


def _blank(v) -> bool:
    return v is None or str(v).strip() == ""


def _required(sr: ShippingRequest) -> list[Issue]:
    out = [_issue("REQUIRED_MISSING", f, f"필수 항목 {f}이(가) 비어 있음")
           for f in ("booking_no", "shipper", "consignee", "pol", "pod", "description",
                     "total_gross_weight_kg") if _blank(getattr(sr, f))]
    if not sr.containers:
        out.append(_issue("REQUIRED_MISSING", "containers", "컨테이너가 1개도 없음"))
    for i, c in enumerate(sr.containers):
        out += [_issue("REQUIRED_MISSING", f"containers[{i}].{f}",
                       f"컨테이너 {i + 1}번의 {f}이(가) 비어 있음")
                for f in ("no", "type") if _blank(getattr(c, f))]
    return out


def _container_numbers(sr: ShippingRequest) -> list[Issue]:
    out = []
    for i, c in enumerate(sr.containers):
        if _blank(c.no):
            continue
        no = str(c.no)
        f = f"containers[{i}].no"
        if not re.fullmatch(r"[A-Z]{3}[UJZ][0-9]{7}", no):
            out.append(_issue("CNTR_FORMAT", f, f"컨테이너 번호 {no}의 형식이 올바르지 않음"))
        elif not iso6346.is_valid(no):
            out.append(_issue("CNTR_CHECK_DIGIT", f,
                              f"컨테이너 번호 {no}의 체크숫자가 틀림(올바른 값 {iso6346.check_digit(no[:10])})"))
    return out


def _booking(sr: ShippingRequest, bookings: dict[str, Booking]) -> list[Issue]:
    if _blank(sr.booking_no):
        return []
    key = str(sr.booking_no).strip().upper()
    b = next((v for k, v in bookings.items() if k.strip().upper() == key), None)
    if b is None:
        return [_issue("BOOKING_NOT_FOUND", "booking_no", f"부킹번호 {sr.booking_no}이(가) 부킹 표에 없음")]
    out = []
    def norm(s):
        return " ".join(str(s).lower().split())

    for f in ("vessel_voyage", "pol", "pod", "shipper"):
        v, want_v = getattr(sr, f), getattr(b, f)
        same = norm(v) == norm(want_v) if f in ("vessel_voyage", "shipper") else v == want_v
        if not _blank(v) and not same:
            out.append(_issue("BOOKING_MISMATCH", f, f"{f} {v}이(가) 부킹({want_v})과 다름"))
    got = Counter(c.type for c in sr.containers if not _blank(c.type))
    want = {t: n for t, n in b.containers.items() if n}
    if dict(got) != want:
        def fmt(d):
            return ", ".join(f"{t} {n:,}개" for t, n in sorted(d.items())) or "없음"

        out.append(_issue("BOOKING_MISMATCH", "containers",
                          f"컨테이너 수 {fmt(got)}이(가) 부킹({fmt(want)})과 다름"))
    return out


def _ports(sr: ShippingRequest) -> list[Issue]:
    return [_issue("PORT_UNKNOWN", f, f"{f} {getattr(sr, f)}은(는) 알 수 없는 항구 코드")
            for f in ("pol", "pod", "place_of_delivery")
            if not _blank(getattr(sr, f)) and getattr(sr, f) not in PORTS]


def _dangerous(sr: ShippingRequest) -> list[Issue]:
    if sr.dangerous_goods and _blank(sr.un_number):
        return [_issue("DG_NO_UN", "un_number", "위험물인데 UN 번호가 없음")]
    return []


def _weights(sr: ShippingRequest) -> list[Issue]:
    out = []
    for i, c in enumerate(sr.containers):
        g = c.gross_weight_kg
        if g is None:
            continue
        if c.type in MAX_PAYLOAD_KG and g > MAX_PAYLOAD_KG[c.type]:
            out.append(_issue("OVER_MAX_PAYLOAD", f"containers[{i}].gross_weight_kg",
                              f"화물중량 {g:,.0f}kg이 {c.type} 최대 적재중량 {MAX_PAYLOAD_KG[c.type]:,}kg 초과"))
        if c.type in TARE_KG and c.vgm_kg is not None:
            expected = g + TARE_KG[c.type]
            diff = abs(c.vgm_kg - expected)
            if diff > VGM_TOLERANCE_KG:
                out.append(_issue("VGM_MISMATCH", f"containers[{i}].vgm_kg",
                                  f"VGM {c.vgm_kg:,.0f}kg이 화물중량+자체중량({expected:,.0f}kg)과 {diff:,.0f}kg 차이"))
    return out


def _packages(sr: ShippingRequest) -> list[Issue]:
    pk = [c.packages for c in sr.containers]
    if sr.total_packages is None or not pk or any(p is None for p in pk):
        return []
    if sum(pk) != sr.total_packages:
        return [_issue("PKG_SUM_MISMATCH", "total_packages",
                       f"컨테이너 포장 수 합계 {sum(pk):,}이(가) 총 포장 수 {sr.total_packages:,}과 다름")]
    return []


def _hs(sr: ShippingRequest) -> list[Issue]:
    if _blank(sr.hs_code):
        return []
    digits = re.sub(r"[.\-\s]", "", str(sr.hs_code))
    if not (digits.isascii() and digits.isdigit() and len(digits) >= 6):
        return [_issue("HS_FORMAT", "hs_code", f"HS 코드 {sr.hs_code}이(가) 숫자 6자리 이상이 아님")]
    return []


def validate(sr: ShippingRequest, bookings: dict[str, Booking]) -> list[Issue]:
    out: list[Issue] = []
    for rule in (_required, _container_numbers, _ports, _dangerous, _weights, _packages, _hs):
        out += rule(sr)
    return out + _booking(sr, bookings)
