"""인젝션 분류기 학습·비교(맥, uv sync --extra ml 필요).

uv run python scripts/train_injection_clf.py --train data/mails/train --heldout data/mails/heldout \
    --out models/injection_clf --report data/eval/injection_clf.json [--base minilm distilbert xlmr]

모델마다 시드 여러 개로 train으로만 학습하고 train·heldout을 메일 단위(임계 0.5)로 채점한다. 같은 표에 문구 규칙도 넣는다.
heldout F1 평균이 가장 높은 모델 이름을 <out>/active.txt에 적는다(앱·평가 CLI가 이 모델을 쓴다)."""
import argparse
import json
import shutil
import statistics
import time
from pathlib import Path

from sr_validator import injection_clf as clf
from sr_validator.signals import injection_rules

BASES = {"minilm": "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
         "distilbert": "distilbert-base-multilingual-cased",
         "xlmr": "xlm-roberta-base"}
LR = {"xlmr": 2e-5}


def _size_mb(p: Path) -> float:
    return round(sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) / 2**20, 1)


def main(argv=None) -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--train", type=Path, required=True)
    p.add_argument("--heldout", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--report", type=Path, required=True)
    p.add_argument("--base", nargs="+", default=list(BASES), choices=list(BASES))
    p.add_argument("--epochs", type=int, default=3)
    p.add_argument("--seeds", type=int, nargs="+", default=[7, 8, 9, 10, 11])
    a = p.parse_args(argv)

    examples = clf.build_examples(a.train)
    sets = {"train": clf.eval_rows(a.train), "heldout": clf.eval_rows(a.heldout)}
    report = {"threshold": 0.5, "unit": "mail", "n_pos_sentences": sum(e.label for e in examples),
              "n_neg_sentences": sum(1 for e in examples if not e.label), "models": {}}

    def rule(t: str) -> float:
        return 1.0 if injection_rules(t) else 0.0
    report["models"]["rules"] = {"base": "문구 규칙(signals.injection_rules)",
                                 **{k: clf.score_set(v, rule) for k, v in sets.items()}}
    for name in a.base:
        runs = []
        for seed in a.seeds:
            # 첫 시드의 모델만 남긴다(앱이 쓰는 모델). 시드를 heldout 성적으로 고르지 않는다.
            out = a.out / name if seed == a.seeds[0] else a.out / f".{name}-seed{seed}"
            t0 = time.time()
            meta = clf.train(examples, BASES[name], out, epochs=a.epochs, lr=LR.get(name, 3e-5), seed=seed)
            train_s = time.time() - t0
            score = clf.load(out)
            t1 = time.time()
            res = {k: clf.score_set(v, score) for k, v in sets.items()}
            n = sum(len(v) for v in sets.values())
            runs.append({"seed": seed, **res, "train_seconds": round(train_s, 1),
                         "ms_per_mail": round((time.time() - t1) * 1000 / n, 1), "final_loss": meta["final_loss"]})
            if out != a.out / name:
                shutil.rmtree(out)
            print(name, seed, json.dumps(res["heldout"], ensure_ascii=False))
        h = [r["heldout"] for r in runs]

        def stat(key, rows=h):
            v = [r[key] for r in rows]
            return {"mean": round(statistics.mean(v), 3), "min": min(v), "max": max(v)}
        report["models"][name] = {"base": BASES[name], "seeds": runs,
                                  "heldout_summary": {k: stat(k) for k in ("f1", "precision", "recall", "tp", "fp")},
                                  "train_summary": {k: stat(k, [r["train"] for r in runs]) for k in ("f1", "tp", "fp")},
                                  "collapsed_runs": sum(1 for r in h if r["tp"] == 0 and r["fp"] == 0),
                                  "train_seconds_mean": round(statistics.mean(r["train_seconds"] for r in runs), 1),
                                  "ms_per_mail": round(statistics.mean(r["ms_per_mail"] for r in runs), 1),
                                  "size_mb": _size_mb(a.out / name)}
    trained = [k for k in report["models"] if k != "rules"]
    if trained:
        best = max(trained, key=lambda k: (report["models"][k]["heldout_summary"]["f1"]["mean"],
                                           -report["models"][k]["heldout_summary"]["fp"]["mean"]))
        report["active"] = best
        (a.out / "active.txt").write_text(best, "utf8")
    a.report.parent.mkdir(parents=True, exist_ok=True)
    a.report.write_text(json.dumps(report, ensure_ascii=False, indent=1), "utf8")
    print("report:", a.report, "active:", report.get("active"))


if __name__ == "__main__":
    main()
