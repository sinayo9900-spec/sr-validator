import hashlib


def text_digest(text: str) -> str:
    """줄바꿈(CRLF/LF)과 무관한 텍스트 해시."""
    return hashlib.sha256(text.replace("\r\n", "\n").encode("utf-8")).hexdigest()
