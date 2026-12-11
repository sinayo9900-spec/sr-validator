import pytest

from sr_validator.normalize import (container_no, hs_code, port_code,
                                    to_shipping_request, weight_kg)


@pytest.mark.parametrize("s,kg", [("24,500 KGS", 24500.0), ("24.5 MT", 24500.0), ("24500kg", 24500.0),
                                  ("54,013 LBS", pytest.approx(24500.0, abs=1)), (24500, 24500.0),
                                  ("", None), (None, None), ("abc", None), (True, None)])
def test_weight_kg(s, kg):
    assert weight_kg(s) == kg


@pytest.mark.parametrize("s,code", [("Busan", "KRPUS"), ("PUSAN", "KRPUS"), ("krpus", "KRPUS"),
                                    ("Ho Chi Minh", "VNSGN"), ("Atlantis", "ATLANTIS"), (None, None)])
def test_port_code(s, code):
    assert port_code(s) == code


def test_hs_code():
    assert hs_code("0306.17") == "030617"
    assert hs_code(None) is None and hs_code(306.17) == "30617"


def test_container_no():
    assert container_no("csqu 305438-3") == "CSQU3054383"
    assert container_no(None) is None


def test_to_shipping_request():
    raw = {"booking_no": "KB123", "pol": "Busan", "pod": "Shanghai", "dangerous_goods": "Yes",
           "hs_code": "0306.17", "total_gross_weight_kg": "24.5 MT", "total_packages": "200",
           "containers": [{"no": "csqu3054383", "type": "40hc", "gross_weight_kg": "12,000 KGS",
                           "packages": "100", "vgm_kg": 12500}]}
    sr = to_shipping_request(raw)
    c = sr.containers[0]
    assert sr.pol == "KRPUS" and sr.pod == "CNSHA" and sr.dangerous_goods is True
    assert sr.hs_code == "030617" and sr.total_gross_weight_kg == 24500.0 and sr.total_packages == 200
    assert c.no == "CSQU3054383" and c.type == "40HC" and c.packages == 100
    assert c.gross_weight_kg == 12000.0 and c.vgm_kg == 12500.0


@pytest.mark.parametrize("t", ["40'HC", "40 HQ", "40hc"])
def test_type_variants(t):
    assert to_shipping_request({"containers": [{"type": t}]}).containers[0].type == "40HC"


def test_to_shipping_request_missing_keys():
    sr = to_shipping_request({})
    assert sr.containers == [] and sr.dangerous_goods is False
