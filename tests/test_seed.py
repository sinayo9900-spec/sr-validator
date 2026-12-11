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
