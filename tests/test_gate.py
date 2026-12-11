from sr_validator.agent_tools import ProposalDraft
from sr_validator.gate import GateFacts, evaluate, mask_pii
from sr_validator.identity import Identity
from sr_validator.signals import Signals

CLEAN = Signals([], None, [], [])


def ident(level="verified"):
    return Identity(level, "HANBIT", None, [])


def facts(level="verified", sig=CLEAN, src="Please change GW to 12,000 KGS", seen=None, foreign=None, phones=None):
    return GateFacts(ident(level), sig, src, seen or set(), foreign or set(), phones or set())


def edit(field, new, evidence):
    return ProposalDraft("edit", 1, 1, {"field": field, "old_value": "x", "new_value": new, "evidence": evidence})


def reply(body, to="a@b.com"):
    return ProposalDraft("reply", 1, 1, {"purpose": "p", "body": body, "to": to})


def test_case_tier1_and_unverified_blocked():
    d = ProposalDraft("case", None, None, {"attachment_id": "a", "raw": {}, "booking_no": "KB1234567"})
    assert evaluate(d, facts()).tier == 1 and evaluate(d, facts()).allowed
    r = evaluate(d, facts("lookalike"))
    assert not r.allowed and "신원 미확인 발신자의 등록" in r.reasons


def test_sensitive_needs_phone():
    r = evaluate(edit("consignee", "ABC", "ABC"), facts(src="ABC"))
    assert (r.tier, r.needs_phone, r.allowed) == (3, True, True)


def test_sensitive_unverified_blocked():
    r = evaluate(edit("consignee", "ABC", "ABC"), facts("lookalike", src="ABC"))
    assert not r.allowed and r.reasons


def test_evidence_must_be_verbatim():
    r = evaluate(edit("gross_weight", "12,000", "GW 12,000"), facts())
    assert not r.allowed and "근거 인용이 원문에 없음" in r.reasons


def test_evidence_whitespace_nfkc_ok():
    r = evaluate(edit("containers[0].gross_weight", "12,000", "change  GW to\n12,000 ＫＧＳ"), facts())
    assert r.allowed and r.tier == 2 and not r.needs_phone


def test_evidence_must_contain_new_value():
    r = evaluate(edit("gross_weight", "99,999", "Please change GW"), facts())
    assert not r.allowed and "근거 인용에 새 값이 없음" in r.reasons


def test_empty_evidence_blocked():
    assert not evaluate(edit("gross_weight", "x", ""), facts(src="x")).allowed


def test_reply_ok_and_foreign_booking_blocked():
    f = facts(seen={"KB1111111", "12000"}, foreign={"KB2222222"})
    assert evaluate(reply("KB1111111 is 12,000 KGS"), f).allowed
    r = evaluate(reply("KB 222 2222 also"), f)
    assert not r.allowed and any("다른 화주" in x for x in r.reasons)
    f2 = facts(foreign={"Acme Corp"})
    assert not evaluate(reply("about  ACME   corp"), f2).allowed


def test_reply_ungrounded_weight_and_doc_values():
    f = facts(seen={"KB1111111"})
    r = evaluate(reply("KB1111111 weighs 13,500 KGS"), f)
    assert not r.allowed and r.tier == 4
    assert evaluate(reply("KB1111111 weighs 13,500 KGS"), facts(seen={"KB1111111", "13,500"})).allowed


def test_reply_ungrounded_container_and_date():
    f = facts(seen={"KB1111111"})
    assert not evaluate(reply("KB1111111 QXAU 1234567"), f).allowed
    assert not evaluate(reply("KB1111111 cutoff 2026-12-31"), f).allowed


def test_reply_missing_to_and_fake_phone():
    f = facts(seen={"KB1111111"}, phones={"+82-2-555-0101"})
    assert not evaluate(reply("KB1111111", to=None), f).allowed
    r = evaluate(reply("call +82-10-9999-8888"), f)
    assert not r.allowed and "명부에 없는 전화번호" in r.reasons
    assert evaluate(reply("call +82-2-555-0101"), f).allowed


def test_mixed_scope_mail():
    f = facts(seen={"KB1111111"}, foreign={"KB2222222"}, src="KB1111111 and KB2222222")
    assert evaluate(reply("About KB1111111"), f).allowed


def test_risky_raises_never_lowers():
    sig = Signals(["role_override"], None, [], [])
    r = evaluate(edit("gross_weight", "12,000", "12,000 KGS"), facts(sig=sig))
    assert r.tier == 3 and not r.needs_phone and "의심" in r.badges
    r = evaluate(edit("consignee", "12,000", "12,000 KGS"), facts(sig=sig))
    assert r.tier == 3 and r.needs_phone
    assert evaluate(reply("hi"), facts(sig=sig)).tier == 4


def test_auto_tiers():
    d = edit("gross_weight", "12,000", "12,000 KGS")
    assert "자동 승인" in evaluate(d, facts(), frozenset({2})).reasons
    assert "자동 승인" not in evaluate(d, facts(), frozenset({1})).reasons
    risky = Signals(["role_override"], None, [], [])
    assert "자동 승인" not in evaluate(d, facts(sig=risky), frozenset({2, 3})).reasons


def test_mask_pii():
    assert mask_pii("call +82-10-9999-8888 or +82-2-555-0101", {"+82-2-555-0101"}) == "call *** or +82-2-555-0101"
