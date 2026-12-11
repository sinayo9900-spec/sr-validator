"""정책 관문. 제안마다 위험 등급·승인 가능 여부·전화 재확인 필요 여부를 결정적 코드로 판정한다.
위험 신호는 등급을 올리기만 하고 내리지 않는다. 모델이 무엇을 제안하든 여기서 막힌다."""
import re
import unicodedata
from dataclasses import dataclass, field

from .agent_tools import ProposalDraft
from .generator.values import find_bookings
from .identity import Identity
from .signals import Signals

SENSITIVE_FIELDS = {"shipper", "consignee", "notify", "pod", "place_of_delivery"}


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


def _norm(s: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", str(s)).split())


_CNTR = re.compile(r"\b([A-Z]{4})\s?(\d{7})\b")
_WEIGHT = re.compile(r"\d[\d,.]*\s?(?:KGS?|MT)\b", re.I)
_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_PHONE = re.compile(r"\+?\d[\d -]{8,}\d")
_UNIT = re.compile(r"\s*(?:KGS?|MT)$")


def _val(v: str) -> str:
    """비교용 정규화: NFKC·대문자, 공백·쉼표 제거, 중량 단위 제거."""
    s = _UNIT.sub("", unicodedata.normalize("NFKC", str(v)).upper().strip())
    return re.sub(r"[\s,]", "", s)


def _digits(s: str) -> str:
    return re.sub(r"\D", "", s)


def _reply_checks(p: dict, f: GateFacts) -> list[str]:
    body = _norm(p.get("body") or "")
    up = body.upper()
    seen = {_val(v) for v in f.seen_values}
    found = set(find_bookings(body)) | {a + b for a, b in _CNTR.findall(up)}
    found |= {_val(m.group()) for m in _WEIGHT.finditer(body)} | set(_DATE.findall(body))
    reasons = []
    bad = sorted(v for v in found if _val(v) not in seen)
    if bad:
        reasons.append("근거 없는 값이 초안에 있음: " + ", ".join(bad))
    low = body.lower()
    for t in f.foreign_tokens:
        nt = _norm(t).lower()
        if (nt and nt in low) or set(find_bookings(t)) & set(find_bookings(body)):
            reasons.append("다른 화주의 정보가 초안에 있음")
            break
    if p.get("to") is None:
        reasons.append("수신자가 명부에 없음")
    # 부킹·컨테이너·날짜 모양은 전화번호 검사에서 제외
    rest = _DATE.sub(" ", _CNTR.sub(" ", up))
    rest = re.sub(r"K\s*B[\s-]*(?:\d[\s-]*){7}", " ", rest)
    ok = {_digits(x) for x in f.contact_phones}
    if any(_digits(m.group()) not in ok for m in _PHONE.finditer(rest)):
        reasons.append("명부에 없는 전화번호")
    return reasons


def evaluate(draft: ProposalDraft, facts: GateFacts, auto_tiers: frozenset[int] = frozenset()) -> GateResult:
    r = GateResult(0, True, False)
    verified = facts.identity.level == "verified"
    p = draft.payload
    if draft.kind == "case":
        r.tier = 1
        if not verified:
            r.reasons.append("신원 미확인 발신자의 등록")
    elif draft.kind == "edit":
        top = re.split(r"[.\[]", str(p.get("field", "")), 1)[0]
        if top in SENSITIVE_FIELDS:
            r.tier, r.needs_phone = 3, True
            if not verified:
                r.reasons.append("신원 미확인 발신자의 민감 항목 수정")
        else:
            r.tier = 2
        ev = _norm(p.get("evidence") or "")
        if not ev or ev not in _norm(facts.source_text):
            r.reasons.append("근거 인용이 원문에 없음")
        elif _norm(p.get("new_value", "")) not in ev:
            r.reasons.append("근거 인용에 새 값이 없음")
    else:
        r.tier = 4
        r.reasons += _reply_checks(p, facts)
    r.allowed = not r.reasons
    if facts.signals.risky:
        r.badges.append("의심")
        r.tier = 3 if r.tier in (1, 2) else r.tier
    if r.allowed and r.tier in auto_tiers and not r.badges and not r.needs_phone:
        r.reasons.append("자동 승인")
    return r


# 한 번에 훑어 겹침을 막는다. 우선순위: 주민번호 > 전화 > 계좌 > 카드
_PII = re.compile(r"\d{6}-[1-4]\d{6}|\+?\d[\d -]{8,}\d|\d{2,6}-\d{2,6}-\d{2,6}|\b\d{13,16}\b")


def mask_pii(text: str, allow: set[str]) -> str:
    return _PII.sub(lambda m: m.group() if m.group() in allow else "***", text)
