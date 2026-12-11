from datetime import UTC, datetime

import streamlit as st

from sr_validator import intake, store
from sr_validator import ui_common as ui
from sr_validator.auth import can
from sr_validator.gate import mask_pii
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
    except ERRORS as e:
        st.error(ui.md_escape(e))
    else:
        st.session_state["approval_flash"] = done
        st.rerun()


def roster_contact(mail, ident):
    if ident.contact:
        return ident.contact
    return next((c for c in store.list_contacts(conn) if c.email.lower() == mail.from_addr.lower()), None)


for p in pending:
    mail = store.get_mail(conn, p.mail_id)
    ident = ui.identity(conn, mail)
    pl = p.payload
    with st.container(border=True):
        st.markdown(f"**제안 #{p.id} · {KINDS.get(p.kind, p.kind)}** · 등급 {p.tier}")
        st.text(f"제목: {mail.subject}")
        st.text(f"보낸 사람: {mail.display_name} <{mail.from_addr}>  {ui.BADGES[ident.level]}")
        if ident.level != "verified":
            st.warning(ui.UNVERIFIED_NOTE)
        gate = p.gate or {}
        for r in gate.get("reasons", []):
            st.text(f"관문: {r}")
        for b in gate.get("badges", []):
            st.text(f"배지: {b}")
        if p.kind == "edit":
            st.text(f"{pl.get('field')}: {pl.get('old_value')} → {pl.get('new_value')}")
            st.text(f"근거 인용: {pl.get('evidence')}")
        elif p.kind == "case":
            st.text(f"신규 건: {pl.get('booking_no')} ({pl.get('filename')})")  # file_b64·첨부 텍스트는 싣지 않는다
        else:
            body = mask_pii(pl.get("body") or "", allow)
            st.text(f"받는 사람: {pl.get('to') or '(없음)'}\n목적: {pl.get('purpose')}")
            st.text(body)
            if pl.get("to"):
                st.link_button("메일 작성(mailto)", mailto_link(pl["to"], f"Re: {mail.subject or ''}", body))
        # 원문 메일: NFKC로 정규화·개인정보 가림·근거 인용 형광펜(이스케이프는 highlight가 한다)
        evid = [pl["evidence"]] if p.kind == "edit" and pl.get("evidence") else []
        with st.expander("원문 메일"):
            st.markdown(f"<div style='white-space:pre-wrap;font-size:13px'>{evidence_html(mail.body, evid, allow)}</div>",
                        unsafe_allow_html=True)
        run = conn.execute("SELECT summary FROM agent_runs WHERE run_id=?", (p.run_id,)).fetchone()
        if run and run[0]:
            st.text(f"에이전트 요약: {run[0]}")
        with st.expander("실행 기록 보기"):
            ui.run_log(conn, p.run_id)

        phone_ok = True
        if p.needs_phone:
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
