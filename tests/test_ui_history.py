import os

from ui_helpers import login
from sr_validator import ui_common as ui
from sr_validator.store import connect, list_history


def _table(at):
    """표의 데이터 행(머리 제외)을 (색, 칸들)로."""
    html_ = next(m.value for m in at.markdown if m.value.startswith("<table"))
    return html_.split("</tr>")[1:-1] if "<tr" in html_ else []


def _open(app_):
    at = login(app_(), "damdang")
    return at.switch_page("screens/history.py").run()


def test_history_lists_entries(app):
    at = _open(app)
    assert not at.exception
    assert len(_table(at)) == len(list_history(connect(os.environ["SRV_DB"])))
    assert any("추가만 되며" in c.value for c in at.caption)


def test_filter_by_kind(app):
    at = _open(app)
    at.selectbox(key="h_kind").select("강행 완료").run()
    rows = _table(at)
    assert len(rows) == 1 and "강행 완료" in rows[0] and "color:#d33" in rows[0]


def test_filter_by_booking_and_case(app):
    at = _open(app)
    conn = connect(os.environ["SRV_DB"])
    h = next(x for x in list_history(conn) if x.kind == "force_complete")
    bk = conn.execute("SELECT booking_no FROM cases WHERE id=?", (h.case_id,)).fetchone()[0]
    at.text_input(key="h_booking").set_value(bk).run()
    assert _table(at) and all(f">{bk}<" in r for r in _table(at))
    at2 = login(app(), "damdang")
    at2.session_state["case_id"] = h.case_id
    at2 = at2.switch_page("screens/history.py").run()
    assert _table(at2) and all(f">{bk}<" in r for r in _table(at2))
    assert len(_table(at2)) == len(list_history(conn, h.case_id))


def test_summary_counts_ai_misread(app):
    at = _open(app)
    assert any("AI가 잘못 읽음 1건" in m.value for m in at.markdown)


def test_download_button_present(app):
    at = _open(app)
    assert at.get("download_button")


def test_csv_has_bom_and_blocks_formula_injection():
    rows = [{"사유": "=HYPERLINK(\"x\")", "이전 값": "+1", "새 값": "-2", "항목": "@a", "시각": "\tx", "사람": "ok,\"q\""}]
    data = ui.history_csv(rows)
    assert data.startswith(b"\xef\xbb\xbf")
    text = data.decode("utf-8-sig")
    assert "'=HYPERLINK" in text and "'+1" in text and "'-2" in text and "'@a" in text and "'\tx" in text
    assert '"ok,""q"""' in text


def test_values_escaped_and_times_in_seoul(app):
    from sr_validator.store import HistoryEntry, _append_history
    conn = connect(os.environ["SRV_DB"])
    cid = conn.execute("SELECT id FROM cases").fetchone()[0]
    with conn:
        _append_history(conn, HistoryEntry(0, "", "damdang", cid, 1, "edit", "hs_code", "<b>1</b>",
                                           "2", "x\n\n![i](http://e/i.png)", "doc_error"))
    newest = list_history(conn)[0]
    at = _open(app)
    t = next(m.value for m in at.markdown if m.value.startswith("<table"))
    assert "&lt;b&gt;1&lt;/b&gt;" in t and "<b>1" not in t and "x ![i]" in t and "\n" not in t
    from datetime import datetime, timedelta
    utc = datetime.fromisoformat(newest.at.replace("Z", "+00:00"))
    assert (utc + timedelta(hours=9)).strftime("%Y-%m-%d %H:%M") in t


def test_show_all_keeps_review_case(app):
    conn = connect(os.environ["SRV_DB"])
    cid = next(x for x in list_history(conn) if x.kind == "force_complete").case_id
    at = login(app(), "damdang")
    at.session_state["case_id"] = cid
    at = at.switch_page("screens/history.py").run()
    assert len(_table(at)) == len(list_history(conn, cid))
    next(b for b in at.button if b.label == "전체 이력 보기").click().run()
    assert len(_table(at)) == len(list_history(conn))
    assert at.session_state["case_id"] == cid
    at = at.switch_page("screens/review.py").run()
    assert not at.exception and at.session_state["case_id"] == cid
