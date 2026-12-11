from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from sr_validator import outputs
from sr_validator.auth import can
from sr_validator.extract.claude_cli import ExtractionResult, extract_with_claude
from sr_validator.extract.text import file_to_text
from sr_validator.pipeline import check_raw
from sr_validator.schema import Booking, Issue, ShippingRequest, get_path, set_path
from sr_validator.store import (REASON_TYPES, Case, HistoryEntry, Version,
                                _set_assignee, _set_status, _add_version, _append_history, _create_case,
                                find_case, get_case, latest_version, list_history)

SEOUL = ZoneInfo("Asia/Seoul")  # si_cutoff 문자열(타임존 없음)은 서울 현지 시각으로 본다
MAX_FILE_BYTES = 10 * 1024 * 1024
TOO_BIG_MSG = "파일이 너무 큽니다(10MB 이하)"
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
    extractor: str
    booking_no: str | None
    existing_case_id: int | None
    file_bytes: bytes | None = None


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
    # 호출한 쪽의 `with conn:` 안에서 실행된다(store 쓰기 함수는 트랜잭션을 열지 않음)
    _append_history(conn, HistoryEntry(0, "", user.username, case_id, version_no, kind, field,
                                      old, new, reason, reason_type))


def _not_completed(conn, case_id) -> None:
    if get_case(conn, case_id).status == "완료":
        raise ValueError("완료된 건입니다. 새 버전을 등록하면 다시 검토할 수 있습니다")


def _need_aware(now: datetime) -> None:
    if now.tzinfo is None:
        raise ValueError("now는 타임존이 있는 시각이어야 합니다")


def prepare_registration(path: Path, user, extractor=extract_with_claude, *, conn,
                         extractor_name: str | None = None) -> Pending:
    """파일 읽기·추출만 한다(DB 쓰기 없음). 같은 부킹번호 건이 있으면 existing_case_id로 알려 준다."""
    _require(user, "register")
    path = Path(path)
    if path.exists() and path.stat().st_size > MAX_FILE_BYTES:  # 없는 파일은 file_to_text가 형식 오류로 알린다
        raise ValueError(TOO_BIG_MSG)
    text = file_to_text(path)
    data = path.read_bytes()
    ext = extractor(text)
    booking_no = check_raw(ext.raw, {})[0].booking_no
    existing = find_case(conn, booking_no) if booking_no else None
    f = getattr(extractor, "func", extractor)  # functools.partial 벗기기
    name = extractor_name or ("claude-cli" if f is extract_with_claude else getattr(f, "__name__", "custom"))
    return Pending(path.name, path.suffix.lower().lstrip("."), text, ext, name, booking_no,
                   existing.id if existing else None, data)


def _new_version(conn, cid, p: Pending, user, now, reason: str | None = None) -> int:
    v = _add_version(conn, cid, p.filename, p.fmt, p.text, p.extraction, p.extractor, now, p.file_bytes)
    _log(conn, user, cid, v, "new_version", new=f"v{v}", reason=reason)
    return v


def commit_registration(conn, pending: Pending, user, bookings: dict[str, Booking],
                        link: bool, now: datetime, reason: str | None = None) -> tuple[int, int]:
    _require(user, "register")
    _need_aware(now)
    # 확인(prepare)과 쓰기 사이의 경쟁은 1인 로컬 사용 전제로 따로 잠그지 않는다
    with conn:
        if link and pending.existing_case_id is not None:
            cid = pending.existing_case_id
            if get_case(conn, cid).booking_no != pending.booking_no:
                raise ValueError("부킹번호가 연결할 건과 다릅니다")
            v = _new_version(conn, cid, pending, user, now, reason)
            _set_status(conn, cid, "검토 대기")
            return cid, v
        if not pending.booking_no:
            raise ValueError("부킹번호를 읽지 못해 새 건으로 등록할 수 없습니다")
        if find_case(conn, pending.booking_no):
            raise ValueError("이미 등록된 부킹번호입니다. 새 버전으로 등록하세요")
        sr = check_raw(pending.extraction.raw, bookings)[0]
        b = bookings.get(pending.booking_no)
        cutoff = b.si_cutoff if b else (now + timedelta(hours=24)).astimezone(SEOUL).strftime("%Y-%m-%dT%H:%M")
        src = b or sr
        cid = _create_case(conn, pending.booking_no, src.vessel_voyage, src.shipper, src.pol,
                          src.pod, cutoff)
        return cid, _new_version(conn, cid, pending, user, now, reason)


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
    _not_completed(conn, case_id)
    if field == "booking_no":  # 건의 식별자: 다르면 새 버전/새 건으로 등록
        raise ValueError("부킹번호는 수정할 수 없습니다")
    if reason_type not in REASON_TYPES:
        raise ValueError(f"알 수 없는 사유 유형: {reason_type}")
    st = review_state(conn, case_id, bookings)
    try:
        get_path(st.sr.to_dict(), field)  # 스키마에 있는 경로인지
        set_path(st.raw, field, new_value)
        if isinstance(get_path(st.sr.to_dict(), field), (dict, list)):
            raise ValueError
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
    _not_completed(conn, case_id)
    st = review_state(conn, case_id, bookings)
    if not any(i.code == code and i.field == field and i.severity == "warning" for i in st.issues):
        raise ValueError("확인할 수 있는 경고가 아닙니다")
    with conn:
        _log(conn, user, case_id, st.version.version_no, "ack", field, None, code, reason)
    return review_state(conn, case_id, bookings)


def complete(conn, case_id, user, bookings, reason: str | None = None) -> None:
    _require(user, "complete")
    _not_completed(conn, case_id)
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
        _set_status(conn, case_id, "완료")


def assign(conn, case_id, assignee: str | None, user) -> None:
    _require(user, "assign")
    case = get_case(conn, case_id)
    if assignee is not None and conn.execute("SELECT 1 FROM users WHERE username=?",
                                             (assignee,)).fetchone() is None:
        raise ValueError(f"없는 사용자입니다: {assignee}")
    with conn:
        _set_assignee(conn, case_id, assignee)
        _log(conn, user, case_id, None, "assign", old=case.assignee, new=assignee)


def record_contact(conn, case_id, summary: str, user) -> None:
    _require(user, "contact")
    _not_completed(conn, case_id)
    with conn:
        _log(conn, user, case_id, None, "contact", new=summary)
        _set_status(conn, case_id, "화주 확인 중")


def time_left(case: Case, now: datetime) -> timedelta:
    _need_aware(now)
    cutoff = datetime.fromisoformat(case.si_cutoff)
    if cutoff.tzinfo is None:
        cutoff = cutoff.replace(tzinfo=SEOUL)
    return cutoff - now


def urgency(case: Case, now: datetime) -> Literal["red", "orange", "normal", "past"]:
    left = time_left(case, now)
    if left < timedelta(0):
        return "past"
    return "red" if left <= timedelta(hours=2) else "orange" if left <= timedelta(hours=6) else "normal"


def draft_email_with_claude(user, sr: ShippingRequest, issues: list[Issue], *, runner=None) -> str:
    """유료 Claude 호출이라 연락 기록과 같은 권한을 요구한다."""
    _require(user, "contact")
    return outputs.email_draft_claude(sr, issues, **({"runner": runner} if runner else {}))
