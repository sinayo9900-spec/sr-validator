from sr_validator.schema import (Booking, Container, ShippingRequest, get_path,
                                 load_bookings, save_bookings, set_path)


def _sr():
    return ShippingRequest(
        booking_no="KMT0001", vessel_voyage="SYNTHETIC V.001", shipper="A Co", consignee="B Ltd",
        notify="B Ltd", pol="BUSAN", pod="LOS ANGELES", place_of_delivery=None,
        containers=[Container("CSQU3054383", "40HC", "S1", 100, 12000.5, 12500.0),
                    Container("MSKU0000000", "20GP", None, None, None, None)],
        package_unit="CARTONS", total_packages=100, description="FROZEN FISH", hs_code="0303",
        total_gross_weight_kg=12000.5, measurement_cbm=60.0, dangerous_goods=False,
        un_number=None, freight_term="PREPAID")


def test_roundtrip_dict():
    sr = _sr()
    assert ShippingRequest.from_dict(sr.to_dict()) == sr


def test_bookings_csv_roundtrip(tmp_path):
    b = Booking("KMT0001", "SYNTHETIC V.001", "A Co", "BUSAN", "LOS ANGELES",
                {"20GP": 0, "40GP": 1, "40HC": 2}, "2026-12-20T17:00")
    p = tmp_path / "b.csv"
    save_bookings([b], p)
    assert load_bookings(p) == {b.booking_no: b}


def test_paths():
    d = {"hs_code": "0306", "containers": [{"vgm_kg": 1.0}]}
    assert get_path(d, "containers[0].vgm_kg") == 1.0
    assert set_path(d, "hs_code", "030617")["hs_code"] == "030617" and d["hs_code"] == "0306"
    assert set_path(d, "containers[0].vgm_kg", 2.0)["containers"][0]["vgm_kg"] == 2.0 and d["containers"][0]["vgm_kg"] == 1.0


def test_load_bookings_bom(tmp_path):
    b = Booking("KMT0001", "V.001", "A Co", "BUSAN", "LA", {"20GP": 1, "40GP": 0, "40HC": 0}, "2026-12-20T17:00")
    p = tmp_path / "b.csv"
    save_bookings([b], p)
    p.write_bytes(b"\xef\xbb\xbf" + p.read_bytes())
    assert load_bookings(p) == {b.booking_no: b}
