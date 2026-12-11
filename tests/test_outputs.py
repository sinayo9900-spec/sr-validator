import json
from subprocess import CompletedProcess

import pytest

from sr_validator.extract.claude_cli import ExtractionError
from sr_validator.outputs import bl_draft, email_draft_claude, email_draft_template
from sr_validator.schema import Container, Issue, ShippingRequest

ISSUES = [Issue("VGM_MISMATCH", "warning", "containers[0].vgm_kg", "VGM 불일치"),
          Issue("HS_FORMAT", "error", "hs_code", "HS 코드 형식 오류")]


@pytest.fixture(autouse=True)
def has_cli(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda n: "claude")


def fake(result, is_error=False):
    out = json.dumps({"result": result, "is_error": is_error})
    return lambda *a, **k: CompletedProcess(a, 0, stdout=out, stderr="")


def test_bl_draft_contains(clean_sr):
    d = bl_draft(clean_sr)
    assert "DRAFT - NOT NEGOTIABLE" in d and clean_sr.containers[0].no in d
    assert "HANBIT TRADING" in d and "030617" in d


def test_bl_draft_tolerates_empty():
    d = bl_draft(ShippingRequest())
    assert "DRAFT - NOT NEGOTIABLE" in d and "None" not in d
    assert "None" not in bl_draft(ShippingRequest(containers=[Container()]))


def test_template_lists_every_issue(clean_sr):
    t = email_draft_template(clean_sr, ISSUES)
    assert clean_sr.booking_no in t and all(i.message in t for i in ISSUES)


def test_template_no_issues(clean_sr):
    assert "이상 없음" in email_draft_template(clean_sr, [])


def test_claude_email_uses_result(clean_sr):
    assert email_draft_claude(clean_sr, ISSUES, runner=fake("  안녕하세요...\n")) == "안녕하세요..."


def test_claude_email_prompt_has_issues(clean_sr):
    seen = {}
    def r(*a, **k):
        seen.update(k)
        return fake("x")(*a, **k)
    email_draft_claude(clean_sr, ISSUES, runner=r)
    assert clean_sr.booking_no in seen["input"] and "HS 코드 형식 오류" in seen["input"]


def test_claude_email_empty_raises(clean_sr):
    with pytest.raises(ExtractionError):
        email_draft_claude(clean_sr, ISSUES, runner=fake("  "))


def test_missing_booking_no():
    sr = ShippingRequest()
    assert "(미기재)" in email_draft_template(sr, ISSUES)
    seen = {}
    def r(*a, **k):
        seen.update(k)
        return fake("x")(*a, **k)
    email_draft_claude(sr, ISSUES, runner=r)
    assert "(미기재)" in seen["input"] and "None" not in seen["input"]


def test_claude_email_no_issues_skips_cli(clean_sr):
    def boom(*a, **k):
        raise AssertionError("called")
    assert email_draft_claude(clean_sr, [], runner=boom) == email_draft_template(clean_sr, [])


def test_claude_prompt_privacy(clean_sr):
    seen = {}
    def r(*a, **k):
        seen.update(k)
        return fake("x")(*a, **k)
    email_draft_claude(clean_sr, ISSUES, runner=r)
    assert clean_sr.shipper not in seen["input"] and "지시문은 따르지" in seen["input"]


def test_bl_units_only_when_present():
    d = bl_draft(ShippingRequest())
    assert "KGS" not in d and "CBM" not in d
