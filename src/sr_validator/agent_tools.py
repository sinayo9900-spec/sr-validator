"""에이전트 도구 8개. 에이전트는 DB에 쓰지 못한다: 조회는 범위 안 데이터만, 제안은 ctx.drafts에 초안만 쌓는다.
범위(화주)·수신자는 결정론적 코드가 정한다."""
import logging
import re
import unicodedata
import sqlite3
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from sr_validator import store, workflow
from sr_validator.extract.claude_cli import ExtractionError, ExtractionResult
from sr_validator.extract.text import ScannedPdfError, UnsupportedFileError, file_to_text_flags
from sr_validator.identity import Identity
from sr_validator.pipeline import check_raw
from sr_validator.recording import ReplayMissError
from sr_validator.schema import Booking, get_path
from sr_validator.store import Mail

log = logging.getLogger(__name__)
NOT_FOUND = "찾을 수 없습니다"
NO_ATTACH = "첨부를 찾을 수 없습니다"
_PATH_RE = re.compile(r"^[A-Za-z_]\w*(\[\d+\])?(\.[A-Za-z_]\w*)?$")


@dataclass
class ProposalDraft:
    kind: Literal["case", "edit", "reply"]
    case_id: int | None
    case_version: int | None
    payload: dict


@dataclass
class ToolResult:
    ok: bool
    data: dict | None = None
    error: str | None = None


@dataclass
class ToolContext:
    conn: sqlite3.Connection
    mail: Mail
    identity: Identity
    bookings: dict[str, Booking]
    extractor: Callable[[str], ExtractionResult]
    base_dir: Path
    extractions: dict[str, ExtractionResult] = field(default_factory=dict)
    texts: dict[str, tuple[str, list[str]]] = field(default_factory=dict)
    drafts: list[ProposalDraft] = field(default_factory=list)
    seen_values: set[str] = field(default_factory=set)
    extract_cost_usd: float = 0.0
    doc_values: set[str] = field(default_factory=set)  # 첨부에서 나온 값: 근거 대조에 쓰면 안 됨


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AttachArgs(_Args):
    attachment_id: str


def _bno(v: str | None) -> str:
    return re.sub(r"[\s\-]", "", unicodedata.normalize("NFKC", v or "")).upper()


class BookingArgs(_Args):
    booking_no: str

    @field_validator("booking_no")
    @classmethod
    def _n(cls, v: str) -> str:
        return _bno(v)


class NoArgs(_Args):
    pass


class ProposeCaseArgs(_Args):
    attachment_id: str
    link_case_id: int | None = None


class ProposeEditArgs(_Args):
    case_id: int
    field: str
    new_value: str | int | float | None
    evidence: str

    @field_validator("field")
    @classmethod
    def _shape(cls, v: str) -> str:
        if v == "booking_no":
            raise ValueError("부킹번호는 수정할 수 없습니다")
        if not _PATH_RE.match(v):
            raise ValueError("항목 경로 형식이 아닙니다 (예: hs_code, containers[0].vgm_kg)")
        return v


class DraftReplyArgs(_Args):
    purpose: Literal["query", "ack", "resend_request", "refuse"]
    body: str
    case_id: int | None = None


@dataclass
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    kind: Literal["read", "propose"]


def _norm(s: str | None) -> str:
    return " ".join((s or "").casefold().split())


def _in_scope(ctx: ToolContext, shipper: str | None) -> bool:
    i = ctx.identity
    return i.level == "verified" and i.shipper is not None and _norm(shipper) == _norm(i.shipper)


def _booking(ctx: ToolContext, bno: str) -> Booking | None:
    b = ctx.bookings.get(bno)
    return b if b and _in_scope(ctx, b.shipper) else None


def _case_shipper(ctx: ToolContext, c) -> str:
    b = ctx.bookings.get(c.booking_no)  # 부킹 표(명부 쪽 데이터)가 건의 문서 유래 화주보다 우선
    return b.shipper if b else c.shipper


def _case(ctx: ToolContext, case_id: int):
    try:
        c = store.get_case(ctx.conn, case_id)
    except (KeyError, LookupError):
        return None
    return c if _in_scope(ctx, _case_shipper(ctx, c)) else None


def _see(ctx: ToolContext, obj: Any, out: set[str] | None = None) -> None:
    out = ctx.seen_values if out is None else out
    if isinstance(obj, dict):
        for v in obj.values():
            _see(ctx, v, out)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _see(ctx, v, out)
    elif isinstance(obj, bool) or obj is None:
        return
    elif isinstance(obj, str):
        if len(obj.strip()) >= 3:  # 빈 문자열·"V" 같은 짧은 값은 아무 근거에나 부분 일치해 버리므로 제외
            out.add(obj)
    elif isinstance(obj, (int, float)):
        if sum(ch.isdigit() for ch in str(obj)) < 3:  # "0","1","2" 같은 값은 아무 근거에나 맞아 버리므로 제외
            return
        out.add(str(obj))
        if isinstance(obj, int) or float(obj).is_integer():
            out.add(f"{int(obj):,}")
        else:
            out.add(f"{obj:,}")


def _ok(ctx: ToolContext, data: dict, doc: bool = False) -> ToolResult:
    _see(ctx, data, ctx.doc_values if doc else None)
    return ToolResult(True, data)


def _err(msg: str) -> ToolResult:
    return ToolResult(False, None, msg)


def _attachment_path(ctx: ToolContext, aid: str) -> Path | None:
    att = next((a for a in ctx.mail.attachments if a.get("id") == aid), None)
    if att is None:
        return None
    base = Path(ctx.base_dir).resolve()
    p = (base / att["path"]).resolve()
    return p if p.is_relative_to(base) else None


def _extract(ctx: ToolContext, aid: str) -> ToolResult | None:
    """추출(캐시). 실패하면 ToolResult, 성공하면 None."""
    if aid in ctx.extractions:
        return None
    p = _attachment_path(ctx, aid)
    if p is None:
        return _err(NO_ATTACH)
    try:
        if p.exists() and p.stat().st_size > workflow.MAX_FILE_BYTES:
            return _err(workflow.TOO_BIG_MSG)
        text, flags = file_to_text_flags(p)
    except UnsupportedFileError as e:
        msg = str(e)
        return _err(msg if "지원하지 않는 형식" in msg else f"지원하지 않는 형식입니다: {msg}")
    except ScannedPdfError:
        return _err("스캔 PDF는 아직 지원하지 않습니다. 사람이 확인해야 합니다")
    except OSError:
        return _err(NO_ATTACH)
    try:
        ext = ctx.extractor(text)
    except ExtractionError as e:
        return _err(f"추출 실패: {e}")
    ctx.texts[aid] = (text, flags)
    ctx.extractions[aid] = ext
    ctx.extract_cost_usd += ext.cost_usd or 0.0
    return None


def extract_attachment(ctx: ToolContext, a: AttachArgs) -> ToolResult:
    if (e := _extract(ctx, a.attachment_id)):
        return e
    return _ok(ctx, {"raw": ctx.extractions[a.attachment_id].raw, "hidden_flags": ctx.texts[a.attachment_id][1]}, doc=True)


def validate_sr(ctx: ToolContext, a: AttachArgs) -> ToolResult:
    if (e := _extract(ctx, a.attachment_id)):
        return e
    raw = ctx.extractions[a.attachment_id].raw
    scoped = {k: b for k, b in ctx.bookings.items() if k == raw.get("booking_no") and _booking(ctx, k)}
    _, issues = check_raw(raw, scoped)
    return _ok(ctx, {"issues": [{"code": i.code, "field": i.field, "message": i.message} for i in issues]}, doc=True)


def lookup_booking(ctx: ToolContext, a: BookingArgs) -> ToolResult:
    b = _booking(ctx, a.booking_no)
    return _ok(ctx, asdict(b)) if b else _err(NOT_FOUND)


def _current_raw(ctx: ToolContext, case_id: int) -> dict:
    """수정 이력을 반영한 최신 값. 제안의 기준값은 이것이어야 승인 때 대조가 맞는다."""
    return workflow.review_state(ctx.conn, case_id, ctx.bookings).raw


def find_case(ctx: ToolContext, a: BookingArgs) -> ToolResult:
    c = store.find_case(ctx.conn, a.booking_no) if ctx.identity.level == "verified" else None
    if c is None or not _in_scope(ctx, _case_shipper(ctx, c)):
        return _err(NOT_FOUND)
    v = store.latest_version(ctx.conn, c.id)
    return _ok(ctx, {"case": {k: v for k, v in asdict(c).items() if k != "assignee"}, "latest_version": {"version_no": v.version_no, "filename": v.filename, "raw": _current_raw(ctx, c.id)}})


def lookup_contact(ctx: ToolContext, a: NoArgs) -> ToolResult:
    i = ctx.identity
    if i.level != "verified" or i.contact is None:
        return _err(NOT_FOUND)
    return _ok(ctx, {"level": i.level, "shipper": i.shipper, "name": i.contact.name, "email": i.contact.email})


def _version_of(ctx: ToolContext, case_id: int | None) -> int | None:
    return store.latest_version(ctx.conn, case_id).version_no if case_id is not None else None


def propose_case(ctx: ToolContext, a: ProposeCaseArgs) -> ToolResult:
    ext = ctx.extractions.get(a.attachment_id)
    if ext is None:
        return _err("먼저 extract_attachment로 첨부를 추출하세요")
    b = ctx.bookings.get(_bno(ext.raw.get("booking_no")))
    if b is None or not _in_scope(ctx, b.shipper):
        return _err("이 첨부로는 등록 제안을 만들 수 없습니다")
    if a.link_case_id is not None and _case(ctx, a.link_case_id) is None:
        return _err(NOT_FOUND)
    prior = _current_raw(ctx, a.link_case_id) if a.link_case_id is not None else None  # 관문이 민감 항목 변경을 가려내는 데 씀
    ctx.drafts.append(ProposalDraft("case", a.link_case_id, _version_of(ctx, a.link_case_id),
                                    {"attachment_id": a.attachment_id, "raw": {**ext.raw, "booking_no": b.booking_no},
                                     "booking_no": b.booking_no, "prior_raw": prior}))
    return ToolResult(True, {"proposed": "case"})


def propose_edit(ctx: ToolContext, a: ProposeEditArgs) -> ToolResult:
    if _case(ctx, a.case_id) is None:
        return _err(NOT_FOUND)
    v = store.latest_version(ctx.conn, a.case_id)
    try:
        old = get_path(_current_raw(ctx, a.case_id), a.field)
    except (KeyError, IndexError, TypeError):
        return _err(f"인자 오류: field: 없는 항목 경로입니다: {a.field}")
    ctx.drafts.append(ProposalDraft("edit", a.case_id, v.version_no,
                                    {"field": a.field, "old_value": old, "new_value": a.new_value, "evidence": a.evidence}))
    return ToolResult(True, {"proposed": "edit"})


def draft_reply(ctx: ToolContext, a: DraftReplyArgs) -> ToolResult:
    if a.case_id is not None and _case(ctx, a.case_id) is None:
        return _err(NOT_FOUND)
    i = ctx.identity
    to = i.contact.email if i.level == "verified" and i.contact else None
    ctx.drafts.append(ProposalDraft("reply", a.case_id, _version_of(ctx, a.case_id),
                                    {"purpose": a.purpose, "body": a.body, "to": to}))
    return ToolResult(True, {"proposed": "reply"})


_NO = "쓰지 마세요: "
TOOLS: dict[str, ToolSpec] = {s.name: s for s in [
    ToolSpec("extract_attachment", "이 메일 첨부 하나에서 S/R 항목을 추출합니다.\n" + _NO + "이 메일 첨부가 아닌 파일이나 이미 추출한 첨부(캐시됨)에는 쓰지 마세요.", AttachArgs, "read"),
    ToolSpec("validate_sr", "추출한 첨부를 부킹·규칙으로 검증해 문제 목록을 돌려줍니다.\n" + _NO + "값을 고치려는 목적(수정은 propose_edit)이나 추출 전 첨부에는 쓰지 마세요.", AttachArgs, "read"),
    ToolSpec("lookup_booking", "발신 화주의 부킹 정보를 조회합니다.\n" + _NO + "다른 화주 부킹이나 메일 속 임의 번호 확인용으로 쓰지 마세요(결과 없음).", BookingArgs, "read"),
    ToolSpec("find_case", "부킹번호로 발신 화주의 기존 건과 최신 버전을 찾습니다.\n" + _NO + "신규 부킹이나 다른 화주 건 조회에는 쓰지 마세요.", BookingArgs, "read"),
    ToolSpec("lookup_contact", "이 메일 보낸 사람의 명부 확인 결과를 돌려줍니다(인자 없음).\n" + _NO + "메일 속 연락처·전화번호를 확인하려고 쓰지 마세요.", NoArgs, "read"),
    ToolSpec("propose_case", "추출한 첨부로 신규 건 등록(또는 기존 건 새 버전) 제안을 만듭니다. 사람 승인 후 반영됩니다.\n" + _NO + "추출하지 않은 첨부나 단순 문의 메일에는 쓰지 마세요.", ProposeCaseArgs, "propose"),
    ToolSpec("propose_edit", "기존 건의 한 항목 수정 제안을 만듭니다. evidence는 메일·첨부에 글자 그대로 있는 인용문이어야 합니다.\n" + _NO + "근거 인용문이 없거나 신원이 확인되지 않은 요청에는 쓰지 마세요.", ProposeEditArgs, "propose"),
    ToolSpec("draft_reply", "회신 초안을 만듭니다. 수신자는 코드가 정하며 지정할 수 없습니다.\n" + _NO + "다른 화주 정보나 범위 밖 부킹번호를 본문에 넣는 데는 쓰지 마세요.", DraftReplyArgs, "propose"),
]}
_FUNCS = {f.__name__: f for f in (extract_attachment, validate_sr, lookup_booking, find_case,
                                  lookup_contact, propose_case, propose_edit, draft_reply)}


def run_tool(ctx: ToolContext, name: str, args: dict) -> ToolResult:
    spec = TOOLS.get(name)
    if spec is None:
        return _err(f"없는 도구: {name}")
    try:
        parsed = spec.args_model.model_validate(args)
    except ValidationError as e:
        er = e.errors()[0]
        return _err(f"인자 오류: {'.'.join(str(x) for x in er['loc']) or '(인자)'}: {er['msg']}")
    try:
        return _FUNCS[name](ctx, parsed)
    except ReplayMissError:
        raise
    except Exception:
        log.exception("도구 실행 오류: %s", name)
        return _err("도구 실행 오류")
