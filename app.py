from pathlib import Path

import streamlit as st

from sr_validator import ui_common as ui

st.set_page_config(page_title="S/R 검증기", layout="wide")
ui.new_run()
try:
    user = ui.current_user()
    pages = [st.Page("screens/login.py", title="로그인", default=True)]
    if user:
        pages = [st.Page("screens/worklist.py", title="작업 목록", default=True)]
        for f, title in (("case.py", "검토"), ("history.py", "수정 이력")):
            if Path(__file__).with_name("screens").joinpath(f).exists():
                pages.append(st.Page(f"screens/{f}", title=title))
    pg = st.navigation(pages, position="top" if user else "hidden")
    if user:
        c1, c2, c3 = st.columns([8, 3, 1])
        c2.markdown(f"👤 **{user.display_name}** ({user.role})")
        if c3.button("로그아웃"):
            st.session_state.pop("username", None)
            st.rerun()
    pg.run()
    ui.footer()
finally:
    ui.end_run()
