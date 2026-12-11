import copy
from random import Random

import pytest

from sr_validator.generator.errors import ERROR_KINDS, inject_error
from sr_validator.generator.values import make_case
from sr_validator.rules import validate


@pytest.mark.parametrize("seed", range(50))
def test_clean_cases_pass(seed):
    sr, b = make_case(Random(seed))
    assert validate(sr, {b.booking_no: b}) == []


@pytest.mark.parametrize("kind", ERROR_KINDS)
@pytest.mark.parametrize("seed", range(10))
def test_injected_error_detected(kind, seed):
    sr, b = make_case(Random(seed))
    bad = inject_error(sr, kind, Random(seed))
    assert kind in {i.code for i in validate(bad, {b.booking_no: b})}


def test_inject_does_not_mutate():
    sr, _ = make_case(Random(1))
    original = copy.deepcopy(sr)
    for k in ERROR_KINDS:
        inject_error(sr, k, Random(1))
    assert sr == original


def test_deterministic():
    assert make_case(Random(7)) == make_case(Random(7))


def test_over_max_payload_has_no_vgm_mismatch():
    for seed in range(10):
        sr, b = make_case(Random(seed))
        bad = inject_error(sr, "OVER_MAX_PAYLOAD", Random(seed))
        codes = {i.code for i in validate(bad, {b.booking_no: b})}
        assert "OVER_MAX_PAYLOAD" in codes and "VGM_MISMATCH" not in codes


def test_hs_format_works_without_containers():
    sr, _ = make_case(Random(1))
    sr.containers = []
    assert inject_error(sr, "HS_FORMAT", Random(1)).hs_code == "12AB"


def test_unknown_kind_raises():
    sr, _ = make_case(Random(1))
    with pytest.raises(ValueError):
        inject_error(sr, "NOPE", Random(1))
