import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from sr_validator.auth import can
from sr_validator.extract.claude_cli import ExtractionResult, extract_with_claude
from sr_validator.extract.text import file_to_text
from sr_validator.pipeline import check_raw
from sr_validator.schema import Booking, Issue, ShippingRequest, get_path, set_path
from sr_validator.store import (REASON_TYPES, Case, HistoryEntry, Version, _utc_iso,
                                find_case, get_case, latest_version, list_history)

SEOUL = ZoneInfo("Asia/Seoul")  # si_cutoff 문자열(타임존 없음)은 서울 현지 시각으로 본다
_DENIED = {"register": "등록", "edit": "수정", "ack": "확인", "complete": "완료 처리",
           "assign": "배정", "contact": "연락 기록"}


class IncompleteError(Exception):
    pass


@dataclass
class Pending:
    filename: str
    fmt: str
    text: str
    extraction: ExtractionResult
    booking_no: str | None
    existing_case_id: int | None


@dataclass
class ReviewState:
    case: Case
    version: Version
    raw: dict
    sr: ShippingRequest
    issues: list[Issue]
    acked: dict[tuple[str, str], HistoryEntry]
    edits: dict[str, HistoryEntry]
    unresolved: list[Issue]


def _require(user, action: str) -> None:
    if not can(user.role, action):
        raise PermissionError(f"{_DENIED[action]} 권한이 없습니다")


def _log(conn, user, case_id, version_no, kind, field=None, old=None, new=None,
         reason=None, reason_type=None) -> None:
    # 호출한 쪽의 `with conn:` 안에서 실행되도록 commit하지 않는다
    conn.execute(
        "INSERT INTO history(username,case_id,version_no,kind,field,old_value,new_value,reason,"
        "reason_type) VALUES (?,?,?,?,?,?,?,?,?)",
        (user.username, case_id, version_no, kind, field, old, new, reason, reason_type))


def _insert_version(conn, case_id, p: Pending, now) -> int:

    n = conn.execute("SELECT COALESCE(MAX(version_no),0)+1 FROM versions WHERE case_id=?",
                     (case_id,)).fetchone()[0]
    e = p.extraction
    conn.execute(
        "INSERT INTO versions(case_id,version_no,filename,fmt,text,raw_json,extractor,cost_usd,"
        "seconds,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (case_id, n, p.filename, p.fmt, p.text, json.dumps(e.raw, ensure_ascii=False),
         "claude-cli", e.cost_usd, e.seconds, _utc_iso(now)))
    return n


def prepare_registration(path: Path, user, extractor=extract_with_claude, *, conn=None) -> Pending:
    """파일 읽기·추출만 한다(DB 쓰기 없음). conn을 주면 같은 부킹번호 건을 찾아 알려 준다."""
    _require(user, "register")
    path = Path(path)
    text = file_to_text(path)
    ext = extractor(text)
    booking_no = check_raw(ext.raw, {})[0].booking_no
    existing = find_case(conn, booking_no) if conn is not None and booking_no else None
    return Pending(path.name, path.suffix.lower().lstrip("."), text, ext, booking_no,
                   existing.id if existing else None)


def commit_registration(conn, pending: Pending, user, bookings: dict[str, Booking],
                        link: bool, now: datetime) -> tuple[int, int]:
    _require(user, "register")
    with conn:
        if link and pending.existing_case_id is not None:
            cid = pending.existing_case_id
            v = _insert_version(conn, cid, pending, now)
            _log(conn, user, cid, v, "new_version", new=f"v{v}")
            conn.execute("UPDATE cases SET status='검토 대기' WHERE id=?", (cid,))
            return cid, v
        if not pending.booking_no:
            raise ValueError("부킹번호를 읽지 못해 새 건으로 등록할 수 없습니다")
        sr = check_raw(pending.extraction.raw, bookings)[0]
        b = bookings.get(pending.booking_no)
        cutoff = b.si_cutoff if b else (now + timedelta(hours=24)).astimezone(SEOUL).strftime("%Y-%m-%dT%H:%M")
        src = b or sr
        cid = conn.execute(
            "INSERT INTO cases(booking_no,vessel_voyage,shipper,pol,pod,si_cutoff) VALUES (?,?,?,?,?,?)",
            (pending.booking_no, src.vessel_voyage, src.shipper, src.pol, src.pod, cutoff)).lastrowid
        return cid, _insert_version(conn, cid, pending, now)


def review_state(conn, case_id: int, bookings: dict[str, Booking]) -> ReviewState:
    case, version = get_case(conn, case_id), latest_version(conn, case_id)
    mine = sorted((h for h in list_history(conn, case_id) if h.version_no == version.version_no),
                  key=lambda h: h.id)
    raw, edits, acked = version.raw, {}, {}
    for h in mine:
        if h.kind == "edit":
            raw = set_path(raw, h.field, h.new_value)
            edits[h.field] = h
        elif h.kind == "ack":
            acked[(h.new_value, h.field)] = h  # new_value = 이슈 코드
    sr, issues = check_raw(raw, bookings)
    unresolved = [i for i in issues if i.severity == "error" or (i.code, i.field) not in acked]
    return ReviewState(case, version, raw, sr, issues, acked, edits, unresolved)


def edit_value(conn, case_id, field: str, new_value: str, reason: str,
               reason_type: Literal["ai_misread", "doc_error"], user, *, bookings) -> ReviewState:
    _require(user, "edit")
    if reason_type not in REASON_TYPES:
        raise ValueError(f"알 수 없는 사유 유형: {reason_type}")
    st = review_state(conn, case_id, bookings)
    try:
        get_path(st.sr.to_dict(), field)  # 스키마에 있는 경로인지
        set_path(st.raw, field, new_value)
    except (KeyError, IndexError, TypeError, ValueError) as e:
        raise ValueError(f"수정할 수 없는 항목입니다: {field}") from e
    try:
        old = get_path(st.raw, field)
    except (KeyError, IndexError, TypeError):
        old = None
    with conn:
        _log(conn, user, case_id, st.version.version_no, "edit", field,
             "" if old is None else str(old), new_value, reason, reason_type)
    return review_state(conn, case_id, bookings)


def acknowledge(conn, case_id, code: str, field: str, reason: str, user, *, bookings) -> ReviewState:
    _require(user, "ack")
    st = review_state(conn, case_id, bookings)
    if not any(i.code == code and i.field == field and i.severity == "warning" for i in st.issues):
        raise ValueError("확인할 수 있는 경고가 아닙니다")
    with conn:
        _log(conn, user, case_id, st.version.version_no, "ack", field, None, code, reason)
    return review_state(conn, case_id, bookings)


def complete(conn, case_id, user, bookings, reason: str | None = None) -> None:
    _require(user, "complete")
    st = review_state(conn, case_id, bookings)
    left = f"오류 {sum(i.severity == 'error' for i in st.unresolved)}건·미확인 경고 " \
           f"{sum(i.severity == 'warning' for i in st.unresolved)}건"
    if st.unresolved and not reason:
        raise IncompleteError(left)
    with conn:
        if st.unresolved:
            _log(conn, user, case_id, st.version.version_no, "force_complete", new=left, reason=reason)
        else:
            _log(conn, user, case_id, st.version.version_no, "complete")
        conn.execute("UPDATE cases SET status='완료' WHERE id=?", (case_id,))


def assign(conn, case_id, assignee: str | None, user) -> None:
    _require(user, "assign")
    case = get_case(conn, case_id)
    if assignee is not None and conn.execute("SELECT 1 FROM users WHERE username=?",
                                             (assignee,)).fetchone() is None:
        raise ValueError(f"없는 사용자입니다: {assignee}")
    with conn:
        conn.execute("UPDATE cases SET assignee=? WHERE id=?", (assignee, case_id))
        _log(conn, user, case_id, None, "assign", old=case.assignee, new=assignee)


def record_contact(conn, case_id, summary: str, user) -> None:
    _require(user, "contact")
    get_case(conn, case_id)
    with conn:
        _log(conn, user, case_id, None, "contact", new=summary)
        conn.execute("UPDATE cases SET status='화주 확인 중' WHERE id=?", (case_id,))


def time_left(case: Case, now: datetime) -> timedelta:
    cutoff = datetime.fromisoformat(case.si_cutoff)
    if cutoff.tzinfo is None:
        cutoff = cutoff.replace(tzinfo=SEOUL)
    return cutoff - now


def urgency(case: Case, now: datetime) -> Literal["red", "orange", "normal", "past"]:
    left = time_left(case, now)
    if left < timedelta(0):
        return "past"
    return "red" if left <= timedelta(hours=2) else "orange" if left <= timedelta(hours=6) else "normal"
