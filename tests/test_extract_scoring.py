import json
import sys
from pathlib import Path

import pytest

from sr_validator.extract.claude_cli import ExtractionResult
from sr_validator.extract.scoring import compare, field_name, load_truth, score
from sr_validator.generator.__main__ import generate

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import make_extract_sets


@pytest.fixture(scope="module")
def sets(tmp_path_factory):
    out = tmp_path_factory.mktemp("extract")
    make_extract_sets.make(out, scale=0.01)  # train 20, test_seen 2, test_unseen 1
    return out


def _oracle(set_dir):
    by_text = {}
    from sr_validator.extract.text import file_to_text
    for t in load_truth(set_dir):
        by_text[file_to_text(set_dir / t["file"])] = t["sr"]
    return lambda text: ExtractionResult(by_text[text], None, 0.0)


def test_sets_use_their_formats_only(sets):
    assert {t["format"] for t in load_truth(sets / "train")} == {"pdf-table", "xlsx", "email"}
    assert {t["format"] for t in load_truth(sets / "test_unseen")} == {"pdf-letter"}


def test_sets_are_deterministic(tmp_path):
    generate(3, 303, tmp_path / "a", ["pdf-letter"])
    generate(3, 303, tmp_path / "b", ["pdf-letter"])
    assert (tmp_path / "a/truth.jsonl").read_text() == (tmp_path / "b/truth.jsonl").read_text()


def test_unseen_layout_never_in_training_formats():
    assert not set(make_extract_sets.UNSEEN) & set(make_extract_sets.SEEN)


def test_perfect_extractor_scores_one(sets):
    r = score(_oracle(sets / "train"), sets / "train")
    assert r["field_accuracy"] == 1.0 and r["doc_exact"] == 1.0 and r["failures"] == 0
    assert set(r["by_format"]) == {"pdf-table", "xlsx", "email"}


def test_one_wrong_field_and_extra_container(sets):
    sr = load_truth(sets / "train")[0]["sr"]
    raw = json.loads(json.dumps(sr))
    raw["pod"] = "ZZZZZ" if sr["pod"] != "ZZZZZ" else "YYYYY"
    raw["containers"].append(dict(raw["containers"][0]))
    c = compare(raw, sr)
    assert "pod" in c["wrong"] and c["correct"] == c["total"] - 1
    assert c["extra"] and all(k.startswith(f"containers[{len(sr['containers'])}]") for k in c["extra"])


def test_missing_container_counts_as_wrong(sets):
    sr = load_truth(sets / "train")[0]["sr"]
    raw = {**sr, "containers": []}
    c = compare(raw, sr)
    assert any(k.startswith("containers[0]") for k in c["wrong"])


def test_extractor_error_is_a_failure(sets):
    def boom(text):
        raise ValueError("x")
    r = score(boom, sets / "test_seen")
    assert r["failures"] == r["docs"] and r["field_accuracy"] == 0.0
    assert r["docs_detail"][0]["error"] == "ValueError"


def test_units_normalized_like_demo(sets):
    sr = load_truth(sets / "train")[0]["sr"]
    raw = {**sr, "total_gross_weight_kg": f"{sr['total_gross_weight_kg']} KGS"}
    assert "total_gross_weight_kg" not in compare(raw, sr)["wrong"]


def test_field_name_groups_containers():
    assert field_name("containers[3].no") == "containers[].no"


def test_cli_writes_report(sets, tmp_path):
    from sr_validator.extract import scoring
    out = tmp_path / "r.json"
    scoring.main(["--set", str(sets / "test_seen"), "--extractor", "json:loads", "--out", str(out)])
    r = json.loads(out.read_text())
    assert r["docs"] == 2 and r["failures"] == 2  # json.loads는 서류 텍스트를 못 읽음 → 실패로 집계


def test_rendered_weights_reparse_to_truth(tmp_path):
    """서류에 적힌 그대로 옮긴 무게("16.246 MT", "34,642 KGS")는 정답과 같다고 채점돼야 한다."""
    from sr_validator.generator.render import _kg
    generate(100, 303, tmp_path, ["pdf-letter"])
    for t in load_truth(tmp_path):
        sr = t["sr"]
        for style in (0, 1):
            raw = {**sr, "total_gross_weight_kg": _kg(sr["total_gross_weight_kg"], style),
                   "containers": [{**c, "gross_weight_kg": _kg(c["gross_weight_kg"], style),
                                   "vgm_kg": _kg(c.get("vgm_kg"), style) or c.get("vgm_kg")}
                                  for c in sr["containers"]]}
            assert compare(raw, sr)["wrong"] == [], (t["id"], style)


def test_empty_extraction_gets_no_filled_credit(sets):
    r = score(lambda text: ExtractionResult({}, None, 0.0), sets / "test_seen")
    assert r["filled_accuracy"] == 0.0 and r["field_accuracy"] > 0.0  # 빈 값끼리 맞는 공짜 정답은 field_accuracy에만


def test_negative_limit_rejected(sets):
    with pytest.raises(ValueError):
        score(_oracle(sets / "train"), sets / "train", limit=-1)


def test_warmup_calls_are_not_scored(sets):
    calls = []
    oracle = _oracle(sets / "test_seen")

    def ex(text):
        calls.append(text)
        return oracle(text)
    r = score(ex, sets / "test_seen", warmup=1)
    assert len(calls) == r["docs"] + 1 and r["docs"] == len(r["docs_detail"])
