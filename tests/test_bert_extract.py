"""BERT 토큰 분류 추출기(설계 5.6-2). 다운로드 없이 작은 임시 모델로 학습→추출까지 확인한다."""
import json
from pathlib import Path

import pytest

from sr_validator.extract import bert
from sr_validator.extract.scoring import compare, load_truth, score
from sr_validator.extract.text import file_to_text
from sr_validator.generator.__main__ import generate
from sr_validator.schema import ShippingRequest

SEEN = ["pdf-table", "xlsx", "email"]


@pytest.fixture(scope="module")
def sets(tmp_path_factory):
    root = tmp_path_factory.mktemp("extract")
    generate(30, 101, root / "train", SEEN)  # 오류 심기 포함(기본 0.67)
    generate(6, 303, root / "test_unseen", ["pdf-letter"])
    return root


def _docs(set_dir):
    return [(file_to_text(set_dir / t["file"]), t) for t in load_truth(set_dir)]


@pytest.mark.parametrize("name", ["train", "test_unseen"])
def test_gold_spans_rebuild_truth(sets, name):
    """정답 값 위치(라벨)만으로 정답 서류를 그대로 다시 만들 수 있어야 한다(라벨이 정확하다는 뜻)."""
    for text, t in _docs(sets / name):
        spans, missing = bert.char_spans(text, t["sr"])
        assert missing == [], (t["id"], missing)
        c = compare(bert.spans_to_raw(text, spans), t["sr"])
        assert c["wrong"] == [] and c["extra"] == [], (t["id"], c["wrong"], c["extra"])


def test_spans_follow_field_order_for_repeated_values():
    text = ("Consignee ACME LTD.\nNotify Party ACME LTD.\nPort of Loading KRPUS\nPort of Discharge CNNGB\n"
            "Place of Delivery CNNGB\nTotal Packages 30 CARTONS\nUN No.\nDangerous Goods NO\nFreight Term PREPAID")
    sr = ShippingRequest(consignee="ACME LTD.", notify="ACME LTD.", pol="KRPUS", pod="CNNGB",
                         place_of_delivery="CNNGB", total_packages=30, package_unit="CARTONS",
                         freight_term="PREPAID").to_dict()
    spans, missing = bert.char_spans(text, sr)
    assert missing == []
    got = {f: text[s:e] for s, e, f in spans}
    assert got["notify"] == "ACME LTD." and got["place_of_delivery"] == "CNNGB"
    pos = {f: s for s, e, f in spans}
    assert pos["consignee"] < pos["notify"] and pos["pod"] < pos["place_of_delivery"]
    assert text[pos["dangerous_goods"]:].startswith("NO")  # 'UN No.'의 No에 걸리지 않음
    assert pos["dangerous_goods"] > text.index("Dangerous")
    assert got["total_packages"] == "30" and got["package_unit"] == "CARTONS"


def test_weight_span_keeps_unit():
    text = "Gross Weight: 11.386 MT\nVolume: 56.3"
    spans, _ = bert.char_spans(text, ShippingRequest(total_gross_weight_kg=11386.0, measurement_cbm=56.3).to_dict())
    got = {f: text[s:e] for s, e, f in spans}
    assert got["total_gross_weight_kg"] == "11.386 MT" and got["measurement_cbm"] == "56.3"


def test_missing_value_is_reported():
    spans, missing = bert.char_spans("Shipper ACME", ShippingRequest(shipper="ACME", consignee="ZETA").to_dict())
    assert [f for _, _, f in spans] == ["shipper"] and missing == ["consignee", "dangerous_goods"]  # 위험물=아니오도


def test_containers_grouped_in_order():
    text = "C1 40GP S1 10\nC2 20GP S2 20\n"
    spans = [(0, 2, "containers.no"), (3, 7, "containers.type"), (8, 10, "containers.seal_no"),
             (11, 13, "containers.packages"), (14, 16, "containers.no"), (17, 21, "containers.type"),
             (25, 27, "containers.packages")]
    raw = bert.spans_to_raw(text, spans)
    assert [c["no"] for c in raw["containers"]] == ["C1", "C2"]
    assert raw["containers"][1]["seal_no"] is None and raw["containers"][1]["packages"] == "20"
    assert set(raw) == set(ShippingRequest().to_dict())


def test_window_starts_cover_everything():
    assert bert.window_starts(3, 8, 2) == [0]
    starts = bert.window_starts(20, 8, 2)
    assert starts[0] == 0 and starts[-1] + 8 == 20
    assert all(b - a <= 8 - 2 for a, b in zip(starts, starts[1:]))  # 이웃 창은 최소 2토큰 겹침


def test_training_refuses_test_sets(sets):
    with pytest.raises(ValueError):
        bert.build_examples(None, sets / "test_unseen")  # 처음 보는 양식은 학습에 절대 쓰지 않는다
    rows = load_truth(sets / "train")
    with pytest.raises(ValueError):
        bert.check_trainable(sets / "train", [{**rows[0], "format": "pdf-letter"}])
    seen = sets / "test_seen"
    generate(3, 202, seen, SEEN)
    with pytest.raises(ValueError):
        bert.check_trainable(seen, load_truth(seen))  # test_* 세트는 학습 금지


def test_split_val_is_last_200():
    rows = [{"id": f"{i:04d}"} for i in range(1, 2001)]
    tr, va = bert.split_train_val(rows)
    assert [r["id"] for r in va] == [f"{i:04d}" for i in range(1801, 2001)]
    assert len(tr) == 1800 and not {r["id"] for r in tr} & {r["id"] for r in va}


def test_load_missing_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        bert.load(tmp_path / "nope")


def test_default_model_path_from_active(tmp_path, monkeypatch):
    monkeypatch.delenv("SR_BERT_EXTRACT_MODEL", raising=False)
    (tmp_path / "seed1").mkdir()
    (tmp_path / "active.txt").write_text("seed1\n", "utf8")
    assert bert.default_model_path(tmp_path) == tmp_path / "seed1"
    monkeypatch.setenv("SR_BERT_EXTRACT_MODEL", str(tmp_path / "x"))
    assert bert.default_model_path(tmp_path) == tmp_path / "x"


# ---- 아래는 transformers가 있어야 한다(CI는 ml extra를 설치하지 않는다)

def _tiny_base(tmp_path, texts, max_pos=64):
    pytest.importorskip("transformers")
    from tokenizers import Tokenizer, models, pre_tokenizers, trainers
    from transformers import (
        BertConfig,
        BertForTokenClassification,
        PreTrainedTokenizerFast,
    )
    tok = Tokenizer(models.WordPiece(unk_token="[UNK]"))
    tok.pre_tokenizer = pre_tokenizers.BertPreTokenizer()
    tok.train_from_iterator(texts, trainers.WordPieceTrainer(
        vocab_size=400, special_tokens=["[PAD]", "[UNK]", "[CLS]", "[SEP]", "[MASK]"]))
    fast = PreTrainedTokenizerFast(tokenizer_object=tok, unk_token="[UNK]", pad_token="[PAD]",
                                   cls_token="[CLS]", sep_token="[SEP]", mask_token="[MASK]")
    cfg = BertConfig(vocab_size=fast.vocab_size, hidden_size=16, num_hidden_layers=1, num_attention_heads=2,
                     intermediate_size=32, max_position_embeddings=max_pos, num_labels=len(bert.LABELS))
    base = tmp_path / "tiny"
    BertForTokenClassification(cfg).save_pretrained(base)
    fast.save_pretrained(base)
    return base


def test_token_labels_rebuild_truth_through_windows(sets, tmp_path):
    """토큰 라벨을 슬라이딩 윈도로 나눴다가 다시 합쳐 풀어도 정답이 그대로 나와야 한다."""
    docs = _docs(sets / "train")[:6] + _docs(sets / "test_unseen")[:3]
    base = _tiny_base(tmp_path, [t for t, _ in docs])
    from transformers import AutoTokenizer
    tok = AutoTokenizer.from_pretrained(base)
    for text, t in docs:
        spans, _ = bert.char_spans(text, t["sr"])
        offsets, wins = bert.encode(tok, text, spans, max_len=32, overlap=8)
        assert len(wins) > 1  # 32토큰보다 긴 서류라 창이 여러 개
        labels = [None] * len(offsets)
        for w in wins:
            for i, lab in zip(w["token_index"], w["labels"][1:-1]):
                assert labels[i] in (None, lab)  # 겹치는 창끼리 라벨이 같다
                labels[i] = lab
        assert None not in labels
        pred = bert.tokens_to_spans(offsets, labels, [1.0] * len(offsets))
        c = compare(bert.spans_to_raw(text, [(s, e, f) for s, e, f, _ in pred]), t["sr"])
        assert c["wrong"] == [] and c["extra"] == [], (t["id"], c["wrong"])


def test_tiny_train_and_extract(sets, tmp_path):
    docs = _docs(sets / "train")
    base = _tiny_base(tmp_path, [t for t, _ in docs])
    rows = load_truth(sets / "train")
    out = tmp_path / "model"
    meta = bert.train(sets / "train", rows[:8], rows[8:10], base=str(base), out=out, epochs=1,
                      batch_size=4, seed=1, device="cpu")
    assert meta["train_seconds"] >= 0 and len(meta["val_filled_accuracy"]) == 1
    assert json.loads((out / "train_meta.json").read_text("utf8"))["n_train"] == 8
    extract = bert.load(out, device="cpu")
    res = extract(docs[0][0])  # 64토큰보다 긴 서류: 슬라이딩 윈도로 추출
    assert res.cost_usd == 0.0 and res.seconds >= 0
    assert set(res.raw) == set(ShippingRequest().to_dict())
    assert all(0.0 <= v <= 1.0 for v in res.confidence.values())
    assert extract("").raw["containers"] == []
    r = score(extract, sets / "test_unseen", warmup=1)
    assert r["failures"] == 0 and r["cost_usd_total"] == 0.0


def test_train_script_end_to_end(sets, tmp_path):
    """학습 스크립트: 시드별 학습 → 검증으로 고른 시드 → 규약 이름의 결과 파일과 시드 요약."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("train_bert_extract",
                                                  Path(__file__).resolve().parent.parent / "scripts/train_bert_extract.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    data = tmp_path / "data"
    data.mkdir()
    (data / "train").symlink_to(sets / "train")
    (data / "test_unseen").symlink_to(sets / "test_unseen")
    generate(3, 202, data / "test_seen", SEEN)
    base = _tiny_base(tmp_path, [t for t, _ in _docs(sets / "train")])
    ev = tmp_path / "eval"
    mod.main(["--data", str(data), "--base", str(base), "--seeds", "1", "2", "--epochs", "1", "--n-val", "5",
              "--out", str(tmp_path / "models"), "--eval-dir", str(ev), "--device", "cpu"])
    names = {p.name for p in ev.iterdir()}
    assert names == {"extract_bert_test_seen.json", "extract_bert_test_seen_30.json", "extract_bert_test_unseen.json",
                     "extract_bert_test_unseen_30.json", "extract_bert_seeds.json"}
    rep = json.loads((ev / "extract_bert_seeds.json").read_text("utf8"))
    assert rep["selected_seed"] in (1, 2) and set(rep["spread"]) == {"test_seen", "test_seen_30", "test_unseen",
                                                                       "test_unseen_30"}
    assert all(rep["train"][str(s)]["n_train"] == 25 and rep["train"][str(s)]["n_val"] == 5 for s in (1, 2))
    r = json.loads((ev / "extract_bert_test_unseen.json").read_text("utf8"))
    assert r["docs"] == 6 and r["cost_usd_total"] == 0.0
    assert (tmp_path / "models/active.txt").read_text("utf8").strip() == f"seed{rep['selected_seed']}"


def test_distill_rows_may_use_unseen_format_but_never_test_sets(sets, tmp_path):
    distill = tmp_path / "distill"
    generate(2, 404, distill, ["pdf-letter"])
    rows = load_truth(distill)
    with pytest.raises(ValueError):  # 표시 없는 처음 보는 양식은 여전히 금지
        bert.check_trainable(sets / "train", [{**r, "dir": str(distill)} for r in rows])
    bert.check_trainable(sets / "train", [{**r, "dir": str(distill), "label_source": "claude"} for r in rows])
    with pytest.raises(ValueError):  # 증류 표시가 있어도 평가 세트 폴더는 금지
        bert.check_trainable(sets / "train", [{**r, "dir": str(sets / "test_unseen"), "label_source": "claude"}
                                              for r in load_truth(sets / "test_unseen")])


def test_continue_training_from_model(sets, tmp_path):
    docs = _docs(sets / "train")
    base = _tiny_base(tmp_path, [t for t, _ in docs])
    rows = load_truth(sets / "train")
    first = tmp_path / "m1"
    bert.train(sets / "train", rows[:4], rows[4:6], base=str(base), out=first, epochs=1, batch_size=4, seed=1,
               device="cpu")
    distill = tmp_path / "distill"
    generate(2, 404, distill, ["pdf-letter"])
    extra = [{**r, "dir": str(distill), "label_source": "claude"} for r in load_truth(distill)]
    meta = bert.train(sets / "train", extra + rows[:2], rows[4:6], base="unused", out=tmp_path / "m2", epochs=1,
                      batch_size=4, seed=1, device="cpu", init=first)
    assert meta["init"] == str(first) and meta["n_train"] == 4
    with pytest.raises(FileNotFoundError):
        bert.train(sets / "train", rows[:2], rows[4:6], base="unused", out=tmp_path / "m3", epochs=1, device="cpu",
                   init=tmp_path / "nope")


def test_overlap_check_uses_folder_and_id(sets, tmp_path):
    rows = load_truth(sets / "train")
    distill = tmp_path / "distill"
    generate(2, 404, distill, ["pdf-letter"])
    d = [{**r, "dir": str(distill), "label_source": "claude"} for r in load_truth(distill)]
    assert d[0]["id"] == rows[0]["id"]  # 번호는 같지만 다른 서류
    with pytest.raises(ValueError, match="겹칩니다"):
        bert.train(sets / "train", rows[:2], rows[1:3], base="unused", out=tmp_path / "m", device="cpu")
    pytest.importorskip("transformers")
    base = _tiny_base(tmp_path, [t for t, _ in _docs(sets / "train")])
    bert.train(sets / "train", d, rows[:2], base=str(base), out=tmp_path / "m", epochs=1, device="cpu")


def test_trainable_rejects_subfolder_of_test_set(sets):
    rows = load_truth(sets / "train")
    with pytest.raises(ValueError):
        bert.check_trainable(sets / "train", [{**rows[0], "dir": str(sets / "test_unseen" / "sub")}])
