import json
import os
import subprocess
from subprocess import CompletedProcess

import pytest

from sr_validator.extract.claude_cli import SAFE_FLAGS, ExtractionError, extract_with_claude, run_claude


def fake(stdout, returncode=0):
    return lambda *a, **k: CompletedProcess(a, returncode, stdout=stdout, stderr="")


def ok(result):
    return json.dumps({"result": result, "total_cost_usd": 0.012, "is_error": False})


@pytest.fixture(autouse=True)
def has_cli(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda n: "claude")


def test_parses_fenced_json():
    r = extract_with_claude("t", runner=fake(ok('```json\n{"booking_no":"KB1"}\n```')))
    assert r.raw["booking_no"] == "KB1" and r.cost_usd == 0.012


def test_prose_around_json():
    r = extract_with_claude("t", runner=fake(ok('결과입니다: {"a": {"b": 1}} 끝')))
    assert r.raw == {"a": {"b": 1}}


def test_non_json_result():
    with pytest.raises(ExtractionError):
        extract_with_claude("t", runner=fake(ok("죄송합니다")))


def test_is_error():
    with pytest.raises(ExtractionError):
        extract_with_claude("t", runner=fake(json.dumps({"result": "x", "is_error": True})))


def test_nonzero_exit_and_garbage():
    with pytest.raises(ExtractionError):
        run_claude("t", runner=fake("not json", returncode=1))


def test_timeout():
    def r(*a, **k):
        raise subprocess.TimeoutExpired("claude", 1)
    with pytest.raises(ExtractionError):
        run_claude("t", runner=r)


def test_cli_missing(monkeypatch):
    def r(*a, **k):
        raise FileNotFoundError
    with pytest.raises(ExtractionError, match="CLI"):
        run_claude("t", runner=r)
    monkeypatch.setattr("shutil.which", lambda n: None)
    with pytest.raises(ExtractionError, match="CLI"):
        run_claude("t", runner=r)


def test_safe_invocation():
    seen = {}

    def r(argv, **k):
        seen.update(argv=argv, cwd=k["cwd"], input=k["input"], existed=os.path.isdir(k["cwd"]))
        return CompletedProcess(argv, 0, stdout=ok("{}"), stderr="")
    run_claude("PROMPT", runner=r)
    a = seen["argv"]
    assert a[1:] == SAFE_FLAGS
    assert a[a.index("--tools") + 1] == "" and "--strict-mcp-config" in a
    assert seen["input"] == "PROMPT" and seen["existed"] and not os.path.exists(seen["cwd"])
