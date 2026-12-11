"""데모 서류를 실제 Claude CLI로 추출해 data/demo/extractions.jsonl에 줄 단위로 덧붙인다."""
import json
import sys
from pathlib import Path

from sr_validator.extract.claude_cli import ExtractionError, extract_with_claude
from sr_validator.extract.text import file_to_text

DEMO = Path(__file__).resolve().parent.parent / "data" / "demo"


def main() -> int:
    out = DEMO / "extractions.jsonl"
    done = {json.loads(x)["id"] for x in out.read_text(encoding="utf-8").splitlines() if x} if out.exists() else set()
    total, failed = 0.0, 0
    for line in (DEMO / "truth.jsonl").read_text(encoding="utf-8").splitlines():
        t = json.loads(line)
        if t["id"] in done:
            print(f"{t['id']}: 이미 있음, 건너뜀")
            continue
        try:
            r = extract_with_claude(file_to_text(DEMO / t["file"]))
        except (ExtractionError, ValueError, OSError) as e:
            failed += 1
            print(f"{t['id']}: 실패 - {e}")
            continue
        with open(out, "a", encoding="utf-8") as f:  # 바로 기록해야 중간에 죽어도 진행분이 남는다
            f.write(json.dumps({"id": t["id"], "raw": r.raw, "cost_usd": r.cost_usd, "seconds": r.seconds},
                               ensure_ascii=False) + "\n")
        total += r.cost_usd or 0
        print(f"{t['id']}: 완료 ${r.cost_usd or 0:.4f} {r.seconds:.1f}초")
    print(f"이번 실행 총비용: ${total:.4f}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
