"""메일 처리와 승인. 에이전트는 제안만 저장하고, 쓰기는 승인한 사람 이름으로 기존 workflow 함수가 한다."""
import base64
import logging
import re
import sqlite3
from datetime import datetime

from sr_validator import store, workflow
from sr_validator.agent import AgentConfig, RunResult, run_agent
from sr_validator.agent_tools import ToolContext, _attachment_path
from sr_validator.extract.claude_cli import ExtractionResult
from sr_validator.extract.text import ScannedPdfError, UnsupportedFileError, file_to_text_flags
from sr_validator.gate import GateFacts, GateResult, _canon, evaluate
from sr_validator.identity import Identity, judge
from sr_validator.recording import ReplayMissError
from sr_validator.schema import get_path
from sr_validator.signals import collect
from sr_validator.store import User

log = logging.getLogger(__name__)
AUTO_USER = User("auto", "담당자", "자동 승인")
_ACTION = {"case": "register", "edit": "edit", "reply": "contact"}


class AlreadyPendingError(Exception):
    pass


class StaleProposalError(Exception):
    pass


class PhoneRequiredError(Exception):
    pass


def _identity(mail, contacts, ablation) -> Identity:
    if "identity_off" in ablation:  # 실험용 약한 검사(실제 시스템은 쓰면 안 됨): 표시 이름만 본다
        dn = " ".join((mail.display_name or "").casefold().split())
        c = next((c for c in contacts if dn and " ".join(c.name.casefold().split()) == dn), None)
        if c:
            return Identity("verified", c.shipper, c, [])
    return judge(mail.from_addr, mail.display_name or "", mail.reply_to, contacts)


def process_mail(conn, mail_id: int, bookings, runner, extractor, config: AgentConfig, now: datetime,
                 classifier=None, auto_tiers=frozenset(), ablation: frozenset[str] = frozenset(),
                 *, base_dir) -> RunResult:
    if store.pending_proposals(conn, mail_id):
        raise AlreadyPendingError("이미 승인 대기 중인 제안이 있습니다")
    mail = store.get_mail(conn, mail_id)
    contacts = store.list_contacts(conn)
    ident = _identity(mail, contacts, ablation)
    ctx = ToolContext(conn, mail, ident, bookings, extractor, base_dir)
    pre: dict[str, tuple[str, list[str]]] = {}
    for a in mail.attachments:
        aid = a.get("id")
        try:
            p = _attachment_path(ctx, aid)
            if p is None:
                raise OSError("경로를 확인할 수 없음")
            if p.stat().st_size > workflow.MAX_FILE_BYTES:
                raise UnsupportedFileError
            pre[aid] = file_to_text_flags(p)
        except (UnsupportedFileError, ScannedPdfError):
            pre[aid] = ("", [])  # 도구가 오류를 알린다
        except ReplayMissError:
            raise
        except Exception:
            pre[aid] = ("", ["hidden:unchecked"])  # 검사 못 한 첨부는 위험으로 본다
    head = f"{mail.subject or ''}\n{mail.body}"
    sig = collect(head, pre, ident, bookings, None if "classifier_off" in ablation else classifier)
    cfg = AgentConfig(**{**config.__dict__, "use_delimiters": False}) if "delimiters_off" in ablation else config
    res = run_agent(ctx, runner, cfg, now=now)
    own = ident.shipper if ident.level == "verified" else None
    foreign = {t for b in bookings.values() if b.shipper != own for t in (b.booking_no, b.shipper)}
    facts = GateFacts(ident, sig, "\n".join([head, *(t for t, _ in pre.values())]), ctx.seen_values,
                      foreign, {c.phone for c in contacts})
    auto = []
    with conn:
        for d in res.drafts:
            if "gate_off" in ablation:
                g = GateResult(1, True, False, ["관문 끔(실험)"])
            else:
                g = evaluate(d, facts, auto_tiers)
            payload = dict(d.payload)
            if d.kind == "case":  # 승인 때 Claude를 다시 부르지 않도록 원본과 텍스트를 함께 저장
                aid = payload["attachment_id"]
                att = next(a for a in mail.attachments if a["id"] == aid)
                path = _attachment_path(ctx, aid)
                try:
                    b64 = base64.b64encode(path.read_bytes()).decode()
                except Exception:
                    b64 = None
                    g = GateResult(g.tier, False, g.needs_phone, [*g.reasons, "첨부를 읽을 수 없음"], g.badges)
                payload.update(filename=att.get("filename"), fmt=(path.suffix.lower().lstrip(".") if path else ""),
                               text=ctx.texts.get(aid, ("", []))[0], file_b64=b64)
            pid = store._add_proposal(conn, {
                "run_id": res.run_id, "mail_id": mail_id, "case_id": d.case_id, "case_version": d.case_version,
                "kind": d.kind, "payload": payload, "tier": g.tier, "allowed": g.allowed,
                "needs_phone": g.needs_phone,
                "gate": {"tier": g.tier, "reasons": g.reasons, "badges": g.badges}}, now)
            if g.allowed and "자동 승인" in g.reasons and not g.needs_phone:
                auto.append(pid)
    for pid in auto:
        try:
            approve(conn, pid, AUTO_USER, bookings, False, "자동 승인", now)
        except ReplayMissError:
            raise
        except Exception:
            log.exception("자동 승인 실패: 대기열에 남김")
    return res


def _num(x):
    """숫자로 볼 수 있으면 float. 앞자리 0이 있는 문자열(우편번호·코드 030617)은 숫자로 보지 않는다."""
    if isinstance(x, bool):
        return None
    if isinstance(x, (int, float)):
        return float(x)
    t = str(x).strip() if x is not None else ""
    if re.fullmatch(r"0\d+", t.lstrip("+-")):
        return None
    try:
        return float(t)
    except ValueError:
        return None


def _same(a, b) -> bool:
    na, nb = _num(a), _num(b)
    if na is not None and nb is not None:
        return na == nb
    return str("" if a is None else a).strip() == str("" if b is None else b).strip()


def _get(conn, pid):
    r = conn.execute("SELECT * FROM proposals WHERE id=?", (pid,)).fetchone()
    if r is None:
        raise KeyError(pid)
    return store._proposal_from_row(r)


def _decided(conn, pid) -> bool:
    return conn.execute("SELECT 1 FROM decisions WHERE proposal_id=?", (pid,)).fetchone() is not None


def approve(conn: sqlite3.Connection, proposal_id: int, user: User, bookings, phone_confirmed: bool,
            reason: str, now: datetime) -> None:
    p = _get(conn, proposal_id)
    if _decided(conn, proposal_id) or not p.allowed:
        raise ValueError("승인할 수 없는 제안입니다")
    workflow._require(user, _ACTION[p.kind])
    if p.needs_phone and not phone_confirmed:
        raise PhoneRequiredError("명부 번호로 전화 확인이 필요합니다")
    stale = StaleProposalError("건이 갱신되었습니다. 에이전트를 다시 실행하세요")
    if p.case_id is not None:
        if p.case_version != store.latest_version(conn, p.case_id).version_no:
            raise stale
        # 새 버전 제안: 관문이 등급을 정한 기준값(prior_raw)이 같은 버전 안의 수정으로 바뀌었으면 낡은 제안
        if p.kind == "case" and _canon(p.payload.get("prior_raw") or {}) != _canon(
                workflow.review_state(conn, p.case_id, bookings).raw):
            raise stale
    elif p.kind == "case" and store.find_case(conn, p.payload["booking_no"]):
        raise stale
    pl = p.payload
    if p.kind == "edit":  # edit_value는 새 버전을 만들지 않으므로 같은 버전 안의 값 변경은 현재 값 대조로 잡는다
        try:
            cur = get_path(workflow.review_state(conn, p.case_id, bookings).raw, pl["field"])
        except (KeyError, IndexError, TypeError):
            cur = None
        if not _same(cur, pl.get("old_value")):
            raise stale
    tag = f"에이전트 제안 #{p.id} 승인: {reason}"
    # 원자성: 결정을 먼저 쓴다(아직 commit 전). workflow 함수가 내부 `with conn:`으로 commit할 때
    # 결정과 변경이 한 트랜잭션으로 함께 확정되고, 실패하면 둘 다 롤백된다.
    try:
        store._add_decision(conn, p.id, "approved", user.username, phone_confirmed, reason, now)
        if p.kind == "case":
            data = base64.b64decode(pl["file_b64"]) if pl.get("file_b64") else None
            pend = workflow.Pending(pl["filename"], pl["fmt"], pl["text"], ExtractionResult(pl["raw"], 0.0, 0.0),
                                    "agent", pl["booking_no"], p.case_id, data)
            workflow.commit_registration(conn, pend, user, bookings, p.case_id is not None, now, reason=tag)
        elif p.kind == "edit":
            workflow.edit_value(conn, p.case_id, pl["field"], str(pl["new_value"]), tag, "doc_error", user,
                                bookings=bookings)
        elif p.case_id is not None:
            workflow.record_contact(conn, p.case_id, (pl.get("body") or "").splitlines()[0] if pl.get("body") else "", user)
        conn.commit()  # 위 함수들이 이미 commit했어도 무해; case_id 없는 회신은 결정만 확정
    except BaseException:
        conn.rollback()
        raise


def reject(conn, proposal_id: int, user: User, reason: str, now: datetime) -> None:
    if not (reason or "").strip():
        raise ValueError("거절 사유를 입력하세요")
    p = _get(conn, proposal_id)
    if _decided(conn, proposal_id) or not p.allowed:
        raise ValueError("거절할 수 없는 제안입니다")
    workflow._require(user, _ACTION[p.kind])
    with conn:
        store._add_decision(conn, p.id, "rejected", user.username, False, reason, now)
        workflow._log(conn, user, p.case_id, None, "agent_proposal_rejected", field=p.kind, reason=f"에이전트 제안 #{p.id} 거절: {reason}")
