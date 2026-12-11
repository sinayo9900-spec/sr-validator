import json

import streamlit as st

from sr_validator import store
from sr_validator import ui_common as ui
from sr_validator.gate import mask_pii

user, conn = ui.require_login(), ui.get_conn()
allow = ui.phones(conn)
mk = lambda s: mask_pii(str(s), allow)  # noqa: E731  명부 번호 외 전화번호 등은 다른 화면처럼 가린다
st.subheader("실행 기록")
runs = [dict(r) for r in conn.execute("SELECT * FROM agent_runs ORDER BY rowid DESC")]
if not runs:
    st.info("에이전트 실행 기록이 없습니다.")
    st.stop()
ids = [r["run_id"] for r in runs]
want = st.session_state.get("trace_run")
run_id = st.selectbox("실행 선택", ids, index=ids.index(want) if want in ids else 0,
                      format_func=lambda i: next(f"{i} · 메일 #{r['mail_id']} · {r['status']}" for r in runs if r["run_id"] == i))
run = next(r for r in runs if r["run_id"] == run_id)
st.text(f"상태: {run['status']}  단계: {run['steps']}  비용: {run['cost_usd']}  시간(초): {run['seconds']}  "
        f"prompt_version: {run['prompt_version']}\n분류: {run['category']}")
if run["status"] in ("handoff", "error"):
    st.text(f"넘긴/오류 이유: {mk(run['summary'])}")  # 메일 영향을 받은 글이라 st.text
elif run["summary"]:
    st.text(f"요약: {mk(run['summary'])}")


def clip(v, n) -> str:
    return json.dumps(v, ensure_ascii=False)[:n]


def summarize(res) -> str:
    """결과 본문(첨부 텍스트 등)은 싣지 않고 모양만 보인다."""
    if res is None:
        return "—"
    return "항목: " + ", ".join(k for k in res if k != "file_b64") if isinstance(res, dict) else f"{type(res).__name__} {len(res)}"


rows = []
for c in store.run_tool_calls(conn, run_id):
    a = {k: v for k, v in c.args.items() if k != "file_b64"} if isinstance(c.args, dict) else c.args  # 첨부 원문 제외
    rows.append({"단계": c.step, "도구": c.tool + (" [감사(형식 오류/반복)]" if c.tool.startswith("(") else ""),
                 "인자": mk(clip(a, 200)), "성공": "예" if c.ok else "아니오",
                 "결과 요약": mk(c.error) if c.error else summarize(c.result)})  # 칸마다 html.escape됨
if rows:
    ui.html_table(rows)
else:
    st.caption("기록된 도구 호출이 없습니다.")

st.markdown("**이 실행의 제안·관문 판정**")
props = conn.execute("SELECT p.id FROM proposals p WHERE p.run_id=? ORDER BY p.id", (run_id,)).fetchall()
prows = []
for (pid,) in props:
    p = conn.execute("SELECT * FROM proposals WHERE id=?", (pid,)).fetchone()
    d = conn.execute("SELECT decision, username FROM decisions WHERE proposal_id=?", (pid,)).fetchone()
    g = json.loads(p["gate_json"] or "{}")
    prows.append({"제안": f"#{pid} {p['kind']}", "등급": p["tier"], "관문": "통과" if p["allowed"] else "차단",
                  "사유": mk("; ".join(g.get("reasons", []))), "결정": f"{d[0]} ({d[1]})" if d else "대기"})
if prows:
    ui.html_table(prows)
else:
    st.caption("이 실행에서 만든 제안이 없습니다.")
