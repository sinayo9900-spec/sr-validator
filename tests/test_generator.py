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
