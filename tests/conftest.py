import pytest

from sr_validator import auth
from sr_validator.schema import Booking, Container, ShippingRequest


@pytest.fixture
def clean_sr() -> ShippingRequest:
    def cn(no, t, pk, g):
        tare = {"20GP": 2200, "40HC": 3900}[t]
        return Container(no, t, "SL1", pk, g, g + tare)
    return ShippingRequest(
        booking_no="KB0001", vessel_voyage="SUNRISE STAR 2612E", shipper="HANBIT TRADING CO., LTD.",
        consignee="SAIGON IMPORT JSC", notify="SAME AS CONSIGNEE", pol="KRPUS", pod="VNSGN",
        place_of_delivery="VNSGN",
        containers=[cn("QXAU1234560", "20GP", 100, 10000), cn("QXAU2345676", "20GP", 100, 10000),
                    cn("QXAU3456782", "40HC", 150, 15000)],
        package_unit="CARTONS", total_packages=350, description="FROZEN SHRIMP", hs_code="030617",
        total_gross_weight_kg=35000, measurement_cbm=60.0, freight_term="PREPAID")


@pytest.fixture
def bookings() -> dict[str, Booking]:
    return {"KB0001": Booking("KB0001", "SUNRISE STAR 2612E", "HANBIT TRADING CO., LTD.", "KRPUS",
                              "VNSGN", {"20GP": 2, "40GP": 0, "40HC": 1}, "2026-12-14T16:00")}


@pytest.fixture(autouse=True)
def _fast_hash(monkeypatch):
    monkeypatch.setattr(auth, "_ITERATIONS", 1_000)  # verify는 저장된 횟수를 읽으므로 안전
