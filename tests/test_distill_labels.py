import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import distill_bert_extract as d

from sr_validator.generator.__main__ import generate


def test_label_resumes_and_quality(tmp_path, monkeypatch):
    generate(3, 404, tmp_path / "distill", ["pdf-letter"])
    rows = [json.loads(x) for x in (tmp_path / "distill" / "truth.jsonl").read_text("utf8").splitlines()]
    calls = []

    class R:
        def __init__(self, raw):
            self.raw, self.cost_usd, self.seconds = raw, 0.01, 0.1

    def fake(text):  # 실제 Claude를 부르지 않는다: 첫 서류는 정답, 나머지는 화주를 틀리게
        calls.append(text)
        r = next(r for r in rows if r["sr"]["booking_no"] in text)
        return R(r["sr"] if r is rows[0] else {**r["sr"], "shipper": "WRONG CO"})

    monkeypatch.setattr(d, "extract_with_claude", fake)
    labels = tmp_path / "labels.jsonl"
    d.label(tmp_path, labels, workers=2, limit=None)
    d.label(tmp_path, labels, workers=2, limit=None)  # 다시 돌려도 재호출 없음
    assert len(calls) == 3
    q = json.loads((tmp_path / "distill_claude_label_quality.json").read_text("utf8"))
    assert q["labeled"] == 3 and q["wrong_by_field"] == {"shipper": 2} and q["doc_exact"] == round(1 / 3, 4)
    got = d.distill_rows(tmp_path, labels, "claude")
    assert {r["label_source"] for r in got} == {"claude"} and got[1]["sr"]["shipper"] == "WRONG CO"


def test_label_sr_keeps_text_as_written_and_normalizes_numbers():
    raw = {"hs_code": "12AB", "total_gross_weight_kg": "12.530 MT", "pol": "KRPUS",
           "containers": [{"no": "ZBKU2539743", "type": "40HC", "gross_weight_kg": "12.530 MT", "packages": "121"}]}
    sr = d.label_sr(raw)
    assert sr["hs_code"] == "12AB" and sr["total_gross_weight_kg"] == 12530.0 and sr["pol"] == "KRPUS"
    assert sr["containers"][0]["no"] == "ZBKU2539743" and sr["containers"][0]["gross_weight_kg"] == 12530.0
    assert sr["containers"][0]["packages"] == 121
