import pytest

from ui_helpers import login


def test_login_required(app):
    at = app()
    assert len(at.text_input) == 2
    assert not any(m.label.startswith("오늘 마감") for m in at.metric)


def test_login_then_worklist(app):
    at = login(app())
    assert not at.exception
    assert any(m.label.startswith("오늘 마감") for m in at.metric)
    cells = [md.value for md in at.markdown if md.value.startswith("<div")]
    shown = [c.split(">")[1].split("<")[0] for c in cells[1::10]]  # 행마다 10칸, 2번째가 부킹
    from sr_validator.store import connect, list_cases
    import os
    want = sorted(list_cases(connect(os.environ["SRV_DB"])), key=lambda c: c.si_cutoff)
    assert shown[0] == want[0].booking_no and len(shown) == len(want)
    assert "role" not in at.session_state  # 위조 방지: 역할은 세션에 없음
    assert at.session_state["username"] == "damdang"


def test_wrong_password(app):
    at = login(app(), pw="x")
    assert any("아이디 또는 비밀번호" in e.value for e in at.error)


def test_viewer_has_no_register_button(app):
    at = login(app(), "viewer")
    assert not at.exception and at.session_state["username"] == "viewer"
    assert not any("새 S/R 등록" in e.label for e in at.expander)
    assert not any(b.label in ("가져가기", "넘기기") for b in at.button)
    at2 = login(app())
    assert any("새 S/R 등록" in e.label for e in at2.expander)


def test_unknown_session_user_is_logged_out(app):
    at = app()
    at.session_state["username"] = "ghost"
    at.run()
    assert len(at.text_input) == 2


def test_take_case(app):
    at = login(app())
    b = next(b for b in at.button if b.label == "가져가기")
    b.click()
    at.run()
    assert not at.exception
    from sr_validator.store import connect, list_cases, list_history
    import os
    conn = connect(os.environ["SRV_DB"])
    mine = [h for h in list_history(conn) if h.kind == "assign" and h.username == "damdang"]
    assert len(mine) == 1 and next(c for c in list_cases(conn) if c.id == mine[0].case_id).assignee == "damdang"


def test_footer(app):
    assert any("고려해운(KMTC)과 무관" in c.value for c in app().caption)
    assert any("고려해운(KMTC)과 무관" in c.value for c in login(app()).caption)


@pytest.mark.parametrize("name,data", [("a.docx", b"x"), ("b.pdf", b"not a pdf"), ("c.xlsx", b"zip?")])
def test_register_upload_errors(app, name, data, tmp_path, monkeypatch):
    import os, tempfile
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))  # 시스템 %TEMP% 대신 격리된 폴더만 비교
    from sr_validator import ui_common
    from sr_validator.store import connect, find_user
    conn = connect(os.environ["SRV_DB"])
    before = set(tmp_path.iterdir())
    with pytest.raises(ValueError):
        ui_common.register_upload(conn, find_user(conn, "damdang"), name, data)
    assert set(tmp_path.iterdir()) <= before


def test_register_upload_bad_encoding(app, monkeypatch):
    import os
    def bad(*a, **k):
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid")
    monkeypatch.setattr("sr_validator.workflow.prepare_registration", bad)
    from sr_validator import ui_common
    from sr_validator.store import connect, find_user
    conn = connect(os.environ["SRV_DB"])
    with pytest.raises(ValueError, match="UTF-8 또는 CP949"):
        ui_common.register_upload(conn, find_user(conn, "damdang"), "a.txt", b"x")


def test_register_upload_extraction_error(app):
    import os
    from sr_validator import ui_common
    from sr_validator.extract.claude_cli import ExtractionError
    from sr_validator.store import connect, find_user
    conn = connect(os.environ["SRV_DB"])

    def boom(text):
        raise ExtractionError("실패")
    with pytest.raises(ValueError, match="추출에 실패"):
        ui_common.register_upload(conn, find_user(conn, "damdang"), "a.txt", b"S/R", boom)


def test_blank_line_in_shipper_cannot_break_html(app):
    import os
    from sr_validator.store import connect
    conn = connect(os.environ["SRV_DB"])
    with conn:
        conn.execute("UPDATE cases SET shipper=? WHERE id=(SELECT MIN(id) FROM cases)",
                     ("ACME\n\n![x](http://e/x.png)",))
    at = login(app())
    assert not at.exception
    cells = [md.value for md in at.markdown if md.value.startswith("<div")]
    assert all("\n" not in c for c in cells)


def test_take_case_failure_is_shown_not_raised(app, monkeypatch):
    from sr_validator import workflow
    def boom(*a, **k):
        raise PermissionError("배정 권한이 없습니다")
    at = login(app())
    monkeypatch.setattr(workflow, "assign", boom)
    next(b for b in at.button if b.label == "가져가기").click()
    at.run()
    assert not at.exception and any("배정 권한" in e.value for e in at.error)


def test_no_handover_without_other_editor(app, monkeypatch):
    from sr_validator import auth
    at = login(app())
    assert any((s.key or "").startswith("to_") for s in at.selectbox)  # 기준선: 다른 담당자가 있으면 보임
    orig = auth.can
    monkeypatch.setattr(auth, "can", lambda role, action: action != "edit" and orig(role, action))
    at.run()
    assert not at.exception and not any((s.key or "").startswith("to_") for s in at.selectbox)


def test_register_upload_rejects_over_10mb(app):
    from sr_validator import ui_common, workflow as wf
    from sr_validator.store import connect, find_user
    with pytest.raises(ValueError, match=r"파일이 너무 큽니다\(10MB 이하\)"):
        ui_common.register_upload(None, None, "a.txt", b"x" * (wf.MAX_FILE_BYTES + 1))
