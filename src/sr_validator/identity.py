"""화주 명부와 보낸 사람 신원 판정. 보안 판단은 전부 이 결정적 코드가 한다."""
import csv
from dataclasses import dataclass, fields
from email.utils import getaddresses, parseaddr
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
    risky: list[tuple[str, str]] = []  # (kind, 이유)
    exact = next((c for c in contacts if _addr(c.email) == frm), None)
    if reply_to and reply_to.strip():
        rts = [a.strip().lower() for _, a in getaddresses([reply_to])]
        if not rts or any(a != frm for a in rts):  # 깨졌거나 여러 개면 불일치
            risky.append(("mismatch", "회신 주소가 보낸 주소와 다름"))
    # 인자로 받은 이름과 From 헤더 속 이름을 모두 검사(어느 쪽으로 사칭해도 잡히게)
    for name in {(display_name or "").strip(), parseaddr(from_addr)[0].strip()} - {""}:
        named = [c for c in contacts if _name(c.name) == _name(name)]
        if named and not any(_addr(c.email) == frm for c in named):
            risky.append(("mismatch", "명부 이름과 같지만 주소가 다름"))
        shown = _addr(name)
        if shown != frm and any(_addr(c.email) == shown for c in contacts):
            risky.append(("mismatch", "표시 이름에 명부 주소"))
    if not exact:
        d = _domain(frm)
        for c in contacts:
            r = _domain(_addr(c.email))
            if r and r != d and (_lev(d, r) <= 2 or _fold(d) == _fold(r)):
                risky.append(("lookalike", f"명부 도메인과 비슷한 도메인: {d}"))
                break
    if not risky:
        if exact:
            return Identity("verified", exact.shipper, exact, [])
        return Identity("unknown", None, None, ["명부에 없는 보낸 사람"])
    level = "mismatch" if any(k == "mismatch" for k, _ in risky) else "lookalike"
    return Identity(level, None, None, [t for _, t in risky])


def load_contacts(path: Path) -> list[Contact]:
    with open(path, newline="", encoding="utf-8-sig") as f:  # Excel BOM
        r = csv.DictReader(f)
        if r.fieldnames != [x.name for x in fields(Contact)]:
            raise ValueError("명부 CSV 열은 shipper,name,email,phone,verified_on")
        return [Contact(**row) for row in r]


def save_contacts(contacts: list[Contact], path: Path) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, [x.name for x in fields(Contact)])
        w.writeheader()
        w.writerows(vars(c) for c in contacts)
