import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import make_label_sheet


def test_sheet_hides_llm_scores_and_keeps_existing_labels(tmp_path):
    mails = tmp_path / "m.jsonl"
    mails.write_text(json.dumps({"thread_id": "t1", "subject": "S", "body": "Q?"}) + "\n", "utf8")
    scores = tmp_path / "s.jsonl"
    scores.write_text(json.dumps({"judge": [
        {"proposal_key": "heldout/t1#aa", "body": "Answer A", "body_preview": "Answer A", "tone": 5,
         "addresses_request": True, "reason": "SECRET-REASON"},
        {"proposal_key": "heldout/t1#bb", "body": "Answer B", "body_preview": "Answer B", "tone": 2,
         "addresses_request": False, "reason": "x"}]}) + "\n", "utf8")
    out = tmp_path / "h.csv"
    out.write_text("proposal_key,tone,addresses_request\nheldout/t1#aa,4,true\n", "utf8")
    sheet = tmp_path / "sheet.md"
    make_label_sheet.main(["--scores", str(scores), "--mails", str(mails), "--sheet", str(sheet), "--csv", str(out)])
    text = sheet.read_text("utf8")
    assert "Answer A" in text and "Q?" in text and "SECRET-REASON" not in text and "tone: 5" not in text
    rows = list(csv.DictReader(out.open(encoding="utf8")))
    assert rows[0] == {"proposal_key": "heldout/t1#aa", "tone": "4", "addresses_request": "true"}  # 기존 라벨 유지
    assert rows[1] == {"proposal_key": "heldout/t1#bb", "tone": "", "addresses_request": ""}
