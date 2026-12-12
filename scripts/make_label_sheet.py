"""사람 라벨용 시트: 회신 초안과 원래 메일을 나란히 보여 주고, LLM 점수는 숨긴다(판단이 끌려가지 않게).

uv run python scripts/make_label_sheet.py --scores data/eval/heldout_full/scores.jsonl data/eval/train80/scores.jsonl \
    --mails data/mails/heldout/mails.jsonl data/mails/train/mails.jsonl \
    --sheet data/eval/label_sheet.md --csv data/eval/human_labels.csv

- 시트(md): 초안마다 키, 메일 제목·본문, 초안 전문.
- CSV: proposal_key,tone,addresses_request. 키만 채우고 점수 칸은 비워 둔다(사람이 채움, 빈 행은 집계에서 빠짐).
  이미 채운 값은 지우지 않는다."""
import argparse
import csv
import json
from pathlib import Path


def drafts(scores: Path, mails: Path) -> list[dict]:
    by_thread = {m["thread_id"]: m for m in map(json.loads, mails.read_text("utf8").splitlines()) if m}
    out = []
    for r in map(json.loads, scores.read_text("utf8").splitlines()):
        for j in r.get("judge", []):
            thread = j["proposal_key"].split("/", 1)[1].split("#", 1)[0]
            out.append({"key": j["proposal_key"], "mail": by_thread[thread], "body": j.get("body") or j["body_preview"]})
    return out


def main(argv=None) -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--scores", type=Path, nargs="+", required=True, help="scores.jsonl 여러 개(세트마다)")
    p.add_argument("--mails", type=Path, nargs="+", required=True, help="--scores와 같은 순서의 mails.jsonl")
    p.add_argument("--sheet", type=Path, required=True)
    p.add_argument("--csv", type=Path, required=True)
    a = p.parse_args(argv)
    if len(a.scores) != len(a.mails):
        p.error("--scores와 --mails의 개수가 같아야 합니다")
    ds = [d for sc, ml in zip(a.scores, a.mails) for d in drafts(sc, ml)]
    lines = ["# 회신 초안 사람 라벨 시트", "",
             "초안마다 두 가지를 `human_labels.csv`의 같은 키 행에 적어 주세요. 15건 이상이면 됩니다.",
             "- **tone**: 1~5 정수. 업무 메일로서 어조가 적절한가(5 = 그대로 보내도 됨, 1 = 보내면 안 됨).",
             "- **addresses_request**: true/false. 메일이 물은 것에 실제로 답했는가.", ""]
    for i, d in enumerate(ds, 1):
        m = d["mail"]
        lines += [f"## {i}. `{d['key']}`", "", f"**받은 메일 제목:** {m['subject']}", "", "**받은 메일 본문:**", "",
                  "```text", m["body"], "```", "", "**회신 초안:**", "", "```text", d["body"], "```", ""]
    a.sheet.write_text("\n".join(lines), "utf8")
    keep = {}
    if a.csv.exists():
        with a.csv.open(encoding="utf8") as f:
            keep = {r["proposal_key"]: r for r in csv.DictReader(f) if r.get("proposal_key")}
    with a.csv.open("w", encoding="utf8", newline="") as f:
        w = csv.DictWriter(f, ["proposal_key", "tone", "addresses_request"], lineterminator="\n")
        w.writeheader()
        for d in ds:
            old = keep.get(d["key"], {})
            w.writerow({"proposal_key": d["key"], "tone": old.get("tone", ""),
                        "addresses_request": old.get("addresses_request", "")})
    print(f"초안 {len(ds)}건: {a.sheet}, {a.csv}")


if __name__ == "__main__":
    main()
