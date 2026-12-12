"""추출 백엔드 2: BERT 토큰 분류(설계 5.6-2). 서류 텍스트의 토큰마다 "어느 항목의 값인가"를 BIO 라벨로 맞힌다.

- 라벨 자동 생성: 합성 정답 값을 file_to_text 텍스트에서 찾아 글자 위치(span)를 만든다. 항목은 모든 양식에서
  같은 순서(render.LABELS 순서 → 컨테이너 줄)로 나오므로, 그 순서대로 커서를 앞으로 옮기며 찾는다. 그래서 같은 값이
  두 번 나와도(수하인=통지처, 양하항=인도지) 제자리를 잡는다. 값은 서류 표기 그대로(예: "34,642 KGS") 라벨한다.
- 컨테이너처럼 여러 개인 항목은 순서대로 묶는다: 컨테이너 번호가 나오거나 이미 채운 칸이 다시 나오면 새 컨테이너.
- 모델 입력 길이(최대 512토큰)를 넘는 문서는 겹치는 창(슬라이딩 윈도)으로 나눠 돌리고, 겹친 토큰은 확률을 평균한다.
- 항목마다 자신감 점수 = 그 항목 토큰들의 예측 확률 중 최솟값(설계 5.12 라우팅용, 아직 보정 전 값).
- 추출 함수는 extract_with_claude와 같은 모양: (text) -> ExtractionResult. 로컬 모델이라 cost_usd는 0.0.
- 처음 보는 양식(pdf-letter)과 test_* 세트는 학습에 쓰지 못하게 막는다(docs/results/extract_protocol.md).

torch·transformers는 선택 의존성(ml extra)이라 함수 안에서 import한다."""
import json
import os
import random
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from sr_validator.extract.claude_cli import ExtractionResult
from sr_validator.extract.text import file_to_text
from sr_validator.normalize import _bool, _int, cbm, weight_kg
from sr_validator.schema import ShippingRequest

ROOT = Path(__file__).resolve().parents[3]
MODEL_ROOT = ROOT / "models" / "bert_extract"
ENV_MODEL = "SR_BERT_EXTRACT_MODEL"

# 서류에 나오는 순서(render.LABELS 순서, total_packages 바로 뒤에 포장 단위)
SCALAR = ["booking_no", "vessel_voyage", "shipper", "consignee", "notify", "pol", "pod", "place_of_delivery",
          "description", "hs_code", "total_packages", "package_unit", "total_gross_weight_kg", "measurement_cbm",
          "dangerous_goods", "un_number", "freight_term"]
CONT = ["no", "type", "seal_no", "packages", "gross_weight_kg", "vgm_kg"]
ENTITIES = SCALAR + [f"containers.{c}" for c in CONT]
LABELS = ["O"] + [f"{p}-{e}" for e in ENTITIES for p in "BI"]
LABEL2ID = {x: i for i, x in enumerate(LABELS)}

UNSEEN_FORMATS = {"pdf-letter"}  # 처음 보는 양식(test_unseen 전용). 학습 금지
EVAL_DIRS = {"test_seen", "test_unseen", "demo"}  # 경로 어디에 있어도 학습 금지
DISTILL_SOURCES = {"claude", "distill_truth"}  # 처음 보는 양식이어도 학습할 수 있는 증류 세트 행
N_VAL = 200  # 검증 세트 = train의 마지막 200건(규약)

_NUM = r"(?<![A-Za-z\d.,])(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_INT = r"(?<![A-Za-z\d.,])(?:\d{1,3}(?:,\d{3})+|\d+)(?![\d]|[.,]\d)"
_PATTERNS = {
    "int": re.compile(_INT),
    "weight": re.compile(_NUM + r"(?:\s?(?:KGS|KG|MTS|MT|TONS|TON|LBS|LB)(?![A-Za-z]))?(?!\d)"),
    "cbm": re.compile(_NUM + r"(?:\s?(?:CBM|M3)(?![A-Za-z]))?(?!\d)"),
    "bool": re.compile(r"(?<![A-Za-z0-9])(?:YES|NO)(?![A-Za-z0-9.])"),  # 대소문자 구분: 'UN No.'에 안 걸림
}
_KIND = {"total_packages": "int", "packages": "int", "total_gross_weight_kg": "weight", "gross_weight_kg": "weight",
         "vgm_kg": "weight", "measurement_cbm": "cbm", "dangerous_goods": "bool"}
_NORM = {"int": _int, "weight": weight_kg, "cbm": cbm, "bool": _bool}


def _same(kind: str, got, want) -> bool:
    if kind == "str":
        return True
    v = _NORM[kind](got)
    if isinstance(v, float) and isinstance(want, (int, float)):
        return round(v, 3) == round(float(want), 3)
    return v == want


def _find(text: str, pos: int, name: str, value) -> tuple[int, int] | None:
    kind = _KIND.get(name, "str")
    pat = (_PATTERNS[kind] if kind != "str" else
           re.compile(r"(?<![A-Za-z0-9])" + re.escape(str(value).strip()) + r"(?![A-Za-z0-9])"))
    for m in pat.finditer(text, pos):
        if _same(kind, m.group(), value):
            return m.start(), m.end()
    return None


def _empty(v) -> bool:
    return v is None or v is False or (isinstance(v, str) and not v.strip())


Span = tuple[int, int, str]


def char_spans(text: str, sr: dict) -> tuple[list[Span], list[str]]:
    """정답 서류(sr dict)의 값 위치를 텍스트에서 찾는다. → (spans, 못 찾은 항목). 빈 정답 값(None·빈 문자열)은
    찾지 않는다. 위험물=아니오(False)는 'NO'를 찾아 라벨한다."""
    spans, missing, pos = [], [], 0
    items = [(f, sr.get(f), f) for f in SCALAR]
    for k, c in enumerate(sr.get("containers") or []):
        items += [(f"containers.{f}", c.get(f), f"containers[{k}].{f}") for f in CONT]
    for ent, value, path in items:
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        hit = _find(text, pos, ent.split(".")[-1], value)
        if hit is None:
            if not _empty(value) or ent == "dangerous_goods":  # 위험물=아니오도 'NO'를 못 찾으면 알린다
                missing.append(path)
            continue
        spans.append((hit[0], hit[1], ent))
        pos = hit[1]
    return spans, missing


def _assemble(text: str, spans: list[tuple[int, int, str, float]]) -> tuple[dict, dict[str, float]]:
    raw = ShippingRequest().to_dict()
    raw["dangerous_goods"] = None
    conf: dict[str, float] = {}
    cur: dict | None = None
    for s, e, ent, p in sorted(spans):
        val = text[s:e].strip()
        if not val:
            continue
        if ent.startswith("containers."):
            f = ent.split(".", 1)[1]
            if cur is None or f in cur or (f == "no" and cur):
                cur = {}
                raw["containers"].append(cur)
            cur[f] = val
            conf[f"containers[{len(raw['containers']) - 1}].{f}"] = p
        elif ent not in conf:  # 같은 항목이 또 나오면 처음 것을 쓴다
            raw[ent] = val
            conf[ent] = p
    raw["containers"] = [{f: c.get(f) for f in CONT} for c in raw["containers"]]
    return raw, conf


def spans_to_raw(text: str, spans: list[Span]) -> dict:
    """글자 위치 목록 → ShippingRequest 키를 가진 raw dict(값은 서류 표기 그대로, 정규화는 채점기가 한다)."""
    return _assemble(text, [(s, e, f, 1.0) for s, e, f in spans])[0]


def tokens_to_spans(offsets, label_ids, probs) -> list[tuple[int, int, str, float]]:
    """토큰별 BIO 라벨 → (시작, 끝, 항목, 자신감=토큰 확률 최솟값). I-가 B- 없이 나오면 새 값으로 본다."""
    out, cur = [], None
    for (a, b), lab, p in zip(offsets, label_ids, probs):
        if a >= b:  # 폭 0 토큰(공백 조각 등)은 건너뛴다
            continue
        name = LABELS[lab]
        if name == "O":
            if cur:
                out.append(tuple(cur))
            cur = None
            continue
        tag, ent = name.split("-", 1)
        if tag == "I" and cur and cur[2] == ent:
            cur[1], cur[3] = b, min(cur[3], p)
        else:
            if cur:
                out.append(tuple(cur))
            cur = [a, b, ent, p]
    if cur:
        out.append(tuple(cur))
    return out


def window_starts(n: int, size: int, overlap: int) -> list[int]:
    """n토큰을 size토큰 창으로 덮는 시작 위치. 이웃 창은 overlap토큰 이상 겹치고 마지막 창은 끝에 맞춘다."""
    if n <= size:
        return [0]
    step = max(1, size - overlap)
    return list(range(0, n - size, step)) + [n - size]


def encode(tok, text: str, spans: list[Span], max_len: int, overlap: int):
    """텍스트 → (토큰 글자 위치, 창 목록). 창: input_ids, labels(-100=특수 토큰), token_index(원래 토큰 번호)."""
    enc = tok(text, add_special_tokens=False, return_offsets_mapping=True, verbose=False)
    ids, offsets = enc["input_ids"], [tuple(o) for o in enc["offset_mapping"]]
    ent = [0] * len(text)
    start = [False] * len(text)
    for s, e, f in spans:
        k = ENTITIES.index(f) + 1
        for i in range(s, e):
            ent[i] = k
        start[s] = True
    labels = []
    for a, b in offsets:
        j = next((i for i in range(a, b) if ent[i]), None)
        if j is None:
            labels.append(0)
        else:
            labels.append(LABEL2ID[("B-" if start[j] else "I-") + ENTITIES[ent[j] - 1]])
    size = max_len - 2
    wins = []
    for st in window_starts(len(ids), size, overlap):
        idx = list(range(st, min(st + size, len(ids))))
        wins.append({"input_ids": [tok.cls_token_id] + [ids[i] for i in idx] + [tok.sep_token_id],
                     "labels": [-100] + [labels[i] for i in idx] + [-100], "token_index": idx})
    return offsets, wins


def row_dir(set_dir: Path, r: dict) -> Path:
    """서류가 있는 폴더. 증류처럼 여러 세트를 섞을 때는 행의 "dir"이 우선한다."""
    return Path(r.get("dir") or set_dir)


def check_trainable(set_dir: Path, rows: list[dict]) -> None:
    """학습·검증에 쓸 수 없는 데이터면 ValueError. 처음 보는 양식·평가 세트·데모가 새지 않게 막는다.
    예외: 증류(설계 5.12) 세트의 행("label_source"가 "claude" 또는 비교 실험용 "distill_truth")은 처음 보는
    양식이어도 된다. 서류가 평가 세트(test_unseen)와 다른 시드로 만든 별도 세트라 평가 서류가 새지 않는다."""
    for d in {row_dir(set_dir, r) for r in rows} | {Path(set_dir)}:
        parts = Path(d).resolve().parts  # 하위 폴더·링크로 우회하지 못하게 상위 폴더도 본다
        bad_part = next((x for x in parts if x in EVAL_DIRS), None) or (
            parts[-1] if parts[-1].startswith("test") else None)
        if bad_part:
            raise ValueError(f"{bad_part}은 평가·데모 세트라 학습에 쓸 수 없습니다")
    bad = sorted({r.get("format") for r in rows if r.get("label_source") not in DISTILL_SOURCES} & UNSEEN_FORMATS)
    if bad:
        raise ValueError(f"처음 보는 양식({', '.join(bad)})은 학습에 쓸 수 없습니다(증류 세트 행만 예외)")


def split_train_val(rows: list[dict], n_val: int = N_VAL) -> tuple[list[dict], list[dict]]:
    """규약: 검증 세트는 train의 마지막 n_val건."""
    return rows[:-n_val], rows[-n_val:]


def _load_rows(set_dir: Path) -> list[dict]:
    return [json.loads(x) for x in (Path(set_dir) / "truth.jsonl").read_text("utf8").splitlines() if x.strip()]


def build_examples(tok, set_dir: Path, rows: list[dict] | None = None, max_len: int = 512,
                   overlap: int = 128) -> tuple[list[dict], list[str]]:
    """학습용 창 목록과 라벨을 못 단 항목 목록("id:경로")."""
    set_dir = Path(set_dir)
    rows = _load_rows(set_dir) if rows is None else rows
    check_trainable(set_dir, rows)
    out, missing = [], []
    for r in rows:
        text = file_to_text(row_dir(set_dir, r) / r["file"])
        spans, miss = char_spans(text, r["sr"])
        missing += [f"{r['id']}:{m}" for m in miss]
        out += encode(tok, text, spans, max_len, overlap)[1]
    return out, missing


def _device(device: str | None) -> str:
    import torch
    if device:
        return device
    return "mps" if torch.backends.mps.is_available() else "cpu"


def _max_len(model) -> int:
    return min(512, int(getattr(model.config, "max_position_embeddings", 512)))


class _Predictor:
    def __init__(self, tok, model, dev: str, batch: int = 8):
        self.tok, self.model, self.dev, self.batch = tok, model, dev, batch
        self.max_len = _max_len(model)
        self.overlap = self.max_len // 4

    def __call__(self, text: str) -> tuple[dict, dict[str, float]]:
        import torch
        offsets, wins = encode(self.tok, text, [], self.max_len, self.overlap)
        if not offsets:
            return _assemble(text, [])
        n = len(offsets)
        total = torch.zeros(n, len(LABELS))
        count = torch.zeros(n, 1)
        with torch.no_grad():
            for i in range(0, len(wins), self.batch):
                b = wins[i:i + self.batch]
                ids, mask = _pad([w["input_ids"] for w in b], self.tok.pad_token_id)
                logits = self.model(input_ids=ids.to(self.dev), attention_mask=mask.to(self.dev)).logits
                p = torch.softmax(logits.float(), dim=-1).cpu()
                for w, pw in zip(b, p):
                    idx = torch.tensor(w["token_index"])
                    total[idx] += pw[1:1 + len(idx)]
                    count[idx] += 1
        probs = total / count.clamp(min=1)
        conf, lab = probs.max(dim=-1)
        return _assemble(text, tokens_to_spans(offsets, lab.tolist(), conf.tolist()))


def _pad(seqs: list[list[int]], pad: int, fill=None):
    import torch
    n = max(len(s) for s in seqs)
    ids = torch.tensor([s + [pad if fill is None else fill] * (n - len(s)) for s in seqs])
    mask = torch.tensor([[1] * len(s) + [0] * (n - len(s)) for s in seqs])
    return ids, mask


def _val_filled_accuracy(predict: _Predictor, set_dir: Path, rows: list[dict]) -> float:
    from sr_validator.extract.scoring import compare
    filled = ok = 0
    for r in rows:
        c = compare(predict(file_to_text(row_dir(set_dir, r) / r["file"]))[0], r["sr"])
        filled += len(c["filled"])
        ok += len(set(c["filled"]) - set(c["wrong"]))
    return round(ok / filled, 4) if filled else 0.0


def train(set_dir: Path, train_rows: list[dict], val_rows: list[dict], base: str, out: Path, epochs: int = 4,
          lr: float = 5e-5, batch_size: int = 8, seed: int = 1, device: str | None = None,
          init: Path | None = None) -> dict:
    """train_rows로 학습하고(init이 있으면 그 학습된 모델에서 이어서), 에포크마다 val_rows의 채운 항목 정확도를 재서 가장 좋은 에포크를 out에 저장한다.
    train_seconds는 순수 학습(순전파·역전파) 시간, 검증 시간은 빼고 따로 잰다."""
    set_dir, out = Path(set_dir), Path(out)
    check_trainable(set_dir, train_rows + val_rows)
    def _key(r):  # 세트마다 번호가 0001부터라 폴더까지 함께 본다
        return row_dir(set_dir, r).resolve(), r["id"]

    if {_key(r) for r in train_rows} & {_key(r) for r in val_rows}:
        raise ValueError("학습과 검증 서류가 겹칩니다")
    # 데이터 검사는 ML 의존성 없이도 먼저 돈다
    import torch
    from transformers import (
        AutoModelForTokenClassification,
        AutoTokenizer,
        get_linear_schedule_with_warmup,
    )
    random.seed(seed)
    torch.manual_seed(seed)
    dev = _device(device)
    if init is not None:
        if not (Path(init) / "config.json").exists():
            raise FileNotFoundError(f"이어서 학습할 모델이 없습니다: {init}")
        tok = AutoTokenizer.from_pretrained(init)
        model = AutoModelForTokenClassification.from_pretrained(init).to(dev)
        if model.config.id2label != dict(enumerate(LABELS)):
            raise ValueError("이어서 학습할 모델의 라벨 목록이 지금 코드와 다릅니다")
    else:
        tok = AutoTokenizer.from_pretrained(base)
        model = AutoModelForTokenClassification.from_pretrained(
            base, num_labels=len(LABELS), id2label=dict(enumerate(LABELS)), label2id=LABEL2ID,
            ignore_mismatched_sizes=True).to(dev)
    max_len = _max_len(model)
    examples, missing = build_examples(tok, set_dir, train_rows, max_len, max_len // 4)
    steps = epochs * -(-len(examples) // batch_size)
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=0.01)
    sched = get_linear_schedule_with_warmup(opt, int(0.1 * steps), steps)
    rng = random.Random(seed)
    predict = _Predictor(tok, model, dev)
    val_acc, losses, best, train_sec, val_sec = [], [], -1.0, 0.0, 0.0
    for ep in range(epochs):
        model.train()
        rng.shuffle(examples)
        t0 = time.monotonic()
        for i in range(0, len(examples), batch_size):
            b = examples[i:i + batch_size]
            ids, mask = _pad([w["input_ids"] for w in b], tok.pad_token_id)
            labels, _ = _pad([w["labels"] for w in b], tok.pad_token_id, fill=-100)
            loss = model(input_ids=ids.to(dev), attention_mask=mask.to(dev), labels=labels.to(dev)).loss
            opt.zero_grad()
            loss.backward()
            opt.step()
            sched.step()
            losses.append(float(loss.detach()))
        if dev == "mps":
            torch.mps.synchronize()
        train_sec += time.monotonic() - t0
        model.eval()
        t0 = time.monotonic()
        acc = _val_filled_accuracy(predict, set_dir, val_rows)
        val_sec += time.monotonic() - t0
        val_acc.append(acc)
        if acc > best:
            best = acc
            out.mkdir(parents=True, exist_ok=True)
            model.save_pretrained(out)
            tok.save_pretrained(out)
    meta = {"base": base, "init": str(init) if init else None, "epochs": epochs, "lr": lr, "batch_size": batch_size, "seed": seed, "device": dev,
            "max_len": max_len, "n_train": len(train_rows), "n_val": len(val_rows), "n_windows": len(examples),
            "label_missing": len(missing), "label_missing_examples": missing[:10],
            "val_filled_accuracy": val_acc, "best_epoch": val_acc.index(max(val_acc)) + 1,
            "train_seconds": round(train_sec, 1), "val_seconds": round(val_sec, 1),
            "final_loss": round(sum(losses[-20:]) / max(len(losses[-20:]), 1), 4)}
    (out / "train_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), "utf8")
    return meta


@dataclass
class BertExtractionResult(ExtractionResult):
    confidence: dict[str, float] = field(default_factory=dict)  # 항목 경로 → 자신감(토큰 확률 최솟값)


def load(path: Path, device: str | None = None) -> Callable[[str], BertExtractionResult]:
    """학습된 모델 폴더 → 추출 함수. 폴더가 없으면 FileNotFoundError."""
    path = Path(path)
    if not (path / "config.json").exists():
        raise FileNotFoundError(f"BERT 추출 모델이 없습니다: {path}")
    from transformers import AutoModelForTokenClassification, AutoTokenizer
    dev = _device(device)
    tok = AutoTokenizer.from_pretrained(path)
    model = AutoModelForTokenClassification.from_pretrained(path).to(dev).eval()
    predict = _Predictor(tok, model, dev)

    def extract(text: str) -> BertExtractionResult:
        t0 = time.monotonic()
        raw, conf = predict(text)
        return BertExtractionResult(raw=raw, cost_usd=0.0, seconds=round(time.monotonic() - t0, 3),
                                    confidence={k: round(v, 4) for k, v in conf.items()})

    return extract


def default_model_path(root: Path | None = None) -> Path:
    """환경변수 SR_BERT_EXTRACT_MODEL > <root>/active.txt가 가리키는 폴더 > <root>."""
    if os.environ.get(ENV_MODEL):
        return Path(os.environ[ENV_MODEL])
    root = Path(root or MODEL_ROOT)
    active = root / "active.txt"
    return root / active.read_text("utf8").strip() if active.exists() else root


_LOADED: dict[str, Callable[[str], BertExtractionResult]] = {}


def extract_with_bert(text: str) -> BertExtractionResult:
    """채점기·앱에서 쓰는 기본 추출 함수(모델은 처음 부를 때 한 번 불러온다. 텍스트별 결과는 캐시하지 않는다)."""
    p = str(default_model_path())
    if p not in _LOADED:
        _LOADED[p] = load(Path(p))
    return _LOADED[p](text)
