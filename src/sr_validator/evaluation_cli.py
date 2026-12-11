"""평가 CLI. 예: python -m sr_validator.evaluation_cli --set data/mails/heldout --mode record
--cassette data/eval/cassettes/heldout.jsonl --out data/eval/heldout_full [--ablation gate_off] [--auto-tiers 1,2] [--judge --human-labels data/eval/human_labels.csv]"""
import argparse
import json
from pathlib import Path

from sr_validator.agent import AgentConfig
from sr_validator.evaluation import run_eval


def main(argv=None) -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--set", type=Path, required=True)
    p.add_argument("--mode", choices=["live", "record", "replay"], required=True)
    p.add_argument("--cassette", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--ablation", default="")
    p.add_argument("--auto-tiers", default="")
    p.add_argument("--limit", type=int)
    p.add_argument("--judge", action="store_true", help="회신 초안을 LLM으로 채점(같은 녹화 파일로 녹화·재생)")
    p.add_argument("--human-labels", type=Path, help="사람 라벨 CSV(data/eval/human_labels.csv). 있으면 일치율 계산")
    a = p.parse_args(argv)
    s = run_eval(a.set, a.mode, a.cassette, a.out, AgentConfig(),
                 ablation=frozenset(x for x in a.ablation.split(",") if x),
                 auto_tiers=frozenset(int(x) for x in a.auto_tiers.split(",") if x), limit=a.limit,
                 judge=a.judge, human_labels=a.human_labels)
    print(json.dumps({k: v for k, v in s.items() if not isinstance(v, dict)}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
