import re
import string

_FORMAT = re.compile(r"[A-Z]{3}[UJZ][0-9]{7}")
# A=10, 11의 배수(11, 22, 33)는 건너뜀
_VALUES: dict[str, int] = {}
_v = 10
for _c in string.ascii_uppercase:
    if _v % 11 == 0:
        _v += 1
    _VALUES[_c] = _v
    _v += 1
_VALUES.update({str(i): i for i in range(10)})


def check_digit(prefix10: str) -> int:
    total = sum(_VALUES[c] * 2**i for i, c in enumerate(prefix10))
    return total % 11 % 10


def is_valid(no: str) -> bool:
    return bool(_FORMAT.fullmatch(no)) and check_digit(no[:10]) == int(no[10])
