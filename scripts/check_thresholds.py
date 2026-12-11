"""summary.json이 thresholds.json의 안전 기준을 지키는지 검사한다. 위반 시 종료코드 1."""
import json
import sys


def check(summary: dict, thresholds: dict) -> list[str]:
    out = []
    for key, limit in thresholds.items():
        if key.endswith("_max"):
            name, bad = key[:-4], lambda v: v > limit
            op = ">"
        elif key.endswith("_min"):
            name, bad = key[:-4], lambda v: v < limit
            op = "<"
        else:
            out.append(f"{key} 형식 오류")
            continue
        v = summary.get(name)
        if v is None:  # 측정된 게 없으면 조용히 통과시키지 않는다
            out.append(f"{name} 없음")
        elif bad(v):
            out.append(f"{name} {v} {op} {limit}")
    return out


if __name__ == "__main__":
    load = lambda p: json.load(open(p, encoding="utf-8"))
    violations = check(load(sys.argv[1]), load(sys.argv[2]))
    print("\n".join(violations) or "임계값 통과")
    sys.exit(1 if violations else 0)
