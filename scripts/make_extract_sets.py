"""추출 3종 비교용 데이터 세트(고정 시드라 언제 만들어도 같다). 결과 폴더 data/extract/는 저장소에 올리지 않는다.

uv run python scripts/make_extract_sets.py [--out data/extract] [--small]

- train       2000건, 시드 101: PDF 표·엑셀·메일 (학습·검증 전용. 검증용은 여기서 떼어 쓴다)
- test_seen    200건, 시드 202: train과 같은 세 양식 (같은 양식 성능)
- test_unseen  100건, 시드 303: PDF 편지 양식만. 항목 이름이 다르다(Exporter, Receiver, Loading Port…).
                학습·조정·모델 선택에 쓰지 않고 최종 보고에만 쓴다(처음 보는 양식 성능)."""
import argparse
from pathlib import Path

from sr_validator.generator.__main__ import generate

SEEN = ["pdf-table", "xlsx", "email"]
UNSEEN = ["pdf-letter"]
SETS = {"train": (2000, 101, SEEN), "test_seen": (200, 202, SEEN), "test_unseen": (100, 303, UNSEEN)}


def make(out: Path, scale: float = 1.0) -> None:
    for name, (n, seed, formats) in SETS.items():
        generate(max(1, int(n * scale)), seed, out / name, formats)


def main(argv=None) -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path, default=Path("data/extract"))
    p.add_argument("--small", action="store_true", help="10분의 1 크기(빠른 확인용)")
    a = p.parse_args(argv)
    make(a.out, 0.1 if a.small else 1.0)
    print("만들었습니다:", ", ".join(str(a.out / k) for k in SETS))


if __name__ == "__main__":
    main()
