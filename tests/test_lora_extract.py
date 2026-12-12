"""추출 백엔드 3(소형 LLM + LoRA). 다운로드 없이 아주 작은 임시 모델로 학습 1스텝·생성·파싱을 돌려 본다."""
import json
from pathlib import Path

import pytest

from sr_validator.extract import lora
from sr_validator.extract.claude_cli import ExtractionError, _prompt

SR = {"booking_no": "KB7469413", "vessel_voyage": "TEST PIONEER 012E", "shipper": "HANBIT TRADING CO., LTD.",
      "consignee": "PACIFIC LINK TRADING", "notify": "GOLDEN HARBOR CO., LTD.", "pol": "KRINC", "pod": "CNNGB",
      "place_of_delivery": "CNNGB",
      "containers": [{"no": "JMQU5279790", "type": "40HC", "seal_no": "SL3599098", "packages": 318,
                      "gross_weight_kg": 6589.0, "vgm_kg": 10452.0}],
      "package_unit": "CARTONS", "total_packages": 318, "description": "COSMETICS", "hs_code": "330499",
      "total_gross_weight_kg": 6589.0, "measurement_cbm": 43.0, "dangerous_goods": False, "un_number": None,
      "freight_term": "COLLECT"}
TEXT = ("SHIPPING REQUEST\nBooking No. KB7469413\nTotal Gross Weight 6,589 KGS\n"
        "JMQU5279790 40HC SL3599098 318 6,589 KGS 10,452 KGS")


def _write_set(d: Path, rows: list[dict]) -> Path:
    d.mkdir(parents=True)
    (d / "truth.jsonl").write_text("\n".join(json.dumps(r) for r in rows), "utf8")
    for r in rows:
        (d / r["file"]).write_text(TEXT, "utf8")
    return d


def _rows(n: int, fmt: str = "email") -> list[dict]:
    return [{"id": f"{i:04d}", "file": f"{i:04d}.txt", "format": fmt, "sr": SR} for i in range(1, n + 1)]


# ---- 프롬프트·정답 문자열·파싱 (모델 불필요) ----

def test_prompt_is_same_as_claude_extraction_prompt():
    assert lora.user_prompt(TEXT) == _prompt(TEXT)


def test_target_copies_weights_as_written_in_the_document():
    t = json.loads(lora.target_json(TEXT, SR))
    assert t["total_gross_weight_kg"] == "6,589 KGS"
    assert t["containers"][0]["vgm_kg"] == "10,452 KGS"
    assert t["booking_no"] == "KB7469413" and t["un_number"] is None
    assert list(t) == list(SR)


def test_target_scores_perfectly_against_truth():
    from sr_validator.extract.scoring import compare
    c = compare(json.loads(lora.target_json(TEXT, SR)), SR)
    assert c["wrong"] == [] and c["extra"] == []


def test_target_keeps_number_when_document_shows_other_format():
    t = json.loads(lora.target_json("no weights here", SR))
    assert t["total_gross_weight_kg"] == 6589.0


def test_target_copies_metric_ton_weights_as_written():
    sr = {**SR, "total_gross_weight_kg": 11386.0, "containers": [{**SR["containers"][0], "gross_weight_kg": 11386.0,
                                                                   "vgm_kg": 13700.0}]}
    text = "Gross Weight: 11.386 MT\nCargo Weight 11.386 MT; Verified Gross Mass 13.700 MT"
    t = json.loads(lora.target_json(text, sr))
    assert t["total_gross_weight_kg"] == "11.386 MT" and t["containers"][0]["vgm_kg"] == "13.700 MT"


@pytest.mark.parametrize("s, done", [
    ('{"booking_no":"KB1","containers":[{"no":"X"}]}', True),
    ('```json\n{"booking_no":"KB1"}\n```', True),
    ('{"booking_no":"KB1","containers":[{"no":"X"}', False),
    # 바깥 객체가 안 끝났는데 안쪽 객체에 SR 키가 있어도 멈추지 않는다
    ('{"booking_no":"KB1","containers":[{"no":"X","description":"PAINT"}', False),
    ('{"note":1} and then', False),
    ('{"note":1} {"booking_no":"KB1"}', True),
])
def test_json_complete_waits_for_outermost_object(s, done):
    assert lora.json_complete(s) is done


def test_parse_output_reads_first_json_object_with_shipping_keys():
    s = 'Sure! here: {"note": 1} then {"booking_no": "KB1", "containers": []} trailing'
    assert lora.parse_output(s) == {"booking_no": "KB1", "containers": []}


@pytest.mark.parametrize("s", ["", "no json at all", '{"booking_no": "KB1", ', '{"foo": 1}'])
def test_parse_output_failure_raises_extraction_error(s):
    with pytest.raises(ExtractionError):
        lora.parse_output(s)


# ---- 누출 방지 ----

def test_training_records_take_only_first_1800_of_train(tmp_path):
    d = _write_set(tmp_path / "train", _rows(2000))
    recs = lora.training_records(d, 5000)
    assert len(recs) == 1800 and max(int(r["id"]) for r in recs) == 1800
    assert [r["id"] for r in lora.training_records(d, 3)] == ["0001", "0002", "0003"]
    assert recs[0]["text"] == TEXT and recs[0]["sr"] == SR


def test_validation_records_are_last_200_of_train(tmp_path):
    d = _write_set(tmp_path / "train", _rows(2000))
    ids = [int(r["id"]) for r in lora.validation_records(d)]
    assert ids == list(range(1801, 2001))


@pytest.mark.parametrize("name", ["test_unseen", "test_seen", "demo"])
def test_training_refuses_sets_other_than_train(tmp_path, name):
    d = _write_set(tmp_path / name, _rows(3))
    with pytest.raises(ValueError):
        lora.training_records(d, 3)
    with pytest.raises(ValueError):
        lora.validation_records(d)


def test_training_refuses_unseen_letter_format_even_in_train_dir(tmp_path):
    d = _write_set(tmp_path / "train", _rows(3, fmt="pdf-letter"))
    with pytest.raises(ValueError):
        lora.training_records(d, 3)


def test_train_refuses_unseen_letter_examples():
    with pytest.raises(ValueError):
        lora.train([{"text": TEXT, "sr": SR, "format": "pdf-letter"}], model=None, tokenizer=None)


def test_train_refuses_validation_ids():
    with pytest.raises(ValueError):
        lora.train([{"id": "1801", "text": TEXT, "sr": SR, "format": "email"}], model=None, tokenizer=None)


def test_training_refuses_train_dir_under_demo_or_test(tmp_path):
    d = _write_set(tmp_path / "demo" / "train", _rows(3))
    with pytest.raises(ValueError):
        lora.training_records(d, 3)


def test_extractor_returns_zero_cost_and_raw_dict():
    class Fake(lora.LoraExtractor):
        def __init__(self):
            pass

        def generate(self, text):
            return json.dumps({"booking_no": "KB1"})
    r = Fake()(TEXT)
    assert r.raw == {"booking_no": "KB1"} and r.cost_usd == 0.0 and r.seconds >= 0


# ---- 아주 작은 임시 모델로 학습 1스텝·생성·파싱 ----

@pytest.fixture(scope="module")
def tiny():
    pytest.importorskip("torch")
    pytest.importorskip("transformers")
    pytest.importorskip("peft")
    import torch
    from tokenizers import Tokenizer, models, pre_tokenizers
    from transformers import PreTrainedTokenizerFast, Qwen2Config, Qwen2ForCausalLM

    chars = sorted(set(_prompt(TEXT) + lora.target_json(TEXT, SR) + "<|>_ \n"))
    vocab = {"<pad>": 0, "<eos>": 1, **{c: i + 2 for i, c in enumerate(chars)}}
    tok = Tokenizer(models.WordLevel(vocab, unk_token="<pad>"))
    tok.pre_tokenizer = pre_tokenizers.Split("", "isolated")
    t = PreTrainedTokenizerFast(tokenizer_object=tok, pad_token="<pad>", eos_token="<eos>")
    t.chat_template = ("{% for m in messages %}<|{{ m.role }}|>{{ m.content }}<eos>{% endfor %}"
                       "{% if add_generation_prompt %}<|assistant|>{% endif %}")
    torch.manual_seed(0)
    cfg = Qwen2Config(vocab_size=len(vocab), hidden_size=32, intermediate_size=64, num_hidden_layers=2,
                      num_attention_heads=4, num_key_value_heads=2, max_position_embeddings=4096,
                      pad_token_id=0, eos_token_id=1, bos_token_id=1, tie_word_embeddings=True)
    return Qwen2ForCausalLM(cfg), t


def test_tiny_model_trains_one_step_and_generates(tiny, tmp_path):
    model, tok = tiny
    out = tmp_path / "adapter"
    meta = lora.train([{"text": TEXT, "sr": SR, "format": "email"}], model=model, tokenizer=tok, out=out,
                      steps=1, device="cpu", grad_accum=1, gradient_checkpointing=False)
    assert meta["steps"] == 1 and meta["examples"] == 1 and meta["final_loss"] > 0
    assert (out / "adapter_config.json").exists()
    assert not any(p.name.startswith("model") for p in out.iterdir())  # 어댑터만 저장

    ex = lora.LoraExtractor(model=meta["model"], tokenizer=tok, device="cpu", max_new_tokens=8)
    s = ex.generate(TEXT)
    assert isinstance(s, str)
    # 무작위 모델의 출력은 JSON이 아니다: 파싱 실패는 ExtractionError로 올라와 채점기가 실패로 센다
    with pytest.raises(ExtractionError):
        ex(TEXT)


def test_encode_example_masks_prompt_and_learns_target_plus_eos(tiny):
    _, tok = tiny
    ids, labels = lora.encode_example(tok, TEXT, SR)
    n_prompt = len(tok(lora._chat(tok, TEXT), add_special_tokens=False)["input_ids"])
    assert len(ids) == len(labels)
    assert labels[:n_prompt] == [-100] * n_prompt
    assert labels[n_prompt:] == ids[n_prompt:]
    want = tok(lora.target_json(TEXT, SR) + tok.eos_token, add_special_tokens=False)["input_ids"]
    assert labels[n_prompt:] == want and want[-1] == tok.eos_token_id


def test_saved_adapter_loads_back_onto_base(tiny, tmp_path):
    from peft import PeftModel
    from transformers import Qwen2ForCausalLM
    model, tok = tiny
    out = tmp_path / "adapter"
    lora.train([{"text": TEXT, "sr": SR, "format": "xlsx"}], model=Qwen2ForCausalLM(model.config), tokenizer=tok,
               out=out, steps=1, device="cpu", grad_accum=1, gradient_checkpointing=False)
    assert isinstance(PeftModel.from_pretrained(Qwen2ForCausalLM(model.config), out), PeftModel)
