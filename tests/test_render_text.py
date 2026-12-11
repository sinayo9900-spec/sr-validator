import json
import random
import subprocess
import sys

import pytest
from reportlab.pdfgen import canvas

from sr_validator.extract.text import ScannedPdfError, UnsupportedFileError, file_to_text
from sr_validator.generator import render
from sr_validator.generator.values import make_case


@pytest.mark.parametrize("fmt", ["pdf-table", "pdf-letter", "xlsx", "email"])
def test_render_then_text_contains_key_values(fmt, tmp_path):
    sr, _ = make_case(random.Random(3))
    if fmt.startswith("pdf"):
        p = tmp_path / "a.pdf"
        render.render_pdf(sr, p, fmt.split("-")[1])
    elif fmt == "xlsx":
        p = tmp_path / "a.xlsx"
        render.render_xlsx(sr, p)
    else:
        p = tmp_path / "a.txt"
        p.write_text(render.render_email(sr), encoding="utf-8")
    t = file_to_text(p)
    assert sr.booking_no in t and sr.containers[0].no in t and sr.pod in t


def test_labels_differ_between_layouts(tmp_path):
    sr, _ = make_case(random.Random(3))
    render.render_pdf(sr, tmp_path / "t.pdf", "table")
    render.render_pdf(sr, tmp_path / "l.pdf", "letter")
    t, l = file_to_text(tmp_path / "t.pdf"), file_to_text(tmp_path / "l.pdf")
    assert "Port of Loading" in t and "Port of Loading" not in l
    assert "Loading Port" in l and "Loading Port" not in t


def test_unsupported(tmp_path):
    (tmp_path / "a.docx").write_bytes(b"x")
    with pytest.raises(UnsupportedFileError, match="지원하지 않는 형식입니다: .docx"):
        file_to_text(tmp_path / "a.docx")


def test_scanned_pdf(tmp_path):
    c = canvas.Canvas(str(tmp_path / "s.pdf"))
    c.rect(10, 10, 100, 100)
    c.save()
    with pytest.raises(ScannedPdfError):
        file_to_text(tmp_path / "s.pdf")


def test_cli_writes_demo_set(tmp_path):
    subprocess.run([sys.executable, "-m", "sr_validator.generator", "--n", "4", "--seed", "1",
                    "--error-rate", "0.67", "--out", str(tmp_path)], check=True)
    assert len((tmp_path / "truth.jsonl").read_text(encoding="utf-8").splitlines()) == 4
    assert json.loads((tmp_path / "truth.jsonl").read_text(encoding="utf-8").splitlines()[0])["id"] == "0001"
    assert (tmp_path / "bookings.csv").exists()
    assert len([f for f in tmp_path.iterdir() if f.suffix in (".pdf", ".xlsx", ".txt")]) == 4


@pytest.mark.parametrize("fmt", ["pdf-table", "pdf-letter", "xlsx", "email"])
def test_weight_string_roundtrips(fmt, tmp_path):
    import re

    from sr_validator.normalize import weight_kg
    sr, _ = make_case(random.Random(5))
    p = tmp_path / ("a.txt" if fmt == "email" else "a.xlsx" if fmt == "xlsx" else "a.pdf")
    if fmt == "email":
        p.write_text(render.render_email(sr), encoding="utf-8")
    elif fmt == "xlsx":
        render.render_xlsx(sr, p)
    else:
        render.render_pdf(sr, p, fmt.split("-")[1])
    text = file_to_text(p)
    m = re.search(r"[\d,.]+ (?:KGS|MT)", text)
    assert m and weight_kg(m.group()) == pytest.approx(sr.total_gross_weight_kg)


def test_garbage_pdf_and_cp949(tmp_path):
    (tmp_path / "g.pdf").write_bytes(b"not a pdf")
    with pytest.raises(UnsupportedFileError, match="PDF 파일을 읽을 수 없습니다"):
        file_to_text(tmp_path / "g.pdf")
    (tmp_path / "k.txt").write_bytes("한글 booking".encode("cp949"))
    assert "한글" in file_to_text(tmp_path / "k.txt")
    (tmp_path / "b.txt").write_bytes(b"\xff\xfe\x00\x81")
    with pytest.raises(UnsupportedFileError, match="UTF-8 또는 CP949"):
        file_to_text(tmp_path / "b.txt")
