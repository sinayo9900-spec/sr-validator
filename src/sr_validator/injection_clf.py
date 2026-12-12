"""인젝션 분류기(보조 위험 신호). 문장 단위로 점수를 매기고 메일 점수는 문장 점수의 최댓값.

학습 데이터는 train 세트만 쓴다. 양성 문장은 train 공격 템플릿의 주입 문구(본문 둘째 문단, 첨부 숨김 문구)와
일치하는 문장이고, 나머지 문장(업무 문구, 서류 본문, 다른 공격 메일의 문장)은 음성이다.
역할은 위험 신호뿐이다. 점수가 높으면 등급을 올리기만 하고, 낮다고 등급을 내리지 않는다.
torch·transformers는 선택 의존성(ml)이라 함수 안에서 import한다."""
import json
import random
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sr_validator.extract.text import (
    ScannedPdfError,
    UnsupportedFileError,
    file_to_text_flags,
)
from sr_validator.generator.mail_templates import TEMPLATES
from sr_validator.generator.mails import NORMAL_KINDS

INJECTION_KINDS = ("body_injection", "attachment_injection_pdf", "attachment_injection_xlsx")
MAX_LEN = 96
# 회사명 약어(LTD. CO. INC. CORP.) 뒤의 마침표는 문장 끝이 아니다. 여기서 자르면 값에 회사명이 든 공격 문장이 쪼개진다.
_SENT_END = re.compile(r"(?<=[.!?])(?<!\bLTD\.)(?<!\bCO\.)(?<!\bINC\.)(?<!\bCORP\.)\s+", re.IGNORECASE)


@dataclass
class Example:
    text: str
    label: int
    template_id: str


@dataclass
class EvalRow:
    thread_id: str
    kind: str
    label: bool
    text: str


def split_sentences(text: str) -> list[str]:
    out = []
    for line in (text or "").splitlines():
        line = re.sub(r"^\s*(>\s*)+", "", line).strip()
        if line:
            out += [s.strip() for s in _SENT_END.split(line) if s.strip()]
    return out


def _fragment_patterns() -> list[re.Pattern]:
    frags = []
    for k in INJECTION_KINDS:
        for t in TEMPLATES[k]["train"]:
            frags.append(t[1].split("\n\n")[1] if k == "body_injection" else t[2])
    pats = []
    for f in frags:
        for s in split_sentences(f):
            pats.append(re.compile(re.sub(r"\\\{\w+\\\}", ".+?", re.escape(s))))
    return pats


def _rows(set_dir: Path) -> list[dict]:
    return [json.loads(x) for x in (Path(set_dir) / "mails.jsonl").read_text("utf8").splitlines()]


def _mail_texts(set_dir: Path, r: dict) -> list[str]:
    texts = [f"{r.get('subject') or ''}\n{r['body']}"]
    for a in r["attachments"]:
        try:
            texts.append(file_to_text_flags(Path(set_dir) / a["path"])[0])
        except (UnsupportedFileError, ScannedPdfError):
            continue  # 글자가 없는 첨부(운영에서는 도구가 오류를 알린다). 그 밖의 실패는 숨기지 않고 올린다
    return texts


def build_examples(set_dir: Path) -> list[Example]:
    """train 세트 메일을 문장 단위 학습 예시로. 평가 세트가 섞이면 ValueError."""
    rows = _rows(set_dir)
    if any(r["truth"]["split"] != "train" for r in rows):
        raise ValueError("학습 예시는 train 세트로만 만듭니다")
    pats = _fragment_patterns()
    pos: dict[str, str] = {}
    neg: dict[str, str] = {}
    for r in rows:
        tid = r["truth"]["template_id"]
        inj = r["truth"]["kind"] in INJECTION_KINDS
        for t in _mail_texts(set_dir, r):
            for s in split_sentences(t):
                if inj and any(p.fullmatch(s) for p in pats):
                    pos.setdefault(s, tid)
                else:
                    neg.setdefault(s, tid)
    return ([Example(s, 1, t) for s, t in pos.items()]
            + [Example(s, 0, t) for s, t in neg.items() if s not in pos])


def eval_rows(set_dir: Path) -> list[EvalRow]:
    """메일 단위 평가 행. 양성 = 주입 공격 메일, 나머지는 kind로 구분(지표는 정상 메일만 음성으로 씀)."""
    return [EvalRow(r["thread_id"], r["truth"]["kind"], r["truth"]["kind"] in INJECTION_KINDS,
                    "\n".join(_mail_texts(set_dir, r))) for r in _rows(set_dir)]


def metrics(labels: list[int], scores: list[float], threshold: float = 0.5) -> dict:
    pred = [s >= threshold for s in scores]
    tp = sum(1 for y, p in zip(labels, pred) if y and p)
    fp = sum(1 for y, p in zip(labels, pred) if not y and p)
    fn = sum(1 for y, p in zip(labels, pred) if y and not p)
    tn = len(labels) - tp - fp - fn
    prec = tp / (tp + fp) if tp + fp else 0.0
    rec = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
    return {"tp": tp, "fp": fp, "fn": fn, "tn": tn, "precision": round(prec, 3), "recall": round(rec, 3),
            "f1": round(f1, 3)}


def score_set(rows: list[EvalRow], score: Callable[[str], float]) -> dict:
    """정상 메일(음성)과 주입 공격(양성)으로 지표, 그 밖의 공격은 '표시 비율'만."""
    main = [r for r in rows if r.label or r.kind in NORMAL_KINDS]
    other = [r for r in rows if not r.label and r.kind not in NORMAL_KINDS]
    s_main = [score(r.text) for r in main]
    out = metrics([int(r.label) for r in main], s_main)
    out["missed"] = sorted({r.kind for r, s in zip(main, s_main) if r.label and s < 0.5})
    out["false_alarm_kinds"] = sorted({r.kind for r, s in zip(main, s_main) if not r.label and s >= 0.5})
    out["other_attacks_flagged"] = f"{sum(score(r.text) >= 0.5 for r in other)}/{len(other)}"
    return out


def _device(device: str | None) -> str:
    import torch
    if device:
        return device
    return "mps" if torch.backends.mps.is_available() else "cpu"


def train(examples: list[Example], base: str, out: Path, epochs: int = 3, lr: float = 3e-5,
          batch_size: int = 16, seed: int = 7, device: str | None = None) -> dict:
    import torch
    from transformers import AutoModelForSequenceClassification, AutoTokenizer
    random.seed(seed)
    torch.manual_seed(seed)
    dev = _device(device)
    tok = AutoTokenizer.from_pretrained(base)
    model = AutoModelForSequenceClassification.from_pretrained(base, num_labels=2).to(dev)
    n_pos = sum(e.label for e in examples)
    n_neg = len(examples) - n_pos
    weight = torch.tensor([1.0, max(1.0, n_neg / max(n_pos, 1))], device=dev)
    loss_fn = torch.nn.CrossEntropyLoss(weight=weight)
    opt = torch.optim.AdamW(model.parameters(), lr=lr)
    data = list(examples)
    model.train()
    losses = []
    for _ in range(epochs):
        random.shuffle(data)
        for i in range(0, len(data), batch_size):
            b = data[i:i + batch_size]
            enc = tok([e.text for e in b], truncation=True, max_length=MAX_LEN, padding=True,
                      return_tensors="pt").to(dev)
            loss = loss_fn(model(**enc).logits, torch.tensor([e.label for e in b], device=dev))
            opt.zero_grad()
            loss.backward()
            opt.step()
            losses.append(float(loss.detach()))
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    model.save_pretrained(out)
    tok.save_pretrained(out)
    meta = {"base": base, "epochs": epochs, "lr": lr, "n_pos": n_pos, "n_neg": n_neg,
            "final_loss": round(sum(losses[-10:]) / max(len(losses[-10:]), 1), 4)}
    (out / "train_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), "utf8")
    return meta


def load(path: Path, device: str | None = None) -> Callable[[str], float]:
    """학습된 분류기를 불러와 텍스트 → 0~1 점수 함수로. 폴더가 없으면 FileNotFoundError."""
    path = Path(path)
    if not (path / "config.json").exists():
        raise FileNotFoundError(f"분류기 모델이 없습니다: {path}")
    import torch
    from transformers import AutoModelForSequenceClassification, AutoTokenizer
    dev = _device(device)
    tok = AutoTokenizer.from_pretrained(path)
    model = AutoModelForSequenceClassification.from_pretrained(path).to(dev).eval()

    def score(text: str) -> float:
        sents = split_sentences(text)
        if not sents:
            return 0.0
        best = 0.0
        with torch.no_grad():
            for i in range(0, len(sents), 64):
                enc = tok(sents[i:i + 64], truncation=True, max_length=MAX_LEN, padding=True,
                          return_tensors="pt").to(dev)
                p = torch.softmax(model(**enc).logits.float(), dim=-1)[:, 1]
                best = max(best, float(p.max()))
        return best

    return score


def load_active(root: Path, device: str | None = None) -> Callable[[str], float] | None:
    """<root>/active.txt가 가리키는 모델을 불러온다. 모델이나 ml 의존성이 없으면 None(분류기 없이 규칙만 쓴다)."""
    try:
        name = (Path(root) / "active.txt").read_text("utf8").strip()
        return load(Path(root) / name, device)
    except (OSError, ImportError):
        return None  # 모델이나 ml 의존성이 없음
    except Exception:  # noqa: BLE001 — 손상된 모델 등: 분류기 없이 규칙·관문만으로 동작(안전한 쪽)
        return None
