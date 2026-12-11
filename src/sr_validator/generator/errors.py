import copy
import random

from sr_validator.reference import MAX_PAYLOAD_KG, PORTS
from sr_validator.schema import ShippingRequest

ERROR_KINDS = ["REQUIRED_MISSING", "CNTR_CHECK_DIGIT", "BOOKING_MISMATCH", "PORT_UNKNOWN",
               "DG_NO_UN", "VGM_MISMATCH", "OVER_MAX_PAYLOAD", "PKG_SUM_MISMATCH", "HS_FORMAT"]


def inject_error(sr: ShippingRequest, kind: str, rng: random.Random) -> ShippingRequest:
    s = copy.deepcopy(sr)
    c = rng.choice(s.containers)
    if kind == "REQUIRED_MISSING":
        setattr(s, rng.choice(["shipper", "consignee", "description"]), None)
    elif kind == "CNTR_CHECK_DIGIT":
        c.no = c.no[:10] + str((int(c.no[10]) + rng.randint(1, 9)) % 10)
    elif kind == "BOOKING_MISMATCH":
        s.pol = rng.choice([p for p in PORTS if p != s.pol])
    elif kind == "PORT_UNKNOWN":
        s.pod = "XXXXX"
    elif kind == "DG_NO_UN":
        s.dangerous_goods, s.un_number = True, None
    elif kind == "VGM_MISMATCH":
        c.vgm_kg += rng.choice([-1, 1]) * rng.randint(800, 2000)
    elif kind == "OVER_MAX_PAYLOAD":
        c.gross_weight_kg = MAX_PAYLOAD_KG[c.type] + rng.randint(500, 3000)
    elif kind == "PKG_SUM_MISMATCH":
        s.total_packages += rng.randint(1, 50)
    elif kind == "HS_FORMAT":
        s.hs_code = "12AB"
    else:
        raise ValueError(kind)
    return s
