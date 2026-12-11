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
    r = extract_with_claude("t", runner=fake(ok('결과입니다: {"booking_no": {"b": 1}} 끝')))
    assert r.raw == {"booking_no": {"b": 1}}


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


def test_oserror():
    def r(*a, **k):
        raise PermissionError("denied")
    with pytest.raises(ExtractionError, match="실행할 수 없습니다"):
        run_claude("t", runner=r)


def test_skips_foreign_dict_in_array():
    r = extract_with_claude("t", runner=fake(ok('[{"no":"X"}] {"booking_no":"KB2"}')))
    assert r.raw == {"booking_no": "KB2"}


def test_prompt_cwd_which_and_cost(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda n: "/x/claude")
    seen = []

    def r(argv, **k):
        seen.append((argv, k["cwd"], k["input"]))
        return CompletedProcess(argv, 0, stdout=json.dumps({"result": '{"booking_no":"A"}'}), stderr="")
    res = extract_with_claude("t", runner=r)
    extract_with_claude("t", runner=r)
    assert seen[0][0][0] == "/x/claude" and seen[0][1] != seen[1][1]
    assert all(w in seen[0][2] for w in ("booking_no", "null", "JSON"))
    assert res.cost_usd is None


def test_safe_flags_pinned():
    assert SAFE_FLAGS == ["-p", "--output-format", "json", "--tools", "", "--strict-mcp-config",
                          "--setting-sources", "", "--disable-slash-commands", "--no-session-persistence"]


def _capture():
    calls = []

    def r(argv, **k):
        calls.append(argv)
        return CompletedProcess(argv, 0, stdout=ok('{"booking_no":"A"}'), stderr="")
    return calls, r


def test_system_prompt_passed():
    calls, r = _capture()
    run_claude("x", runner=r, system_prompt="S")
    run_claude("x", runner=r)
    a = calls[0]
    assert a[1:1 + len(SAFE_FLAGS)] == SAFE_FLAGS and a[a.index("--system-prompt") + 1] == "S"
    assert "--system-prompt" not in calls[1]


def test_extract_uses_safe_flags():
    calls, r = _capture()
    extract_with_claude("t", runner=r)
    assert calls[0][1:] == SAFE_FLAGS


def test_cmd_exe_rejects_system_prompt(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda n: "C:/x/claude.CMD")
    calls, r = _capture()
    with pytest.raises(ExtractionError, match="명령줄"):
        run_claude("x", runner=r, system_prompt="S")
    run_claude("x", runner=r)
    assert len(calls) == 1
