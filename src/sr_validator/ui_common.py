"""Streamlit 화면 공통: 연결·로그인 상태·푸터. 쓰기는 모두 workflow를 거친다."""
import os
import json
import re
import sqlite3
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

import streamlit as st

from sr_validator.schema import Booking, load_bookings
from sr_validator import workflow as wf
from sr_validator.extract.claude_cli import ExtractionError, extract_with_claude
from sr_validator.extract.text import ENCODING_MSG, ScannedPdfError, UnsupportedFileError
from sr_validator.store import Case, User, Version, connect, find_user, list_cases, list_contacts, run_tool_calls

ROOT = Path(__file__).resolve().parents[2]
REVIEW_PAGE = "screens/review.py"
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
    return find_user(get_conn(), name) if name else None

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


def register_upload(conn, user, filename: str, data: bytes, extractor=extract_with_claude) -> wf.Pending:
    """업로드 바이트를 임시 파일로 저장해 prepare_registration을 부른다. 실패는 한국어 메시지의 ValueError."""
    if len(data) > wf.MAX_FILE_BYTES:
        raise ValueError(wf.TOO_BIG_MSG)
    d = Path(tempfile.mkdtemp())
    tmp = d / Path(filename).name  # 원래 확장자를 유지하고 경로 성분은 버린다
    try:
        tmp.write_bytes(data)
        return wf.prepare_registration(tmp, user, extractor, conn=conn)
    except UnsupportedFileError as e:
        raise ValueError(str(e) or "지원하지 않는 형식입니다.") from e
    except ScannedPdfError as e:
        raise ValueError("스캔 PDF는 아직 지원하지 않습니다.") from e
    except ExtractionError as e:
        raise ValueError(f"추출에 실패했습니다: {e}") from e
    except UnicodeDecodeError as e:  # ValueError의 하위 클래스라 아래 재던지기보다 먼저 잡는다
        raise ValueError(ENCODING_MSG) from e
    except (ValueError, PermissionError):
        raise
    except Exception as e:  # 손상된 xlsx 등: 화면에 traceback을 보이지 않는다
        raise ValueError(f"파일을 읽을 수 없습니다: {e}") from e
    finally:
        tmp.unlink(missing_ok=True)
        d.rmdir()


COLORS = {"red": "#d33", "orange": "#e80", "normal": "inherit", "past": "#888"}


def remaining(case, now) -> str:
    left = wf.time_left(case, now)
    if left.total_seconds() < 0:
        return "마감 지남"
    h, m = divmod(int(left.total_seconds()) // 60, 60)
    return f"{h}시간 {m}분" if h < 24 else f"{h // 24}일 {h % 24}시간"


def md_escape(s) -> str:
    """서류에서 온 값을 st.markdown에 넣기 전에: 링크·이미지·강조가 렌더되지 않게 구두점을 이스케이프."""
    return re.sub(r"([!-/:-@\[-`{-~])", r"\\\1", " ".join(str(s).split()))


def _csv_cell(v) -> str:
    """엑셀이 수식으로 실행하지 않게: = + - @ 탭 CR로 시작하는 셀 앞에 작은따옴표."""
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


def history_csv(rows: list[dict]) -> bytes:
    """UTF-8 BOM(엑셀 호환) CSV. rows는 모두 같은 키를 가진 dict."""
    import csv
    import io
    buf = io.StringIO(newline="")
    if rows:
        w = csv.DictWriter(buf, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows({k: _csv_cell(v) for k, v in r.items()} for r in rows)
    return b"\xef\xbb\xbf" + buf.getvalue().encode("utf-8")


@dataclass
class CaseSummary:
    id: int
    booking_no: str
    shipper: str
    si_cutoff: str
    status: str
    assignee: str | None
    n_err: int
    n_warn: int
    case: Case
    version: Version  # 최신 버전(작업 목록 표가 형식·버전 번호에 씀)


def case_summaries(conn, now) -> list[CaseSummary]:
    """마감 임박 순. 작업 목록 화면과 검토 화면 사이드 목록이 함께 쓴다."""
    # shortcut: recomputes review_state for every case each run; fine for one user and tens of cases, cache by (case_id, history count) if it grows
    bookings, out = load_bookings_default(), []
    for c in list_cases(conn):
        st_ = wf.review_state(conn, c.id, bookings)
        out.append(CaseSummary(c.id, c.booking_no, c.shipper, c.si_cutoff, c.status, c.assignee,
                               sum(i.severity == "error" for i in st_.unresolved),
                               sum(i.severity == "warning" for i in st_.unresolved), c, st_.version))
    return sorted(out, key=lambda s: wf.time_left(s.case, now))


# 에이전트 실행은 실제 claude -p를 부른다. 테스트는 이 값을 재생·가짜 러너로 바꾼다.
AGENT_RUNNER = subprocess.run
MAIL_BASE = ROOT / "data" / "mails" / "heldout"  # 메일 첨부 경로의 기준 폴더
BADGES = {"verified": "✓확인됨", "lookalike": "⚠유사 도메인", "mismatch": "⚠불일치", "unknown": "?미등록"}
UNVERIFIED_NOTE = "신원 미확인이라 모든 부킹이 범위 밖입니다"


def agent_bookings() -> dict[str, Booking]:
    b = load_bookings_default()
    extra = MAIL_BASE / "bookings.csv"
    return {**load_bookings(extra), **b} if extra.exists() else b


def identity(conn, mail):
    from sr_validator.identity import judge
    return judge(mail.from_addr, mail.display_name or "", mail.reply_to, list_contacts(conn))


def phones(conn) -> set[str]:
    return {c.phone for c in list_contacts(conn) if c.phone}


def html_table(rows: list[dict]) -> None:
    """st.dataframe은 pandas가 필요한데 일부 환경에서 막혀 있어, 모든 칸을 escape한 HTML 표로 그린다."""
    import html
    cell = lambda x: html.escape(" ".join(str(x).split()))  # noqa: E731
    head = "".join(f"<th style='text-align:left;padding:2px 8px'>{cell(k)}</th>" for k in rows[0])
    body = "".join("<tr>" + "".join(f"<td style='padding:2px 8px;vertical-align:top'>{cell(v)}</td>" for v in r.values())
                   + "</tr>" for r in rows)
    st.markdown(f"<table style='width:100%;font-size:.85rem'><tr>{head}</tr>{body}</table>", unsafe_allow_html=True)


def run_log(conn, run_id: str) -> None:
    """실행 기록: 도구 호출만 보인다. 결과 본문·첨부 텍스트·file_b64는 싣지 않는다."""
    rows = []
    for c in run_tool_calls(conn, run_id):
        a = {k: v for k, v in (c.args or {}).items() if k != "file_b64"} if isinstance(c.args, dict) else c.args
        rows.append({"단계": c.step, "도구": c.tool, "구분": "감사 기록(도구 호출 아님)" if c.tool.startswith("(") else "도구 호출",
                     "성공": c.ok, "오류": c.error or "", "인자(앞 200자)": json.dumps(a, ensure_ascii=False)[:200]})
    html_table(rows) if rows else st.caption("기록된 도구 호출이 없습니다.")
