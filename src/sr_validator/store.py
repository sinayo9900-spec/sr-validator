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
_DUMMY_HASH = "pbkdf2_sha256$200000$" + "00" * 16 + "$" + "00" * 32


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
    return conn


def _build(cls, row):
    return cls(**{f.name: row[f.name] for f in fields(cls)})


def add_user(conn, username, password, role, display_name) -> None:
    with conn:
        conn.execute("INSERT INTO users VALUES (?,?,?,?)",
                     (username, hash_password(password), role, display_name))


def get_user(conn, username, password) -> User | None:
    row = conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    ok = verify_password(password, row["pw_hash"] if row else _DUMMY_HASH)
    if row is None or not ok:
        return None
    return _build(User, row)


def create_case(conn, booking_no, vessel_voyage, shipper, pol, pod, si_cutoff, assignee=None) -> int:
    with conn:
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


def _utc_iso(dt: datetime) -> str:
    # naive는 UTC로 간주. history.at과 같은 형식
    dt = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def add_version(conn, case_id, filename, fmt, text, extraction: ExtractionResult,
                extractor: str, now: datetime) -> int:
    with conn:
        n = conn.execute("SELECT COALESCE(MAX(version_no),0)+1 FROM versions WHERE case_id=?",
                         (case_id,)).fetchone()[0]
        conn.execute(
            "INSERT INTO versions(case_id,version_no,filename,fmt,text,raw_json,extractor,"
            "cost_usd,seconds,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (case_id, n, filename, fmt, text, json.dumps(extraction.raw, ensure_ascii=False),
             extractor, extraction.cost_usd, extraction.seconds, _utc_iso(now)))
    return n


def latest_version(conn, case_id) -> Version:
    row = conn.execute("SELECT * FROM versions WHERE case_id=? ORDER BY version_no DESC LIMIT 1",
                       (case_id,)).fetchone()
    if row is None:
        raise KeyError(case_id)
    d = dict(row)
    d["raw"] = json.loads(d.pop("raw_json"))
    return Version(**d)


def append_history(conn, entry: HistoryEntry) -> None:
    with conn:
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


def set_status(conn, case_id, status) -> None:
    with conn:
        conn.execute("UPDATE cases SET status=? WHERE id=?", (status, case_id))


def set_assignee(conn, case_id, username) -> None:
    with conn:
        conn.execute("UPDATE cases SET assignee=? WHERE id=?", (username, case_id))
