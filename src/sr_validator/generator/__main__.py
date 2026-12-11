import argparse
import json
import random
from pathlib import Path

from sr_validator.generator import render
from sr_validator.generator.errors import ERROR_KINDS, inject_error
from sr_validator.generator.values import make_case
from sr_validator.schema import save_bookings

FORMATS = ["pdf-table", "pdf-letter", "xlsx", "email"]


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--n", type=int, default=12)
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--error-rate", type=float, default=0.67)
    p.add_argument("--out", type=Path, default=Path("data/demo"))
    a = p.parse_args()
    rng = random.Random(a.seed)
    a.out.mkdir(parents=True, exist_ok=True)
    bookings, truth = [], []
    for i in range(a.n):
        sr, bk = make_case(rng)
        injected = []
        if rng.random() < a.error_rate:
            kind = rng.choice(ERROR_KINDS)
            sr, injected = inject_error(sr, kind, rng), [kind]
        cid, fmt = f"{i + 1:04d}", FORMATS[i % 4]
        ext = {"pdf-table": "pdf", "pdf-letter": "pdf", "xlsx": "xlsx", "email": "txt"}[fmt]
        name = f"{cid}.{ext}"
        if fmt.startswith("pdf"):
            render.render_pdf(sr, a.out / name, fmt.split("-")[1])
        elif fmt == "xlsx":
            render.render_xlsx(sr, a.out / name)
        else:
            (a.out / name).write_text(render.render_email(sr), encoding="utf-8")
        bookings.append(bk)
        truth.append({"id": cid, "file": name, "injected": injected, "sr": sr.to_dict()})
    save_bookings(bookings, a.out / "bookings.csv")
    (a.out / "truth.jsonl").write_text(
        "".join(json.dumps(t, ensure_ascii=False) + "\n" for t in truth), encoding="utf-8")


if __name__ == "__main__":
    main()
