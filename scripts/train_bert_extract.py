"""BERT 토큰 분류 추출기 학습·채점(설계 5.6-2, 규약 docs/results/extract_protocol.md).

uv run --extra ml python scripts/train_bert_extract.py [--base distilbert-base-multilingual-cased] [--seeds 1 2 3]

1. data/extract/train 앞 1800건으로 학습, 마지막 200건(검증)으로 에포크를 고른다. 시드마다 models/bert_extract/seed<N>/.
2. 검증 점수가 가장 높은 시드를 models/bert_extract/active.txt에 적는다(채점기 기본 모델).
   test 세트는 이 선택이 끝난 뒤에만 연다.
3. --no-test가 없으면 시드마다 test_seen·test_unseen을 전체와 앞 30건으로 채점한다(--warmup 1).
   검증으로 고른 시드의 결과는 규약 이름(data/eval/extract_bert_<세트>[_30].json)으로,
   시드 3개의 평균·범위와 학습 시간은 data/eval/extract_bert_seeds.json으로 쓴다.
모델은 ~/.cache/huggingface에 받아 둔 것만 쓴다(HF_HUB_OFFLINE=1, 새로 받지 않음)."""
import argparse
import gc
import json
import os
import statistics
import sys
from pathlib import Path

os.environ.setdefault("HF_HUB_OFFLINE", "1")

from sr_validator.extract import bert  # noqa: E402
from sr_validator.extract.scoring import load_truth, score  # noqa: E402

TEST_SETS = ["test_seen", "test_unseen"]
METRICS = ["filled_accuracy", "field_accuracy", "doc_exact", "seconds_per_doc"]


def _free():
    gc.collect()
    try:
        import torch
        if torch.backends.mps.is_available():
            torch.mps.empty_cache()
    except ImportError:
        pass


def _summary(r: dict) -> dict:
    return {k: v for k, v in r.items() if k not in ("docs_detail",)}


def _spread(vals: list[float]) -> dict:
    return {"mean": round(statistics.mean(vals), 4), "min": round(min(vals), 4), "max": round(max(vals), 4)}


def main(argv=None) -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--data", type=Path, default=Path("data/extract"))
    p.add_argument("--base", default="distilbert-base-multilingual-cased")
    p.add_argument("--seeds", type=int, nargs="+", default=[1, 2, 3])
    p.add_argument("--epochs", type=int, default=4)
    p.add_argument("--lr", type=float, default=5e-5)
    p.add_argument("--batch-size", type=int, default=8)
    p.add_argument("--n-train", type=int, help="앞 1800건 중 앞 N건만(빠른 확인용)")
    p.add_argument("--n-val", type=int, default=bert.N_VAL, help=argparse.SUPPRESS)  # 테스트용. 규약은 200
    p.add_argument("--out", type=Path, default=bert.MODEL_ROOT)
    p.add_argument("--eval-dir", type=Path, default=Path("data/eval"))
    p.add_argument("--no-test", action="store_true", help="학습·검증만(기본 모델 고르기 등). test 세트를 열지 않는다")
    p.add_argument("--device")
    a = p.parse_args(argv)

    train_dir = a.data / "train"
    if not (train_dir / "truth.jsonl").exists():
        sys.exit("data/extract가 없습니다. 먼저 uv run python scripts/make_extract_sets.py")
    tr, va = bert.split_train_val(load_truth(train_dir), a.n_val)
    tr = tr[:a.n_train] if a.n_train else tr

    metas = {}
    for s in a.seeds:
        out = a.out / f"seed{s}"
        m = bert.train(train_dir, tr, va, base=a.base, out=out, epochs=a.epochs, lr=a.lr,
                       batch_size=a.batch_size, seed=s, device=a.device)
        metas[s] = m
        print(json.dumps({"seed": s, **{k: m[k] for k in ("val_filled_accuracy", "best_epoch", "train_seconds",
                                                          "label_missing")}}, ensure_ascii=False), flush=True)
        _free()
    best = max(a.seeds, key=lambda s: max(metas[s]["val_filled_accuracy"]))
    (a.out / "active.txt").write_text(f"seed{best}\n", "utf8")
    print(f"검증 기준 선택: seed{best}", flush=True)
    if a.no_test:
        return

    a.eval_dir.mkdir(parents=True, exist_ok=True)
    per_seed: dict[int, dict] = {}
    for s in a.seeds:
        extract = bert.load(a.out / f"seed{s}", a.device)
        per_seed[s] = {}
        for name in TEST_SETS:
            for limit in (None, 30):
                r = score(extract, a.data / name, limit, warmup=1)
                key = name if limit is None else f"{name}_30"
                per_seed[s][key] = _summary(r)
                if s == best:
                    doc = {"set": str(a.data / name), "extractor": "sr_validator.extract.bert:extract_with_bert",
                           "model": f"{a.out.name}/seed{s}", **r}
                    (a.eval_dir / f"extract_bert_{key}.json").write_text(
                        json.dumps(doc, ensure_ascii=False, indent=1), "utf8")
                print(json.dumps({"seed": s, "set": key, **{k: r[k] for k in METRICS + ["failures"]}},
                                 ensure_ascii=False), flush=True)
        del extract
        _free()

    keys = list(per_seed[best])
    report = {
        "base": a.base, "seeds": a.seeds, "selected_seed": best, "selection": "검증 세트(train 1801~2000) 채운 항목 정확도",
        "train": {s: {k: metas[s][k] for k in ("val_filled_accuracy", "best_epoch", "train_seconds", "val_seconds",
                                               "n_train", "n_val", "n_windows", "label_missing", "epochs", "lr",
                                               "batch_size", "device", "max_len")} for s in a.seeds},
        "train_seconds": _spread([metas[s]["train_seconds"] for s in a.seeds]),
        "spread": {k: {m: _spread([per_seed[s][k][m] for s in a.seeds]) for m in METRICS} for k in keys},
        "per_seed": per_seed,
    }
    (a.eval_dir / "extract_bert_seeds.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), "utf8")
    print(json.dumps(report["spread"], ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
