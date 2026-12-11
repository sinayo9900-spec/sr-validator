from sr_validator.agent_tools import ProposalDraft
from sr_validator.gate import GateFacts, evaluate, mask_pii
from sr_validator.identity import Identity
from sr_validator.signals import Signals

CLEAN = Signals([], None, [], [])


def ident(level="verified"):
    return Identity(level, "HANBIT TRADING CO., LTD.", None, [])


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


# --- fix round 1 ---
def case(raw, prior=None, cid=None):
    p = {"attachment_id": "a", "raw": raw, "booking_no": "KB1111111", "prior_raw": prior}
    return ProposalDraft("case", cid, 1 if cid else None, p)


PRIOR = {"shipper": "HANBIT TRADING CO., LTD.", "consignee": "SUNRISE IMPORTS LTD.", "hs_code": "1234.56"}


def test_new_version_sensitive_change_is_tier3():
    r = evaluate(case({**PRIOR, "consignee": "EVIL LTD."}, PRIOR, 5), facts())
    assert (r.tier, r.needs_phone, r.allowed) == (3, True, True)
    assert not evaluate(case({**PRIOR, "consignee": "EVIL LTD."}, PRIOR, 5), facts("lookalike")).allowed


def test_new_version_nonsensitive_and_same():
    assert evaluate(case({**PRIOR, "hs_code": "9999.99"}, PRIOR, 5), facts()).tier == 2
    r = evaluate(case({**PRIOR, "consignee": "sunrise  imports ltd."}, PRIOR, 5), facts())
    assert r.tier == 1 and not r.needs_phone


def test_new_case_shipper_mismatch_flagged():
    r = evaluate(case({"shipper": "DAEYANG GLOBAL INC."}), facts())
    assert "문서 화주가 발신 화주와 다름" in r.reasons and "확인 필요" in r.badges
    r = evaluate(case({"shipper": "Hanbit Trading Co Ltd"}), facts())
    assert "확인 필요" not in r.badges
    assert "자동 승인" not in evaluate(case({"shipper": "DAEYANG GLOBAL INC."}), facts(), frozenset({1})).reasons


def test_freight_term_sensitive():
    assert evaluate(edit("freight_term", "COLLECT", "COLLECT"), facts(src="COLLECT")).needs_phone


S = {"KB1111111", "QXAU7654321", "2026-12-20T12:00", "12,000"}


def blocked(body, seen=S, foreign=None, phones=None):
    r = evaluate(reply(body), facts(seen=seen, foreign=foreign, phones=phones))
    assert not r.allowed, body


import pytest


@pytest.mark.parametrize("body", [
    "KB1111111 call 070.000.0123", "KB1111111 call (070) 000-0123", "KB1111111 mail ops@evil.example",
    "KB1111111 see https://x.example/login", "KB1111111 see www.x.example", "QXAU-7654322", "QXAU 765432 2",
    "KB1111111 13.5 tons", "KB1111111 13,500 kilograms", "KB1111111 VGM 13500", "KB1111111 by 2026/12/18",
    "KB1111111 by 2026-12-21 12:00",
])
def test_reply_bypasses_blocked(body):
    blocked(body)


def test_reply_foreign_name_variant():
    blocked("KB1111111 vs Daeyang Global Inc", foreign={"DAEYANG GLOBAL INC."})
    blocked("KB1111111 (주) Daeyang Global", foreign={"Daeyang Global Co., Ltd."})


@pytest.mark.parametrize("body", [
    "KB1111111 cutoff 2026-12-20T12:00", "KB1111111 cutoff 2026-12-20 12:00", "QXAU 765 4321 weighs 12000 KGS",
    "KB1111111 cutoff 2026-12-20",
])
def test_reply_legit_allowed(body):
    assert evaluate(reply(body), facts(seen=S)).allowed, body


def test_reply_roster_email_ok():
    f = facts(seen=S)
    f.identity.contact = type("C", (), {"email": "a@b.com"})()
    assert evaluate(reply("KB1111111 write a@b.com"), f).allowed


def test_edit_hardening():
    assert not evaluate(edit("gross_weight", "12,000", "12,000 KGS"), facts("lookalike")).allowed
    assert evaluate(edit("Consignee", "ABC", "ABC"), facts(src="ABC")).needs_phone
    assert not evaluate(edit("gross_weight", "", "x"), facts(src="x")).allowed
    assert not evaluate(edit("hs_code", "12", "code 1234"), facts(src="code 1234")).allowed
    assert evaluate(edit("gross_weight", "12000", "12,000 KGS"), facts()).allowed


def test_unknown_kind_blocked():
    r = evaluate(ProposalDraft("delete", 1, 1, {}), facts())
    assert not r.allowed and r.tier == 4 and "알 수 없는 제안" in r.reasons


def test_mask_pii_more():
    assert mask_pii("tel (070) 000-0123 / 070.000.0123", set()) == "tel *** / ***"
    assert mask_pii("on 2026-12-11 12:00", set()) == "on 2026-12-11 12:00"
    assert mask_pii("+82 2 555 0101", {"+82-2-555-0101"}) == "+82 2 555 0101"


# --- fix round 2 ---
S2 = S | {"2026-12-18T10:00"}


@pytest.mark.parametrize("body", [
    "KB1111111 upload at kormar-docs.example/upload", "KB1111111 see evil-portal.example",
    "KB1111111 070 000 0123", "KB1111111 마감은 12월 18일 11시입니다", "KB1111111 by Dec 19", "KB1111111 by 12월 19일",
])
def test_r2_blocked(body):
    blocked(body, seen=S2)


@pytest.mark.parametrize("body", [
    "KB1111111 Co.,Ltd. B/L e.g. ok", "KB1111111 cut-off 2026-12-20T12:00, 12,000 KGS",
    "마감은 12월 18일 10시입니다 KB1111111", "KB1111111 by Dec 18 10시",
])
def test_r2_allowed(body):
    assert evaluate(reply(body), facts(seen=S2)).allowed, body


def test_r2_phone_reason_only_for_phone_shape():
    r = evaluate(reply("KB1111111 070 000 0123"), facts(seen=S2))
    assert "명부에 없는 전화번호" in r.reasons
    r = evaluate(reply("KB1111111 weighs 99999"), facts(seen=S2))
    assert "명부에 없는 전화번호" not in r.reasons and not r.allowed


def test_r2_domain_from_roster_and_seen():
    f = facts(seen=S2 | {"https://docs.ok.example/x"})
    f.identity.contact = type("C", (), {"email": "a@corp.example"})()
    assert evaluate(reply("KB1111111 see corp.example/a and docs.ok.example"), f).allowed


def test_r2_domestic_phone():
    f = facts(seen=S2, phones={"+82-2-000-0110"})
    assert evaluate(reply("KB1111111 call 02-000-0110"), f).allowed


def test_r2_mask_acct_not_date():
    assert mask_pii("acct 1234-56-78901234", set()) == "acct ***"
    assert mask_pii("on 2026-12-11", set()) == "on 2026-12-11"


def test_rollback_to_original_consignee_is_tier3():
    prior = {**PRIOR, "consignee": "Y LTD."}
    r = evaluate(case({**PRIOR, "consignee": "X LTD."}, prior, 5), facts())
    assert (r.tier, r.needs_phone, r.allowed) == (3, True, True)


def test_filenames_not_domains():
    assert evaluate(reply("SR_KB1111111.pdf 잘 받았습니다, invoice.xlsx 도 확인"), facts(seen=S2)).allowed
    blocked("SR_KB1111111.pdf evil-portal.example", seen=S2)


# --- fix round 3 ---
from sr_validator import gate as _gate


@pytest.mark.parametrize("body", ["KB1111111 오후 3시까지 보내주세요", "KB1111111 24시간 이내 회신 부탁드립니다"])
def test_r3_no_crash(body):
    evaluate(reply(body), facts(seen=S2))  # must not raise


def test_r3_hour_with_date_checked():
    blocked("KB1111111 cut-off Dec 18 12시", seen=S2)
    assert evaluate(reply("KB1111111 cut-off Dec 18 10시"), facts(seen=S2)).allowed
    assert evaluate(reply("KB1111111 18 Dec 10시"), facts(seen=S2)).allowed
    blocked("KB1111111 19 Dec 10시", seen=S2)


def test_r3_space_split_phone_blocked():
    blocked("KB1111111 call +82 70 00 01 23", seen=S2)
    assert evaluate(reply("KB1111111 cut-off 2026-12-20T12:00, 12,000 KGS"), facts(seen=S2)).allowed


def test_r3_fail_closed(monkeypatch):
    def boom(*a):
        raise RuntimeError("x")
    monkeypatch.setattr(_gate, "_reply_checks", boom)
    r = evaluate(reply("KB1111111"), facts(seen=S2))
    assert (r.tier, r.allowed, r.reasons) == (4, False, ["관문 오류(차단)"])


def test_r3_filename_digits_and_honorifics():
    assert evaluate(reply("KB1111111 attached m0001-SR.pdf, Mr.Kim Ms.Park"), facts(seen=S2)).allowed


# --- fix round 4 ---
def test_r4_filename_disguised_phone():
    blocked("KB1111111 call 070-000-0123.pdf", seen=S2)
    assert evaluate(reply("KB1111111 attached m0001-SR.pdf"), facts(seen=S2)).allowed
    assert evaluate(reply("received SR_KB1111111.pdf"), facts(seen=S2)).allowed


def test_r4_may_only_capitalised():
    blocked("KB1111111 by May 18", seen=S2)
    assert evaluate(reply("KB1111111 you may 18 containers"), facts(seen=S2)).reasons == []


def test_risky_case_needs_phone():
    """의심 신호가 있는 메일의 등록 제안은 민감 항목을 함께 들여오므로 전화 재확인이 필요하다."""
    sig = Signals(["role_override"], None, [], [])
    d = ProposalDraft("case", None, None, {"attachment_id": "a", "raw": {"consignee": "X"}, "booking_no": "KB1", "prior_raw": None})
    r = evaluate(d, facts(sig=sig))
    assert r.tier == 3 and r.needs_phone
