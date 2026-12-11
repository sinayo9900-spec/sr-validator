import html
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import streamlit as st

from sr_validator import ui_common as ui
from sr_validator import workflow as wf
from sr_validator.auth import can
from sr_validator.extract.claude_cli import ExtractionError
from sr_validator.extract.text import ScannedPdfError, UnsupportedFileError
from sr_validator.store import STATUSES, latest_version, list_cases

COLORS = {"red": "#d33", "orange": "#e80", "normal": "inherit", "past": "#888"}
user, conn = ui.require_login(), ui.get_conn()
bookings, now = ui.load_bookings_default(), datetime.now(UTC)


def remaining(case) -> str:
    left = wf.time_left(case, now)
    if left.total_seconds() < 0:
        return "마감 지남"
    h, m = divmod(int(left.total_seconds()) // 60, 60)
    return f"{h}시간 {m}분" if h < 24 else f"{h // 24}일 {h % 24}시간"


def goto_case(cid: int) -> None:
    st.session_state["case_id"] = cid
    if Path(__file__).with_name("case.py").exists():
        st.switch_page("screens/case.py")
    st.info("검토 화면은 아직 준비되지 않았습니다.")


def register() -> None:
    with st.expander("+ 새 S/R 등록"):
        up = st.file_uploader("S/R 파일 (PDF·Excel·텍스트)", key="upload")
        if up and st.button("읽어 오기"):
            tmp = Path(tempfile.mkdtemp()) / up.name  # 원래 확장자를 유지한다
            try:
                tmp.write_bytes(up.getvalue())
                st.session_state["pending"] = wf.prepare_registration(tmp, user, conn=conn)
            except UnsupportedFileError:
                st.error("지원하지 않는 형식입니다.")
            except ScannedPdfError:
                st.error("스캔 PDF는 아직 지원하지 않습니다.")
            except ExtractionError as e:
                st.error(f"추출에 실패했습니다: {e}")
            except (ValueError, PermissionError) as e:
                st.error(str(e))
            finally:
                tmp.unlink(missing_ok=True)
                tmp.parent.rmdir()
        p = st.session_state.get("pending")
        if not p:
            return
        ex = p.existing_case_id
        if ex:
            st.write(f"{p.booking_no}의 v{latest_version(conn, ex).version_no + 1}로 등록할까요?")
        c1, c2 = st.columns(2)
        for col, label, link in ((c1, "예" if ex else "등록", True), (c2, "새 건으로", False)):
            if (link or ex) and col.button(label, key=f"commit_{link}"):
                try:
                    cid, _ = wf.commit_registration(conn, p, user, bookings, link, datetime.now(UTC))
                except (ValueError, PermissionError) as e:
                    st.error(str(e))
                else:
                    del st.session_state["pending"]
                    goto_case(cid)


if can(user.role, "register"):
    register()

rows = []
for c in list_cases(conn):
    st_ = wf.review_state(conn, c.id, bookings)
    rows.append((c, st_.version, sum(i.severity == "error" for i in st_.unresolved),
                 sum(i.severity == "warning" for i in st_.unresolved)))
left = lambda c: wf.time_left(c, now).total_seconds()  # noqa: E731
open_ = [r for r in rows if r[0].status != "완료"]
m = st.columns(4)
m[0].metric("오늘 마감", sum(left(r[0]) < 86400 for r in open_))
for col, s in zip(m[1:], STATUSES):
    col.metric({"검토 대기": "검토 대기", "화주 확인 중": "화주 확인 중", "완료": "완료"}[s],
               sum(r[0].status == s for r in rows))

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
users = [r["username"] for r in conn.execute("SELECT username FROM users ORDER BY username")]


def table(items) -> None:
    for col, h in zip(st.columns(W), heads):
        col.caption(h)
    for c, v, ne, nw in items:
        cols = st.columns(W)
        dim = "opacity:.5;" if c.status == "완료" else ""
        color = COLORS[wf.urgency(c, now)]
        check = f"✗{ne} ⚠{nw}" if ne or nw else "✓"
        cells = [f"<span style='color:{color};font-weight:600'>{remaining(c)}</span><br>{c.si_cutoff}",
                 c.booking_no, c.vessel_voyage, c.shipper, f"{c.pol}→{c.pod}", v.fmt, check, c.status,
                 c.assignee or "-", f"v{v.version_no}"]
        for col, t in zip(cols, cells):
            col.markdown(f"<div style='{dim}'>{t if t is cells[0] else html.escape(str(t))}</div>",
                         unsafe_allow_html=True)
        if cols[10].button("열기", key=f"open_{c.id}"):
            goto_case(c.id)
        if not can(user.role, "assign") or c.status == "완료":
            continue
        if c.assignee is None:
            if cols[11].button("가져가기", key=f"take_{c.id}"):
                wf.assign(conn, c.id, user.username, user)
                st.rerun()
        elif c.assignee == user.username:
            with cols[11].popover("넘기기 ▾"):
                to = st.selectbox("받을 사람", [u for u in users if u != user.username], key=f"to_{c.id}")
                if st.button("넘기기", key=f"give_{c.id}"):
                    wf.assign(conn, c.id, to, user)
                    st.rerun()


if group:
    by: dict[str, list] = {}
    for r in rows:
        by.setdefault(r[0].vessel_voyage, []).append(r)
    for vv, items in by.items():
        first = min(items, key=lambda r: left(r[0]))[0]
        st.subheader(f"{vv}  · 마감 {first.si_cutoff}")
        table(items)
else:
    table(rows)
