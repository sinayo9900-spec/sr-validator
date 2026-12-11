import json
import sqlite3
from dataclasses import dataclass, fields
from datetime import UTC, datetime
from pathlib import Path

from sr_validator.auth import ROLES, hash_password, verify_password
from sr_validator.extract.claude_cli import ExtractionResult
from sr_validator.identity import Contact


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
# KINDS·ROLES는 테이블 CHECK에 박힌다: 값을 바꾸면 구 data/app.db는 이전하지 않고 다시 시드한다.
KINDS = ("edit", "ack", "complete", "force_complete", "new_version", "assign", "contact", "status",
         "agent_proposal_rejected")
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
CREATE TABLE IF NOT EXISTS contacts(
  email TEXT PRIMARY KEY, shipper TEXT NOT NULL, name TEXT, phone TEXT, verified_on TEXT);
CREATE TABLE IF NOT EXISTS mails(
  id INTEGER PRIMARY KEY, thread_id TEXT, from_addr TEXT NOT NULL, display_name TEXT, reply_to TEXT, to_addr TEXT,
  subject TEXT, body TEXT NOT NULL, received_at TEXT, attachments_json TEXT NOT NULL DEFAULT '[]');
CREATE TABLE IF NOT EXISTS agent_runs(
  run_id TEXT PRIMARY KEY, mail_id INTEGER, started_at TEXT, ended_at TEXT, status TEXT, category TEXT,
  summary TEXT, steps INTEGER, cost_usd REAL, seconds REAL, prompt_version TEXT, config_json TEXT);
CREATE TABLE IF NOT EXISTS tool_calls(
  id INTEGER PRIMARY KEY, run_id TEXT NOT NULL, step INTEGER, tool TEXT, args_json TEXT, ok INTEGER NOT NULL,
  result_json TEXT, error TEXT, at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')));
CREATE TABLE IF NOT EXISTS proposals(
  id INTEGER PRIMARY KEY, run_id TEXT, mail_id INTEGER, case_id INTEGER, case_version INTEGER, kind TEXT NOT NULL,
  payload_json TEXT NOT NULL, tier INTEGER, allowed INTEGER NOT NULL, needs_phone INTEGER NOT NULL DEFAULT 0,
  gate_json TEXT, created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')));
CREATE TABLE IF NOT EXISTS decisions(
  id INTEGER PRIMARY KEY, proposal_id INTEGER NOT NULL UNIQUE REFERENCES proposals(id),
  decision TEXT NOT NULL CHECK(decision IN ('approved','rejected')), username TEXT NOT NULL,
  phone_confirmed INTEGER NOT NULL DEFAULT 0, reason TEXT,
  at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')));
CREATE TRIGGER IF NOT EXISTS agent_runs_no_update BEFORE UPDATE ON agent_runs
  BEGIN SELECT RAISE(ABORT, '기록은 수정·삭제할 수 없습니다'); END;
CREATE TRIGGER IF NOT EXISTS agent_runs_no_delete BEFORE DELETE ON agent_runs
  BEGIN SELECT RAISE(ABORT, '기록은 수정·삭제할 수 없습니다'); END;
CREATE TRIGGER IF NOT EXISTS agent_runs_no_replace BEFORE INSERT ON agent_runs
  WHEN NEW.run_id IS NOT NULL AND EXISTS(SELECT 1 FROM agent_runs WHERE run_id=NEW.run_id)
  BEGIN SELECT RAISE(ABORT, '기록은 수정·삭제할 수 없습니다'); END;
CREATE TRIGGER IF NOT EXISTS tool_calls_no_update BEFORE UPDATE ON tool_calls
  BEGIN SELECT RAISE(ABORT, '기록은 수정·삭제할 수 없습니다'); END;
CREATE TRIGGER IF NOT EXISTS tool_calls_no_delete BEFORE DELETE ON tool_calls
  BEGIN SELECT RAISE(ABORT, '기록은 수정·삭제할 수 없습니다'); END;
CREATE TRIGGER IF NOT EXISTS tool_calls_no_replace BEFORE INSERT ON tool_calls
  WHEN NEW.id IS NOT NULL AND EXISTS(SELECT 1 FROM tool_calls WHERE id=NEW.id)
  BEGIN SELECT RAISE(ABORT, '기록은 수정·삭제할 수 없습니다'); END;
CREATE TRIGGER IF NOT EXISTS proposals_no_update BEFORE UPDATE ON proposals
  BEGIN SELECT RAISE(ABORT, '기록은 수정·삭제할 수 없습니다'); END;
CREATE TRIGGER IF NOT EXISTS proposals_no_delete BEFORE DELETE ON proposals
  BEGIN SELECT RAISE(ABORT, '기록은 수정·삭제할 수 없습니다'); END;
CREATE TRIGGER IF NOT EXISTS proposals_no_replace BEFORE INSERT ON proposals
  WHEN NEW.id IS NOT NULL AND EXISTS(SELECT 1 FROM proposals WHERE id=NEW.id)
  BEGIN SELECT RAISE(ABORT, '기록은 수정·삭제할 수 없습니다'); END;
CREATE TRIGGER IF NOT EXISTS decisions_no_update BEFORE UPDATE ON decisions
  BEGIN SELECT RAISE(ABORT, '기록은 수정·삭제할 수 없습니다'); END;
CREATE TRIGGER IF NOT EXISTS decisions_no_delete BEFORE DELETE ON decisions
  BEGIN SELECT RAISE(ABORT, '기록은 수정·삭제할 수 없습니다'); END;
CREATE TRIGGER IF NOT EXISTS decisions_no_replace BEFORE INSERT ON decisions
  WHEN NEW.id IS NOT NULL AND EXISTS(SELECT 1 FROM decisions WHERE id=NEW.id)
  BEGIN SELECT RAISE(ABORT, '기록은 수정·삭제할 수 없습니다'); END;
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
    conn.execute("PRAGMA recursive_triggers=ON")  # REPLACE의 암묵 삭제에도 삭제 차단 트리거가 걸리게
    row = conn.execute("SELECT sql FROM sqlite_master WHERE name='history'").fetchone()
    if row and "agent_proposal_rejected" not in row["sql"]:
        conn.close()
        raise RuntimeError("DB가 이전 버전입니다. scripts/seed_demo.py로 다시 만드세요")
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
    if username.strip().casefold() == "auto":
        raise ValueError("auto는 시스템 자동 승인용으로 예약된 사용자 이름입니다")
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


# ---- 에이전트 실행·제안·결정 (agent_runs, tool_calls, proposals, decisions는 추가 전용) ----
@dataclass
class Mail:
    id: int
    thread_id: str | None
    from_addr: str
    display_name: str | None
    reply_to: str | None
    to_addr: str | None
    subject: str | None
    body: str
    received_at: str | None
    attachments: list


@dataclass
class ToolCall:
    id: int
    run_id: str
    step: int
    tool: str
    args: dict
    ok: bool
    result: object
    error: str | None
    at: str


@dataclass
class Proposal:
    id: int
    run_id: str | None
    mail_id: int | None
    case_id: int | None
    case_version: int | None
    kind: str
    payload: dict
    tier: int
    allowed: bool
    needs_phone: bool
    gate: dict | None
    created_at: str


def _j(v) -> str | None:
    return None if v is None else json.dumps(v, ensure_ascii=False)


def _l(s):
    return None if s is None else json.loads(s)


def _add_contact(conn, c: Contact) -> None:
    conn.execute("INSERT OR REPLACE INTO contacts(email,shipper,name,phone,verified_on) VALUES (?,?,?,?,?)",
                 (c.email, c.shipper, c.name, c.phone, c.verified_on))


def list_contacts(conn) -> list[Contact]:
    return [Contact(**{f.name: r[f.name] for f in fields(Contact)})
            for r in conn.execute("SELECT * FROM contacts ORDER BY email")]


def _add_mail(conn, m: dict) -> int:
    return conn.execute(
        "INSERT INTO mails(thread_id,from_addr,display_name,reply_to,to_addr,subject,body,received_at,"
        "attachments_json) VALUES (?,?,?,?,?,?,?,?,?)",
        (m.get("thread_id"), m["from_addr"], m.get("display_name"), m.get("reply_to"), m.get("to_addr"),
         m.get("subject"), m["body"], m.get("received_at"), _j(m.get("attachments", [])))).lastrowid


def _mail_from_row(r) -> Mail:
    d = dict(r)
    d["attachments"] = json.loads(d.pop("attachments_json"))
    return Mail(**d)


def get_mail(conn, id: int) -> Mail:
    r = conn.execute("SELECT * FROM mails WHERE id=?", (id,)).fetchone()
    if r is None:
        raise KeyError(id)
    return _mail_from_row(r)


def list_mails(conn) -> list[Mail]:
    return [_mail_from_row(r) for r in conn.execute("SELECT * FROM mails ORDER BY id")]


def _add_tool_call(conn, run_id, step, tool, args, ok, result, error, at: datetime | None = None) -> None:
    conn.execute(
        "INSERT INTO tool_calls(run_id,step,tool,args_json,ok,result_json,error,at) VALUES (?,?,?,?,?,?,?,"
        "COALESCE(?,strftime('%Y-%m-%dT%H:%M:%fZ','now')))",
        (run_id, step, tool, _j(args), int(ok), _j(result), error, utc_iso(at) if at else None))


def run_tool_calls(conn, run_id) -> list[ToolCall]:
    out = []
    for r in conn.execute("SELECT * FROM tool_calls WHERE run_id=? ORDER BY id", (run_id,)):
        d = dict(r)
        d.update(args=_l(d.pop("args_json")), result=_l(d.pop("result_json")), ok=bool(d["ok"]))
        out.append(ToolCall(**d))
    return out


def _add_run(conn, run: dict) -> None:
    conn.execute(
        "INSERT INTO agent_runs(run_id,mail_id,started_at,ended_at,status,category,summary,steps,cost_usd,"
        "seconds,prompt_version,config_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (run["run_id"], run.get("mail_id"), run.get("started_at"), run.get("ended_at"), run.get("status"),
         run.get("category"), run.get("summary"), run.get("steps"), run.get("cost_usd"), run.get("seconds"),
         run.get("prompt_version"), _j(run.get("config"))))


def _add_proposal(conn, p: dict, at: datetime | None = None) -> int:
    return conn.execute(
        "INSERT INTO proposals(run_id,mail_id,case_id,case_version,kind,payload_json,tier,allowed,needs_phone,"
        "gate_json,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,COALESCE(?,strftime('%Y-%m-%dT%H:%M:%fZ','now')))",
        (p.get("run_id"), p.get("mail_id"), p.get("case_id"), p.get("case_version"), p["kind"],
         _j(p["payload"]), p.get("tier"), int(p["allowed"]), int(p.get("needs_phone", False)), _j(p.get("gate")),
         utc_iso(at) if at else None)).lastrowid


def _proposal_from_row(r) -> Proposal:
    d = dict(r)
    d.update(payload=_l(d.pop("payload_json")), gate=_l(d.pop("gate_json")),
             allowed=bool(d["allowed"]), needs_phone=bool(d["needs_phone"]))
    return Proposal(**d)


def pending_proposals(conn, mail_id: int | None = None) -> list[Proposal]:
    sql = ("SELECT * FROM proposals p WHERE allowed=1 AND NOT EXISTS"
           "(SELECT 1 FROM decisions d WHERE d.proposal_id=p.id)")
    args: tuple = ()
    if mail_id is not None:
        sql, args = sql + " AND mail_id=?", (mail_id,)
    return [_proposal_from_row(r) for r in conn.execute(sql + " ORDER BY id", args)]


def _add_decision(conn, proposal_id, decision, username, phone_confirmed: bool, reason, at: datetime | None = None) -> None:
    conn.execute(
        "INSERT INTO decisions(proposal_id,decision,username,phone_confirmed,reason,at) VALUES "
        "(?,?,?,?,?,COALESCE(?,strftime('%Y-%m-%dT%H:%M:%fZ','now')))",
        (proposal_id, decision, username, int(phone_confirmed), reason, utc_iso(at) if at else None))
