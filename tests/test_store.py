import re
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from sr_validator.extract.claude_cli import ExtractionResult
from sr_validator.store import (HistoryEntry, add_user, _add_version, _append_history, connect,
                                _create_case, find_case, get_case, get_user, latest_version,
                                list_cases, list_history, _set_assignee, _set_status)

NOW = datetime(2026, 12, 1, 9, 0)


def mkcase(conn):
    return _create_case(conn, "KB1234567", "SUNRISE STAR 2612E", "ACME", "BUSAN", "JAKARTA", "2026-12-05")


def entry(case_id, reason="r"):
    return HistoryEntry(id=0, at="ignored", username="damdang", case_id=case_id, version_no=1,
                        kind="edit", field="pod", old_value="a", new_value="b", reason=reason,
                        reason_type="ai_misread")


def test_connect_creates_parent_and_is_idempotent(tmp_path):
    p = tmp_path / "x" / "y" / "a.db"
    connect(p).close()
    conn = connect(p)
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_history_is_append_only(tmp_path):
    conn = connect(tmp_path / "a.db")
    cid = mkcase(conn)
    _append_history(conn, entry(cid))
    with pytest.raises(sqlite3.DatabaseError, match="이력은 수정·삭제할 수 없습니다"):
        conn.execute("UPDATE history SET reason='x'")
    with pytest.raises(sqlite3.DatabaseError, match="이력은 수정·삭제할 수 없습니다"):
        conn.execute("DELETE FROM history")
    with pytest.raises(sqlite3.DatabaseError, match="이력은 수정·삭제할 수 없습니다"):
        conn.execute("INSERT OR REPLACE INTO history(id, kind, reason) VALUES (1, 'edit', 'hacked')")
    rows = conn.execute("SELECT id, reason FROM history").fetchall()
    assert [(r["id"], r["reason"]) for r in rows] == [(1, "r")]


def test_history_at_filled_by_db_and_newest_first(tmp_path):
    conn = connect(tmp_path / "a.db")
    c1, c2 = mkcase(conn), _create_case(conn, "B2", "V", "S", "P", "D", "2026-12-06")
    _append_history(conn, entry(c1, "first"))
    _append_history(conn, entry(c2, "second"))
    _append_history(conn, entry(c1, "third"))
    allh = list_history(conn)
    assert [h.reason for h in allh] == ["third", "second", "first"]
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", allh[0].at)
    assert allh[0].id > allh[1].id
    assert [h.reason for h in list_history(conn, c1)] == ["third", "first"]


def test_versions_increment(tmp_path):
    conn = connect(tmp_path / "a.db")
    cid = mkcase(conn)
    ex = ExtractionResult(raw={"pod": "서울 JAKARTA"}, cost_usd=0.01, seconds=1.5)
    assert _add_version(conn, cid, "a.txt", "txt", "t", ex, "claude", NOW) == 1
    assert _add_version(conn, cid, "b.txt", "txt", "t2", ex, "claude", NOW) == 2
    v = latest_version(conn, cid)
    assert v.version_no == 2 and v.raw == {"pod": "서울 JAKARTA"} and v.cost_usd == 0.01
    assert "서울" in conn.execute("SELECT raw_json FROM versions").fetchone()[0]


def test_login_and_cases(tmp_path):
    conn = connect(tmp_path / "a.db")
    add_user(conn, "damdang", "demo1234", "담당자", "김서류")
    u = get_user(conn, "damdang", "demo1234")
    assert u.role == "담당자" and u.display_name == "김서류"
    assert get_user(conn, "damdang", "bad") is None and get_user(conn, "nobody", "x") is None
    cid = mkcase(conn)
    assert find_case(conn, "KB1234567").id == cid and find_case(conn, "nope") is None
    assert get_case(conn, cid).status == "검토 대기"
    _set_status(conn, cid, "완료")
    _set_assignee(conn, cid, "damdang")
    c = get_case(conn, cid)
    assert (c.status, c.assignee) == ("완료", "damdang") and list_cases(conn) == [c]


def test_created_at_utc_z(tmp_path):
    conn = connect(tmp_path / "a.db")
    cid = mkcase(conn)
    ex = ExtractionResult(raw={}, cost_usd=None, seconds=0.1)
    _add_version(conn, cid, "a", "txt", "t", ex, "c", datetime(2026, 12, 1, 9, 0))
    _add_version(conn, cid, "a", "txt", "t", ex, "c",
                datetime(2026, 12, 1, 18, 0, tzinfo=timezone(timedelta(hours=9))))
    rows = conn.execute("SELECT created_at FROM versions ORDER BY version_no").fetchall()
    assert [r[0] for r in rows] == ["2026-12-01T09:00:00.000Z"] * 2


@pytest.mark.parametrize("sql", [
    "INSERT INTO users VALUES ('u','h','해커','n')",
    "INSERT INTO cases(booking_no, status) VALUES ('X','이상한상태')",
    "INSERT INTO history(kind) VALUES ('bogus')",
    "INSERT INTO history(kind, reason_type) VALUES ('edit','bogus')",
])
def test_check_constraints(tmp_path, sql):
    conn = connect(tmp_path / "a.db")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(sql)


def test_get_user_unknown_runs_verify(tmp_path, monkeypatch):
    import sr_validator.store as st
    conn = connect(tmp_path / "a.db")
    calls = []
    monkeypatch.setattr(st, "verify_password", lambda p, h: calls.append(h) or False)
    assert get_user(conn, "ghost", "x") is None and calls == [st._DUMMY_HASH]


def test_get_version_file_none_when_missing(tmp_path):
    from sr_validator.store import get_version_file
    conn = connect(tmp_path / "a.db")
    with conn:
        cid = mkcase(conn)
        _add_version(conn, cid, "a.txt", "txt", "t", ExtractionResult({}, None, 0), "x", NOW)
        _add_version(conn, cid, "b.txt", "txt", "t", ExtractionResult({}, None, 0), "x", NOW, file_bytes=b"PK")
    assert get_version_file(conn, cid, 1) is None
    assert get_version_file(conn, cid, 2) == ("b.txt", "txt", b"PK")
    assert get_version_file(conn, cid, 9) is None


def test_connect_adds_file_bytes_column_to_old_db(tmp_path):
    p = tmp_path / "old.db"
    raw = sqlite3.connect(p)
    raw.executescript("""
    CREATE TABLE cases(id INTEGER PRIMARY KEY, booking_no TEXT NOT NULL UNIQUE, vessel_voyage TEXT, shipper TEXT,
      pol TEXT, pod TEXT, si_cutoff TEXT, status TEXT NOT NULL DEFAULT '검토 대기', assignee TEXT);
    CREATE TABLE versions(id INTEGER PRIMARY KEY, case_id INTEGER NOT NULL, version_no INTEGER NOT NULL,
      filename TEXT, fmt TEXT, text TEXT, raw_json TEXT NOT NULL, extractor TEXT, cost_usd REAL,
      seconds REAL, created_at TEXT, UNIQUE(case_id, version_no));
    INSERT INTO cases(booking_no) VALUES ('K1');
    INSERT INTO versions(case_id,version_no,filename,raw_json) VALUES (1,1,'a.txt','{}');
    """)
    raw.commit()
    raw.close()
    conn = connect(p)
    assert "file_bytes" in [r["name"] for r in conn.execute("PRAGMA table_info(versions)")]
    assert conn.execute("SELECT filename FROM versions").fetchone()[0] == "a.txt"
    assert latest_version(conn, 1).filename == "a.txt"
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
    assert {"history_no_update", "history_no_replace", "history_no_delete"} <= names
    conn.close()
    again = connect(p)
    assert "file_bytes" in [r["name"] for r in again.execute("PRAGMA table_info(versions)")]
