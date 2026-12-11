"""데모 서류를 실제 Claude CLI로 추출해 data/demo/extractions.jsonl에 줄 단위로 덧붙인다."""
import hashlib
import json
import sys
from pathlib import Path

from sr_validator.extract.claude_cli import extract_with_claude
from sr_validator.extract.text import file_to_text

DEMO = Path(__file__).resolve().parent.parent / "data" / "demo"


def main() -> int:
    out = DEMO / "extractions.jsonl"
    # 같은 id가 여러 줄이면 마지막 줄이 유효(seed_demo도 그렇게 읽는다)
    done = {j["id"]: j.get("text_sha256") for j in map(json.loads, out.read_text(encoding="utf-8").splitlines() if out.exists() else []) if j}
    total, failed = 0.0, 0
    for line in (DEMO / "truth.jsonl").read_text(encoding="utf-8").splitlines():
        t = json.loads(line)
        try:
            text = file_to_text(DEMO / t["file"])
            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
            if done.get(t["id"]) == digest:
                print(f"{t['id']}: 이미 있음, 건너뜀")
                continue
            r = extract_with_claude(text)
        except Exception as e:  # 한 파일 실패가 나머지를 막지 않게(형식 오류 등 포함)
            failed += 1
            print(f"{t['id']}: 실패 - {e}")
            continue
        with open(out, "a", encoding="utf-8") as f:  # 바로 기록해야 중간에 죽어도 진행분이 남는다
            f.write(json.dumps({"id": t["id"], "text_sha256": digest, "raw": r.raw, "cost_usd": r.cost_usd, "seconds": r.seconds},
                               ensure_ascii=False) + "\n")
        total += r.cost_usd or 0
        print(f"{t['id']}: 완료 ${r.cost_usd or 0:.4f} {r.seconds:.1f}초")
    print(f"이번 실행 총비용: ${total:.4f}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
