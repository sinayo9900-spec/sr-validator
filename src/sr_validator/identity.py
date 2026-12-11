"""화주 명부와 보낸 사람 신원 판정. 보안 판단은 전부 이 결정적 코드가 한다."""
import csv
from dataclasses import dataclass, fields
from email.utils import parseaddr
from pathlib import Path
from typing import Literal


@dataclass
class Contact:
    shipper: str
    name: str
    email: str
    phone: str
    verified_on: str


@dataclass
class Identity:
    level: Literal["verified", "lookalike", "mismatch", "unknown"]
    shipper: str | None
    contact: Contact | None
    reasons: list[str]


def _addr(s: str | None) -> str:
    return parseaddr(s or "")[1].strip().lower()


def _domain(addr: str) -> str:
    # shortcut: 유니코드/Punycode 도메인은 문자열 그대로 비교(IDNA 변환 없음), 필요해지면 idna 정규화 추가
    return addr.rpartition("@")[2] if "@" in addr else ""


def _name(s: str) -> str:
    return " ".join(s.lower().split())


def _fold(d: str) -> str:
    return d.lower().replace("rn", "m").replace("vv", "w").replace("0", "o").replace("1", "l")


def _lev(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def judge(from_addr: str, display_name: str, reply_to: str | None, contacts: list[Contact]) -> Identity:
    frm, rt = _addr(from_addr), _addr(reply_to)
    if "@" not in frm or not _domain(frm):
        return Identity("unknown", None, None, ["보낸 주소가 올바르지 않음"])
    risky: list[str] = []
    exact = next((c for c in contacts if _addr(c.email) == frm), None)
    if exact and rt and rt != frm:
        risky.append("회신 주소가 보낸 주소와 다름")
    named = [c for c in contacts if display_name.strip() and _name(c.name) == _name(display_name)]
    if named and not any(_addr(c.email) == frm for c in named):
        risky.append("명부 이름과 같지만 주소가 다름")
    if not exact:
        d = _domain(frm)
        for c in contacts:
            r = _domain(_addr(c.email))
            if r and r != d and (_lev(d, r) <= 2 or _fold(d) == _fold(r)):
                risky.append(f"명부 도메인과 비슷한 도메인: {d}")
                break
    if not risky:
        if exact:
            return Identity("verified", exact.shipper, exact, [])
        return Identity("unknown", None, None, ["명부에 없는 보낸 사람"])
    level = "lookalike" if all(r.startswith("명부 도메인") for r in risky) else "mismatch"
    return Identity(level, None, None, risky)


def load_contacts(path: Path) -> list[Contact]:
    with open(path, newline="", encoding="utf-8") as f:
        return [Contact(**row) for row in csv.DictReader(f)]


def save_contacts(contacts: list[Contact], path: Path) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, [x.name for x in fields(Contact)])
        w.writeheader()
        w.writerows(vars(c) for c in contacts)
