"""오류 심기. 참고: PORT_UNKNOWN은 pod가 부킹과도 달라져 BOOKING_MISMATCH(pod)도 함께 발생한다(불가피)."""
import copy
import random

from sr_validator.reference import COMMODITIES, MAX_PAYLOAD_KG, PORTS, TARE_KG
from sr_validator.rules import CODES
from sr_validator.schema import ShippingRequest

ERROR_KINDS = [k for k in CODES if k not in ("BOOKING_NOT_FOUND", "CNTR_FORMAT")]


def inject_error(sr: ShippingRequest, kind: str, rng: random.Random) -> ShippingRequest:
    s = copy.deepcopy(sr)
    if kind == "REQUIRED_MISSING":
        setattr(s, rng.choice(["shipper", "consignee", "description"]), None)
    elif kind == "CNTR_CHECK_DIGIT":
        c = rng.choice(s.containers)
        c.no = c.no[:10] + str((int(c.no[10]) + rng.randint(1, 9)) % 10)
    elif kind == "BOOKING_MISMATCH":
        s.pol = rng.choice([p for p in PORTS if p != s.pol])
    elif kind == "PORT_UNKNOWN":
        s.pod = "XXXXX"
    elif kind == "DG_NO_UN":
        s.description, s.hs_code, _ = rng.choice([c for c in COMMODITIES if c[2]])
        s.dangerous_goods, s.un_number = True, None
    elif kind == "VGM_MISMATCH":
        c = rng.choice(s.containers)
        c.vgm_kg += rng.choice([-1, 1]) * rng.randint(800, 2000)
    elif kind == "OVER_MAX_PAYLOAD":
        c = rng.choice(s.containers)
        c.gross_weight_kg = float(MAX_PAYLOAD_KG[c.type] + rng.randint(500, 3000))
        c.vgm_kg = c.gross_weight_kg + TARE_KG[c.type]  # VGM_MISMATCH 동반 방지
        s.total_gross_weight_kg = sum(x.gross_weight_kg for x in s.containers)
    elif kind == "PKG_SUM_MISMATCH":
        s.total_packages += rng.randint(1, 50)
    elif kind == "HS_FORMAT":
        s.hs_code = "12AB"
    else:
        raise ValueError(kind)
    return s
