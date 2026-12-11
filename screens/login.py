import streamlit as st

from sr_validator import ui_common as ui
from sr_validator.store import get_user

st.title("S/R 오류 사전 검증기")
with st.form("login"):
    username = st.text_input("아이디")
    password = st.text_input("비밀번호", type="password")
    if st.form_submit_button("로그인"):
        u = get_user(ui.get_conn(), username, password)
        if u:
            st.session_state["username"] = u.username
            st.rerun()
        st.error("아이디 또는 비밀번호가 올바르지 않습니다.")
st.caption("데모 계정: damdang / admin / viewer (비밀번호 demo1234)")
