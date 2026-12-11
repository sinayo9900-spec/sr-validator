"""Streamlit 화면 공통: 연결·로그인 상태·푸터. 쓰기는 모두 workflow를 거친다."""
import os
import sqlite3
from pathlib import Path

import streamlit as st

from sr_validator.schema import Booking, load_bookings
from sr_validator.store import User, connect

ROOT = Path(__file__).resolve().parents[2]
FOOTER = "개인 포트폴리오 프로젝트이며 고려해운(KMTC)과 무관합니다. 모든 데이터는 합성 데이터입니다."


def new_run() -> None:
    """실행(run)마다 연결을 새로 연다: sqlite 연결은 만든 스레드에서만 쓸 수 있다."""
    st.session_state["_conn"] = connect(Path(os.environ.get("SRV_DB", ROOT / "data" / "app.db")))


def end_run() -> None:
    """같은 스레드(run의 끝)에서 닫는다. st.rerun/stop 예외 때도 불리도록 finally에서 호출."""
    conn = st.session_state.pop("_conn", None)
    if conn is not None:
        conn.close()


def get_conn() -> sqlite3.Connection:
    if "_conn" not in st.session_state:
        new_run()
    return st.session_state["_conn"]


def current_user() -> User | None:
    """세션에는 아이디만 두고 역할은 매번 DB에서 읽는다(세션 값으로 권한을 위조할 수 없게)."""
    name = st.session_state.get("username")
    row = get_conn().execute("SELECT username, role, display_name FROM users WHERE username=?",
                             (name,)).fetchone() if name else None
    return User(**dict(row)) if row else None


def require_login() -> User:
    user = current_user()
    if user is None:
        st.session_state.pop("username", None)
        st.warning("로그인이 필요합니다.")
        st.stop()
    return user


def footer() -> None:
    st.divider()
    st.caption(FOOTER)


def load_bookings_default() -> dict[str, Booking]:
    return load_bookings(ROOT / "data" / "demo" / "bookings.csv")
