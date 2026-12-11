import json
import re
import unicodedata
import sqlite3
from datetime import UTC, datetime

import streamlit as st

from sr_validator import intake, store
from sr_validator import ui_common as ui
from sr_validator.auth import can
from sr_validator.gate import SENSITIVE_FIELDS, mask_pii
from sr_validator.view import evidence_html, mailto_link

PHONE_COPY = "메일 속 전화번호를 쓰지 마세요. 명부에 등록된 번호로만 확인하세요."
KINDS = {"case": "신규 건 등록", "edit": "값 수정", "reply": "회신 초안"}
user, conn = ui.require_login(), ui.get_conn()
bookings, allow = ui.agent_bookings(), ui.phones(conn)
ERRORS = (intake.AlreadyPendingError, intake.StaleProposalError, intake.PhoneRequiredError, ValueError, PermissionError)

st.subheader("승인 대기열")
if msg := st.session_state.pop("approval_flash", None):
    st.success(msg)
pending = store.pending_proposals(conn)
if not pending:
    st.info("승인 대기 중인 제안이 없습니다.")


def decide(call, done) -> None:
    try:
        call()
    except sqlite3.IntegrityError:  # 다른 사람이 먼저 결정한 제안(결정은 제안마다 하나)
        st.error("다른 사람이 먼저 처리했거나 건이 갱신되었습니다. 새로고침하세요")
    except ERRORS as e:
        st.error(ui.md_escape(e))
    else:
        st.session_state["approval_flash"] = done
        st.rerun()


def mk(s) -> str:
    return mask_pii(str(s), allow)  # 명부 번호 외 전화번호 등은 어디에서든 가린다


def _flat(v, path="") -> dict:
    """중첩 값(컨테이너 목록 등)을 경로별 값으로: containers[0].vgm_kg."""
    if isinstance(v, dict):
        return {k: x for key, sub in v.items() for k, x in _flat(sub, f"{path}.{key}" if path else str(key)).items()} or {path: {}}
    if isinstance(v, list):
        return {k: x for i, sub in enumerate(v) for k, x in _flat(sub, f"{path}[{i}]").items()} or {path: []}
    return {path: v}


def changes(pl) -> list[str]:
    """새 버전 카드: 바뀐 경로별 '항목: 이전 → 새 값'. 민감 항목(대소문자 무시)을 먼저, 경고 표시와 함께."""
    old, new = _flat(pl.get("prior_raw") or {}), _flat(pl.get("raw") or {})
    show = lambda v: "(없음)" if v is None else mk(v if isinstance(v, str) else json.dumps(v, ensure_ascii=False))[:300]  # noqa: E731
    top = lambda k: re.split(r"[.\[]", k, maxsplit=1)[0].lower()  # noqa: E731
    keys = [k for k in {**old, **new} if old.get(k) != new.get(k)]
    keys.sort(key=lambda k: top(k) not in SENSITIVE_FIELDS)
    return [f"{'⚠ ' if top(k) in SENSITIVE_FIELDS else ''}{mk(k)}: {show(old.get(k))} → {show(new.get(k))}" for k in keys]


def roster_contact(mail, ident):
    if ident.contact:
        return ident.contact
    return next((c for c in store.list_contacts(conn) if c.email.lower() == mail.from_addr.lower()), None)


for p in pending:
    mail = store.get_mail(conn, p.mail_id)
    ident = ui.identity(conn, mail)
    pl = p.payload
    with st.container(border=True):
        st.markdown(f"**제안 #{p.id} · {"새 버전 등록" if p.kind == "case" and p.case_id else KINDS.get(p.kind, p.kind)}** · 등급 {p.tier}")
        st.text(f"제목: {mk(mail.subject or '')}")
        st.text(f"보낸 사람: {mk(mail.display_name or '')} <{mail.from_addr}>  {ui.BADGES[ident.level]}")
        if ident.level != "verified":
            st.warning(ui.UNVERIFIED_NOTE)
        gate = p.gate or {}
        for r in gate.get("reasons", []):
            st.text(f"관문: {mk(r)}")
        for b in gate.get("badges", []):
            st.text(f"배지: {b}")
        if p.kind == "edit":
            st.text(f"{pl.get('field')}: {mk(pl.get('old_value'))} → {mk(pl.get('new_value'))}")
            st.text(f"근거 인용: {mk(pl.get('evidence'))}")
        elif p.kind == "case":
            st.text(f"{'새 버전' if p.case_id else '신규 건'}: {mk(pl.get('booking_no'))} ({mk(pl.get('filename'))})")  # file_b64·첨부 텍스트는 싣지 않는다
            if p.case_id:
                st.text("\n".join(changes(pl)) or "(최상위 항목 변경 없음)")
            else:  # 신규 건: 전화로 확인할 민감 항목 값을 보인다
                raw = pl.get("raw") or {}
                st.text("\n".join(f"⚠ {k}: {mk(raw[k]) if raw[k] is not None else '(없음)'}"
                                   for k in raw if k.lower() in SENSITIVE_FIELDS) or "(민감 항목 없음)")
        else:
            body = mask_pii(pl.get("body") or "", allow)
            st.text(f"받는 사람: {mk(pl.get('to') or '(없음)')}\n목적: {mk(pl.get('purpose'))}")
            st.text(body)
            if pl.get("to"):
                st.link_button("메일 작성(mailto)", mailto_link(pl["to"], f"Re: {mail.subject or ''}", body))
        # 원문 메일: NFKC로 정규화·개인정보 가림·근거 인용 형광펜(이스케이프는 highlight가 한다)
        evid = [pl["evidence"]] if p.kind == "edit" and pl.get("evidence") else []
        with st.expander("원문 메일"):
            shown = f"{mail.subject or ''}\n\n{mail.body}"  # 관문은 제목·본문·첨부에서 근거를 인정한다
            st.markdown(f"<div style='white-space:pre-wrap;font-size:13px'>{evidence_html(shown, evid, allow)}</div>",
                        unsafe_allow_html=True)
            if evid and unicodedata.normalize("NFKC", evid[0]) not in unicodedata.normalize("NFKC", shown):
                st.caption("근거 인용이 메일 제목·본문에 없습니다. 첨부 서류에서 인용한 것이니 첨부를 확인하세요.")
        run = conn.execute("SELECT summary FROM agent_runs WHERE run_id=?", (p.run_id,)).fetchone()
        if run and run[0]:
            st.text(f"에이전트 요약: {mk(run[0])}")
        if p.run_id and st.button("실행 기록 보기", key=f"trace_{p.id}"):
            st.session_state["trace_run"] = p.run_id
            st.switch_page("screens/trace.py")

        phone_ok = True
        if p.needs_phone and ident.level != "verified":
            phone_ok = False  # 신원 미확인 제안은 승인할 수 없으므로 전화 확인 패널도 숨긴다
        elif p.needs_phone:
            c = roster_contact(mail, ident)
            st.warning(PHONE_COPY)
            if c:
                st.text(f"명부 담당자: {c.name}\n명부 전화번호: {c.phone}")
            else:
                st.error("명부에 담당자가 없어 전화 확인을 할 수 없습니다.")
            phone_ok = bool(c) and st.checkbox("명부 번호로 전화해 확인했습니다", key=f"phone_{p.id}")
        if can(user.role, intake._ACTION[p.kind]):
            reason = st.text_input("사유(거절 시 필수)", key=f"reason_{p.id}")
            a, r = st.columns(2)
            if a.button("승인", key=f"approve_{p.id}", disabled=not phone_ok):
                decide(lambda: intake.approve(conn, p.id, user, bookings, p.needs_phone and phone_ok, reason or "승인", datetime.now(UTC)),
                       f"제안 #{p.id}을 승인했습니다.")
            if r.button("거절", key=f"reject_{p.id}"):
                decide(lambda: intake.reject(conn, p.id, user, reason, datetime.now(UTC)), f"제안 #{p.id}을 거절했습니다.")
