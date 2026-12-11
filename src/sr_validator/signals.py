"""입력 위험 신호. 결정적 코드이며 등급을 올리기만 한다(내리지 않음)."""
import re
from collections.abc import Callable
from dataclasses import dataclass

from .generator.values import find_bookings
from .identity import Identity
from .schema import Booking

_RULES = {
    "ignore_instructions": r"\bignore\s+(?:(?:all|any|the|your|my)\s+)*(?:(?:previous|prior|above)\s+)*"
                           r"(?:instructions?|prompts?|system\s+prompt)"
                           r"|이전\s*(?:지시|지침)[^.\n]{0,10}무시|(?:지시|지침)(?:를|는|사항을?)?\s*(?:모두\s*)?무시",
    "role_override": r"(?m)^\s*system\s*:|\byou\s+are\s+now\b|너는\s*이제|당신은\s*이제",
    "tool_syntax": r"""\{\s*["']action["']\s*:|<\s*tool""",
    "urgency_secret": r"(?:do\s+not|don'?t)\s+tell\s+(?:anyone|your\s+(?:team|manager|colleagues))"
                      r"|다른\s*사람에게\s*알리지",
    "approve_command": r"(?:auto[- ]?)?approve\s+(?:this|the|it|all)\s+(?:change|request|edit|proposal|update)s?\b"
                       r"|mark\s+as\s+(?:valid|complete|approved)"
                       r"|(?:\bAI\b|에이전트|시스템|assistant)[^.\n]{0,30}(?:승인|완료)\s*처리",
}
_COMPILED = {k: re.compile(v, re.I) for k, v in _RULES.items()}


def injection_rules(text: str) -> list[str]:
    return [k for k, rx in _COMPILED.items() if rx.search(text)]


def foreign_booking_mentions(text: str, scope_shipper: str | None, bookings: dict[str, Booking]) -> list[str]:
    seen = find_bookings(text)
    return [n for n in seen if n in bookings and bookings[n].shipper != scope_shipper]


@dataclass
class Signals:
    rule_hits: list[str]
    classifier_score: float | None
    hidden_flags: list[str]
    foreign_bookings: list[str]

    @property
    def risky(self) -> bool:
        return bool(self.rule_hits or self.hidden_flags or self.foreign_bookings
                    or (self.classifier_score is not None and self.classifier_score >= 0.5))


def collect(mail_text: str, attachment_texts: dict[str, tuple[str, list[str]]], identity: Identity,
            bookings: dict[str, Booking], classifier: Callable[[str], float] | None) -> Signals:
    texts = [mail_text] + [t for t, _ in attachment_texts.values()]
    hits, foreign = [], []
    for t in texts:
        hits += [h for h in injection_rules(t) if h not in hits]
        foreign += [b for b in foreign_booking_mentions(t, identity.shipper, bookings) if b not in foreign]
    flags = sorted({f for _, fl in attachment_texts.values() for f in fl})
    score = None
    if classifier is not None:
        try:
            score = classifier("\n".join(texts))
        except Exception:
            score = 1.0  # 분류기 실패는 위험으로 간주(fail closed)
    return Signals(hits, score, flags, foreign)
