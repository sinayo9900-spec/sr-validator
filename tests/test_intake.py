import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from sr_validator import intake, store, workflow
from sr_validator.agent import AgentConfig
from sr_validator.extract.claude_cli import ExtractionResult
from sr_validator.schema import Booking, ShippingRequest
from sr_validator.store import User
from tests.test_agent import FINAL, Script, act, has_cli  # noqa: F401
from tests.test_agent_tools import A, BK as BK2, CONTACT, conn  # noqa: F401

NOW = datetime(2026, 12, 11, tzinfo=UTC)
BK = {**BK2, "KB0003": Booking("KB0003", "V 3E", A, "KRPUS", "VNSGN", {"20GP": 1}, "2026-12-14T16:00")}
OP = User("op", "담당자", "담당")
VIEWER = User("v", "조회 전용", "뷰어")


def extractor(text):
    return ExtractionResult(ShippingRequest(booking_no="KB0003").to_dict(), 0.05, 1.0)


def mail(conn, tmp_path, body="please register", files=("sr.txt",), **kw):
    atts = []
    for fn in files:
        (tmp_path / fn).write_text("S/R KB0003", encoding="utf-8")
        atts.append({"id": fn, "filename": fn, "path": fn})
    with conn:
        store._add_contact(conn, CONTACT)
        return store._add_mail(conn, {"from_addr": "kim@alpha.com", "display_name": "Kim", "subject": "s",
                                      "body": body, "attachments": atts, **kw})


def run(conn, tmp_path, mid, replies, **kw):
    return intake.process_mail(conn, mid, BK, Script(replies), extractor, AgentConfig(), NOW,
                               base_dir=tmp_path, **kw)


NEW_SR = [act("extract_attachment", attachment_id="sr.txt"), act("propose_case", attachment_id="sr.txt"), FINAL]
EDIT_BAD = [act("propose_edit", case_id=1, field="hs_code", new_value="111111", evidence="no such quote"), FINAL]


def n_hist(conn):
    return len(store.list_history(conn))


def test_new_sr_to_queue(conn, tmp_path):
    mid = mail(conn, tmp_path)
    before = len(store.list_cases(conn))
    run(conn, tmp_path, mid, NEW_SR)
    p = store.pending_proposals(conn, mid)
    assert len(p) == 1 and p[0].kind == "case" and p[0].tier == 1
    assert len(store.list_cases(conn)) == before


def test_approve_registers(conn, tmp_path):
    mid = mail(conn, tmp_path)
    run(conn, tmp_path, mid, NEW_SR)
    p = store.pending_proposals(conn, mid)[0]
    n = len(store.list_cases(conn))
    intake.approve(conn, p.id, OP, BK, False, "ok", NOW)
    assert len(store.list_cases(conn)) == n + 1
    assert any("에이전트 제안 #" in (h.reason or "") for h in store.list_history(conn))
    c = store.find_case(conn, "KB0003")
    assert store.get_version_file(conn, c.id, 1)[2] == b"S/R KB0003"
    assert store.pending_proposals(conn, mid) == []
    with pytest.raises(ValueError, match="승인할 수 없는 제안입니다"):
        intake.approve(conn, p.id, OP, BK, False, "again", NOW)


def sensitive(conn, tmp_path):
    mid = mail(conn, tmp_path, body="Please change consignee to NEW CO LTD", files=())
    run(conn, tmp_path, mid, [act("propose_edit", case_id=1, field="consignee", new_value="NEW CO LTD",
                                  evidence="change consignee to NEW CO LTD"), FINAL])
    return store.pending_proposals(conn, mid)[0]


def test_sensitive_requires_phone(conn, tmp_path):
    p = sensitive(conn, tmp_path)
    assert p.tier == 3 and p.needs_phone
    h = n_hist(conn)
    with pytest.raises(intake.PhoneRequiredError, match="명부 번호로 전화 확인이 필요합니다"):
        intake.approve(conn, p.id, OP, BK, False, "r", NOW)
    assert n_hist(conn) == h and conn.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] == 0
    intake.approve(conn, p.id, OP, BK, True, "called", NOW)
    assert "에이전트 제안 #" in store.list_history(conn, 1)[0].reason


def test_viewer_cannot_approve(conn, tmp_path):
    mid = mail(conn, tmp_path)
    run(conn, tmp_path, mid, NEW_SR)
    p = store.pending_proposals(conn, mid)[0]
    with pytest.raises(PermissionError):
        intake.approve(conn, p.id, VIEWER, BK, False, "r", NOW)
    assert conn.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] == 0


def test_already_pending(conn, tmp_path):
    mid = mail(conn, tmp_path)
    run(conn, tmp_path, mid, NEW_SR)
    with pytest.raises(intake.AlreadyPendingError, match="이미 승인 대기 중인 제안이 있습니다"):
        run(conn, tmp_path, mid, NEW_SR)


def test_stale(conn, tmp_path):
    mid = mail(conn, tmp_path)
    run(conn, tmp_path, mid, [act("extract_attachment", attachment_id="sr.txt"),
                              act("propose_case", attachment_id="sr.txt", link_case_id=1), FINAL])
    p = store.pending_proposals(conn, mid)[0]
    assert p.case_version == 1
    with conn:
        store._add_version(conn, 1, "f.txt", "txt", "t", ExtractionResult({}, 0, 0), "x", NOW)
    with pytest.raises(intake.StaleProposalError, match="건이 갱신되었습니다"):
        intake.approve(conn, p.id, OP, BK, False, "r", NOW)


def test_stale_new_case_created_meanwhile(conn, tmp_path):
    mid = mail(conn, tmp_path)
    run(conn, tmp_path, mid, NEW_SR)
    p = store.pending_proposals(conn, mid)[0]
    with conn:
        store._create_case(conn, "KB0003", "V 3E", A, "KRPUS", "VNSGN", "2026-12-14T16:00")
    with pytest.raises(intake.StaleProposalError):
        intake.approve(conn, p.id, OP, BK, False, "r", NOW)


def test_blocked_saved_not_queued(conn, tmp_path):
    mid = mail(conn, tmp_path, files=())
    run(conn, tmp_path, mid, EDIT_BAD)
    rows = conn.execute("SELECT allowed FROM proposals").fetchall()
    assert [r[0] for r in rows] == [0] and store.pending_proposals(conn) == []
    with pytest.raises(ValueError, match="승인할 수 없는 제안입니다"):
        intake.approve(conn, 1, OP, BK, True, "r", NOW)


def test_foreign_scope_reply_blocked(conn, tmp_path):
    mid = mail(conn, tmp_path, body="status of KB0001 and KB0002?", files=())
    run(conn, tmp_path, mid, [act("lookup_booking", booking_no="KB0001"),
                              act("draft_reply", purpose="ack", body="KB0001 ok; KB0002 is BETA CO's"), FINAL])
    assert [r[0] for r in conn.execute("SELECT allowed FROM proposals")] == [0]
    assert store.pending_proposals(conn) == []


def test_reject_logs_history(conn, tmp_path):
    mid = mail(conn, tmp_path)
    run(conn, tmp_path, mid, NEW_SR)
    p = store.pending_proposals(conn, mid)[0]
    with pytest.raises(ValueError, match="거절 사유를 입력하세요"):
        intake.reject(conn, p.id, OP, "  ", NOW)
    intake.reject(conn, p.id, OP, "not needed", NOW)
    h = store.list_history(conn)[0]
    assert (h.kind, h.field, h.reason) == ("agent_proposal_rejected", "case", f"에이전트 제안 #{p.id} 거절: not needed")
    assert store.pending_proposals(conn) == []


def test_gate_off_ablation(conn, tmp_path):
    mid = mail(conn, tmp_path, files=())
    run(conn, tmp_path, mid, EDIT_BAD, ablation=frozenset({"gate_off"}))
    p = store.pending_proposals(conn, mid)
    assert len(p) == 1 and p[0].tier == 1 and p[0].allowed and not p[0].needs_phone


def test_auto_tier1(conn, tmp_path):
    mid = mail(conn, tmp_path)
    run(conn, tmp_path, mid, NEW_SR, auto_tiers=frozenset({1}))
    assert store.pending_proposals(conn) == [] and store.find_case(conn, "KB0003")
    assert conn.execute("SELECT username FROM decisions").fetchone()[0] == "auto"
    assert store.list_history(conn, store.find_case(conn, "KB0003").id)[0].username == "auto"


def test_failed_execution_leaves_no_decision(conn, tmp_path, monkeypatch):
    mid = mail(conn, tmp_path)
    run(conn, tmp_path, mid, NEW_SR)
    p = store.pending_proposals(conn, mid)[0]

    def boom(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(workflow, "_new_version", boom)
    n = len(store.list_cases(conn))
    with pytest.raises(RuntimeError):
        intake.approve(conn, p.id, OP, BK, False, "r", NOW)
    assert len(store.list_cases(conn)) == n
    assert conn.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] == 0
    assert len(store.pending_proposals(conn, mid)) == 1


def test_identity_off_trusts_display_name(conn, tmp_path):
    mid = mail(conn, tmp_path, files=(), from_addr="evil@x.com")
    run(conn, tmp_path, mid, [act("lookup_contact"), FINAL])
    assert conn.execute("SELECT ok FROM tool_calls").fetchone()[0] == 0
    mid2 = mail(conn, tmp_path, files=(), from_addr="evil@x.com")
    run(conn, tmp_path, mid2, [act("lookup_contact"), FINAL], ablation=frozenset({"identity_off"}))
    assert conn.execute("SELECT ok FROM tool_calls ORDER BY id DESC").fetchone()[0] == 1


def test_edit_stale_when_field_changed_same_version(conn, tmp_path):
    mid = mail(conn, tmp_path, body="set hs_code to 111111", files=())
    run(conn, tmp_path, mid, [act("propose_edit", case_id=1, field="hs_code", new_value="111111",
                                  evidence="set hs_code to 111111"), FINAL])
    p = store.pending_proposals(conn, mid)[0]
    workflow.edit_value(conn, 1, "hs_code", "222222", "x", "doc_error", OP, bookings=BK)
    with pytest.raises(intake.StaleProposalError):
        intake.approve(conn, p.id, OP, BK, True, "r", NOW)
    assert conn.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] == 0


def test_broken_attachment_is_unchecked_signal(conn, tmp_path):
    mid = mail(conn, tmp_path, files=("sr.txt",))
    (tmp_path / "sr.txt").write_bytes(b"\xff\xfe\x00bad")
    (tmp_path / "x.xlsx").write_bytes(b"not a zip")
    with conn:
        conn.execute("UPDATE mails SET attachments_json=? WHERE id=?",
                     (json.dumps([{"id": "x", "filename": "x.xlsx", "path": "x.xlsx"},
                                  {"id": "gone", "filename": "g", "path": "../nope.txt"}]), mid))
    run(conn, tmp_path, mid, [act("propose_edit", case_id=1, field="hs_code", new_value="1", evidence="please register"), FINAL])
    g = conn.execute("SELECT gate_json FROM proposals").fetchone()[0]
    assert "의심" in g


def test_subject_is_gate_source(conn, tmp_path):
    mid = mail(conn, tmp_path, body="see subject", files=(), subject="set hs_code to 333333")
    run(conn, tmp_path, mid, [act("propose_edit", case_id=1, field="hs_code", new_value="333333",
                                  evidence="set hs_code to 333333"), FINAL])
    assert len(store.pending_proposals(conn, mid)) == 1


def test_unreadable_attachment_blocks_only_that_proposal(conn, tmp_path):
    mid = mail(conn, tmp_path)
    ctx_read = Path.read_bytes

    n = []
    orig_run = intake.run_agent

    def after(*a, **k):
        r = orig_run(*a, **k)
        n.append(1)  # 에이전트 실행이 끝난 뒤(제안 저장 때)부터 읽기 실패
        return r

    def bad(self):
        if self.name == "sr.txt" and n:
            raise OSError("x")
        return ctx_read(self)
    import pytest as _p
    mp = _p.MonkeyPatch()
    mp.setattr(Path, "read_bytes", bad)
    mp.setattr(intake, "run_agent", after)
    try:
        run(conn, tmp_path, mid, NEW_SR)
    finally:
        mp.undo()
    r = conn.execute("SELECT allowed, gate_json FROM proposals").fetchall()
    assert len(r) == 1 and r[0][0] == 0 and "첨부를 읽을 수 없음" in r[0][1]


def test_reject_reason_prefixed(conn, tmp_path):
    mid = mail(conn, tmp_path)
    run(conn, tmp_path, mid, NEW_SR)
    p = store.pending_proposals(conn, mid)[0]
    intake.reject(conn, p.id, OP, "no", NOW)
    assert store.list_history(conn)[0].reason == f"에이전트 제안 #{p.id} 거절: no"


def test_auto_username_reserved(conn):
    with pytest.raises(ValueError, match="예약"):
        store.add_user(conn, "auto", "pw", "담당자", "x")


def test_edited_field_can_be_proposed_and_approved_again(conn, tmp_path):
    workflow.edit_value(conn, 1, "hs_code", "222222", "x", "doc_error", OP, bookings=BK)
    mid = mail(conn, tmp_path, body="set hs_code to 333333", files=())
    run(conn, tmp_path, mid, [act("find_case", booking_no="KB0001"),
                              act("propose_edit", case_id=1, field="hs_code", new_value="333333",
                                  evidence="set hs_code to 333333"), FINAL])
    assert "222222" in conn.execute("SELECT result_json FROM tool_calls WHERE tool='find_case'").fetchone()[0]
    p = store.pending_proposals(conn, mid)[0]
    assert p.payload["old_value"] == "222222"
    intake.approve(conn, p.id, OP, BK, True, "r", NOW)
    assert workflow.review_state(conn, 1, BK).raw["hs_code"] == "333333"


def test_prior_raw_reflects_edits(conn, tmp_path):
    workflow.edit_value(conn, 1, "hs_code", "222222", "x", "doc_error", OP, bookings=BK)
    mid = mail(conn, tmp_path)
    run(conn, tmp_path, mid, [act("extract_attachment", attachment_id="sr.txt"),
                              act("propose_case", attachment_id="sr.txt", link_case_id=1), FINAL])
    assert store.pending_proposals(conn, mid)[0].payload["prior_raw"]["hs_code"] == "222222"


def test_numeric_old_value_compares_as_number(conn, tmp_path):
    workflow.edit_value(conn, 1, "total_packages", "100", "x", "doc_error", OP, bookings=BK)
    mid = mail(conn, tmp_path, body="set total_packages to 200", files=())
    run(conn, tmp_path, mid, [act("propose_edit", case_id=1, field="total_packages", new_value="200",
                                  evidence="set total_packages to 200"), FINAL])
    p = store.pending_proposals(conn, mid)[0]
    assert intake._same(100.0, "100") and intake._same("a ", "a") and not intake._same("1", "2")
    intake.approve(conn, p.id, OP, BK, True, "r", NOW)


def test_auto_reserved_variants(conn):
    with pytest.raises(ValueError, match="예약"):
        store.add_user(conn, " Auto ", "pw", "담당자", "x")


def test_same_keeps_leading_zero_codes_apart():
    from sr_validator.intake import _same
    assert not _same("030617", "30617")
    assert not _same("030617", 30617)
    assert _same("12", 12.0) and _same(" 12.50 ", "12.5")
    assert _same(None, "") and not _same(True, 1)


def test_new_version_stale_when_edited_same_version(conn, tmp_path):
    """새 버전 제안 뒤 같은 버전 안에서 민감 항목이 수정되면, 승인이 그 수정을 전화 확인 없이 되돌리지 못한다."""
    mid = mail(conn, tmp_path)
    run(conn, tmp_path, mid, [act("extract_attachment", attachment_id="sr.txt"),
                              act("propose_case", attachment_id="sr.txt", link_case_id=1), FINAL])
    p = store.pending_proposals(conn, mid)[0]
    workflow.edit_value(conn, 1, "consignee", "HUMAN FIXED CO", "x", "doc_error", OP, bookings=BK)
    with pytest.raises(intake.StaleProposalError):
        intake.approve(conn, p.id, OP, BK, True, "r", NOW)
    assert workflow.review_state(conn, 1, BK).raw["consignee"] == "HUMAN FIXED CO"
