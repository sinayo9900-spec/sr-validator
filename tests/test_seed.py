import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from sr_validator.schema import load_bookings
from sr_validator.workflow import review_state, urgency
from sr_validator.store import connect, get_user, list_cases, list_history

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
from seed_demo import seed  # noqa: E402

NOW = datetime(2026, 12, 10, 3, 0, tzinfo=UTC)


def test_seed_requires_real_extractions(demo, tmp_path):
    (demo / "extractions.jsonl").unlink()
    with pytest.raises(SystemExit):
        seed(tmp_path / "a.db", demo, NOW)


def test_seed_builds_team_state(demo, tmp_path):
    seed(tmp_path / "a.db", demo, NOW)
    conn = connect(tmp_path / "a.db")
    cases = list_cases(conn)
    assert len(cases) == 6
    assert get_user(conn, "viewer", "demo1234").role == "조회 전용"
    assert sum(c.assignee is None for c in cases) >= 2


def test_ai_misread_only_from_real_diff(demo, tmp_path):
    seed(tmp_path / "a.db", demo, NOW)
    h = [x for x in list_history(connect(tmp_path / "a.db")) if x.reason_type == "ai_misread"]
    assert {x.field for x in h} == {"hs_code"}
    assert [(x.old_value, x.reason) for x in h] == [("999999", "원문 대조")]


def test_seed_distribution_and_ack(demo, tmp_path):
    seed(tmp_path / "a.db", demo, NOW)
    conn = connect(tmp_path / "a.db")
    cases = list_cases(conn)
    ug = [urgency(c, NOW) for c in cases]
    assert ug.count("red") == 2 and ug.count("orange") == 2 and ug.count("past") == 2
    assert {c.status for c in cases[4:]} == {"완료"}
    assert all(c.si_cutoff[:10] == "2026-12-09" for c in cases[4:])  # 서울 기준 어제
    h = list_history(conn)
    assert sorted(x.kind for x in h if x.kind in ("complete", "force_complete")) == ["complete", "force_complete"]
    acks = [x for x in h if x.kind == "ack"]
    assert [x.case_id for x in acks] == [cases[2].id]
    bk = load_bookings(demo / "bookings.csv")
    assert not [i for i in review_state(conn, cases[2].id, bk).unresolved if i.code == "VGM_MISMATCH"]


def _rewrite(demo, fn):
    p = demo / "extractions.jsonl"
    p.write_text("".join(json.dumps(fn(json.loads(x))) + "\n" for x in p.read_text(encoding="utf-8").splitlines()),
                 encoding="utf-8")


def test_seed_rejects_stale_or_missing_hash(demo, tmp_path):
    (demo / "0003.txt").write_text("changed", encoding="utf-8")
    with pytest.raises(SystemExit, match="extract_demo"):
        seed(tmp_path / "a.db", demo, NOW)
    _rewrite(demo, lambda e: {k: v for k, v in e.items() if k != "text_sha256"})
    with pytest.raises(SystemExit, match="extract_demo"):
        seed(tmp_path / "b.db", demo, NOW)


def test_extract_demo_reextracts_only_changed(demo, monkeypatch, capsys):
    import extract_demo
    from sr_validator.extract.claude_cli import ExtractionResult
    monkeypatch.setattr(extract_demo, "DEMO", demo)
    calls = []
    monkeypatch.setattr(extract_demo, "extract_with_claude",
                        lambda text: calls.append(text) or ExtractionResult({"booking_no": "X"}, 0.0, 0.1))
    assert extract_demo.main() == 0 and calls == []  # 해시가 모두 맞으면 호출 없음
    (demo / "0002.txt").write_text("changed", encoding="utf-8")
    assert extract_demo.main() == 0 and calls == ["changed"]
    last = [json.loads(x) for x in (demo / "extractions.jsonl").read_text(encoding="utf-8").splitlines()][-1]
    assert last["id"] == "0002" and last["text_sha256"]


def test_seed_stores_bytes_for_all_cases(demo, tmp_path):
    from sr_validator.store import get_version_file
    seed(tmp_path / "t.db", demo, NOW)
    conn = connect(tmp_path / "t.db")
    cases = list_cases(conn)
    assert cases
    for c in cases:
        name, _, data = get_version_file(conn, c.id, 1)
        assert data == (demo / name).read_bytes()


def test_digest_ignores_line_endings():
    from demo_hash import text_digest
    assert text_digest("a\r\nb\r\n") == text_digest("a\nb\n")


def test_seed_replays_heldout_cassette(demo, tmp_path, monkeypatch):
    """eval 방식(새 DB에 상태 시드 → 처리)으로 녹화한 것을 seed가 미스 없이 재생한다."""
    import json
    from sr_validator import intake, store
    from sr_validator.agent import AgentConfig
    from sr_validator.extract.claude_cli import extract_with_claude
    from sr_validator.identity import Contact, save_contacts
    from sr_validator.recording import Recorder
    from sr_validator.schema import Booking, save_bookings
    import functools
    from subprocess import CompletedProcess
    monkeypatch.setattr("shutil.which", lambda n: "claude")
    hd = tmp_path / "heldout"
    hd.mkdir()
    b = Booking("KB7000001", "V 1E", "ALPHA CO", "KRPUS", "VNSGN", {"20GP": 1}, "2026-12-14T16:00")
    save_bookings([b], hd / "bookings.csv")
    save_contacts([Contact("ALPHA CO", "Kim", "kim@alpha.com", "+82-2-0", "2026-01-01")], hd / "contacts.csv")
    (hd / "state.json").write_text(json.dumps([{"booking_no": "KB7000001", "raw": {"booking_no": "KB7000001", "shipper": "ALPHA CO"}}]), encoding="utf-8")
    m = {"thread_id": "t1", "from_addr": "kim@alpha.com", "display_name": "Kim", "reply_to": None, "to_addr": "d@x", "subject": "q",
         "body": "hello", "received_at": "2026-12-10T09:00", "attachments": []}
    (hd / "mails.jsonl").write_text(json.dumps(m) + "\n", encoding="utf-8")
    final = json.dumps({"result": json.dumps({"final": {"category": "inquiry", "summary": "ok"}}), "total_cost_usd": 0, "is_error": False})
    cass = tmp_path / "heldout.jsonl"
    rec = Recorder(cass, "record", inner=lambda argv, input=None, **k: CompletedProcess(argv, 0, stdout=final, stderr=""))
    ec = store.connect(tmp_path / "eval.db")
    bk = {"KB7000001": b}
    with ec:
        store._add_contact(ec, Contact("ALPHA CO", "Kim", "kim@alpha.com", "+82-2-0", "2026-01-01"))
        mid = store._add_mail(ec, m)
    intake.process_mail(ec, mid, bk, rec, functools.partial(extract_with_claude, runner=rec), AgentConfig(),
                        datetime(2026, 12, 11, tzinfo=UTC), base_dir=hd)
    seed(tmp_path / "s.db", demo, NOW, hd, cassette=cass)
    c = store.connect(tmp_path / "s.db")
    assert [r["status"] for r in c.execute("SELECT status FROM agent_runs")] == ["done"]
    assert store.find_case(c, "KB7000001") is not None
    # 녹화가 없는 메일은 건너뛰고 "녹화 없음"으로 남긴다
    (hd / "mails.jsonl").write_text(json.dumps({**m, "subject": "other", "thread_id": "t2"}) + "\n", encoding="utf-8")
    seed(tmp_path / "s2.db", demo, NOW, hd, cassette=cass)
    c = store.connect(tmp_path / "s2.db")
    assert [tuple(r) for r in c.execute("SELECT status, summary FROM agent_runs")] == [("error", "녹화 없음")] and len(store.list_mails(c)) == 1
