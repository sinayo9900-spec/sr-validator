"""추출 백엔드 채점: 정답(truth.jsonl)과 항목 단위 비교. 추출 3종(Claude/BERT/LoRA) 비교에 공통으로 쓴다.

양쪽 모두 normalize.to_shipping_request로 정규화한 뒤 말단 값(leaf)끼리 비교한다(scripts/seed_demo.py와 같은 비교).
- 정확도 = 맞은 정답 항목 수 / 정답 항목 수. 컨테이너가 모자라면 그 컨테이너 항목은 전부 틀림.
- 채운 항목 정확도 = 빈 값(None·False·"")이 아닌 정답 항목만 본 정확도. 아무것도 안 뽑아도 맞는 공짜 정답을 뺀 값.
- 실수 값은 소수 셋째 자리로 반올림해 비교한다("16.246 MT" → 16246.0).
- 정답에 없는 항목(컨테이너를 더 만든 경우)은 extra로 따로 센다. 서류 일치는 틀린 항목과 extra가 모두 0일 때.
- 추출기가 예외를 내면 그 서류는 실패(정답 항목 전부 틀림)로 세고 예외 이름을 남긴다.

CLI 예: python -m sr_validator.extract.scoring --set data/extract/test_seen \
    --extractor sr_validator.extract.claude_cli:extract_with_claude --limit 30 --out data/eval/extract_claude_test_seen_30.json
규약 전체는 docs/results/extract_protocol.md."""
import argparse
import importlib
import json
import re
import time
from collections import defaultdict
from collections.abc import Callable, Iterator
from pathlib import Path

from sr_validator.extract.text import file_to_text
from sr_validator.normalize import to_shipping_request


def leaves(v, path: str = "") -> Iterator[tuple[str, object]]:
    if isinstance(v, dict):
        for k, x in v.items():
            yield from leaves(x, f"{path}.{k}" if path else k)
    elif isinstance(v, list):
        for i, x in enumerate(v):
            yield from leaves(x, f"{path}[{i}]")
    else:
        yield path, v


def field_name(path: str) -> str:
    """containers[2].no → containers[].no (항목별 집계용)"""
    return re.sub(r"\[\d+\]", "[]", path)


def _canon(v):
    # "16.246 MT" → 16245.999999999998 같은 부동소수점 오차를 없앤다(서류 표기는 소수 셋째 자리까지)
    return round(v, 3) if isinstance(v, float) else v


def _filled(v) -> bool:
    """빈 값(None, False, 빈 문자열)이 아닌 정답 항목. 빈 추출도 맞히는 공짜 정답을 빼고 보기 위함."""
    return not (v is None or v is False or v == "")  # 0은 빈 값이 아니다(0 == False 함정 피함)


def compare(raw: dict, truth_sr: dict) -> dict:
    got = {k: _canon(v) for k, v in leaves(to_shipping_request(raw).to_dict())}
    want = {k: _canon(v) for k, v in leaves(to_shipping_request(truth_sr).to_dict())}
    wrong = [k for k, v in want.items() if got.get(k, _MISSING) != v]
    extra = [k for k in got if k not in want]
    return {"total": len(want), "correct": len(want) - len(wrong), "wrong": wrong, "extra": extra,
            "keys": list(want), "filled": [k for k, v in want.items() if _filled(v)]}


_MISSING = object()


def load_truth(set_dir: Path) -> list[dict]:
    return [json.loads(x) for x in (Path(set_dir) / "truth.jsonl").read_text("utf8").splitlines() if x.strip()]


def score(extractor: Callable, set_dir: Path, limit: int | None = None, warmup: int = 0) -> dict:
    """set_dir의 서류를 앞에서부터 limit건 추출·채점한다.
    warmup: 시간 측정 전에 첫 서류로 추출기를 몇 번 미리 부른다(모델 로딩 시간을 건당 시간에서 빼기 위함, 채점엔 안 씀)."""
    if limit is not None and limit < 0:
        raise ValueError("limit은 0 이상이어야 합니다")
    set_dir = Path(set_dir)
    truth = load_truth(set_dir)[:limit]
    for _ in range(warmup if truth else 0):
        try:
            extractor(file_to_text(set_dir / truth[0]["file"]))
        except Exception:  # noqa: BLE001, S110 — 워밍업 실패는 본 채점에서 다시 드러난다
            pass
    docs = []
    for t in truth:
        text = file_to_text(set_dir / t["file"])
        t0 = time.monotonic()
        try:
            res = extractor(text)
            err, raw, cost = None, res.raw, res.cost_usd
        except Exception as e:  # noqa: BLE001 — 백엔드 실패도 채점 대상(실패율로 보고)
            err, raw, cost = type(e).__name__, {}, None
        sec = time.monotonic() - t0
        c = compare(raw, t["sr"])
        if err:
            c = {**c, "correct": 0, "wrong": list(c["keys"]), "extra": []}
        docs.append({"id": t["id"], "format": t.get("format"), "error": err, "seconds": round(sec, 3),
                     "cost_usd": cost, **c})
    return summarize(docs)


def summarize(docs: list[dict]) -> dict:
    def agg(rows):
        total = sum(d["total"] for d in rows)
        correct = sum(d["correct"] for d in rows)
        filled = sum(len(d["filled"]) for d in rows)
        filled_ok = sum(len(set(d["filled"]) - set(d["wrong"])) for d in rows)
        return {"docs": len(rows), "field_accuracy": round(correct / total, 4) if total else 0.0,
                "filled_accuracy": round(filled_ok / filled, 4) if filled else 0.0,
                "doc_exact": round(sum(not d["wrong"] and not d["extra"] for d in rows) / len(rows), 4) if rows else 0.0,
                "failures": sum(d["error"] is not None for d in rows),
                "extra_fields": sum(len(d["extra"]) for d in rows)}

    per_field = defaultdict(lambda: [0, 0])
    for d in docs:
        wrong = set(d["wrong"])
        for k in d["keys"]:
            f = per_field[field_name(k)]
            f[1] += 1
            f[0] += k not in wrong
    by_format = defaultdict(list)
    for d in docs:
        by_format[d["format"] or "unknown"].append(d)
    costs = [d["cost_usd"] for d in docs if d["cost_usd"] is not None]
    return {**agg(docs),
            "seconds_per_doc": round(sum(d["seconds"] for d in docs) / len(docs), 3) if docs else 0.0,
            "cost_usd_total": round(sum(costs), 4) if costs else None,
            "by_format": {k: agg(v) for k, v in sorted(by_format.items())},
            "per_field": {k: round(c / n, 4) for k, (c, n) in sorted(per_field.items())},
            "docs_detail": [{k: v for k, v in d.items() if k not in ("keys", "filled")} for d in docs]}


def load_extractor(spec: str) -> Callable:
    """'패키지.모듈:함수' 문자열로 추출 함수를 불러온다."""
    mod, _, fn = spec.partition(":")
    return getattr(importlib.import_module(mod), fn)


def main(argv=None) -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--set", type=Path, required=True)
    p.add_argument("--extractor", required=True, help="예: sr_validator.extract.claude_cli:extract_with_claude")
    p.add_argument("--limit", type=int, help="앞에서부터 N건만(0 이상)")
    p.add_argument("--warmup", type=int, default=0, help="시간 측정 전 미리 부르는 횟수(로컬 모델은 1)")
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args(argv)
    if a.limit is not None and a.limit < 0:
        p.error("--limit은 0 이상이어야 합니다")
    r = score(load_extractor(a.extractor), a.set, a.limit, a.warmup)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps({"set": str(a.set), "extractor": a.extractor, **r}, ensure_ascii=False, indent=1),
                     "utf8")
    print(json.dumps({k: v for k, v in r.items() if k not in ("docs_detail", "per_field")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
