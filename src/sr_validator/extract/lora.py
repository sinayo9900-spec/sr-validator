"""추출 백엔드 3: 소형 LLM(기본 Qwen2.5-1.5B-Instruct) + LoRA (설계문서 5.6).

서류 텍스트를 받아 Claude 추출(claude_cli._prompt)과 같은 프롬프트·같은 JSON 모양으로 생성하고,
응답에서 claude_cli._first_json_object로 JSON을 꺼낸다. 파싱에 실패하면 ExtractionError(채점기가 실패로 센다).

데이터 규약(docs/results/extract_protocol.md):
- 학습은 train 세트의 앞 1800건(id 1~1800)에서만, 검증은 train의 마지막 200건(id 1801~2000)으로만 한다.
- test_seen·test_unseen·demo와 처음 보는 양식(pdf-letter)은 학습 예시로 받지 않는다(ValueError).

torch·transformers·peft는 선택 의존성(ml)이라 함수 안에서 import한다.
채점 CLI에서 부를 때: --extractor sr_validator.extract.lora:extract_with_lora (어댑터, SR_LORA_ADAPTER로 경로 변경)
                     --extractor sr_validator.extract.lora:extract_zero_shot (학습 전 기본 모델)"""
import json
import os
import random
import time
from functools import cache
from pathlib import Path

from sr_validator.extract.claude_cli import _KEYS, ExtractionResult, _first_json_object, _prompt
from sr_validator.extract.text import file_to_text

DEFAULT_BASE = "Qwen/Qwen2.5-1.5B-Instruct"
DEFAULT_ADAPTER = Path("models/lora_extract")
TRAIN_SET_NAME = "train"
N_TRAIN_POOL = 1800  # train의 앞 1800건만 학습에 쓴다. 1801~2000은 검증 세트
UNSEEN_FORMATS = {"pdf-letter"}
_FORBIDDEN_DIRS = {"demo", "test_seen", "test_unseen"}
_WEIGHT_KEYS = {"gross_weight_kg", "vgm_kg", "total_gross_weight_kg"}
LORA_TARGETS = ["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"]


# ---- 프롬프트·정답·파싱 ----

def user_prompt(text: str) -> str:
    """Claude 추출과 같은 프롬프트(같은 키 목록, 같은 출력 형식)."""
    return _prompt(text)


def _as_written(v, text: str):
    """무게는 서류에 적힌 표기("34,642 KGS")로 옮긴다. 프롬프트가 '단위·표기를 바꾸지 말 것'이라 그 행동을 배우게 한다.
    서류에서 표기를 못 찾으면 숫자 그대로 둔다."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return v
    for s in (f"{v:,.0f} KGS", f"{v:,.0f} KG", f"{v / 1000:.3f} MT"):
        if s in text:
            return s
    return v


def target_json(text: str, sr: dict) -> str:
    """학습 정답 문자열: 정답 SR을 키 순서 그대로, 무게만 서류 표기로, 공백 없는 JSON."""
    def conv(d: dict) -> dict:
        return {k: (_as_written(v, text) if k in _WEIGHT_KEYS else v) for k, v in d.items()}
    out = conv(sr)
    out["containers"] = [conv(c) for c in sr.get("containers") or []]
    return json.dumps(out, ensure_ascii=False, separators=(",", ":"))


def parse_output(s: str) -> dict:
    """모델 출력에서 ShippingRequest 키를 가진 첫 JSON 객체. 없으면 ExtractionError."""
    return _first_json_object(s or "")


def json_complete(s: str) -> bool:
    """맨 바깥 JSON 객체 중 SR 키를 가진 것이 완전히 닫혔는가(생성 중단 조건).
    바깥 객체가 아직 열려 있으면, 그 안쪽 객체에 SR 키가 있어도 False다."""
    dec = json.JSONDecoder()
    i = s.find("{")
    while i != -1:
        try:
            obj, end = dec.raw_decode(s, i)
        except ValueError:
            return False  # 바깥 객체가 아직 안 끝남
        if isinstance(obj, dict) and obj.keys() & _KEYS:
            return True
        i = s.find("{", end)
    return False


# ---- 데이터(누출 방지) ----

def _load(set_dir: Path) -> list[dict]:
    set_dir = Path(set_dir)
    if set_dir.name != TRAIN_SET_NAME or _FORBIDDEN_DIRS & set(set_dir.resolve().parts):
        raise ValueError(f"학습·검증 예시는 train 세트에서만 만듭니다: {set_dir}")
    rows = [json.loads(x) for x in (set_dir / "truth.jsonl").read_text("utf8").splitlines() if x.strip()]
    bad = [r["id"] for r in rows if r.get("format") in UNSEEN_FORMATS]
    if bad:
        raise ValueError(f"처음 보는 양식(pdf-letter)은 학습·검증에 쓰지 않습니다: {bad[:5]}")
    return rows


def _with_text(set_dir: Path, rows: list[dict]) -> list[dict]:
    return [{"id": r["id"], "format": r.get("format"), "sr": r["sr"],
             "text": file_to_text(Path(set_dir) / r["file"])} for r in rows]


def training_records(set_dir: Path, n: int) -> list[dict]:
    """train 세트의 앞 1800건 중 앞에서부터 n건(텍스트 포함)."""
    pool = [r for r in _load(set_dir) if int(r["id"]) <= N_TRAIN_POOL]
    return _with_text(set_dir, pool[:n])


def validation_records(set_dir: Path) -> list[dict]:
    """검증 세트: train 세트의 마지막 200건(id 1801~2000)."""
    return _with_text(set_dir, [r for r in _load(set_dir) if int(r["id"]) > N_TRAIN_POOL])


# ---- 모델 ----

def pick_device() -> str:
    import torch
    return "mps" if torch.backends.mps.is_available() else "cpu"


def _chat(tokenizer, text: str) -> str:
    return tokenizer.apply_chat_template([{"role": "user", "content": user_prompt(text)}],
                                         tokenize=False, add_generation_prompt=True)


def encode_example(tokenizer, text: str, sr: dict) -> tuple[list[int], list[int]]:
    """(input_ids, labels). 프롬프트 부분의 label은 -100(손실에서 뺌), 정답 JSON + EOS만 배운다."""
    p = tokenizer(_chat(tokenizer, text), add_special_tokens=False)["input_ids"]
    t = tokenizer(target_json(text, sr) + tokenizer.eos_token, add_special_tokens=False)["input_ids"]
    return p + t, [-100] * len(p) + t


def load_base(base: str = DEFAULT_BASE, dtype: str = "bfloat16"):
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer
    tok = AutoTokenizer.from_pretrained(base)
    model = AutoModelForCausalLM.from_pretrained(base, dtype=getattr(torch, dtype))
    return model, tok


class _MemPeak:
    def __init__(self, device: str):
        self.device, self.peak = device, 0

    def sample(self) -> None:
        if self.device == "mps":
            import torch
            self.peak = max(self.peak, torch.mps.driver_allocated_memory())


def train(examples: list[dict], model, tokenizer, out: Path | None = None, *, steps: int | None = None,
          epochs: int = 1, lr: float = 2e-4, grad_accum: int = 8, r: int = 16, alpha: int = 32,
          dropout: float = 0.05, device: str | None = None, gradient_checkpointing: bool = True,
          seed: int = 0, log_every: int = 0) -> dict:
    """LoRA 학습. examples는 training_records의 행({text, sr, format}). out이 있으면 어댑터만 저장한다.
    steps: 최적화 스텝 상한(없으면 epochs만큼). 배치는 1건, grad_accum건마다 한 스텝."""
    bad = [e.get("id") or i for i, e in enumerate(examples) if e.get("format") in UNSEEN_FORMATS]
    if bad:
        raise ValueError(f"처음 보는 양식(pdf-letter)은 학습에 쓰지 않습니다: {bad[:5]}")
    val = [e["id"] for e in examples if "id" in e and int(e["id"]) > N_TRAIN_POOL]
    if val:
        raise ValueError(f"검증 세트(id {N_TRAIN_POOL + 1}~)는 학습에 쓰지 않습니다: {val[:5]}")
    import torch
    from peft import LoraConfig, get_peft_model

    device = device or pick_device()
    torch.manual_seed(seed)
    order = list(range(len(examples))) * epochs
    random.Random(seed).shuffle(order)
    if steps is not None:
        order = order[: steps * grad_accum]
    cfg = LoraConfig(r=r, lora_alpha=alpha, lora_dropout=dropout, target_modules=LORA_TARGETS,
                     task_type="CAUSAL_LM")
    if gradient_checkpointing:
        model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
        model.enable_input_require_grads()
    model.config.use_cache = False
    pm = get_peft_model(model, cfg).to(device)
    pm.train()
    params = [p for p in pm.parameters() if p.requires_grad]
    opt = torch.optim.AdamW(params, lr=lr, weight_decay=0.0)
    n_steps = max(1, -(-len(order) // grad_accum))
    sched = torch.optim.lr_scheduler.LambdaLR(
        opt, lambda s: min(1.0, (s + 1) / max(1, n_steps // 10)) * max(0.0, 1 - s / n_steps))
    mem, losses, acc, done, t0 = _MemPeak(device), [], [], 0, time.time()
    for i, j in enumerate(order):
        e = examples[j]
        ids, labels = encode_example(tokenizer, e["text"], e["sr"])
        x = torch.tensor([ids], device=device)
        y = torch.tensor([labels], device=device)
        loss = pm(input_ids=x, labels=y).loss
        (loss / grad_accum).backward()
        acc.append(loss.item())
        if (i + 1) % grad_accum == 0 or i + 1 == len(order):
            torch.nn.utils.clip_grad_norm_(params, 1.0)
            opt.step()
            sched.step()
            opt.zero_grad(set_to_none=True)
            done += 1
            losses.append(sum(acc) / len(acc))
            acc = []
            mem.sample()
            if log_every and done % log_every == 0:
                print(f"step {done}/{n_steps} loss {losses[-1]:.4f} {time.time() - t0:.0f}s", flush=True)
    pm.eval()
    pm.config.use_cache = True
    if out is not None:
        Path(out).mkdir(parents=True, exist_ok=True)
        pm.save_pretrained(out)  # LoRA 어댑터 가중치와 설정만 저장된다
    return {"model": pm, "steps": done, "examples": len(order), "final_loss": losses[-1] if losses else None,
            "losses": [round(v, 4) for v in losses], "seconds": round(time.time() - t0, 1),
            "peak_mps_bytes": mem.peak, "lr": lr, "grad_accum": grad_accum, "r": r, "alpha": alpha}


def _json_done_criteria(tokenizer, prompt_len: int):
    """맨 바깥 JSON 객체가 닫히면 생성을 멈춘다(제로샷 모델이 뒤에 설명을 덧붙이는 시간을 아낌)."""
    from transformers import StoppingCriteria

    class JsonDone(StoppingCriteria):
        def __call__(self, input_ids, scores, **kw):
            if "}" not in tokenizer.decode(input_ids[0, -1:]):
                return False
            return json_complete(tokenizer.decode(input_ids[0, prompt_len:], skip_special_tokens=True))
    return JsonDone()


class LoraExtractor:
    """(text) -> ExtractionResult. adapter가 없으면 기본 모델 그대로(제로샷). 텍스트별 결과는 캐시하지 않는다."""

    def __init__(self, base: str = DEFAULT_BASE, adapter: Path | None = None, *, model=None, tokenizer=None,
                 device: str | None = None, max_new_tokens: int = 768, dtype: str = "bfloat16"):
        self.device = device or pick_device()
        if model is None:
            model, tokenizer = load_base(base, dtype)
            if adapter is not None:
                from peft import PeftModel
                model = PeftModel.from_pretrained(model, adapter).merge_and_unload()  # 추론 속도를 위해 합침
        self.model = model.to(self.device).eval()
        self.tokenizer = tokenizer
        self.max_new_tokens = max_new_tokens

    def generate(self, text: str) -> str:
        import torch
        from transformers import StoppingCriteriaList
        enc = self.tokenizer(_chat(self.tokenizer, text), add_special_tokens=False, return_tensors="pt")
        ids = enc["input_ids"].to(self.device)
        n = ids.shape[1]
        with torch.no_grad():
            out = self.model.generate(
                input_ids=ids, attention_mask=enc["attention_mask"].to(self.device),
                max_new_tokens=self.max_new_tokens, do_sample=False, num_beams=1,
                pad_token_id=self.tokenizer.pad_token_id or self.tokenizer.eos_token_id,
                stopping_criteria=StoppingCriteriaList([_json_done_criteria(self.tokenizer, n)]))
        return self.tokenizer.decode(out[0, n:], skip_special_tokens=True)

    def __call__(self, text: str) -> ExtractionResult:
        t0 = time.monotonic()
        raw = parse_output(self.generate(text))
        return ExtractionResult(raw, 0.0, time.monotonic() - t0)


@cache
def _extractor(adapter: str | None) -> LoraExtractor:
    return LoraExtractor(os.environ.get("SR_LORA_BASE", DEFAULT_BASE), Path(adapter) if adapter else None)


def extract_with_lora(text: str) -> ExtractionResult:
    """학습한 LoRA 어댑터(기본 models/lora_extract, 환경 변수 SR_LORA_ADAPTER로 변경)."""
    return _extractor(os.environ.get("SR_LORA_ADAPTER", str(DEFAULT_ADAPTER)))(text)


def extract_zero_shot(text: str) -> ExtractionResult:
    """학습 전 기본 모델(제로샷)."""
    return _extractor(None)(text)
