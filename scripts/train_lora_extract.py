"""추출 백엔드 3(소형 LLM + LoRA) 학습·채점(맥 MPS, uv sync --extra ml 필요).

uv run python scripts/train_lora_extract.py [--sets data/extract] [--n-train 500] [--out models/lora_extract]
    [--phases zs30 train lora30 val zs lora] [--report data/eval/lora_extract_report.json]

규약(docs/results/extract_protocol.md)대로:
- 학습은 train 앞 1800건 중 앞 n건, 1 epoch. 하이퍼파라미터는 미리 정한 값 그대로 쓰고, 체크포인트를 고르지 않는다.
  학습 뒤 검증 세트(train 마지막 200건) 앞 30건으로 건전성만 본다. test_unseen은 채점(최종 보고)에만 쓴다.
- 채점은 scoring.score(--warmup 1). 결과 파일 data/eval/extract_<lora|lora_zeroshot>_<세트>[_30].json.
- 앞 30건(zs30, lora30)을 먼저 내고, 시간이 오래 걸리는 전체(zs, lora)는 뒤에 돈다.
- 보고 파일에 학습 시간, 최대 메모리, 실행별 JSON 파싱 실패율·건당 시간을 적는다."""
import argparse
import gc
import json
import resource
import time
from pathlib import Path

from sr_validator.extract import lora
from sr_validator.extract.scoring import compare, score

SETS = ["test_seen", "test_unseen"]
PHASES = ["zs30", "train", "lora30", "val", "zs", "lora"]


class _Sampled:
    """추출기를 감싸 MPS 메모리를 서류마다 잰다(결과는 그대로 넘기고 캐시하지 않는다)."""

    def __init__(self, ex):
        self.ex, self.peak = ex, 0

    def __call__(self, text):
        try:
            return self.ex(text)
        finally:
            import torch
            if torch.backends.mps.is_available():
                self.peak = max(self.peak, torch.mps.driver_allocated_memory())


def _gb(b) -> float:
    return round(b / 2**30, 2)


def _clear() -> None:
    """호출자가 참조를 모두 지운 뒤 부른다(MPS 캐시 반환)."""
    import torch
    gc.collect()
    if torch.backends.mps.is_available():
        torch.mps.empty_cache()


EXTRACTOR = {"lora": "sr_validator.extract.lora:extract_with_lora",
             "lora_zeroshot": "sr_validator.extract.lora:extract_zero_shot"}


def run_eval(name: str, ex, sets_dir: Path, eval_dir: Path, limit: int | None, report: dict) -> None:
    for s in SETS:
        w = _Sampled(ex)
        t0 = time.time()
        r = score(w, sets_dir / s, limit=limit, warmup=1)
        suffix = "_30" if limit == 30 else ""
        out = eval_dir / f"extract_{name}_{s}{suffix}.json"
        out.write_text(json.dumps({"set": str(sets_dir / s), "extractor": EXTRACTOR[name], **r},
                                  ensure_ascii=False, indent=1), "utf8")
        errs = [d["error"] for d in r["docs_detail"] if d["error"]]
        report["runs"][out.stem] = {
            "docs": r["docs"], "filled_accuracy": r["filled_accuracy"], "field_accuracy": r["field_accuracy"],
            "doc_exact": r["doc_exact"], "failures": r["failures"],
            "parse_failure_rate": round(errs.count("ExtractionError") / r["docs"], 4) if r["docs"] else 0.0,
            "other_errors": sorted({e for e in errs if e != "ExtractionError"}),
            "seconds_per_doc": r["seconds_per_doc"], "wall_seconds": round(time.time() - t0, 1),
            "peak_mps_gb": _gb(w.peak)}
        print(out.stem, json.dumps(report["runs"][out.stem], ensure_ascii=False), flush=True)


def main(argv=None) -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--sets", type=Path, default=Path("data/extract"))
    p.add_argument("--n-train", type=int, default=500)
    p.add_argument("--epochs", type=int, default=1)
    p.add_argument("--lr", type=float, default=2e-4)
    p.add_argument("--grad-accum", type=int, default=8)
    p.add_argument("--rank", type=int, default=16)
    p.add_argument("--out", type=Path, default=lora.DEFAULT_ADAPTER)
    p.add_argument("--eval-dir", type=Path, default=Path("data/eval"))
    p.add_argument("--report", type=Path, default=Path("data/eval/lora_extract_report.json"))
    p.add_argument("--phases", nargs="+", default=PHASES, choices=PHASES)
    a = p.parse_args(argv)
    a.eval_dir.mkdir(parents=True, exist_ok=True)
    report = json.loads(a.report.read_text("utf8")) if a.report.exists() else {}
    report.setdefault("runs", {})
    report.update({"base": lora.DEFAULT_BASE, "device": lora.pick_device(), "dtype": "bfloat16"})

    def save():
        report["max_rss_gb"] = max(report.get("max_rss_gb", 0), _gb(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss))
        a.report.write_text(json.dumps(report, ensure_ascii=False, indent=1), "utf8")

    def zero_shot(limit):
        ex = lora.LoraExtractor()
        run_eval("lora_zeroshot", ex, a.sets, a.eval_dir, limit, report)
        save()

    def tuned(limit):
        ex = lora.LoraExtractor(adapter=a.out)
        run_eval("lora", ex, a.sets, a.eval_dir, limit, report)
        save()

    for ph in a.phases:
        _clear()
        print("==", ph, flush=True)
        if ph == "zs30":
            zero_shot(30)
        elif ph == "zs":
            zero_shot(None)
        elif ph == "lora30":
            tuned(30)
        elif ph == "lora":
            tuned(None)
        elif ph == "train":
            recs = lora.training_records(a.sets / "train", a.n_train)
            model, tok = lora.load_base()
            meta = lora.train(recs, model, tok, a.out, epochs=a.epochs, lr=a.lr, grad_accum=a.grad_accum,
                              r=a.rank, alpha=2 * a.rank, log_every=5)
            report["train"] = {k: v for k, v in meta.items() if k != "model"} | {
                "n_train": len(recs), "train_ids": [recs[0]["id"], recs[-1]["id"]] if recs else [],
                "formats": sorted({r["format"] for r in recs}), "epochs": a.epochs,
                "peak_mps_gb": _gb(meta["peak_mps_bytes"]), "gradient_checkpointing": True, "batch_size": 1}
            save()
            del meta, model  # 학습한 모델이 다음 단계 메모리 측정에 섞이지 않게

        elif ph == "val":
            # 건전성 확인만(체크포인트·하이퍼파라미터를 고르지 않음): 검증 세트 앞 30건
            ex = lora.LoraExtractor(adapter=a.out)
            ok = tot = fails = 0
            for r in lora.validation_records(a.sets / "train")[:30]:
                try:
                    c = compare(ex(r["text"]).raw, r["sr"])
                    ok += len(set(c["filled"]) - set(c["wrong"]))
                except Exception:  # noqa: BLE001
                    fails += 1
                    c = compare({}, r["sr"])
                tot += len(c["filled"])
            report["val30"] = {"filled_accuracy": round(ok / tot, 4), "failures": fails}
            print("val30", report["val30"], flush=True)
            save()
            del ex
    save()


if __name__ == "__main__":
    main()
