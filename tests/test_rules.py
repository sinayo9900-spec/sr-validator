from dataclasses import replace

from sr_validator.rules import validate
from sr_validator.schema import ShippingRequest


def sev(issues):
    return [(i.code, i.severity) for i in issues]


def with_c(sr, i, **kw):
    cs = list(sr.containers)
    cs[i] = replace(cs[i], **kw)
    return replace(sr, containers=cs)


def test_clean_has_no_issues(clean_sr, bookings):
    assert validate(clean_sr, bookings) == []


def test_booking_not_found_only(clean_sr, bookings):
    sr = replace(clean_sr, booking_no="NOPE")
    assert sev(validate(sr, bookings)) == [("BOOKING_NOT_FOUND", "error")]


def test_booking_not_found_other_rules_still_run(clean_sr, bookings):
    sr = replace(clean_sr, booking_no="NOPE", hs_code="0306")
    assert sorted(i.code for i in validate(sr, bookings)) == ["BOOKING_NOT_FOUND", "HS_FORMAT"]


def test_mixed_container_counts(clean_sr, bookings):
    sr = with_c(clean_sr, 1, type="40HC", vgm_kg=13900)  # 20GP 1 + 40HC 2
    issues = validate(sr, bookings)
    assert sev(issues) == [("BOOKING_MISMATCH", "error")]
    assert issues[0].field == "containers"


def test_booking_header_mismatch(clean_sr, bookings):
    sr = replace(clean_sr, vessel_voyage="X 1", shipper="  hanbit  trading co., ltd. ", pod="KRINC")
    issues = validate(sr, bookings)
    assert sorted((i.field, i.severity) for i in issues) == [("pod", "error"), ("vessel_voyage", "error")]
    assert {i.code for i in issues} == {"BOOKING_MISMATCH"}


def test_vgm_warning(clean_sr, bookings):
    sr = with_c(clean_sr, 0, vgm_kg=10000 + 2200 + 600)
    issues = validate(sr, bookings)
    assert sev(issues) == [("VGM_MISMATCH", "warning")]
    assert issues[0].field == "containers[0].vgm_kg"
    assert "600kg 차이" in issues[0].message and "12,200kg" in issues[0].message


def test_vgm_within_tolerance(clean_sr, bookings):
    assert validate(with_c(clean_sr, 0, vgm_kg=10000 + 2200 + 400), bookings) == []


def test_over_payload(clean_sr, bookings):
    sr = with_c(clean_sr, 0, gross_weight_kg=28201, vgm_kg=28201 + 2200)
    issues = validate(sr, bookings)
    assert sev(issues) == [("OVER_MAX_PAYLOAD", "error")]
    assert issues[0].field == "containers[0].gross_weight_kg"
    assert "28,201kg" in issues[0].message


def test_dg_without_un(clean_sr, bookings):
    issues = validate(replace(clean_sr, dangerous_goods=True), bookings)
    assert sev(issues) == [("DG_NO_UN", "error")]
    assert validate(replace(clean_sr, dangerous_goods=True, un_number="UN1263"), bookings) == []


def test_pkg_sum(clean_sr, bookings):
    issues = validate(replace(clean_sr, total_packages=360), bookings)
    assert sev(issues) == [("PKG_SUM_MISMATCH", "warning")]
    assert issues[0].field == "total_packages"


def test_pkg_sum_skipped_when_value_missing(clean_sr, bookings):
    assert validate(with_c(replace(clean_sr, total_packages=999), 0, packages=None), bookings) == []


def test_hs_format(clean_sr, bookings):
    issues = validate(replace(clean_sr, hs_code="0306"), bookings)
    assert sev(issues) == [("HS_FORMAT", "error")]
    assert issues[0].field == "hs_code"


def test_unknown_port(clean_sr, bookings):
    sr = replace(clean_sr, place_of_delivery="ATLANTIS")
    issues = validate(sr, bookings)
    assert sev(issues) == [("PORT_UNKNOWN", "error")]
    assert issues[0].field == "place_of_delivery"


def test_check_digit(clean_sr, bookings):
    issues = validate(with_c(clean_sr, 0, no="CSQU3054384"), bookings)
    assert sev(issues) == [("CNTR_CHECK_DIGIT", "error")]
    assert issues[0].field == "containers[0].no"


def test_cntr_format(clean_sr, bookings):
    issues = validate(with_c(clean_sr, 0, no="ABC123"), bookings)
    assert sev(issues) == [("CNTR_FORMAT", "error")]


def test_required_missing(clean_sr, bookings):
    issues = validate(replace(clean_sr, consignee=None), bookings)
    assert sev(issues) == [("REQUIRED_MISSING", "error")]
    assert issues[0].field == "consignee"


def test_required_missing_container_fields(clean_sr, bookings):
    issues = validate(with_c(clean_sr, 0, no="", type=None), bookings)
    assert {(i.code, i.field) for i in issues if i.code == "REQUIRED_MISSING"} == {
        ("REQUIRED_MISSING", "containers[0].no"), ("REQUIRED_MISSING", "containers[0].type")}


def test_never_raises_on_empty_and_unknown_type(clean_sr, bookings):
    empty = validate(ShippingRequest(), bookings)
    assert all(i.severity == "error" for i in empty) and len(empty) >= 7
    sr = with_c(clean_sr, 0, type="45RF")
    assert "VGM_MISMATCH" not in {i.code for i in validate(sr, bookings)}


def test_booking_no_case_and_space_insensitive(clean_sr, bookings):
    assert validate(replace(clean_sr, booking_no=" kb0001 "), bookings) == []


def test_vessel_voyage_case_space_insensitive(clean_sr, bookings):
    assert validate(replace(clean_sr, vessel_voyage="sunrise  star 2612e"), bookings) == []


def test_pol_stays_exact(clean_sr, bookings):
    assert sev(validate(replace(clean_sr, pol="krpus"), bookings)) == [
        ("PORT_UNKNOWN", "error"), ("BOOKING_MISMATCH", "error")]


def test_hs_dotted_ok_and_short_rejected(clean_sr, bookings):
    assert validate(replace(clean_sr, hs_code="0306.17"), bookings) == []
    assert sev(validate(replace(clean_sr, hs_code="0306"), bookings)) == [("HS_FORMAT", "error")]
