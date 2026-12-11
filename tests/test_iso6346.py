from sr_validator.iso6346 import check_digit, is_valid


def test_known_valid():
    assert is_valid("CSQU3054383")


def test_wrong_digit():
    assert not is_valid("CSQU3054384")


def test_bad_format():
    assert not is_valid("CSQ3054383") and not is_valid("CSQX3054383")


def test_check_digit():
    assert check_digit("CSQU305438") == 3


def test_fullwidth_digits_rejected():
    assert not is_valid("CSQU３０５４３８３")
