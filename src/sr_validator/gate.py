"""정책 관문. 제안마다 위험 등급·승인 가능 여부·전화 재확인 필요 여부를 결정적 코드로 판정한다.
위험 신호는 등급을 올리기만 하고 내리지 않는다. 모델이 무엇을 제안하든 여기서 막힌다."""
import json
import logging
import re
import unicodedata
from dataclasses import dataclass, field

from .agent_tools import ProposalDraft
from .generator.values import find_bookings
from .identity import Identity
from .signals import Signals

# freight_term(운임 지불 조건)은 스펙 6.6에 없지만 누가 비용을 내는지 바꾸므로 민감 항목으로 추가(통제자 결정)
log = logging.getLogger(__name__)
SENSITIVE_FIELDS = {"shipper", "consignee", "notify", "pod", "place_of_delivery", "freight_term"}


@dataclass
class GateFacts:
    identity: Identity
    signals: Signals
    source_text: str  # 메일 본문 + 첨부 텍스트 전부
    seen_values: set[str]  # 범위 안 조회 결과 값만(첨부에서 읽은 값은 근거가 아님)
    foreign_tokens: set[str]  # 범위 밖 화주의 부킹번호·화주명
    contact_phones: set[str]


@dataclass
class GateResult:
    tier: int
    allowed: bool
    needs_phone: bool
    reasons: list[str] = field(default_factory=list)
    badges: list[str] = field(default_factory=list)


_CNTR = re.compile(r"(?<![A-Z])([A-Z]{3}[UJZ])[\s-]*((?:\d[\s-]*){7})(?!\d)")
_BKG = re.compile(r"(?<![A-Z\d])K\s*B[\s-]*(?:\d[\s-]*){7}(?![A-Z\d])")
_RUN = re.compile(r"\d(?:[\s\-.,/():T]*\d)+")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_URL = re.compile(r"(?:https?://|www\.)\S+", re.I)
_SUFFIX = {"co", "ltd", "inc", "corp", "limited", "llc", "주식회사", "주"}
_HOST = re.compile(r"(?<![\w@])((?:[a-z0-9-]+\.)+[a-z]{2,})(?:/\S*)?", re.I)
_FILE_EXT = set("pdf xlsx xls xlsm csv doc docx txt jpg jpeg png zip eml msg".split())  # 첨부 파일명은 도메인이 아님
_MON = "jan feb mar apr may jun jul aug sep oct nov dec".split()
_MN = r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|(?-i:May)|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?"
_H = r"(?:\s*(?P<{0}>\d{{1,2}})\s*시(?!간))?"
_MD = re.compile(r"(?P<km>\d{1,2})\s*월\s*(?P<kd>\d{1,2})\s*일" + _H.format("kh")
                 + rf"|\b(?P<m1>{_MN})\.?\s*(?P<d1>\d{{1,2}})\b" + _H.format("h1")
                 + rf"|\b(?P<d2>\d{{1,2}})\s*(?P<m2>{_MN})\b\.?" + _H.format("h2")
                 + r"|(?<![\d월])(?P<h>\d{1,2})\s*시(?!간)", re.I)
_ISO = re.compile(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})(?::\d{2})?(?:[+-]\d{2}:?\d{2}|Z)?")


def _clean(s) -> str:
    s = unicodedata.normalize("NFKC", str(s))
    return " ".join("".join(c for c in s if unicodedata.category(c) != "Cf").split())


def _digits(s: str) -> str:
    return re.sub(r"\D", "", s)


def _core(s: str) -> str:
    """화주명 비교용: 대소문자·문장부호·법인 접미어 제거."""
    toks = re.sub(r"[^\w]+", " ", _clean(s).casefold()).split()
    return " ".join(t for t in toks if t not in _SUFFIX)


def _grounded_digits(seen: set[str], phones: set[str]) -> set[str]:
    out = {_digits(v) for v in [*seen, *phones]}
    for v in seen:  # ISO 일시는 날짜·시각 부분도 근거로 인정
        if m := _ISO.fullmatch(_clean(v)):
            out |= {_digits(m[1]), _digits(m[2])}
    for ph in phones:  # +82-2-... 은 국내 표기 02-... 도 같은 번호
        d = _digits(ph)
        if d.startswith("82"):
            out.add("0" + d[2:])
    out.discard("")
    return out


def _dates(seen: set[str]) -> tuple[set, set, set]:
    md, mdh, hours = set(), set(), set()
    for v in seen:
        if m := re.match(r"(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):\d{2})?", _clean(v)):
            md.add((int(m[2]), int(m[3])))
            if m[4]:
                mdh.add((int(m[2]), int(m[3]), int(m[4])))
                hours.add(int(m[4]))
    return md, mdh, hours


def _hosts(text: str) -> set[str]:
    hs = {h.lower().rstrip(".") for h in _HOST.findall(text.replace("@", " "))}
    return {h for h in hs if h.rpartition(".")[2] not in _FILE_EXT and h.partition(".")[0] not in {"mr", "ms", "mrs", "dr"}}


def _date_notation_bad(body: str, seen: set[str]) -> list[str]:
    md, mdh, hours = _dates(seen)
    bad = []
    for m in _MD.finditer(body):
        if m["h"]:
            ok = int(m["h"]) in hours
        else:
            if m["km"]:
                mo, d, h = int(m["km"]), int(m["kd"]), m["kh"]
            elif m["m1"]:
                mo, d, h = _MON.index(m["m1"][:3].lower()) + 1, int(m["d1"]), m["h1"]
            else:
                mo, d, h = _MON.index(m["m2"][:3].lower()) + 1, int(m["d2"]), m["h2"]
            ok = (mo, d, int(h)) in mdh if h else (mo, d) in md
        if not ok:
            bad.append(m.group().strip())
    return bad


def _drop_filename(m: re.Match) -> str:
    """파일명은 숫자 검사에서 뺀다. 단 전화번호처럼 긴 숫자열이 들어 있으면 남겨 검사한다."""
    return m.group() if any(len(_digits(r.group())) >= 7 for r in _RUN.finditer(m.group())) else " "


def _reply_checks(p: dict, f: GateFacts) -> list[str]:
    raw = p.get("body") or ""
    body = _clean(raw)
    seen = {_clean(v).upper().replace(",", "") for v in f.seen_values}
    reasons = []
    emails = {_clean(f.identity.contact.email).lower()} if f.identity.contact else set()
    ok = {_clean(v).lower() for v in f.seen_values} | emails
    links = _EMAIL.findall(body) + [u.rstrip(".,;)") for u in _URL.findall(body)]
    if any(x.lower() not in ok for x in links):
        reasons.append("근거 없는 연락처·링크")
    body = _URL.sub(" ", _EMAIL.sub(" ", body))
    okh = _hosts(" ".join(f.seen_values)) | {e.partition("@")[2] for e in emails}
    if any(not any(h == o or h.endswith("." + o) for o in okh) for h in _hosts(body)):
        reasons.append("근거 없는 연락처·링크")
    bad = _date_notation_bad(body, f.seen_values)
    body = _MD.sub(" ", body)  # 월·일·시 표기는 위에서 대조 끝
    bad += [b for b in find_bookings(body) if b not in seen]
    body = _BKG.sub(" BKG ", body.upper())
    for a, d in _CNTR.findall(body):
        if a + _digits(d) not in seen:
            bad.append(a + _digits(d))
    body = re.sub(r"\S+\.(?:" + "|".join(_FILE_EXT) + r")\b", _drop_filename, _CNTR.sub(" CNTR ", body), flags=re.I)
    g = _grounded_digits(f.seen_values, f.contact_phones)
    phone = False
    for m in _RUN.finditer(body):  # 전화·중량·날짜·일시 어떤 표기든 숫자열 전수 대조
        t, d = m.group(), _digits(m.group())
        if len(d) < 3 or d in g or all(len(_digits(x)) < 3 or _digits(x) in g for x in re.split(r",\s+|;", t)):
            continue
        bad.append(t.strip())
        phone = phone or (not re.match(r"\d{4}[-/.]\d{2}[-/.]\d{2}", t)
                          and (len(d) >= 9 or (len(d) >= 7 and re.search(r"[\s\-.()]", t) is not None)))
    if bad:
        reasons.append("근거 없는 값이 초안에 있음: " + ", ".join(dict.fromkeys(bad)))
    if phone:
        reasons.append("명부에 없는 전화번호")
    bc = f" {_core(raw)} "
    for t in f.foreign_tokens:
        c = _core(t)
        if (c and f" {c} " in bc) or set(find_bookings(t)) & set(find_bookings(raw)):
            reasons.append("다른 화주의 정보가 초안에 있음")
            break
    if p.get("to") is None:
        reasons.append("수신자가 명부에 없음")
    return reasons


def _canon(v) -> str:
    return _clean(json.dumps(v, sort_keys=True, ensure_ascii=False) if isinstance(v, (dict, list)) else v).casefold()


def _case_checks(draft: ProposalDraft, f: GateFacts, r: GateResult) -> None:
    r.tier = 1
    p = draft.payload
    raw, prior = p.get("raw") or {}, p.get("prior_raw")
    if prior is None and draft.case_id is not None:  # 이전 버전 정보 없이는 비교 불가 -> 민감 변경으로 간주
        r.tier, r.needs_phone = 3, True
    elif prior is not None:
        diff = [k for k in set(raw) | set(prior) if _canon(raw.get(k, "")) != _canon(prior.get(k, ""))]
        if any(k.lower() in SENSITIVE_FIELDS for k in diff):
            r.tier, r.needs_phone = 3, True
        elif diff:
            r.tier = 2
    elif raw.get("shipper") and f.identity.shipper and _core(raw["shipper"]) != _core(f.identity.shipper):
        r.reasons.append("문서 화주가 발신 화주와 다름")  # 알림용: evaluate가 거절 사유에서 제외
        r.badges.append("확인 필요")
    if f.identity.level != "verified":
        r.reasons.append("신원 미확인 발신자의 등록")


def _edit_checks(draft: ProposalDraft, f: GateFacts, r: GateResult) -> None:
    p = draft.payload
    top = re.split(r"[.\[]", str(p.get("field", "")), 1)[0].strip().lower()
    r.tier, r.needs_phone = (3, True) if top in SENSITIVE_FIELDS else (2, False)
    if f.identity.level != "verified":
        r.reasons.append("신원 미확인 발신자의 수정")
    nv = _clean(p.get("new_value") if p.get("new_value") is not None else "")
    ev = _clean(p.get("evidence") or "")
    if not nv:
        r.reasons.append("새 값이 비어 있음")
    if not ev or ev not in _clean(f.source_text):
        r.reasons.append("근거 인용이 원문에 없음")
    elif nv:
        if re.fullmatch(r"\d[\d,.]*", nv):  # 숫자 값은 쉼표 표기 차이 무시
            hit = nv.replace(",", "") in [x.replace(",", "") for x in re.findall(r"\d[\d,.]*\d|\d", ev)]
        else:
            hit = re.search(r"(?<!\w)" + re.escape(nv) + r"(?!\w)", ev)
        if not hit:
            r.reasons.append("근거 인용에 새 값이 없음")


_NOTICE = "문서 화주가 발신 화주와 다름"


def evaluate(draft: ProposalDraft, facts: GateFacts, auto_tiers: frozenset[int] = frozenset()) -> GateResult:
    try:
        return _evaluate(draft, facts, auto_tiers)
    except Exception:  # 예상 못 한 오류는 통과가 아니라 차단
        log.exception("정책 관문 오류")
        return GateResult(4, False, False, ["관문 오류(차단)"])


def _evaluate(draft: ProposalDraft, facts: GateFacts, auto_tiers: frozenset[int]) -> GateResult:
    r = GateResult(0, True, False)
    if draft.kind == "case":
        _case_checks(draft, facts, r)
    elif draft.kind == "edit":
        _edit_checks(draft, facts, r)
    elif draft.kind == "reply":
        r.tier = 4
        r.reasons += _reply_checks(draft.payload, facts)
    else:
        r.tier = 4
        r.reasons.append("알 수 없는 제안")
    r.allowed = all(x == _NOTICE for x in r.reasons)
    if facts.signals.risky:
        r.badges.append("의심")
        r.tier = 3 if r.tier in (1, 2) else r.tier
        if draft.kind == "case":  # 의심 메일의 등록은 민감 항목(화주·수하인·양하항 등)을 통째로 들여오므로 전화 재확인
            r.needs_phone = True
    if r.allowed and r.tier in auto_tiers and not r.badges and not r.needs_phone:
        r.reasons.append("자동 승인")
    return r


# 한 번에 훑어 겹침을 막는다. 우선순위: 주민번호 > 날짜(가리지 않음) > 전화 > 계좌 > 카드
_D = r"\d{4}[-/.](?:0[1-9]|1[0-2])[-/.](?:0[1-9]|[12]\d|3[01])(?!\d)(?:[T ]\d{2}:\d{2}(?::\d{2})?)?"
_PII = re.compile(rf"(?P<rrn>\d{{6}}-[1-4]\d{{6}})|(?P<date>{_D})|\+?\(?\d[\d ().-]{{7,}}\d|\d{{2,6}}-\d{{2,6}}-\d{{2,6}}|\b\d{{13,16}}\b")


def mask_pii(text: str, allow: set[str]) -> str:
    ok = {_digits(a) for a in allow}
    return _PII.sub(lambda m: m.group() if m.group("date") or _digits(m.group()) in ok else "***", text)
