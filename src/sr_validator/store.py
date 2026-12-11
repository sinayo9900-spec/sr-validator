import json
import sqlite3
from dataclasses import dataclass, fields
from datetime import UTC, datetime
from pathlib import Path

from sr_validator.auth import ROLES, hash_password, verify_password
from sr_validator.extract.claude_cli import ExtractionResult


@dataclass
class User:
    username: str
    role: str
    display_name: str


@dataclass
class Case:
    id: int
    booking_no: str
    vessel_voyage: str
    shipper: str
    pol: str
    pod: str
    si_cutoff: str
    status: str
    assignee: str | None


@dataclass
class Version:
    id: int
    case_id: int
    version_no: int
    filename: str
    fmt: str
    text: str
    raw: dict
    extractor: str
    cost_usd: float | None
    seconds: float
    created_at: str


@dataclass
class HistoryEntry:
    id: int
    at: str
    username: str
    case_id: int | None
    version_no: int | None
    kind: str
    field: str | None
    old_value: str | None
    new_value: str | None
    reason: str | None
    reason_type: str | None


STATUSES = ("검토 대기", "화주 확인 중", "완료")
KINDS = ("edit", "ack", "complete", "force_complete", "new_version", "assign", "contact", "status")
REASON_TYPES = ("ai_misread", "doc_error")
# 존재하지 않는 사용자도 같은 시간이 걸리도록 검증에 쓰는 더미 해시
_DUMMY_HASH = hash_password("")


def _in(values) -> str:
    return "(" + ",".join(f"'{v}'" for v in values) + ")"


_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS users(
  username TEXT PRIMARY KEY, pw_hash TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN {_in(ROLES)}), display_name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS cases(
  id INTEGER PRIMARY KEY, booking_no TEXT NOT NULL UNIQUE, vessel_voyage TEXT, shipper TEXT,
  pol TEXT, pod TEXT, si_cutoff TEXT, status TEXT NOT NULL DEFAULT '검토 대기' CHECK(status IN {_in(STATUSES)}), assignee TEXT);
CREATE TABLE IF NOT EXISTS versions(
  id INTEGER PRIMARY KEY, case_id INTEGER NOT NULL REFERENCES cases(id), version_no INTEGER NOT NULL,
  filename TEXT, fmt TEXT, text TEXT, raw_json TEXT NOT NULL, extractor TEXT, cost_usd REAL,
  seconds REAL, created_at TEXT, UNIQUE(case_id, version_no));
CREATE TABLE IF NOT EXISTS history(
  id INTEGER PRIMARY KEY, at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
  username TEXT, case_id INTEGER REFERENCES cases(id), version_no INTEGER, kind TEXT NOT NULL CHECK(kind IN {_in(KINDS)}),
  field TEXT, old_value TEXT, new_value TEXT, reason TEXT,
  reason_type TEXT CHECK(reason_type IS NULL OR reason_type IN {_in(REASON_TYPES)}));
CREATE TRIGGER IF NOT EXISTS history_no_update BEFORE UPDATE ON history
  BEGIN SELECT RAISE(ABORT, '이력은 수정·삭제할 수 없습니다'); END;
CREATE TRIGGER IF NOT EXISTS history_no_replace BEFORE INSERT ON history
  WHEN NEW.id IS NOT NULL AND EXISTS(SELECT 1 FROM history WHERE id=NEW.id)
  BEGIN SELECT RAISE(ABORT, '이력은 수정·삭제할 수 없습니다'); END;
CREATE TRIGGER IF NOT EXISTS history_no_delete BEFORE DELETE ON history
  BEGIN SELECT RAISE(ABORT, '이력은 수정·삭제할 수 없습니다'); END;
"""


def create_schema(conn: sqlite3.Connection) -> None:
    """모든 테이블·트리거 생성(멱등). 새 테이블은 여기에 추가한다."""
    conn.executescript(_SCHEMA)


def connect(path: Path) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    create_schema(conn)
    if "file_bytes" not in [r["name"] for r in conn.execute("PRAGMA table_info(versions)")]:
        try:
            conn.execute("ALTER TABLE versions ADD COLUMN file_bytes BLOB")  # 구 DB 이전: 기존 행 보존
        except sqlite3.OperationalError as e:
            if "duplicate column name" not in str(e):  # 동시 접속이 먼저 추가한 경우만 무시
                raise
    return conn


def _build(cls, row):
    return cls(**{f.name: row[f.name] for f in fields(cls)})


def add_user(conn, username, password, role, display_name) -> None:
    with conn:
        conn.execute("INSERT INTO users VALUES (?,?,?,?)",
                     (username, hash_password(password), role, display_name))


def find_user(conn, username) -> User | None:
    row = conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    return _build(User, row) if row else None


def list_users(conn) -> list[User]:
    return [_build(User, r) for r in conn.execute("SELECT * FROM users ORDER BY username")]


def get_user(conn, username, password) -> User | None:
    row = conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    ok = verify_password(password, row["pw_hash"] if row else _DUMMY_HASH)
    if row is None or not ok:
        return None
    return _build(User, row)


# _로 시작하는 쓰기 함수는 commit하지 않는다: 호출한 쪽이 트랜잭션(`with conn:`)을 맡는다.
# add_user만 예외로 스스로 commit한다. 시드 스크립트 등은 workflow를 거치거나 `with conn:`으로 감쌀 것.
def _create_case(conn, booking_no, vessel_voyage, shipper, pol, pod, si_cutoff, assignee=None) -> int:
    return conn.execute(
        "INSERT INTO cases(booking_no,vessel_voyage,shipper,pol,pod,si_cutoff,assignee)"
        " VALUES (?,?,?,?,?,?,?)",
        (booking_no, vessel_voyage, shipper, pol, pod, si_cutoff, assignee)).lastrowid


def find_case(conn, booking_no) -> Case | None:
    row = conn.execute("SELECT * FROM cases WHERE booking_no=?", (booking_no,)).fetchone()
    return _build(Case, row) if row else None


def get_case(conn, case_id) -> Case:
    row = conn.execute("SELECT * FROM cases WHERE id=?", (case_id,)).fetchone()
    if row is None:
        raise KeyError(case_id)
    return _build(Case, row)


def list_cases(conn) -> list[Case]:
    return [_build(Case, r) for r in conn.execute("SELECT * FROM cases ORDER BY id")]


def utc_iso(dt: datetime) -> str:
    # naive는 UTC로 간주. history.at과 같은 형식
    dt = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def _add_version(conn, case_id, filename, fmt, text, extraction: ExtractionResult,
                extractor: str, now: datetime, file_bytes: bytes | None = None) -> int:
    n = conn.execute("SELECT COALESCE(MAX(version_no),0)+1 FROM versions WHERE case_id=?",
                     (case_id,)).fetchone()[0]
    conn.execute(
        "INSERT INTO versions(case_id,version_no,filename,fmt,text,raw_json,extractor,"
        "cost_usd,seconds,created_at,file_bytes) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (case_id, n, filename, fmt, text, json.dumps(extraction.raw, ensure_ascii=False),
         extractor, extraction.cost_usd, extraction.seconds, utc_iso(now), file_bytes))
    return n


# file_bytes(BLOB)는 목록·조회에 싣지 않는다: get_version_file로만 읽는다
_VCOLS = ("id,case_id,version_no,filename,fmt,text,raw_json,extractor,cost_usd,seconds,created_at")


def get_version_file(conn, case_id: int, version_no: int) -> tuple[str, str, bytes] | None:
    r = conn.execute("SELECT filename,fmt,file_bytes FROM versions WHERE case_id=? AND version_no=?",
                     (case_id, version_no)).fetchone()
    return (r["filename"], r["fmt"], r["file_bytes"]) if r and r["file_bytes"] else None


def _version_from_row(row) -> Version:
    d = dict(row)
    d["raw"] = json.loads(d.pop("raw_json"))
    return Version(**d)


def latest_version(conn, case_id) -> Version:
    row = conn.execute(f"SELECT {_VCOLS} FROM versions WHERE case_id=? ORDER BY version_no DESC LIMIT 1",
                       (case_id,)).fetchone()
    if row is None:
        raise KeyError(case_id)
    return _version_from_row(row)


def list_versions(conn, case_id) -> list[Version]:
    out = []
    for r in conn.execute(f"SELECT {_VCOLS} FROM versions WHERE case_id=? ORDER BY version_no DESC", (case_id,)):
        out.append(_version_from_row(r))
    return out


def _append_history(conn, entry: HistoryEntry) -> None:
    conn.execute(
        "INSERT INTO history(username,case_id,version_no,kind,field,old_value,new_value,"
        "reason,reason_type) VALUES (?,?,?,?,?,?,?,?,?)",
        (entry.username, entry.case_id, entry.version_no, entry.kind, entry.field,
         entry.old_value, entry.new_value, entry.reason, entry.reason_type))


def list_history(conn, case_id: int | None = None) -> list[HistoryEntry]:
    sql, args = "SELECT * FROM history", ()
    if case_id is not None:
        sql, args = sql + " WHERE case_id=?", (case_id,)
    return [_build(HistoryEntry, r) for r in conn.execute(sql + " ORDER BY at DESC, id DESC", args)]


def _set_status(conn, case_id, status) -> None:
    conn.execute("UPDATE cases SET status=? WHERE id=?", (status, case_id))


def _set_assignee(conn, case_id, username) -> None:
    conn.execute("UPDATE cases SET assignee=? WHERE id=?", (username, case_id))
