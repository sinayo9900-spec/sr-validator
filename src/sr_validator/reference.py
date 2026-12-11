PORTS = {
    "KRPUS": "Busan", "KRINC": "Incheon", "KRKAN": "Gwangyang", "JPTYO": "Tokyo",
    "JPYOK": "Yokohama", "JPOSA": "Osaka", "JPUKB": "Kobe", "JPNGO": "Nagoya",
    "CNSHA": "Shanghai", "CNNGB": "Ningbo", "CNTAO": "Qingdao", "CNTXG": "Tianjin(Xingang)",
    "CNSHK": "Shekou", "HKHKG": "Hong Kong", "TWKHH": "Kaohsiung", "VNSGN": "Ho Chi Minh",
    "VNCMT": "Cai Mep", "VNHPH": "Haiphong", "THLCH": "Laem Chabang", "THBKK": "Bangkok",
    "MYPKG": "Port Klang", "SGSIN": "Singapore", "IDJKT": "Jakarta", "IDSUB": "Surabaya",
    "PHMNL": "Manila", "INNSA": "Nhava Sheva", "AEJEA": "Jebel Ali",
}

# 이름(대문자) -> 코드. 정식 이름은 PORTS에서 자동 생성, 아래는 별칭.
PORT_ALIASES = {n.upper(): c for c, n in PORTS.items()} | {
    "PUSAN": "KRPUS", "HOCHIMINH": "VNSGN", "HCMC": "VNSGN", "SAIGON": "VNSGN",
    "XINGANG": "CNTXG", "TIANJIN": "CNTXG", "INCHEON": "KRINC", "SINGAPORE": "SGSIN",
}

# 대표값(통상 수치)
TARE_KG = {"20GP": 2200, "40GP": 3750, "40HC": 3900}
MAX_PAYLOAD_KG = {"20GP": 28200, "40GP": 26700, "40HC": 26500}
VGM_TOLERANCE_KG = 500

# (품명, HS 6자리, UN번호 또는 None)
COMMODITIES: list[tuple[str, str, str | None]] = [
    ("FROZEN SHRIMP", "030617", None),
    ("POLYETHYLENE RESIN", "390110", None),
    ("BRAKE PADS", "870830", None),
    ("STEEL COILS", "720839", None),
    ("LAPTOP COMPUTERS", "847130", None),
    ("COTTON T-SHIRTS", "610910", None),
    ("WOODEN FURNITURE", "940360", None),
    ("COSMETICS", "330499", None),
    ("INSTANT NOODLES", "190230", None),
    ("TELEVISION SETS", "852872", None),
    ("SYNTHETIC RUBBER", "400219", None),
    ("PAINT, FLAMMABLE", "320890", "UN1263"),
]
