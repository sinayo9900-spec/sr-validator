import hashlib
import json
import sys
from pathlib import Path
from random import Random

import pytest
from streamlit.testing.v1 import AppTest

from sr_validator import auth
from sr_validator import ui_common
from sr_validator.generator.values import make_case
from sr_validator.schema import Booking, Container, ShippingRequest, save_bookings

ui_common.INJECTION_CLF_DIR = None  # 테스트는 학습된 분류기를 불러오지 않는다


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


@pytest.fixture
def demo(tmp_path):
    d = tmp_path / "demo"
    d.mkdir()
    bks, truth, ext = [], [], []
    for i in range(6):
        sr, b = make_case(Random(i))
        if i in (2, 5):  # 문서 자체의 VGM 불일치(경고): 정답과 추출 모두 같다
            sr.containers[0].vgm_kg += 5000
        cid = f"{i + 1:04d}"
        text = f"S/R {sr.booking_no}"
        (d / f"{cid}.txt").write_text(text, encoding="utf-8")
        bks.append(b)
        truth.append({"id": cid, "file": f"{cid}.txt", "injected": [], "sr": sr.to_dict()})
        raw = sr.to_dict()
        if i == 1:
            raw["hs_code"] = "999999"  # 실제 AI 오독을 흉내 낸 가짜 추출(테스트 전용)
        ext.append({"id": cid, "text_sha256": hashlib.sha256(text.encode()).hexdigest(), "raw": raw, "cost_usd": 0.04, "seconds": 5.0})
    save_bookings(bks, d / "bookings.csv")
    (d / "truth.jsonl").write_text("".join(json.dumps(t) + "\n" for t in truth), encoding="utf-8")
    (d / "extractions.jsonl").write_text("".join(json.dumps(e) + "\n" for e in ext), encoding="utf-8")
    return d


sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
from seed_demo import seed  # noqa: E402

APP = str(Path(__file__).parent.parent / "app.py")


@pytest.fixture
def app(demo, tmp_path, monkeypatch):
    from datetime import UTC, datetime
    seed(tmp_path / "t.db", demo, datetime.now(UTC))
    monkeypatch.setenv("SRV_DB", str(tmp_path / "t.db"))
    return lambda: AppTest.from_file(APP, default_timeout=60).run()

