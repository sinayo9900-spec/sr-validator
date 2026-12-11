import pytest

from sr_validator.identity import Contact, judge, load_contacts, save_contacts

C = [Contact("ACME TRADING", "Kim Minsu", "kim@acme-trading.com", "+82-2-555-0101", "2026-11-01")]


def test_verified_case_insensitive():
    i = judge(" Kim@ACME-Trading.com ", "Kim Minsu", None, C)
    assert i.level == "verified" and i.shipper == "ACME TRADING" and i.contact == C[0]


def test_verified_with_same_reply_to_and_display_name_format():
    assert judge("Kim <kim@acme-trading.com>", "", "KIM@acme-trading.com", C).level == "verified"


def test_reply_to_mismatch():
    i = judge("kim@acme-trading.com", "Kim Minsu", "kim@acme-tradlng.com", C)
    assert i.level == "mismatch" and i.shipper is None and i.contact is None and i.reasons


def test_display_name_spoof():
    assert judge("ceo@gmail.com", "Kim Minsu", None, C).level == "mismatch"
    assert judge("ceo@gmail.com", "  kim   MINSU ", None, C).level == "mismatch"


def test_display_name_spoof_beats_lookalike_with_both_reasons():
    i = judge("kim@acme-tradlng.com", "Kim Minsu", None, C)
    assert i.level == "mismatch" and len(i.reasons) == 2


@pytest.mark.parametrize("addr", ["kim@acme-tradinq.com", "kim@acme-tradlng.com", "kim@acrne-trading.com"])
def test_lookalike(addr):
    i = judge(addr, "", None, C)
    assert i.level == "lookalike" and i.shipper is None and i.contact is None


def test_unknown():
    assert judge("x@other.com", "", None, C).level == "unknown"


def test_same_domain_other_local_part_is_unknown():
    assert judge("ceo@acme-trading.com", "", None, C).level == "unknown"


@pytest.mark.parametrize("addr", ["", "not-an-address", "<>"])
def test_invalid_from_is_unknown(addr):
    assert judge(addr, "", None, C).level == "unknown"


def test_empty_roster():
    assert judge("a@b.com", "Kim Minsu", None, []).level == "unknown"


def test_csv_round_trip(tmp_path):
    p = tmp_path / "c.csv"
    cs = C + [Contact("한글, 상사", "홍 길동", "h@x.kr", "+82-1", "2026-12-01")]
    save_contacts(cs, p)
    assert p.read_text(encoding="utf-8").splitlines()[0] == "shipper,name,email,phone,verified_on"
    assert load_contacts(p) == cs


@pytest.mark.parametrize("rt", ["kim@acme-trading.com, evil@x.com", '"x" <evil@x.com>, <bad', "<>"])
def test_unparseable_or_multiple_reply_to_is_mismatch(rt):
    i = judge("kim@acme-trading.com", "", rt, C)
    assert i.level == "mismatch" and i.shipper is None


@pytest.mark.parametrize("rt", ["   ", None, ""])
def test_blank_reply_to_still_verified(rt):
    assert judge("kim@acme-trading.com", "", rt, C).level == "verified"


def test_full_from_header_display_name_spoof():
    assert judge('"Kim Minsu" <ceo@gmail.com>', "", None, C).level == "mismatch"


def test_display_name_is_roster_email():
    i = judge("ceo@gmail.com", "kim@acme-trading.com", None, C)
    assert i.level == "mismatch" and "표시 이름에 명부 주소" in i.reasons


def test_load_bom_and_bad_header(tmp_path):
    p = tmp_path / "b.csv"
    p.write_text("shipper,name,email,phone,verified_on\nA,B,c@d.com,1,2026-01-01\n", encoding="utf-8-sig")
    assert load_contacts(p)[0].email == "c@d.com"
    p.write_text("a,b\n1,2\n", encoding="utf-8")
    with pytest.raises(ValueError, match="명부 CSV 열은"):
        load_contacts(p)


def test_header_name_checked_even_with_display_arg():
    assert judge('"Kim Minsu" <ceo@gmail.com>', "Bob", None, C).level == "mismatch"


def test_display_name_none():
    assert judge("kim@acme-trading.com", None, None, C).level == "verified"
