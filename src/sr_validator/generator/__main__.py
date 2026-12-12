import argparse
import json
import random
from pathlib import Path

from sr_validator.generator import render
from sr_validator.generator.errors import ERROR_KINDS, inject_error
from sr_validator.generator.values import make_case
from sr_validator.schema import save_bookings

FORMATS = ["pdf-table", "pdf-letter", "xlsx", "email"]


def generate(n: int, seed: int, out: Path, formats: list[str] = FORMATS, error_rate: float = 0.67) -> None:
    """S/R n건을 out에 만든다. 양식은 formats를 차례로 돌려 쓴다(기본은 4종 전부)."""
    rng = random.Random(seed)
    out.mkdir(parents=True, exist_ok=True)
    bookings, truth = [], []
    for i in range(n):
        sr, bk = make_case(rng)
        injected = []
        if rng.random() < error_rate:
            kind = rng.choice(ERROR_KINDS)
            sr, injected = inject_error(sr, kind, rng), [kind]
        cid, fmt = f"{i + 1:04d}", formats[i % len(formats)]
        ext = {"pdf-table": "pdf", "pdf-letter": "pdf", "xlsx": "xlsx", "email": "txt"}[fmt]
        name = f"{cid}.{ext}"
        if fmt.startswith("pdf"):
            render.render_pdf(sr, out / name, fmt.split("-")[1])
        elif fmt == "xlsx":
            render.render_xlsx(sr, out / name)
        else:
            (out / name).write_text(render.render_email(sr), encoding="utf-8")
        bookings.append(bk)
        truth.append({"id": cid, "file": name, "format": fmt, "injected": injected, "sr": sr.to_dict()})
    save_bookings(bookings, out / "bookings.csv")
    (out / "truth.jsonl").write_text(
        "".join(json.dumps(t, ensure_ascii=False) + "\n" for t in truth), encoding="utf-8")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--n", type=int, default=12)
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--error-rate", type=float, default=0.67)
    p.add_argument("--out", type=Path, default=Path("data/demo"))
    a = p.parse_args()
    generate(a.n, a.seed, a.out, error_rate=a.error_rate)


if __name__ == "__main__":
    main()
