import hashlib
import hmac
import secrets

ROLES = ("담당자", "관리자", "조회 전용", "에이전트")
_ITERATIONS = 200_000
_ALL = {"view", "edit", "ack", "complete", "assign", "contact", "register", "approve", "admin"}
_PERMISSIONS = {
    "조회 전용": {"view"},
    "에이전트": {"view"},
    "담당자": _ALL - {"approve", "admin"},
    "관리자": _ALL,
}


def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, _ITERATIONS)
    return f"pbkdf2_sha256${_ITERATIONS}${salt.hex()}${h.hex()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        scheme, iters, salt, expected = stored.split("$")
        if scheme != "pbkdf2_sha256":
            return False
        n = int(iters)
        if not 1 <= n <= 10_000_000:
            return False
        h = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), n)
        return hmac.compare_digest(h, bytes.fromhex(expected))
    except (ValueError, AttributeError, TypeError, OverflowError):
        return False


def can(role: str, action: str) -> bool:
    return action in _PERMISSIONS.get(role, ())
