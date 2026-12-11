import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from random import Random

import pytest

from sr_validator.generator.values import make_case
from sr_validator.schema import save_bookings
from sr_validator.workflow import review_state, urgency
from sr_validator.schema import load_bookings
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
