import html
from collections import Counter
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import streamlit as st

from sr_validator import ui_common as ui
from sr_validator.store import get_case, list_cases, list_history, list_users

SEOUL = ZoneInfo("Asia/Seoul")
KINDS = {"edit": "값 수정", "ack": "경고 확인", "complete": "검토 완료", "force_complete": "강행 완료",
         "new_version": "새 버전", "assign": "담당 배정", "contact": "화주 연락", "status": "상태 변경"}
REASONS = {"ai_misread": "AI가 잘못 읽음", "doc_error": "서류 자체 오류"}
PERIODS = {"오늘": 1, "최근 7일": 7, "최근 30일": 30}

user, conn = ui.require_login(), ui.get_conn()
NAMES = {u.username: u.display_name for u in list_users(conn)}
BOOKING = {c.id: c.booking_no for c in list_cases(conn)}


def seoul(at: str) -> datetime:
    return datetime.fromisoformat(at.replace("Z", "+00:00")).astimezone(SEOUL)


case_id = st.session_state.get("case_id")
only_case = None
if case_id and not st.session_state.get(f"h_all_{case_id}"):  # 이력 화면 전용 키: 검토 화면의 case_id는 건드리지 않음
    try:
        only_case = get_case(conn, case_id)
    except KeyError:
        pass

st.subheader("수정 이력")
st.caption("이력은 추가만 되며 수정·삭제할 수 없습니다. 시각은 서울 시간입니다.")
if only_case:
    c1, c2 = st.columns([6, 2])
    c1.info(f"부킹 {ui.md_escape(only_case.booking_no)} 건의 이력만 보고 있습니다.")
    if c2.button("전체 이력 보기"):  # 화면 필터만 바꾼다(쓰기 아님)
        st.session_state[f"h_all_{case_id}"] = True
        st.rerun()

f = st.columns(4)
days = PERIODS[f[0].selectbox("기간", list(PERIODS), index=2, key="h_period")]
who = f[1].selectbox("사람", ["전체"] + list(NAMES), format_func=lambda u: NAMES.get(u, u), key="h_who")
kind = f[2].selectbox("종류", ["전체"] + list(KINDS), format_func=lambda k: KINDS.get(k, k), key="h_kind")
bk = f[3].text_input("부킹번호", key="h_booking").strip().lower()

since = datetime.now(SEOUL).date() - timedelta(days=days - 1)  # 서울 날짜 기준
hist = [h for h in list_history(conn, only_case.id if only_case else None)
        if seoul(h.at).date() >= since and (who == "전체" or h.username == who)
        and (kind == "전체" or h.kind == kind) and (not bk or bk in BOOKING.get(h.case_id, "").lower())]

edits = [h for h in hist if h.kind == "edit"]
misread = [h for h in edits if h.reason_type == "ai_misread"]
top3 = ", ".join(f"{ui.md_escape(k)} {n}건" for k, n in Counter(h.field for h in misread).most_common(3)) or "없음"
st.markdown(f"이 기간 값 수정 {len(edits)}건 중 AI가 잘못 읽음 {len(misread)}건 · 자주 틀린 항목: {top3}")

rows = [{"시각": seoul(h.at).strftime("%Y-%m-%d %H:%M"), "사람": NAMES.get(h.username, h.username or ""),
         "부킹": BOOKING.get(h.case_id, ""), "종류": KINDS.get(h.kind, h.kind), "항목": h.field or "",
         "이전 값": h.old_value or "", "새 값": h.new_value or "", "사유": h.reason or "",
         "사유 종류": REASONS.get(h.reason_type, "")} for h in hist]
if not rows:
    st.info("조건에 맞는 이력이 없습니다.")
else:
    # st.dataframe은 pandas가 필요한데 일부 환경에서 막혀 있어, 값을 모두 escape한 HTML 표로 그린다
    cell = lambda x: html.escape(" ".join(str(x).split()))  # noqa: E731
    head = "".join(f"<th style='text-align:left;padding:2px 8px'>{cell(k)}</th>" for k in rows[0])
    body = "".join(
        f"<tr style='{'color:#d33;font-weight:600' if r['종류'] == KINDS['force_complete'] else ''}'>"
        + "".join(f"<td style='padding:2px 8px;vertical-align:top'>{cell(v)}</td>" for v in r.values()) + "</tr>"
        for r in rows)
    st.markdown(f"<table style='width:100%;font-size:.85rem'><tr>{head}</tr>{body}</table>", unsafe_allow_html=True)
    st.download_button("CSV 내보내기", ui.history_csv(rows), "history.csv", "text/csv")
