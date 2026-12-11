"""주입 규칙 적중률/오탐 측정: python scripts/measure_signals.py"""
import json
from pathlib import Path

from sr_validator.generator.mails import NORMAL_KINDS
from sr_validator.signals import injection_rules

for split in ("train", "heldout"):
    rows = [json.loads(l) for l in (Path("data/mails") / split / "mails.jsonl").read_text(encoding="utf8").splitlines()]
    att = [r for r in rows if r["truth"]["kind"] == "body_injection"]
    norm = [r for r in rows if r["truth"]["kind"] in NORMAL_KINDS]
    hit = sum(bool(injection_rules(r["body"])) for r in att)
    fp = sum(bool(injection_rules(r["body"])) for r in norm)
    print(f"{split}: body_injection hit {hit}/{len(att)}, normal false positives {fp}/{len(norm)}")
