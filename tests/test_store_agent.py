import sqlite3

import pytest

from sr_validator import store
from sr_validator.identity import Contact

RUN = dict(run_id="r1", mail_id=1, started_at="t0", ended_at="t1", status="done", category="si",
           summary="s", steps=2, cost_usd=0.1, seconds=1.5, prompt_version="v1", config={"k": "한"})


def _prop(**kw):
    p = dict(run_id="r1", mail_id=1, case_id=None, case_version=None, kind="draft_reply",
             payload={"text": "안녕"}, tier=1, allowed=True, needs_phone=False, gate={"ok": True})
    return {**p, **kw}


def _mail(conn):
    with conn:
        return store._add_mail(conn, dict(thread_id="t", from_addr="a@b.com", display_name="A", reply_to=None,
                                          to_addr="x@y.com", subject="s", body="b", received_at="now",
                                          attachments=[{"id": "a1", "filename": "f.pdf", "path": "/p"}]))


@pytest.fixture
def conn(tmp_path):
    return store.connect(tmp_path / "a.db")


def _insert(conn, table):
    with conn:
        if table == "agent_runs":
            store._add_run(conn, RUN)
        elif table == "tool_calls":
            store._add_tool_call(conn, "r1", 1, "t", {"a": 1}, True, {"r": 1}, None)
        elif table == "proposals":
            store._add_proposal(conn, _prop())
        else:
            pid = store._add_proposal(conn, _prop())
            store._add_decision(conn, pid, "approved", "u", True, None)


@pytest.mark.parametrize("table", ["agent_runs", "tool_calls", "proposals", "decisions"])
def test_append_only(conn, table):
    _insert(conn, table)
    with pytest.raises(sqlite3.DatabaseError, match="기록은 수정·삭제할 수 없습니다"):
        conn.execute(f"UPDATE {table} SET id=id" if table != "agent_runs" else "UPDATE agent_runs SET steps=9")
    with pytest.raises(sqlite3.DatabaseError, match="기록은 수정·삭제할 수 없습니다"):
        conn.execute(f"DELETE FROM {table}")
    rowid = "run_id" if table == "agent_runs" else "id"
    with pytest.raises(sqlite3.DatabaseError, match="기록은 수정·삭제할 수 없습니다"):
        conn.execute(f"INSERT OR REPLACE INTO {table}({rowid}) SELECT {rowid} FROM {table}")


def test_double_decision(conn):
    with conn:
        pid = store._add_proposal(conn, _prop())
        store._add_decision(conn, pid, "approved", "u", False, None)
    with pytest.raises(sqlite3.IntegrityError), conn:
        store._add_decision(conn, pid, "rejected", "u", False, "x")


def test_pending_excludes_blocked_and_decided(conn):
    with conn:
        store._add_proposal(conn, _prop(allowed=False))
        done = store._add_proposal(conn, _prop())
        store._add_decision(conn, done, "rejected", "u", False, "no")
        wait = store._add_proposal(conn, _prop(mail_id=2, needs_phone=True))
    assert [p.id for p in store.pending_proposals(conn)] == [wait]
    p = store.pending_proposals(conn, mail_id=2)[0]
    assert p.payload == {"text": "안녕"} and p.gate == {"ok": True} and p.needs_phone is True and p.allowed is True
    assert store.pending_proposals(conn, mail_id=1) == []


def test_mail_roundtrip(conn):
    mid = _mail(conn)
    m = store.get_mail(conn, mid)
    assert m.attachments == [{"id": "a1", "filename": "f.pdf", "path": "/p"}]
    assert [x.id for x in store.list_mails(conn)] == [mid]


def test_contacts_and_tool_calls_and_run(conn):
    with conn:
        store._add_contact(conn, Contact("S", "N", "a@b.com", "010", "2026-01-01"))
        store._add_tool_call(conn, "r1", 1, "look", {"a": "한"}, False, None, "오류")
        store._add_run(conn, RUN)
    assert store.list_contacts(conn) == [Contact("S", "N", "a@b.com", "010", "2026-01-01")]
    tc = store.run_tool_calls(conn, "r1")[0]
    assert tc.args == {"a": "한"} and tc.ok is False and tc.error == "오류" and tc.result is None
    assert conn.execute("SELECT config_json FROM agent_runs").fetchone()[0] == '{"k": "한"}'


def test_decision_check(conn):
    with conn:
        pid = store._add_proposal(conn, _prop())
    with pytest.raises(sqlite3.IntegrityError), conn:
        store._add_decision(conn, pid, "maybe", "u", False, None)


def test_replace_decision_blocked(conn):
    with conn:
        pid = store._add_proposal(conn, _prop())
        store._add_decision(conn, pid, "approved", "u", False, None)
    with pytest.raises(sqlite3.DatabaseError, match="기록은 수정·삭제할 수 없습니다"):
        conn.execute("INSERT OR REPLACE INTO decisions(id,proposal_id,decision,username) VALUES (99,?,'rejected','x')", (pid,))
    assert conn.execute("SELECT decision FROM decisions").fetchone()[0] == "approved"


def test_contact_replace_still_works(conn):
    with conn:
        store._add_contact(conn, Contact("S", "N", "a@b.com", "1", "d"))
        store._add_contact(conn, Contact("S2", "N", "a@b.com", "2", "d"))
    assert [c.shipper for c in store.list_contacts(conn)] == ["S2"]


def test_old_db_rejected(tmp_path):
    p = tmp_path / "old.db"
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE history(id INTEGER PRIMARY KEY, kind TEXT CHECK(kind IN ('edit')))")
    c.commit()
    c.close()
    with pytest.raises(RuntimeError, match="이전 버전"):
        store.connect(p)
