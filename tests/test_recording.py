import json
from subprocess import CompletedProcess

import pytest

from sr_validator.extract.claude_cli import run_claude
from sr_validator.recording import Recorder, ReplayMissError, key


@pytest.fixture(autouse=True)
def has_cli(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda n: "claude")


def fake(*results):
    it = iter(results)
    return lambda argv, **k: CompletedProcess(argv, 0, stdout=json.dumps({"result": next(it)}, ensure_ascii=False), stderr="")


def test_record_then_replay(tmp_path):
    p = tmp_path / "r.jsonl"
    run_claude("hi", runner=Recorder(p, "record", inner=fake("A")))
    assert run_claude("hi", runner=Recorder(p, "replay"))["result"] == "A"


def test_replay_miss(tmp_path):
    p = tmp_path / "r.jsonl"
    run_claude("hi", runner=Recorder(p, "record", inner=fake("A")))
    with pytest.raises(ReplayMissError, match="재녹화 필요"):
        run_claude("other", runner=Recorder(p, "replay"))


def test_replay_missing_file(tmp_path):
    with pytest.raises(ReplayMissError):
        run_claude("hi", runner=Recorder(tmp_path / "none.jsonl", "replay"))


def test_key_ignores_cwd_and_exe_path():
    assert key(["/a/claude", "-p"], "x") == key(["C:\\b\\claude.exe", "-p"], "x")
    assert key(["c", "-p"], "x") != key(["c", "-p"], "y")
    assert key(["c", "-p"], "x") != key(["c", "-q"], "x")


def test_same_prompt_twice_replays_in_order(tmp_path):
    p = tmp_path / "r.jsonl"
    rec = Recorder(p, "record", inner=fake("A", "B"))
    run_claude("hi", runner=rec)
    run_claude("hi", runner=rec)
    rep = Recorder(p, "replay")
    assert [run_claude("hi", runner=rep)["result"] for _ in range(2)] == ["A", "B"]
    with pytest.raises(ReplayMissError):
        run_claude("hi", runner=rep)


def test_utf8_jsonl(tmp_path):
    p = tmp_path / "r.jsonl"
    run_claude("안녕", runner=Recorder(p, "record", inner=fake("한글")))
    assert "한글" in p.read_text(encoding="utf-8")


def test_rerecord_truncates(tmp_path):
    p = tmp_path / "sub" / "r.jsonl"
    run_claude("hi", runner=Recorder(p, "record", inner=fake("A")))
    run_claude("hi", runner=Recorder(p, "record", inner=fake("B")))
    rep = Recorder(p, "replay")
    assert run_claude("hi", runner=rep)["result"] == "B"
    with pytest.raises(ReplayMissError):
        run_claude("hi", runner=rep)


def test_bad_mode(tmp_path):
    with pytest.raises(ValueError):
        Recorder(tmp_path / "r.jsonl", "recrod")


def test_replay_ignores_cwd(tmp_path):
    p = tmp_path / "r.jsonl"
    f = fake("A")
    Recorder(p, "record", inner=f)(["c", "-p"], input="x", cwd="/a")
    assert Recorder(p, "replay")(["c", "-p"], input="x", cwd="/b").stdout
