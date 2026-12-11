import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from random import Random

import pytest

from sr_validator.generator.values import make_case
from sr_validator.schema import save_bookings
from sr_validator.store import connect, get_user, list_cases, list_history

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
from seed_demo import seed  # noqa: E402

NOW = datetime(2026, 12, 10, 3, 0, tzinfo=UTC)


@pytest.fixture
def demo(tmp_path):
    d = tmp_path / "demo"
    d.mkdir()
    bks, truth, ext = [], [], []
    for i in range(4):
        sr, b = make_case(Random(i))
        cid = f"{i + 1:04d}"
        (d / f"{cid}.txt").write_text(f"S/R {sr.booking_no}", encoding="utf-8")
        bks.append(b)
        truth.append({"id": cid, "file": f"{cid}.txt", "injected": [], "sr": sr.to_dict()})
        raw = sr.to_dict()
        if i == 1:
            raw["hs_code"] = "999999"  # 실제 AI 오독을 흉내 낸 가짜 추출(테스트 전용)
        ext.append({"id": cid, "raw": raw, "cost_usd": 0.04, "seconds": 5.0})
    save_bookings(bks, d / "bookings.csv")
    (d / "truth.jsonl").write_text("".join(json.dumps(t) + "\n" for t in truth), encoding="utf-8")
    (d / "extractions.jsonl").write_text("".join(json.dumps(e) + "\n" for e in ext), encoding="utf-8")
    return d


def test_seed_requires_real_extractions(demo, tmp_path):
    (demo / "extractions.jsonl").unlink()
    with pytest.raises(SystemExit):
        seed(tmp_path / "a.db", demo, NOW)


def test_seed_builds_team_state(demo, tmp_path):
    seed(tmp_path / "a.db", demo, NOW)
    conn = connect(tmp_path / "a.db")
    cases = list_cases(conn)
    assert len(cases) == 4
    assert get_user(conn, "viewer", "demo1234").role == "조회 전용"
    assert sum(c.assignee is None for c in cases) >= 2


def test_ai_misread_only_from_real_diff(demo, tmp_path):
    seed(tmp_path / "a.db", demo, NOW)
    h = [x for x in list_history(connect(tmp_path / "a.db")) if x.reason_type == "ai_misread"]
    assert {x.field for x in h} == {"hs_code"}
    assert [(x.old_value, x.reason) for x in h] == [("999999", "원문 대조")]
