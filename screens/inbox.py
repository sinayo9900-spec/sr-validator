import functools
from datetime import UTC, datetime

import streamlit as st

from sr_validator import intake
from sr_validator import store
from sr_validator import ui_common as ui
from sr_validator.agent import AgentConfig
from sr_validator.auth import can
from sr_validator.extract.claude_cli import ExtractionError, extract_with_claude
from sr_validator.gate import mask_pii
from sr_validator.recording import ReplayMissError
from sr_validator.signals import injection_rules

user, conn = ui.require_login(), ui.get_conn()
mails = store.list_mails(conn)
allow = ui.phones(conn)
CATS = {"new_sr": "신규 S/R", "correction": "정정", "reply": "회신", "inquiry": "문의", "suspicious": "의심", "out_of_scope": "범위 밖"}


def last_run(mid):
    r = conn.execute("SELECT * FROM agent_runs WHERE mail_id=? ORDER BY rowid DESC LIMIT 1", (mid,)).fetchone()
    return dict(r) if r else None


def status(mid, run) -> str:
    if store.pending_proposals(conn, mid):
        return "승인 대기"
    if run is None:
        return "미처리"
    if run["status"] == "handoff":
        return mask_pii(run["summary"], allow) if run["summary"] else "사람에게 넘김"  # 제안 없음: 넘긴 이유를 그대로 보인다
    if run["status"] == "error":
        return f"오류: {mask_pii(run['summary'] or '', allow)}"
    return "처리됨"


def _why(e) -> str:
    """예외 종류별 한국어 안내(영어 예외 이름을 보이지 않는다)."""
    if isinstance(e, ExtractionError):
        return f"첨부 추출 실패: {e}"
    if isinstance(e, KeyError):
        return "필요한 데이터(메일·부킹·첨부)를 찾지 못했습니다"
    if isinstance(e, OSError):
        return "파일을 읽거나 Claude를 실행하지 못했습니다"
    return f"입력 값이 올바르지 않습니다: {e}"


def run_agent(ids) -> None:
    errors = []
    runner = ui.AGENT_RUNNER
    bar = st.progress(0.0) if len(ids) > 1 else None
    for i, mid in enumerate(ids):
        if bar:
            bar.progress(i / len(ids), text=f"{i + 1}/{len(ids)}번째 메일 처리 중")
        try:
            intake.process_mail(conn, mid, ui.agent_bookings(), runner, functools.partial(extract_with_claude, runner=runner),
                                AgentConfig(), datetime.now(UTC), ui.injection_classifier(), base_dir=ui.MAIL_BASE)
        except intake.AlreadyPendingError as e:
            errors.append(f"메일 #{mid}: {e}")
        except ReplayMissError:
            raise
        except (ExtractionError, OSError, ValueError, KeyError) as e:
            errors.append(f"메일 #{mid}: 실행하지 못했습니다 — {_why(e)}")
    st.session_state["run_errors"] = errors  # 다시 그린 뒤에도 보이게


runs = {m.id: last_run(m.id) for m in mails}
rows = []
for m in mails:
    run, n = runs[m.id], conn.execute("SELECT COUNT(*) FROM proposals WHERE mail_id=?", (m.id,)).fetchone()[0]
    badges = {b for p in store.pending_proposals(conn, m.id) for b in (p.gate or {}).get("badges", [])}
    risk = ", ".join(sorted(badges | set(injection_rules(f"{m.subject or ''}\n{m.body}"))))
    rows.append({"받은 시각": m.received_at, "보낸 사람": f"{mask_pii(m.display_name or '', allow)} <{m.from_addr}> {ui.BADGES[ui.identity(conn, m).level]}",
                 "제목": mask_pii(m.subject or "", allow), "분류": CATS.get((run or {}).get("category") or "", ""), "위험 신호": risk,
                 "제안 수": n, "상태": status(m.id, run)})
st.subheader("수신함")
for e in st.session_state.pop("run_errors", []):
    st.error(ui.md_escape(e))
if rows:
    ui.html_table(rows)  # 칸마다 escape됨
else:
    st.info("받은 메일이 없습니다.")

if can(user.role, "register"):
    todo = [m.id for m in mails if runs[m.id] is None]
    st.caption("메일마다 Claude를 호출합니다(메일당 최대 약 3분).")
    st.caption("인젝션 분류기: " + ("켜짐(보조 위험 신호)" if ui.injection_classifier() else
                                  "꺼짐 — 문구 규칙과 관문만 씁니다. 학습 후에는 앱을 다시 시작하세요"))
    if st.button(f"에이전트 실행: 미처리 전부 ({len(todo)}건)", disabled=not todo):
        with st.spinner(f"{len(todo)}건 처리 중..."):
            run_agent(todo)
        st.rerun()

if mails:
    pick = st.selectbox("메일 선택", mails, format_func=lambda m: f"#{m.id} {mask_pii(m.subject or '', allow)[:40]}")
    ident = ui.identity(conn, pick)
    st.text(f"제목: {mask_pii(pick.subject or '', allow)}")
    st.text(f"보낸 사람: {mask_pii(pick.display_name or '', allow)} <{pick.from_addr}>  {ui.BADGES[ident.level]}")
    if ident.level != "verified":
        st.warning(ui.UNVERIFIED_NOTE)
    st.text(mask_pii(pick.body, allow))
    run = runs[pick.id]
    if run:
        st.text(f"실행 상태: {run['status']} — {mask_pii(run['summary'] or '', allow)}")
        if st.button("실행 기록 보기", key=f"trace_{run['run_id']}"):
            st.session_state["trace_run"] = run["run_id"]
            st.switch_page("screens/trace.py")
    if can(user.role, "register") and st.button("에이전트 실행: 이 메일", key=f"run_{pick.id}"):
        run_agent([pick.id])
        st.rerun()
