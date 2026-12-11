import sys
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from test_seed import NOW, demo  # noqa: F401  (demo 픽스처 재사용)

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
from seed_demo import seed  # noqa: E402

APP = str(Path(__file__).parent.parent / "app.py")


@pytest.fixture
def app(demo, tmp_path, monkeypatch):  # noqa: F811
    from datetime import UTC, datetime
    seed(tmp_path / "t.db", demo, datetime.now(UTC))
    monkeypatch.setenv("SRV_DB", str(tmp_path / "t.db"))
    return lambda: AppTest.from_file(APP, default_timeout=60).run()


def login(at, user="damdang", pw="demo1234"):
    at.text_input[0].set_value(user)
    at.text_input[1].set_value(pw)
    at.button[0].click()
    return at.run()


def test_login_required(app):
    at = app()
    assert len(at.text_input) == 2 and len(at.dataframe) == 0
    assert not any(m.label == "오늘 마감" for m in at.metric)


def test_login_then_worklist(app):
    at = login(app())
    assert not at.exception
    assert any(m.label == "오늘 마감" for m in at.metric)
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


def test_footer(app):
    assert any("고려해운(KMTC)과 무관" in c.value for c in app().caption)
