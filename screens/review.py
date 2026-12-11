import hashlib
import logging
import html
import io
import re
import time
from datetime import UTC, datetime

import streamlit as st
import streamlit.components.v1 as components

from sr_validator import original, outputs
from sr_validator import ui_common as ui
from sr_validator import ui_original as uo
from sr_validator import workflow as wf
from sr_validator.auth import can
from sr_validator.extract.claude_cli import ExtractionError
from sr_validator.schema import get_path
from sr_validator.store import get_case, get_version_file, list_history, list_users, list_versions
from sr_validator.view import (build_rows, exact_for, fmt_cutoff, highlight, mailto_link, marks_for,
                               row_issues, sort_rows, targets, word_re)

user, conn = ui.require_login(), ui.get_conn()
bookings, now = ui.load_bookings_default(), datetime.now(UTC)
cid = st.session_state.get("case_id")
try:
    case = get_case(conn, cid) if cid else None
except KeyError:
    case = None
if case is None:
    st.info("작업 목록에서 건을 선택하세요.")
    st.page_link("screens/worklist.py", label="← 작업 목록")
    st.stop()

NAMES = {u.username: u.display_name for u in list_users(conn)}
REASONS = {"ai_misread": "AI가 잘못 읽음", "doc_error": "서류 자체 오류"}
SUBFIELDS = ["no", "type", "seal_no", "packages", "gross_weight_kg", "vgm_kg"]


def go(new_id: int) -> None:
    """다른 건으로: 이전 건의 선택·편집·메일 초안 상태를 버린다(콜백이라 이번 실행 전에 적용)."""
    for k in ("act", "mail_note", f"sel_{st.session_state.get('case_id')}"):
        st.session_state.pop(k, None)
    st.session_state["case_id"] = new_id


with st.sidebar:
    st.subheader("작업 목록")
    q = st.text_input("검색 (부킹·화주)", key="nav_q").strip().lower()
    can_edit = can(user.role, "edit")
    mine = can_edit and st.checkbox("내 건만", value=True, key="nav_mine")
    incl_done = st.checkbox("완료 포함", key="nav_done")
    nav = [s for s in ui.case_summaries(conn, now)
           if (incl_done or s.status != "완료" or s.id == case.id) and (not mine or s.assignee == user.username)
           and (not q or q in s.booking_no.lower() or q in (s.shipper or "").lower())]
    pos = next((n for n, s in enumerate(nav) if s.id == case.id), None)
    p_, n_ = st.columns(2)
    p_.button("← 이전 건", key="nav_prev", disabled=not pos, on_click=lambda: go(nav[pos - 1].id))
    n_.button("다음 건 →", key="nav_next", disabled=not nav or pos == len(nav) - 1,
              on_click=lambda: go(nav[0 if pos is None else pos + 1].id))
    for s in nav:
        mark = f"✗{s.n_err} " * bool(s.n_err) + f"⚠{s.n_warn} " * bool(s.n_warn)
        st.button(ui.md_escape(f"{s.booking_no} · {s.shipper or ""} {mark}· {s.status}"), key=f"nav_{s.id}",
                  type="primary" if s.id == case.id else "secondary", use_container_width=True,
                  on_click=go, args=(s.id,))
    if not nav:
        st.caption("조건에 맞는 건이 없습니다.")


def attempt(fn, *a, **k):
    """workflow 호출: 성공하면 결과(없으면 True), 예상 가능한 실패는 한국어 메시지로 보이고 False."""
    try:
        r = fn(*a, **k)
        return True if r is None else r
    except (ValueError, PermissionError, wf.IncompleteError) as e:
        st.error(ui.md_escape(e))
        return False


st.page_link("screens/worklist.py", label="← 작업 목록")
versions = list_versions(conn, case.id)
state = wf.review_state(conn, case.id, bookings)
top = st.columns([4, 2, 2, 2, 3, 2])
top[0].subheader(ui.md_escape(case.booking_no))  # md_escape: 서류 값이 마크다운으로 렌더되지 않게
top[0].text(f"{case.vessel_voyage} · {case.pol}→{case.pod}")
top[0].text(f"화주 {case.shipper}")
top[1].text(f"상태 {case.status}")
editors = [u.username for u in list_users(conn) if can(u.role, "edit")]
if can(user.role, "assign") and case.status != "완료":
    opts = ["(미배정)"] + editors + ([case.assignee] if case.assignee and case.assignee not in editors else [])
    pick = top[2].selectbox("담당", opts, index=opts.index(case.assignee) if case.assignee in opts else 0,
                            key=f"assign_{case.id}")
    if pick != (case.assignee or "(미배정)"):
        if attempt(wf.assign, conn, case.id, None if pick == "(미배정)" else pick, user):
            st.rerun()
else:
    top[2].text(f"담당 {NAMES.get(case.assignee, case.assignee) if case.assignee else '-'}")
vno = top[3].selectbox("버전", [v.version_no for v in versions], format_func=lambda n: f"v{n}",
                       key=f"ver_{case.id}")
color = ui.COLORS[wf.urgency(case, now)]
top[4].markdown(f"<span style='color:{color};font-weight:600'>마감 {ui.remaining(case, now)}</span>"
                f"<br>{html.escape(fmt_cutoff(case.si_cutoff))}", unsafe_allow_html=True)
n_hist = len(list_history(conn, case.id))
top[5].page_link("screens/history.py", label=f"수정 이력 ({n_hist})")

current = vno == versions[0].version_no
if not current:  # 과거 버전: 그 버전의 추출 결과만 읽기 전용으로 보여 준다
    old = next(v for v in versions if v.version_no == vno)
    sr, issues = wf.check_raw(old.raw, bookings)
    state = wf.ReviewState(case, old, old.raw, sr, issues, {}, {}, issues)
    st.info(f"v{vno}은(는) 과거 버전이라 읽기 전용입니다. 수정·확인 내역은 최신 버전 기준으로만 반영됩니다.")
rows = build_rows(state, NAMES)
count = lambda s: sum(r.status == s for r in rows)  # noqa: E731
v = state.version
t = st.columns([1, 1, 1, 2])
t[0].metric("오류", sum(i.severity == "error" for i in state.unresolved))
t[1].metric("경고", sum(i.severity == "warning" for i in state.unresolved))
t[2].metric("정상", count("ok") + count("fixed") + count("acked"))
t[3].caption(f"추출: {v.extractor} · {v.seconds:.1f}초 · "
             f"{'-' if v.cost_usd is None else f'${v.cost_usd:.4f}'}")

done = case.status == "완료"
editable = current and not done and can(user.role, "edit")
ackable = current and not done and can(user.role, "ack")
contactable = not done and can(user.role, "contact")


# 비싼 순수 단계는 (건, 버전, 바이트 sha)로 캐시한다. 바이트·Target은 키에서 빼고(_접두) 그 키가 대신한다.
@st.cache_data(show_spinner=False, max_entries=16)
def _pdf_png(key, _data):
    out = []
    for p in original.render_pdf(_data):
        b = io.BytesIO()
        p.image.save(b, "PNG")
        out.append((b.getvalue(), p.width_pt, p.height_pt))
    return out


@st.cache_data(show_spinner=False, max_entries=64)
def _pdf_boxes(key, tkey, _data, _tgts):
    return original.pdf_boxes(_data, _tgts)


@st.cache_data(show_spinner=False, max_entries=16)
def _xlsx(key, _data):
    return original.xlsx_sheets(_data)


@st.cache_data(show_spinner=False, max_entries=16)
def _mail(key, fmt, _data):
    return original.mail_view(_data, fmt)


@st.cache_data(show_spinner=False, max_entries=16)
def _original_html(key, tkey, selected, fmt, _data, _tgts):
    """-> (iframe HTML, 원본에서 못 찾은 Target.key 목록)"""
    if fmt == "pdf":
        pages = [original.PdfPage(png, w, h) for png, w, h in _pdf_png(key, _data)]
        boxes, missing = _pdf_boxes(key, tkey, _data, _tgts)
        return uo.pdf_html(pages, boxes, selected), missing
    if fmt == "xlsx":
        sheets = _xlsx(key, _data)
        hits, missing = original.xlsx_hits(sheets, _tgts)
        return uo.xlsx_html(sheets, hits, selected), missing
    mail = _mail(key, fmt, _data)
    missing = [t.key for t in _tgts if not any(re.search(word_re(c, t.exact), mail.body, re.I) for c in t.candidates)]
    return uo.mail_html(mail, _tgts, selected), missing


def show_original(vno: int) -> None:
    f = get_version_file(conn, case.id, vno)
    if f is None:
        st.info("원본 파일이 저장되지 않은 버전입니다. 추출 텍스트 탭에서 확인하세요")
        return
    _, fmt, data = f
    tgts = targets(state, rows)
    key = (case.id, vno, hashlib.sha256(data).hexdigest())
    try:
        page, missing = _original_html(key, repr(tgts), st.session_state.get(f"sel_{case.id}"), fmt, data, tgts)
    except Exception:  # 손상된 원본: 화면을 죽이지 않고 안내(원문 탭은 그대로 쓸 수 있다)
        logging.exception("원본 표시 실패: case %s v%s", case.id, vno)
        st.warning("원본 파일을 표시하지 못했습니다. 추출 텍스트 탭에서 확인하세요")
        return
    components.html(page, height=760, scrolling=True)
    if fmt == "pdf" and (n := original.pdf_page_count(data)) > 10:
        st.caption(f"앞 10쪽만 표시(전체 {n}쪽)")
    if fmt == "xlsx":
        for name in original.xlsx_clipped(data):
            st.caption(f"시트 '{ui.md_escape(name)}'는 앞 200행×30열만 표시")
    if missing:
        names = {t.key: t.label for t in tgts}
        st.caption("원본에서 위치를 찾지 못함: " + ", ".join(ui.md_escape(names[k]) for k in missing))


def select(field: str) -> None:
    st.session_state[f"sel_{case.id}"] = field


left, right = st.columns([1.15, 1])
with left:
    t_orig, t_text = st.tabs(["원본 파일", "추출 텍스트"])
    with t_orig:
        show_original(vno)
    with t_text:
        body = highlight(v.text, marks_for(state, rows), exact_for(state, rows)).replace("\n", "<br>")  # highlight가 이스케이프함
        with st.container(height=700, border=True):  # 오른쪽이 길어도 원문은 자기 스크롤로 나란히 본다
            st.markdown(f"<div style='font-family:monospace;font-size:12px;white-space:pre-wrap'>{body}</div>",
                        unsafe_allow_html=True)

ICON = {"error": "✗", "warning": "⚠", "fixed": "✎", "acked": "✓확인", "ok": "✓"}
with right, st.container(height=760):
    if editable:
        st.caption("부킹번호가 다르면 새 버전으로 등록하세요")
    mode = st.radio("정렬", ["problems_first", "document"], horizontal=True, key="sort",
                    format_func=lambda m: "문제 먼저" if m == "problems_first" else "서류 순서")
    W = [2, 3, 1, 4, 2]
    for r in sort_rows(rows, mode):
        c = st.columns(W)
        c[0].button(r.label, key=f"sel_{case.id}_{r.field}", type="tertiary", on_click=select, args=(r.field,))
        c[1].text(r.value)
        c[2].text(ICON[r.status])
        c[3].text(r.reason)
        if editable and r.field != "booking_no" and c[4].button("✏️", key=f"edit_{r.field}"):
            st.session_state["act"] = ("edit", case.id, r.field)
        if ackable and r.status == "warning" and c[4].button("확인함…", key=f"ack_{r.field}"):
            st.session_state["act"] = ("ack", case.id, r.field)
        act = st.session_state.get("act")
        if (not act or act[1:] != (case.id, r.field) or not current
                or not (editable if act[0] == "edit" else ackable)):
            continue
        with st.container(border=True):
            if act[0] == "edit" and editable:
                path = r.field
                if r.field.startswith("containers["):
                    path += "." + st.selectbox("항목", SUBFIELDS, key=f"subfield_{case.id}_{r.field}")
                try:
                    cur = get_path(state.raw, path)
                except (KeyError, IndexError, TypeError):
                    cur = None
                new = st.text_input("새 값", value="" if cur is None else str(cur), key=f"new_value_{case.id}_{path}")
                reason = st.text_input("사유", key=f"edit_reason_{case.id}_{r.field}")
                rt = st.radio("사유 종류", list(REASONS), format_func=REASONS.get, horizontal=True,
                              key=f"edit_rt_{case.id}_{r.field}")
                if st.button("저장 후 재검사"):
                    if not reason.strip():
                        st.error("사유를 입력하세요.")
                    elif attempt(wf.edit_value, conn, case.id, path, new, reason.strip(), rt, user,
                                 bookings=bookings):
                        del st.session_state["act"]
                        st.rerun()
            elif act[0] == "ack" and ackable:
                reason = st.text_input("확인 사유", key=f"ack_reason_{case.id}_{r.field}")
                if st.button("확인 처리"):
                    if not reason.strip():
                        st.error("사유를 입력하세요.")
                    else:
                        done = [attempt(wf.acknowledge, conn, case.id, i.code, i.field, reason.strip(),
                                        user, bookings=bookings)
                                for i in row_issues(state, r.field)
                                if i.severity == "warning" and (i.code, i.field) not in state.acked]
                        if done and all(done):
                            del st.session_state["act"]
                            st.rerun()

st.divider()
BODY = f"mail_body_{case.id}"
st.subheader("화주 확인 메일")


def use_template() -> None:
    st.session_state[BODY] = outputs.email_draft_template(state.sr, list(state.unresolved))


def use_claude() -> None:
    t0 = time.time()
    try:
        st.session_state[BODY] = wf.draft_email_with_claude(user, state.sr, list(state.unresolved))
        st.session_state["mail_note"] = ("success", f"AI가 다시 썼습니다 ({time.time() - t0:.1f}초)")
    except (ExtractionError, PermissionError) as e:
        st.session_state["mail_note"] = ("warning", f"AI 초안을 만들지 못해 템플릿 초안을 유지합니다: {ui.md_escape(e)}")


st.button("확인 메일 초안", on_click=use_template)
if BODY in st.session_state:
    to = st.text_input("받는 사람", key=f"mail_to_{case.id}")
    st.text_area("메일 본문", key=BODY, height=240)
    if note := st.session_state.pop("mail_note", None):
        getattr(st, note[0])(note[1])
    b = st.columns(4)
    if contactable:
        b[0].button("AI로 다시 쓰기", on_click=use_claude)
    b[1].link_button("메일 앱으로 열기", mailto_link(to, f"[{case.booking_no}] S/R 확인 요청", st.session_state[BODY]))
    if contactable:
        st.write("보냈나요?")
        if st.button("예"):
            if attempt(wf.record_contact, conn, case.id, f"메일 발송: {to or '(받는 사람 미입력)'}", user):
                st.rerun()

with st.expander("B/L 초안 미리보기·다운로드"):
    bl = outputs.bl_draft(state.sr)
    st.code(bl, language=None)
    st.download_button("B/L 초안 다운로드", bl, file_name=re.sub(r"[^A-Za-z0-9_-]", "_", case.booking_no) + "_BL_draft.txt")

if current and case.status != "완료" and can(user.role, "complete"):
    st.divider()
    if st.button("검토 완료"):
        err = None
        try:
            wf.complete(conn, case.id, user, bookings)
        except wf.IncompleteError:
            st.session_state[f"force_{case.id}"] = True
        except (ValueError, PermissionError) as e:
            err = e
        else:
            st.session_state.pop(f"force_{case.id}", None)
            st.rerun()
        if err:
            st.error(ui.md_escape(err))
    if st.session_state.get(f"force_{case.id}"):
        e, w = (sum(i.severity == s for i in state.unresolved) for s in ("error", "warning"))
        st.warning(f"오류 {e}건·미확인 경고 {w}건이 남아 있습니다. 사유를 남기면 그대로 완료할 수 있습니다.")
        why = st.text_input("완료 사유", key=f"force_reason_{case.id}")
        if st.button("사유 남기고 완료"):
            if not why.strip():
                st.error("사유를 입력하세요.")
            elif attempt(wf.complete, conn, case.id, user, bookings, why.strip()):
                st.session_state.pop(f"force_{case.id}", None)
                st.rerun()
