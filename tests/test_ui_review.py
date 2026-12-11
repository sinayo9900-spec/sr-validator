import re
import os
from datetime import UTC, datetime

import pytest

from sr_validator import outputs
from sr_validator import workflow as wf
from sr_validator.extract.claude_cli import ExtractionError
from sr_validator.schema import load_bookings
from sr_validator.store import connect, find_user, list_cases, list_history
from ui_helpers import login


def _db():
    return connect(os.environ["SRV_DB"])


def _bk():
    from sr_validator import ui_common
    return ui_common.load_bookings_default()


def _open(at, cid):
    at.session_state["case_id"] = cid
    return at.switch_page("screens/review.py").run()


def _tile(at, label):
    return int(next(m for m in at.metric if m.label == label).value)


def _case_with_hs_error(user="damdang"):
    conn = _db()
    case = list_cases(conn)[0]
    wf.edit_value(conn, case.id, "hs_code", "0306", "t", "ai_misread", find_user(conn, user), bookings=_bk())
    return case.id


def test_review_edit_flow(app):
    cid = _case_with_hs_error()
    at = login(app())
    at = _open(at, cid)
    assert not at.exception
    before = _tile(at, "오류")
    next(b for b in at.button if b.key == "edit_hs_code").click()
    at.run()
    at.text_input(key="new_value_%d_hs_code" % cid).set_value("030617")
    at.text_input(key=f"edit_reason_{cid}_hs_code").set_value("원문 대조")
    next(b for b in at.button if b.label == "저장 후 재검사").click()
    at.run()
    assert not at.exception
    assert _tile(at, "오류") == before - 1


def test_review_force_complete(app):
    cid = _case_with_hs_error()
    at = _open(login(app()), cid)
    next(b for b in at.button if b.label == "검토 완료").click()
    at.run()
    assert any("남아 있습니다" in w.value for w in at.warning)
    at.text_input(key=f"force_reason_{cid}").set_value("화주 확인 예정")
    next(b for b in at.button if b.label == "사유 남기고 완료").click()
    at.run()
    assert not at.exception
    conn = _db()
    from sr_validator.store import get_case
    assert get_case(conn, cid).status == "완료"
    assert [h.kind for h in list_history(conn, cid)][0] == "force_complete"


def test_viewer_sees_no_edit_buttons(app):
    cid = _case_with_hs_error()
    at = _open(login(app(), "viewer"), cid)
    assert not at.exception
    next(b for b in at.button if b.label == "확인 메일 초안").click()  # 초안을 열어도 쓰기 버튼은 없다
    at.run()
    assert not at.exception and at.text_area(key=f"mail_body_{cid}")
    assert not [b for b in at.button if b.label in ("검토 완료", "확인함…", "AI로 다시 쓰기", "예")
                or (b.key or "").startswith("edit_")]
    assert not [s for s in at.selectbox if s.label == "담당"]


def test_email_ai_fallback_and_success(app, monkeypatch):
    cid = _case_with_hs_error()
    at = _open(login(app()), cid)
    next(b for b in at.button if b.label == "확인 메일 초안").click()
    at.run()
    tmpl = at.text_area(key=f"mail_body_{cid}").value
    assert "HS" in tmpl

    def boom(*a, **k):
        raise ExtractionError("CLI 없음")
    monkeypatch.setattr(outputs, "email_draft_claude", boom)
    next(b for b in at.button if b.label == "AI로 다시 쓰기").click()
    at.run()
    assert not at.exception and at.text_area(key=f"mail_body_{cid}").value == tmpl
    assert any("템플릿" in w.value for w in at.warning)

    monkeypatch.setattr(outputs, "email_draft_claude", lambda sr, issues: "AI 초안입니다")
    next(b for b in at.button if b.label == "AI로 다시 쓰기").click()
    at.run()
    assert at.text_area(key=f"mail_body_{cid}").value == "AI 초안입니다"


def test_ack_warning(app):
    conn = _db()
    case = list_cases(conn)[0]
    wf.edit_value(conn, case.id, "containers[0].vgm_kg", "99999", "t", "doc_error",
                  find_user(conn, "damdang"), bookings=_bk())
    at = _open(login(app()), case.id)
    w0 = _tile(at, "경고")
    assert w0 >= 1
    next(b for b in at.button if b.label == "확인함…").click()
    at.run()
    at.text_input(key=f"ack_reason_{case.id}_containers[0]").set_value("화주 확인함")
    next(b for b in at.button if b.label == "확인 처리").click()
    at.run()
    assert not at.exception and _tile(at, "경고") == w0 - 1
    assert [h.kind for h in list_history(conn, case.id)][0] == "ack"


def test_open_page_does_not_reassign(app):
    from sr_validator.store import _set_assignee
    conn = _db()
    cid = list_cases(conn)[0].id
    with conn:
        _set_assignee(conn, cid, "viewer")
    n = len([h for h in list_history(conn) if h.kind == "assign"])
    at = _open(login(app(), "admin"), cid)
    assert not at.exception
    assert len([h for h in list_history(_db()) if h.kind == "assign"]) == n


def test_edit_panel_not_shared_between_cases(app):
    cid = _case_with_hs_error()
    at = _open(login(app()), cid)
    next(b for b in at.button if b.key == "edit_hs_code").click()
    at.run()
    assert any(b.label == "저장 후 재검사" for b in at.button)
    other = next(c.id for c in list_cases(_db()) if c.id != cid)
    at.session_state["case_id"] = other
    at.run()
    assert not any(b.label == "저장 후 재검사" for b in at.button)


def test_completed_case_shows_no_write_controls(app):
    conn = _db()
    cid = next(c.id for c in list_cases(conn) if c.status == "완료")
    at = _open(login(app()), cid)
    next(b for b in at.button if b.label == "확인 메일 초안").click()
    at.run()
    assert not at.exception
    assert not [b for b in at.button if b.label in ("확인함…", "예", "AI로 다시 쓰기")
                or (b.key or "").startswith("edit_")]


def test_booking_no_has_no_edit_button_and_cutoff_has_no_T(app):
    cid = _case_with_hs_error()
    at = _open(login(app()), cid)
    keys = [b.key for b in at.button]
    assert "edit_hs_code" in keys and "edit_booking_no" not in keys
    assert any("부킹번호가 다르면 새 버전으로 등록하세요" in c.value for c in at.caption)
    assert not any(re.search(r"\d{4}-\d\d-\d\dT\d\d:\d\d", m.value) for m in at.markdown)


def _booking(at):
    return at.subheader[0].value.replace("\\", "")


def _worklist_order(now=None):
    from sr_validator.ui_common import case_summaries
    return case_summaries(_db(), now or datetime.now(UTC))


def test_sidebar_lists_cases_and_switches(app):
    open_ = [s for s in _worklist_order() if s.status != "완료"]
    at = _open(login(app()), open_[0].id)
    navs = [b for b in at.sidebar.button if (b.key or "").startswith("nav_") and b.key[4:].isdigit()]
    assert {int(b.key[4:]) for b in navs} >= {s.id for s in open_ if s.assignee == "damdang"}
    assert next(b for b in navs if b.key == f"nav_{open_[0].id}").proto.type == "primary"
    other = next(b for b in navs if b.key != f"nav_{open_[0].id}")
    other.click()
    at.run()
    assert not at.exception
    assert at.session_state["case_id"] == int(other.key[4:])
    assert _booking(at) != open_[0].booking_no


def test_sidebar_mine_filter_and_viewer(app):
    at = _open(login(app()), list_cases(_db())[0].id)
    mine = at.sidebar.checkbox(key="nav_mine")
    assert mine.value is True
    ids = {int(b.key[4:]) for b in at.sidebar.button if (b.key or "").startswith("nav_") and b.key[4:].isdigit()}
    assert all(s.assignee == "damdang" for s in _worklist_order() if s.id in ids)
    at = _open(login(app(), "viewer"), list_cases(_db())[0].id)
    assert not [c for c in at.sidebar.checkbox if c.key == "nav_mine"]
    assert [b for b in at.sidebar.button if (b.key or "").startswith("nav_") and b.key[4:].isdigit()]


def test_next_goes_to_next_by_deadline(app):
    order = [s for s in _worklist_order() if s.status != "완료"]
    at = _open(login(app()), order[0].id)
    at.sidebar.checkbox(key="nav_mine").set_value(False)
    at.run()
    at.sidebar.button(key="nav_next").click()
    at.run()
    assert at.session_state["case_id"] == order[1].id


def test_switching_case_drops_selection_and_edit(app):
    cid = _case_with_hs_error()
    at = _open(login(app()), cid)
    next(b for b in at.button if b.key == "edit_hs_code").click()
    at.run()
    at.button(key=f"sel_{cid}_hs_code").click()
    at.run()
    assert at.session_state[f"sel_{cid}"] == "hs_code"
    other = next(b for b in at.sidebar.button if (b.key or "").startswith("nav_") and b.key[4:].isdigit()
                 and int(b.key[4:]) != cid)
    other.click()
    at.run()
    assert "act" not in at.session_state and f"sel_{cid}" not in at.session_state
    assert not any(b.label == "저장 후 재검사" for b in at.button)


def test_original_missing_notice_and_tabs(app):
    cid = list_cases(_db())[0].id
    at = _open(login(app()), cid)
    assert [t.label for t in at.tabs][:2] == ["원본 파일", "추출 텍스트"]
    assert not at.exception
    conn = _db()
    with conn:
        conn.execute("UPDATE versions SET file_bytes=NULL")
    at = _open(login(app()), cid)
    assert not at.exception
    assert any("원본 파일이 저장되지 않은 버전입니다" in i.value for i in at.info)
    assert [t.label for t in at.tabs][:2] == ["원본 파일", "추출 텍스트"]


def test_row_label_button_selects_field(app):
    cid = list_cases(_db())[0].id
    at = _open(login(app()), cid)
    at.button(key=f"sel_{cid}_hs_code").click()
    at.run()
    assert not at.exception
    assert at.session_state[f"sel_{cid}"] == "hs_code"


def test_mail_draft_not_shared_between_cases(app):
    cid = _case_with_hs_error()
    at = _open(login(app()), cid)
    next(b for b in at.button if b.label == "확인 메일 초안").click()
    at.run()
    assert at.text_area(key=f"mail_body_{cid}")
    other = next(c.id for c in list_cases(_db()) if c.id != cid)
    at.session_state["case_id"] = other
    at.run()
    assert not at.exception and not [t for t in at.text_area if t.label == "메일 본문"]
