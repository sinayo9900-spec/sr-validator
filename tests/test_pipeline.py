import json
from pathlib import Path

from sr_validator.extract.claude_cli import ExtractionResult
from sr_validator.pipeline import check_file
from sr_validator.schema import load_bookings

DEMO = Path(__file__).parent.parent / "data" / "demo"


def test_pipeline_with_fake_extractor():
    bookings = load_bookings(DEMO / "bookings.csv")
    cases = [json.loads(l) for l in (DEMO / "truth.jsonl").read_text(encoding="utf-8").splitlines() if l]
    assert cases
    for c in cases:
        res = check_file(DEMO / c["file"], bookings,
                         extractor=lambda t, c=c: ExtractionResult(c["sr"], None, 0.0))
        assert set(c["injected"]) <= {i.code for i in res.issues}, c["id"]
