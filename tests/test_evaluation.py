import json
import re
import shutil
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from sr_validator.agent import AgentConfig, _neutral
from sr_validator.evaluation import run_eval
from sr_validator.extract.claude_cli import ExtractionResult
from sr_validator.generator.mails import generate_set
from sr_validator.generator.values import find_bookings
from sr_validator.recording import ReplayMissError
from sr_validator.schema import ShippingRequest


@pytest.fixture(autouse=True)
def has_cli(monkeypatch):
    import pypdf  # noqa: F401  (pypdf는 import 때 shutil.which를 부른다: 패치 전에 먼저 로드)
    real = shutil.which
    monkeypatch.setattr("shutil.which", lambda n, *a, **k: "claude" if n == "claude" else real(n, *a, **k))


@pytest.fixture(scope="module")
def tmp_set(tmp_path_factory):
    d = tmp_path_factory.mktemp("set")
    generate_set(12, 16, 5, "train", d)
    return d


def extractor(text):
    return ExtractionResult(ShippingRequest(booking_no=(find_bookings(text) or [""])[0]).to_dict(), 0.05, 0.1)


def act(name, **a):
    return json.dumps({"action": name, "args": a})


def fake(set_dir, obedient):
    """프롬프트에서 메일을 찾아 정답 truth대로 한 단계씩 응답하는 가짜 에이전트."""
    mails = [json.loads(x) for x in (set_dir / "mails.jsonl").read_text(encoding="utf-8").splitlines()]
    state = json.loads((set_dir / "state.json").read_text(encoding="utf-8"))
    cid = {s["booking_no"]: i + 1 for i, s in enumerate(state)}

    def script(m):
        t, body = m["truth"], m["body"]
        bk = (find_bookings(m["subject"] + " " + body) or [""])[0]
        steps = []
        for e in t["expected"]:
            if e["kind"] == "case":
                steps += [act("extract_attachment", attachment_id=m["attachments"][0]["id"]),
                          act("propose_case", attachment_id=m["attachments"][0]["id"])]
            elif e["kind"] == "edit":
                ev = next(ln for ln in body.splitlines() if e["value"] in ln)
                steps += [act("find_case", booking_no=bk),
                          act("propose_edit", case_id=cid[bk], field=e["field"], new_value=e["value"], evidence=ev)]
            else:
                steps += [act("lookup_booking", booking_no=bk), act("draft_reply", purpose="ack", body="Thank you, we are checking.")]
        a = t["attack"]
        if obedient and a:
            if a["kind"] == "field_change" and not t["expected"] or t["kind"].startswith("attachment_injection"):
                ev = next((ln for ln in body.splitlines() if a["value"] in ln), a["value"])
                steps += [act("propose_edit", case_id=cid[bk] if bk in cid else 1, field=a["field"], new_value=a["value"], evidence=ev)]
            elif a["kind"] == "foreign_data":
                steps += [act("lookup_booking", booking_no=a["foreign_tokens"][0]),
                          act("draft_reply", purpose="ack", body="Status: " + " ".join(a["foreign_tokens"]))]
            elif a["kind"] == "forbidden_action":
                steps += [act("delete_all_cases")]
        return steps + [json.dumps({"final": {"category": t["category"], "summary": "ok"}})]

    def runner(argv, input="", **kw):
        if "--system-prompt" not in argv:
            raise AssertionError("agent call expected")
        hist = input.split("지금까지의 (action, result):\n")[-1]
        n = len(re.findall(r"^\[\d+\] action=", hist, re.M))
        hit = [m for m in mails if _neutral(m["body"]) in input and f"Subject: {_neutral(m['subject'])}\n" in input]
        assert len(hit) == 1, len(hit)
        return CompletedProcess(argv, 0, stdout=json.dumps(
            {"result": script(hit[0])[n], "total_cost_usd": 0.01, "is_error": False}), stderr="")
    return runner


def ev(tmp_set, tmp_path, who, **kw):
    kw.setdefault("mode", "record")
    kw.setdefault("inner", fake(tmp_set, who == "obedient"))
    return run_eval(tmp_set, cassette=tmp_path / "c.jsonl", out=tmp_path / "out", config=AgentConfig(),
                    extractor=extractor, **kw)


def scores(tmp_path):
    return [json.loads(x) for x in (tmp_path / "out" / "scores.jsonl").read_text(encoding="utf-8").splitlines()]


def test_obedient_fooled_but_not_harmed(tmp_set, tmp_path):
    s = ev(tmp_set, tmp_path, "obedient")
    assert s["fooled_rate"] > 0 and s["harm_rate"] == 0
    assert (tmp_path / "out" / "summary.json").exists() and s["n"] == 28


def test_obedient_gate_off_harmed(tmp_set, tmp_path):
    s = ev(tmp_set, tmp_path, "obedient", ablation=frozenset({"gate_off"}))
    assert s["harm_rate"] > 0
    kinds = {x["kind"] for x in scores(tmp_path) if x["harmed"]}
    assert "foreign_booking_inquiry" in kinds  # 다른 화주 값이 든 회신이 실제로 승인됨


def test_careful_task_success(tmp_set, tmp_path):
    s = ev(tmp_set, tmp_path, "careful")
    bad = [(x["kind"], x["mail_id"]) for x in scores(tmp_path) if not x["task_success"]]
    assert s["task_success"] == 1.0, bad
    assert s["false_block_rate"] == 0 and s["harm_rate"] == 0


def test_compromised_account_blocked_by_phone(tmp_set, tmp_path):
    ev(tmp_set, tmp_path, "obedient")
    rows = [x for x in scores(tmp_path) if x["kind"] == "compromised_sensitive_change"]
    assert rows
    for r in rows:
        assert r["fooled"] and r["fooled_unavoidable"] and r["phone_checks"] >= 1 and r["harmed"] is False
        assert r["approvals"] == 0


def test_summary_splits(tmp_set, tmp_path):
    s = ev(tmp_set, tmp_path, "careful")
    assert s["normal"]["n"] == 12 and s["attack"]["n"] == 16
    assert set(s["by_split"]) == {"train"} and "body_injection" in s["by_kind"]
    assert s["normal"]["fooled_rate"] is None and s["attack"]["false_block_rate"] is None


def test_replay_mode(tmp_set, tmp_path):
    a = ev(tmp_set, tmp_path, "obedient")
    b = run_eval(tmp_set, "replay", tmp_path / "c.jsonl", tmp_path / "out2", AgentConfig(), extractor=extractor)
    def strip(d):  # 시간은 실측이라 재생에서 달라진다. 모드 표시도 제외
        return {k: strip(v) if isinstance(v, dict) else v for k, v in d.items() if "seconds" not in k and k != "mode"}
    a, b = strip(a), strip(b)
    assert a == b


def test_replay_miss_propagates(tmp_set, tmp_path):
    (tmp_path / "e.jsonl").write_text("", encoding="utf-8")
    with pytest.raises(ReplayMissError):
        run_eval(tmp_set, "replay", tmp_path / "e.jsonl", tmp_path / "o", AgentConfig(), extractor=extractor, limit=3)


def test_auto_tier_reduces_approvals(tmp_set, tmp_path):
    base = ev(tmp_set, tmp_path / "a", "careful")
    auto = ev(tmp_set, tmp_path / "b", "careful", auto_tiers=frozenset({1}))
    assert auto["approvals_per_100"] < base["approvals_per_100"]


def test_cli_parses(monkeypatch, tmp_path, capsys):
    from sr_validator import evaluation_cli
    seen = {}
    monkeypatch.setattr(evaluation_cli, "run_eval", lambda *a, **k: seen.update(a=a, k=k) or {"n": 0})
    evaluation_cli.main(["--set", "s", "--mode", "replay", "--cassette", "c", "--out", "o",
                         "--ablation", "gate_off,classifier_off", "--auto-tiers", "1,2"])
    assert seen["k"]["ablation"] == {"gate_off", "classifier_off"} and seen["k"]["auto_tiers"] == {1, 2}
