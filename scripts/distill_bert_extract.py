"""지식 증류(설계 5.12): Claude가 뽑은 값을 라벨로 삼아 BERT를 처음 보는 양식(PDF 편지)에 적응시킨다.
사람 라벨 없이 새 양식에 적응할 수 있는지 보는 실험이다.

uv run --extra ml python scripts/distill_bert_extract.py make
uv run --extra ml python scripts/distill_bert_extract.py label [--workers 4]       # Claude 호출(100건)
uv run --extra ml python scripts/distill_bert_extract.py train --init-root PATH [--labels claude|truth]

- 증류 세트: PDF 편지 100건, 시드 404(test_unseen의 303과 다름). data/extract/distill(저장소에 안 올림)
- 라벨: 서류마다 extract_with_claude를 한 번 부르고 결과를 data/eval/distill_claude_labels.jsonl에 쌓는다.
  다시 돌리면 이미 있는 서류는 건너뛴다(재호출 없음). 라벨은 정규화(to_shipping_request)한 뒤 정답과 같은 방식으로
  서류에서 위치를 찾고, 서류에서 못 찾은 값은 버린다.
- 학습: init-root/seed{s}(기존 BERT)에서 이어서, 증류 앞 80건(Claude 라벨) + train 앞 400건(정답 라벨,
  같은 양식 성능 유지용)으로 학습한다. 에포크 선택은 증류 뒤 20건(Claude 라벨)과 train 검증 앞 100건으로 한다.
  test_unseen·test_seen은 최종 채점에만 쓴다.
- --labels truth: 같은 서류를 정답 라벨로 학습한 비교 실험(Claude 라벨 오류의 영향 상한). Claude 호출 없음.
"""
import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import train_bert_extract as tb

from sr_validator.extract import bert
from sr_validator.extract.claude_cli import extract_with_claude
from sr_validator.extract.scoring import compare, load_truth, score
from sr_validator.extract.text import file_to_text
from sr_validator.generator.__main__ import generate
from sr_validator.normalize import to_shipping_request

N, SEED, FORMATS = 100, 404, ["pdf-letter"]
N_DISTILL_TRAIN, N_SEEN_TRAIN, N_SEEN_VAL = 80, 400, 100


def make(data: Path) -> None:
    generate(N, SEED, data / "distill", FORMATS)


def _done(labels: Path) -> dict[str, dict]:
    if not labels.exists():
        return {}
    rows = [json.loads(x) for x in labels.read_text("utf8").splitlines() if x.strip()]
    return {r["id"]: r for r in rows if r.get("error") is None}


def label(data: Path, labels: Path, workers: int, limit: int | None) -> None:
    rows = load_truth(data / "distill")[:limit]
    done = _done(labels)
    todo = [r for r in rows if r["id"] not in done]
    print(f"Claude 호출 {len(todo)}건(이미 있음 {len(rows) - len(todo)}건)", flush=True)

    def one(r):
        try:
            res = extract_with_claude(file_to_text(data / "distill" / r["file"]))
            return {"id": r["id"], "raw": res.raw, "cost_usd": res.cost_usd, "seconds": round(res.seconds, 2),
                    "error": None}
        except Exception as e:  # noqa: BLE001 - 실패는 기록하고 다음 실행 때 다시 시도
            return {"id": r["id"], "raw": None, "cost_usd": None, "seconds": None, "error": repr(e)[:300]}

    labels.parent.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(workers) as ex, labels.open("a", encoding="utf8") as f:
        for out in ex.map(one, todo):
            f.write(json.dumps(out, ensure_ascii=False) + "\n")
            f.flush()
            print(out["id"], "오류" if out["error"] else f"${out['cost_usd']}", flush=True)
    quality(data, labels)


def quality(data: Path, labels: Path) -> dict:
    """Claude 라벨을 정답과 비교한 오류율(합성 데이터라 정답이 있다). 학습에는 쓰지 않고 보고만 한다."""
    truth = {r["id"]: r for r in load_truth(data / "distill")}
    got = _done(labels)
    filled = ok = total = right = exact = 0
    wrong_fields: dict[str, int] = {}
    for i, g in got.items():
        c = compare(g["raw"], truth[i]["sr"])
        total += c["total"]
        right += c["correct"]
        filled += len(c["filled"])
        ok += len(set(c["filled"]) - set(c["wrong"]))
        exact += not c["wrong"] and not c["extra"]
        for w in c["wrong"]:
            k = w.split(".")[-1]
            wrong_fields[k] = wrong_fields.get(k, 0) + 1
    rep = {"labeled": len(got), "filled_accuracy": round(ok / filled, 4) if filled else None,
           "field_accuracy": round(right / total, 4) if total else None,
           "doc_exact": round(exact / len(got), 4) if got else None,
           "wrong_by_field": dict(sorted(wrong_fields.items(), key=lambda x: -x[1])),
           "cost_usd_total": round(sum(g["cost_usd"] or 0 for g in got.values()), 4),
           "seconds_per_doc": round(sum(g["seconds"] or 0 for g in got.values()) / max(len(got), 1), 2)}
    out = labels.with_name("distill_claude_label_quality.json")
    out.write_text(json.dumps(rep, ensure_ascii=False, indent=1), "utf8")
    print(json.dumps(rep, ensure_ascii=False))
    return rep


def label_sr(raw: dict) -> dict:
    """Claude 추출 → 학습 라벨. 숫자·예/아니오 항목은 정규화하고(서류의 '12.530 MT'와 12530을 같게 찾도록),
    글자 항목은 Claude가 옮긴 표기 그대로 둔다. 정규화하면 'HS 12AB'가 '12'가 되어 서류의 엉뚱한 숫자에
    맞춰지고, 위치를 앞에서부터 찾는 라벨링이 그 뒤 항목까지 놓치기 때문이다(정답 라벨도 서류 표기 그대로다)."""
    n = to_shipping_request(raw).to_dict()
    for f in bert.SCALAR:
        if f not in bert._KIND and isinstance(raw.get(f), str) and raw[f].strip():
            n[f] = raw[f].strip()
    rc = raw.get("containers") or []
    if len(rc) == len(n["containers"]):
        for c, rcc in zip(n["containers"], rc):
            if not isinstance(rcc, dict):
                continue
            for f in bert.CONT:
                if f not in bert._KIND and isinstance(rcc.get(f), str) and rcc[f].strip():
                    c[f] = rcc[f].strip()
    return n


def distill_rows(data: Path, labels: Path, source: str) -> list[dict]:
    """증류 세트 행. source=claude면 sr을 정규화한 Claude 라벨로 바꾼다(정답은 쓰지 않음)."""
    rows = load_truth(data / "distill")
    got = _done(labels) if source == "claude" else {}
    out = []
    for r in rows:
        if source == "claude":
            if r["id"] not in got:
                raise SystemExit(f"Claude 라벨이 없는 서류가 있습니다: {r['id']} (먼저 label)")
            sr = label_sr(got[r["id"]]["raw"])
            out.append({**r, "sr": sr, "dir": str(data / "distill"), "label_source": "claude"})
        else:  # 비교 실험: 같은 증류 서류를 정답 라벨로(Claude 라벨 오류가 없을 때의 상한)
            out.append({**r, "dir": str(data / "distill"), "label_source": "distill_truth"})
    return out


def train(a) -> None:
    if not 1 <= a.n_distill <= N_DISTILL_TRAIN:
        raise SystemExit(f"--n-distill은 1~{N_DISTILL_TRAIN}")
    rows = distill_rows(a.data, a.labels, a.labels_from)
    seen_tr, seen_va = bert.split_train_val(load_truth(a.data / "train"))
    tr = rows[:a.n_distill] + seen_tr[:N_SEEN_TRAIN]
    va = rows[N_DISTILL_TRAIN:] + seen_va[:N_SEEN_VAL]
    suffix = "" if a.n_distill == N_DISTILL_TRAIN else f"_n{a.n_distill}"
    out_root = a.out / f"{a.labels_from}{suffix}"
    tag = ("extract_bert_distill" if a.labels_from == "claude" else "extract_bert_distill_truth") + suffix
    metas, per_seed = {}, {}
    for s in a.seeds:
        m = bert.train(a.data / "train", tr, va, base=a.base, out=out_root / f"seed{s}", epochs=a.epochs, lr=a.lr,
                       batch_size=a.batch_size, seed=s, device=a.device, init=a.init_root / f"seed{s}")
        metas[s] = m
        print(json.dumps({"seed": s, **{k: m[k] for k in ("val_filled_accuracy", "best_epoch", "train_seconds",
                                                          "label_missing")}}, ensure_ascii=False), flush=True)
        tb._free()
    best = max(a.seeds, key=lambda s: max(metas[s]["val_filled_accuracy"]))
    (out_root / "active.txt").write_text(f"seed{best}\n", "utf8")
    for s in a.seeds:
        extract = bert.load(out_root / f"seed{s}", a.device)
        per_seed[s] = {}
        for name in tb.TEST_SETS:
            for limit in (None, 30):
                r = score(extract, a.data / name, limit, warmup=1)
                key = name if limit is None else f"{name}_30"
                per_seed[s][key] = tb._summary(r)
                if s == best and not suffix:  # 건수 실험은 시드 요약만 남긴다
                    doc = {"set": str(a.data / name), "extractor": "sr_validator.extract.bert:extract_with_bert",
                           "model": f"{out_root.name}/seed{s}", **r}
                    (a.eval_dir / f"{tag}_{key}.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1),
                                                                  "utf8")
                print(json.dumps({"seed": s, "set": key, **{k: r[k] for k in tb.METRICS}}, ensure_ascii=False),
                      flush=True)
        del extract
        tb._free()
    keys = list(per_seed[best])
    report = {
        "labels": a.labels_from, "init": str(a.init_root.name), "seeds": a.seeds, "selected_seed": best,
        "data": {"distill_train": a.n_distill, "seen_train": N_SEEN_TRAIN,
                 "val": f"증류 {N - N_DISTILL_TRAIN}건({a.labels_from} 라벨) + train 검증 앞 {N_SEEN_VAL}건"},
        "train": {s: {k: metas[s][k] for k in ("val_filled_accuracy", "best_epoch", "train_seconds", "n_train",
                                               "n_val", "n_windows", "label_missing", "epochs", "lr")}
                  for s in a.seeds},
        "spread": {k: {m: tb._spread([per_seed[s][k][m] for s in a.seeds]) for m in tb.METRICS} for k in keys},
        "per_seed": per_seed,
    }
    (a.eval_dir / f"{tag}_seeds.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), "utf8")
    print(json.dumps(report["spread"], ensure_ascii=False, indent=1))


def main(argv=None) -> None:
    p = argparse.ArgumentParser()
    p.add_argument("step", choices=["make", "label", "quality", "train"])
    p.add_argument("--data", type=Path, default=Path("data/extract"))
    p.add_argument("--labels", type=Path, default=Path("data/eval/distill_claude_labels.jsonl"))
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--limit", type=int, help="label: 앞 N건만(시험용)")
    p.add_argument("--labels-from", choices=["claude", "truth"], default="claude")
    p.add_argument("--n-distill", type=int, default=N_DISTILL_TRAIN,
                   help="증류 학습에 쓸 앞 N건(라벨 건수 실험). 검증은 늘 증류 81~100번")
    p.add_argument("--init-root", type=Path, default=bert.MODEL_ROOT)
    p.add_argument("--base", default="distilbert-base-multilingual-cased")
    p.add_argument("--seeds", type=int, nargs="+", default=[1, 2, 3])
    p.add_argument("--epochs", type=int, default=3)
    p.add_argument("--lr", type=float, default=3e-5)
    p.add_argument("--batch-size", type=int, default=8)
    p.add_argument("--out", type=Path, default=bert.MODEL_ROOT.parent / "bert_extract_distill")
    p.add_argument("--eval-dir", type=Path, default=Path("data/eval"))
    p.add_argument("--device")
    a = p.parse_args(argv)
    if a.step == "make":
        make(a.data)
    elif a.step == "label":
        label(a.data, a.labels, a.workers, a.limit)
    elif a.step == "quality":
        quality(a.data, a.labels)
    else:
        train(a)


if __name__ == "__main__":
    main()
