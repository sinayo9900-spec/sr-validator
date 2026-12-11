import html
from datetime import UTC, datetime

import streamlit as st

from sr_validator import ui_common as ui
from sr_validator import workflow as wf
from sr_validator.auth import can
from sr_validator.store import STATUSES, latest_version, list_cases, list_users
from sr_validator.view import fmt_cutoff

user, conn = ui.require_login(), ui.get_conn()
bookings, now = ui.load_bookings_default(), datetime.now(UTC)


def goto_case(cid: int) -> None:
    st.session_state["case_id"] = cid
    st.switch_page(ui.REVIEW_PAGE)


def register() -> None:
    with st.expander("+ 새 S/R 등록"):
        up = st.file_uploader("S/R 파일 (PDF·Excel·텍스트)", key="upload")
        if up and st.button("읽어 오기"):
            st.session_state.pop("pending", None)
            try:
                st.session_state["pending"] = ui.register_upload(conn, user, up.name, up.getvalue())
            except (ValueError, PermissionError) as e:
                st.error(ui.md_escape(e))
        p = st.session_state.get("pending")
        if not p:
            return
        ex = p.existing_case_id
        if ex:
            st.write(f"{ui.md_escape(p.booking_no)}의 v{latest_version(conn, ex).version_no + 1}로 등록할까요?")
        c1, c2 = st.columns(2)
        if c1.button("예(새 버전으로)" if ex else "등록"):
            try:
                cid, _ = wf.commit_registration(conn, p, user, bookings, ex is not None, datetime.now(UTC))
            except (ValueError, PermissionError) as e:
                st.error(ui.md_escape(e))
            else:
                del st.session_state["pending"]
                goto_case(cid)
        if ex and c2.button("취소"):
            del st.session_state["pending"]
            st.rerun()


if can(user.role, "register"):
    register()

rows = []
# shortcut: recomputes review_state for every case each run; fine for one user and tens of cases, cache by (case_id, history count) if it grows
for c in list_cases(conn):
    st_ = wf.review_state(conn, c.id, bookings)
    rows.append((c, st_.version, sum(i.severity == "error" for i in st_.unresolved),
                 sum(i.severity == "warning" for i in st_.unresolved)))
left = lambda c: wf.time_left(c, now).total_seconds()  # noqa: E731
open_ = [r for r in rows if r[0].status != "완료"]
m = st.columns(4)
m[0].metric("오늘 마감 (24시간 이내, 지난 마감 제외)", sum(0 <= left(r[0]) < 86400 for r in open_))
for col, s in zip(m[1:], STATUSES):
    col.metric(s, sum(r[0].status == s for r in rows))

f = st.columns([3, 3, 3, 2, 2])
q = f[0].text_input("검색 (부킹·화주)").strip().lower()
sts = f[1].multiselect("상태", STATUSES)
voy = f[2].selectbox("선명/항차", ["전체"] + sorted({r[0].vessel_voyage for r in rows}))
order = f[3].radio("정렬", ["마감 순", "최근 등록 순"])
group = f[4].toggle("항차별 묶어 보기")
rows = [r for r in rows if (not q or q in r[0].booking_no.lower() or q in (r[0].shipper or "").lower())
        and (not sts or r[0].status in sts) and (voy == "전체" or r[0].vessel_voyage == voy)]
rows.sort(key=(lambda r: left(r[0])) if order == "마감 순" else (lambda r: -r[0].id))
if not rows:
    st.info("조건에 맞는 건이 없습니다.")

W = [2, 1.5, 2.5, 2.5, 2, 1, 1.5, 1.5, 1.5, 1, 1, 1.5]
heads = ["마감", "부킹", "선명/항차", "화주", "구간", "형식", "검사 결과", "상태", "담당", "버전", "", ""]
editors = [u.username for u in list_users(conn) if can(u.role, "edit") and u.username != user.username]


def attempt_assign(cid: int, to: str) -> bool:
    try:
        wf.assign(conn, cid, to, user)
        return True
    except (ValueError, PermissionError) as e:
        st.error(ui.md_escape(e))
        return False


def table(items) -> None:
    for col, h in zip(st.columns(W), heads):
        col.caption(h)
    for c, v, ne, nw in items:
        cols = st.columns(W)
        dim = "opacity:.5;" if c.status == "완료" else ""
        color = ui.COLORS[wf.urgency(c, now)]
        check = f"✗{ne} ⚠{nw}" if ne or nw else "✓"
        cells = [f"<span style='color:{color};font-weight:600'>{html.escape(ui.remaining(c, now))}</span><br>"
                 f"{html.escape(fmt_cutoff(c.si_cutoff))}"]  # 마감 칸만 직접 만든 마크업(내용은 escape함)
        cells += [html.escape(" ".join(str(x).split())) for x in (c.booking_no, c.vessel_voyage, c.shipper,
                  f"{c.pol}→{c.pod}", v.fmt, check, c.status, c.assignee or "-", f"v{v.version_no}")]
        for col, t in zip(cols, cells):
            col.markdown(f"<div style='{dim}'>{t}</div>", unsafe_allow_html=True)
        if cols[10].button("열기", key=f"open_{c.id}"):
            goto_case(c.id)
        if not can(user.role, "assign") or c.status == "완료":
            continue
        if c.assignee is None:
            if cols[11].button("가져가기", key=f"take_{c.id}"):
                if attempt_assign(c.id, user.username):
                    st.rerun()
        elif c.assignee == user.username and editors:  # 받을 사람이 없으면 넘기기를 숨긴다
            with cols[11].popover("넘기기 ▾"):
                to = st.selectbox("받을 사람", editors, key=f"to_{c.id}")
                if st.button("넘기기", key=f"give_{c.id}"):
                    if attempt_assign(c.id, to):
                        st.rerun()


if group:
    by: dict[str, list] = {}
    for r in rows:
        by.setdefault(r[0].vessel_voyage, []).append(r)
    for vv, items in by.items():
        first = min(items, key=lambda r: left(r[0]))[0]
        st.subheader(f"{ui.md_escape(vv)}  · 마감 {ui.md_escape(fmt_cutoff(first.si_cutoff))}")
        table(items)
else:
    table(rows)
