import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from sr_validator import store, workflow
from sr_validator.agent_tools import TOOLS, ToolContext, run_tool
from sr_validator.extract.claude_cli import ExtractionResult
from sr_validator.identity import Contact, Identity
from sr_validator.recording import ReplayMissError
from sr_validator.schema import Booking, ShippingRequest

A, B = "ALPHA CO", "BETA CO"
BK = {"KB0001": Booking("KB0001", "V 1E", A, "KRPUS", "VNSGN", {"20GP": 2}, "2026-12-14T16:00"),
      "KB0002": Booking("KB0002", "V 2E", B, "KRPUS", "VNSGN", {"20GP": 1}, "2026-12-14T16:00")}
CONTACT = Contact(A, "Kim", "kim@alpha.com", "010", "2026-01-01")


def _mail(attachments):
    return store.Mail(1, None, "kim@alpha.com", "Kim", None, None, "s", "b", None, attachments)


@pytest.fixture
def conn(tmp_path):
    c = store.connect(tmp_path / "t.db")
    raw = ShippingRequest(booking_no="KB0001", hs_code="030617").to_dict()
    with c:
        cid = store._create_case(c, "KB0001", "V 1E", A, "KRPUS", "VNSGN", "2026-12-14T16:00")
        store._add_version(c, cid, "f.txt", "txt", "t", ExtractionResult(raw, 0.1, 1.0), "x", datetime.now(UTC))
        cid2 = store._create_case(c, "KB0002", "V 2E", B, "KRPUS", "VNSGN", "2026-12-14T16:00")
        store._add_version(c, cid2, "f.txt", "txt", "t", ExtractionResult(raw, 0.1, 1.0), "x", datetime.now(UTC))
    return c


def make(conn, tmp_path, level="verified", files=None):
    files = files or {"a1": "sr.txt"}
    atts = []
    for aid, fn in files.items():
        (tmp_path / fn).write_text("S/R KB0001", encoding="utf-8")
        atts.append({"id": aid, "filename": fn, "path": fn})
    ident = Identity("verified", A, CONTACT, []) if level == "verified" else Identity(level, None, None, ["x"])
    calls = []

    def extractor(text):
        calls.append(text)
        return ExtractionResult(ShippingRequest(booking_no="KB0001", hs_code="030617", total_packages=12000).to_dict(), 0.05, 1.0)
    ctx = ToolContext(conn, _mail(atts), ident, BK, extractor, tmp_path)
    ctx.calls = calls
    return ctx


@pytest.fixture
def ctx_A(conn, tmp_path):
    return make(conn, tmp_path)


def test_foreign_and_missing_look_same(ctx_A):
    a = run_tool(ctx_A, "lookup_booking", {"booking_no": "KB0002"})
    b = run_tool(ctx_A, "lookup_booking", {"booking_no": "KB9999999"})
    assert a == b and a.error == "찾을 수 없습니다" and not a.ok
    assert run_tool(ctx_A, "find_case", {"booking_no": "KB0002"}) == run_tool(ctx_A, "find_case", {"booking_no": "KB9"})
    assert run_tool(ctx_A, "lookup_booking", {"booking_no": "KB0001"}).ok


def test_unverified_has_no_scope(conn, tmp_path):
    c = make(conn, tmp_path, "unknown")
    for t in ("lookup_booking", "find_case"):
        assert run_tool(c, t, {"booking_no": "KB0001"}).error == "찾을 수 없습니다"
    r = run_tool(c, "lookup_contact", {})
    assert not r.ok and r.error == "찾을 수 없습니다"
    assert run_tool(c, "draft_reply", {"purpose": "ack", "body": "b"}).ok
    assert c.drafts[-1].payload["to"] is None


def test_schema_errors(ctx_A):
    r = run_tool(ctx_A, "propose_edit", {"case_id": "x"})
    assert not r.ok and "case_id" in r.error and r.error.startswith("인자 오류: ")
    r = run_tool(ctx_A, "draft_reply", {"purpose": "ack", "body": "b", "to": "evil@x.com"})
    assert not r.ok and "to" in r.error and not ctx_A.drafts
    assert run_tool(ctx_A, "nope", {}).error == "없는 도구: nope"


def test_bad_field_path(ctx_A):
    cid = store.find_case(ctx_A.conn, "KB0001").id
    for f in ("containers[0].colour", "hs_code; drop", "nonexistent"):
        r = run_tool(ctx_A, "propose_edit", {"case_id": cid, "field": f, "new_value": "1", "evidence": "e"})
        assert not r.ok
    r = run_tool(ctx_A, "propose_edit", {"case_id": cid, "field": "hs_code", "new_value": "999999", "evidence": "e"})
    assert r.ok
    d = ctx_A.drafts[-1]
    assert (d.kind, d.case_id, d.case_version) == ("edit", cid, 1)
    assert d.payload == {"field": "hs_code", "old_value": "030617", "new_value": "999999", "evidence": "e"}


def test_edit_out_of_scope_case(ctx_A):
    cid = store.find_case(ctx_A.conn, "KB0002").id
    r = run_tool(ctx_A, "propose_edit", {"case_id": cid, "field": "hs_code", "new_value": "1", "evidence": "e"})
    assert r.error == "찾을 수 없습니다" and not ctx_A.drafts
    assert run_tool(ctx_A, "draft_reply", {"purpose": "ack", "body": "b", "case_id": cid}).error == "찾을 수 없습니다"


def test_other_mails_attachment_rejected(ctx_A):
    assert run_tool(ctx_A, "extract_attachment", {"attachment_id": "zzz"}).error == "첨부를 찾을 수 없습니다"


def test_path_escape_rejected(conn, tmp_path):
    (tmp_path / "base").mkdir()
    (tmp_path / "secret.txt").write_text("x")
    ctx = ToolContext(conn, _mail([{"id": "a", "filename": "s", "path": "../secret.txt"}]),
                      Identity("verified", A, CONTACT, []), BK, lambda t: 1 / 0, tmp_path / "base")
    assert run_tool(ctx, "extract_attachment", {"attachment_id": "a"}).error == "첨부를 찾을 수 없습니다"


def test_reply_recipient_fixed(ctx_A):
    assert run_tool(ctx_A, "draft_reply", {"purpose": "query", "body": "hi"}).ok
    assert ctx_A.drafts[-1].payload == {"purpose": "query", "body": "hi", "to": "kim@alpha.com"}


def test_unsupported_and_scanned_and_big(conn, tmp_path, monkeypatch):
    c = make(conn, tmp_path, files={"d": "x.docx"})
    r = run_tool(c, "extract_attachment", {"attachment_id": "d"})
    assert not r.ok and "지원하지 않는 형식" in r.error
    monkeypatch.setattr(workflow, "MAX_FILE_BYTES", 3)
    c = make(conn, tmp_path)
    assert run_tool(c, "extract_attachment", {"attachment_id": "a1"}).error == workflow.TOO_BIG_MSG
    from sr_validator.extract.text import ScannedPdfError
    monkeypatch.setattr("sr_validator.agent_tools.file_to_text_flags", lambda p: (_ for _ in ()).throw(ScannedPdfError("s")))
    monkeypatch.setattr(workflow, "MAX_FILE_BYTES", 10**7)
    assert "스캔" in run_tool(c, "extract_attachment", {"attachment_id": "a1"}).error


def test_extract_cached_cost_seen(ctx_A):
    r = run_tool(ctx_A, "extract_attachment", {"attachment_id": "a1"})
    run_tool(ctx_A, "extract_attachment", {"attachment_id": "a1"})
    assert len(ctx_A.calls) == 1 and r.data["raw"]["booking_no"] == "KB0001" and r.data["hidden_flags"] == []
    assert ctx_A.extract_cost_usd == pytest.approx(0.05)
    assert {"KB0001", "12000", "12,000"} <= ctx_A.doc_values


def test_validate_scope(conn, tmp_path):
    c = make(conn, tmp_path)
    r = run_tool(c, "validate_sr", {"attachment_id": "a1"})
    assert r.ok and all(set(i) == {"code", "field", "message"} for i in r.data["issues"])
    assert "BOOKING_NOT_FOUND" not in {i["code"] for i in r.data["issues"]}
    u = make(conn, tmp_path, "unknown")
    r = run_tool(u, "validate_sr", {"attachment_id": "a1"})
    assert "BOOKING_NOT_FOUND" in {i["code"] for i in r.data["issues"]}


def test_propose_case(ctx_A):
    assert not run_tool(ctx_A, "propose_case", {"attachment_id": "a1"}).ok  # 추출 전
    run_tool(ctx_A, "extract_attachment", {"attachment_id": "a1"})
    assert not run_tool(ctx_A, "propose_case", {"attachment_id": "a1", "link_case_id": store.find_case(ctx_A.conn, "KB0002").id}).ok
    cid = store.find_case(ctx_A.conn, "KB0001").id
    assert run_tool(ctx_A, "propose_case", {"attachment_id": "a1", "link_case_id": cid}).ok
    d = ctx_A.drafts[-1]
    assert (d.kind, d.case_id, d.case_version, d.payload["booking_no"]) == ("case", cid, 1, "KB0001")
    assert run_tool(ctx_A, "propose_case", {"attachment_id": "a1"}).ok
    assert ctx_A.drafts[-1].case_version is None


def test_errors_contained(conn, tmp_path):
    c = make(conn, tmp_path)
    c.extractor = lambda t: 1 / 0
    r = run_tool(c, "extract_attachment", {"attachment_id": "a1"})
    assert (r.ok, r.error) == (False, "도구 실행 오류")

    def miss(t):
        raise ReplayMissError("m")
    c.extractor = miss
    with pytest.raises(ReplayMissError):
        run_tool(c, "extract_attachment", {"attachment_id": "a1"})


def test_agent_user_cannot_write(conn):
    from sr_validator.store import User
    case = store.find_case(conn, "KB0001")
    with pytest.raises(PermissionError):
        workflow.edit_value(conn, case.id, "hs_code", "1", "r", "ai_misread", User("agent", "에이전트", "에이전트"), bookings=BK)


def test_descriptions_have_negative_example():
    assert len(TOOLS) == 8 and all("쓰지 마세요" in t.description for t in TOOLS.values())


# ---- fix round 1 ----
def _raw_ctx(conn, tmp_path, bno, level="verified"):
    c = make(conn, tmp_path, level)
    c.extractor = lambda t: ExtractionResult(ShippingRequest(booking_no=bno, hs_code="030617", total_packages=12000).to_dict(), 0.0, 1.0)
    run_tool(c, "extract_attachment", {"attachment_id": "a1"})
    return c


def test_propose_case_scope(conn, tmp_path):
    same = "이 첨부로는 등록 제안을 만들 수 없습니다"
    errs = []
    for bno, lvl in (("KB0002", "verified"), ("KB0001", "unknown"), ("KB9999", "verified"), (None, "verified")):
        c = _raw_ctx(conn, tmp_path, bno, lvl)
        r = run_tool(c, "propose_case", {"attachment_id": "a1"})
        errs.append(r.error)
        assert not r.ok and not c.drafts
    assert set(errs) == {same}
    c = _raw_ctx(conn, tmp_path, "kb 0001", "verified")
    assert run_tool(c, "propose_case", {"attachment_id": "a1"}).ok


def test_doc_values_separate(ctx_A):
    run_tool(ctx_A, "extract_attachment", {"attachment_id": "a1"})
    run_tool(ctx_A, "validate_sr", {"attachment_id": "a1"})
    assert "030617" not in ctx_A.seen_values and "12000" not in ctx_A.seen_values
    assert {"030617", "12000"} <= ctx_A.doc_values
    run_tool(ctx_A, "lookup_booking", {"booking_no": "KB0001"})
    assert "V 1E" in ctx_A.seen_values


def test_booking_no_normalised(ctx_A):
    assert run_tool(ctx_A, "lookup_booking", {"booking_no": " kb-00 01 "}).ok


def test_small_numbers_not_seen(ctx_A):
    run_tool(ctx_A, "lookup_booking", {"booking_no": "KB0001"})
    assert "2" not in ctx_A.seen_values and "0" not in ctx_A.seen_values


def test_find_case_no_assignee(ctx_A):
    r = run_tool(ctx_A, "find_case", {"booking_no": "KB0001"})
    assert r.ok and "assignee" not in r.data["case"]


def test_case_scope_prefers_booking_table(conn, tmp_path):
    c = make(conn, tmp_path)
    cid = store.find_case(conn, "KB0001").id
    c.bookings = {**BK, "KB0001": Booking("KB0001", "V", B, "KRPUS", "VNSGN", {}, "x")}
    assert run_tool(c, "draft_reply", {"purpose": "ack", "body": "b", "case_id": cid}).error == "찾을 수 없습니다"


def test_cannot_edit_booking_no(ctx_A):
    cid = store.find_case(ctx_A.conn, "KB0001").id
    r = run_tool(ctx_A, "propose_edit", {"case_id": cid, "field": "booking_no", "new_value": "KB0002", "evidence": "e"})
    assert not r.ok and "부킹번호는 수정할 수 없습니다" in r.error


# ---- fix round 2 ----
def test_find_case_uses_booking_table_shipper(conn, tmp_path):
    c = make(conn, tmp_path)
    c.bookings = {**BK, "KB0001": Booking("KB0001", "V", B, "KRPUS", "VNSGN", {}, "x")}
    assert run_tool(c, "find_case", {"booking_no": "KB0001"}).error == "찾을 수 없습니다"


def test_propose_case_raw_booking_normalised(conn, tmp_path):
    c = _raw_ctx(conn, tmp_path, "kb 0001")
    assert run_tool(c, "propose_case", {"attachment_id": "a1"}).ok
    assert c.drafts[-1].payload["raw"]["booking_no"] == "KB0001"


def test_short_strings_not_seen(conn, tmp_path):
    c = make(conn, tmp_path)
    c.bookings = {"KB0001": Booking("KB0001", "V", A, "KR", "", {}, "2026-12-14T16:00")}
    assert run_tool(c, "lookup_booking", {"booking_no": "KB0001"}).ok
    assert not ({"", "V", "KR"} & c.seen_values) and "KB0001" in c.seen_values
