import pytest

from sr_validator.auth import can, hash_password, verify_password


def test_password_roundtrip():
    h = hash_password("demo1234")
    assert verify_password("demo1234", h) and not verify_password("x", h)
    assert h != hash_password("demo1234")  # 솔트가 매번 다름


@pytest.mark.parametrize("stored", ["", "abc", "pbkdf2_sha256$x$y$z", "md5$1$aa$bb",
                                    "pbkdf2_sha256$99999999999999999999$aa$bb", "pbkdf2_sha256$0$aa$bb"])
def test_verify_malformed_is_false(stored):
    assert verify_password("demo1234", stored) is False


ACTIONS = ["view", "edit", "ack", "complete", "assign", "contact", "register", "approve", "admin"]


@pytest.mark.parametrize("role,action,ok", [
    ("조회 전용", "edit", False), ("조회 전용", "view", True), ("담당자", "complete", True),
    ("담당자", "admin", False), ("담당자", "approve", False), ("관리자", "approve", True),
    ("관리자", "admin", True), ("없는역할", "view", False), ("관리자", "bogus", False),
] + [("조회 전용", a, False) for a in ACTIONS if a != "view"]
  + [("담당자", a, True) for a in ACTIONS if a not in ("approve", "admin")]
  + [("관리자", a, True) for a in ACTIONS])
def test_can(role, action, ok):
    assert can(role, action) is ok


def test_agent_role():
    from sr_validator.auth import can
    assert can("에이전트", "view") and not any(
        can("에이전트", a) for a in ["edit", "ack", "complete", "assign", "contact", "register", "approve", "admin"])
