import sys
from types import SimpleNamespace
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import unquote

import pytest

from sr_validator import workflow as wf
from sr_validator.outputs import bl_draft
from sr_validator.schema import load_bookings
from sr_validator.store import connect, find_user, list_cases
from sr_validator.schema import Container
from sr_validator.view import (Row, build_rows, fmt, fmt_container, fmt_cutoff, highlight, mailto_link,
                               sort_rows)

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
from seed_demo import seed  # noqa: E402


def R(status):
    return Row("f", "F", "v", status, "", None)


def test_highlight_escapes():
    out = highlight("<b>Vessel: X 1S</b>", {"X 1S": "error"})
    assert "&lt;b&gt;" in out and "<mark" in out and "<b>" not in out


def test_highlight_ignores_missing():
    assert highlight("abc", {"zzz": "error"}) == "abc"


def test_sort_problems_first():
    rows = [R("ok"), R("warning"), R("error"), R("fixed"), R("acked")]
    assert [r.status for r in sort_rows(rows, "problems_first")] == ["error", "warning", "fixed", "acked", "ok"]
    assert sort_rows(rows, "document") == rows


def test_mailto():
    m = mailto_link("a@b.c", "[KB1] 확인", "1줄\n2줄")
    assert m.startswith("mailto:a@b.c?subject=") and "%0A" in m and "\n" not in m
    assert unquote(m).endswith("1줄\n2줄")


@pytest.fixture
def env(demo, tmp_path):
    seed(tmp_path / "t.db", demo, datetime.now(UTC))
    conn = connect(tmp_path / "t.db")
    return conn, load_bookings(demo / "bookings.csv"), find_user(conn, "damdang"), list_cases(conn)[0]


def test_build_rows_fixed(env):
    conn, bk, u, case = env
    wf.edit_value(conn, case.id, "hs_code", "0306", "t", "ai_misread", u, bookings=bk)
    st = wf.edit_value(conn, case.id, "hs_code", "030617", "원문 대조", "ai_misread", u, bookings=bk)
    row = next(r for r in build_rows(st, {"damdang": "김서류"}) if r.field == "hs_code")
    assert row.status == "fixed" and "0306" in row.reason and "030617" in row.reason
    assert "김서류" in row.reason and row.confidence is None


def test_build_rows_error_and_containers(env):
    conn, bk, u, case = env
    st = wf.edit_value(conn, case.id, "hs_code", "0306", "t", "ai_misread", u, bookings=bk)
    rows = build_rows(st)
    assert next(r for r in rows if r.field == "hs_code").status == "error"
    assert [r.label for r in rows if r.label.startswith("Container ")] == \
        [f"Container {i + 1}" for i in range(len(st.sr.containers))]


def test_string_edited_weight_still_renders_bl(env):
    conn, bk, u, case = env
    st = wf.edit_value(conn, case.id, "total_gross_weight_kg", "24500", "t", "doc_error", u, bookings=bk)
    assert "24,500" in bl_draft(st.sr)


def test_marks_skip_short_and_word_boundary():
    from sr_validator.view import marks_for
    rows = [Row("a", "A", "1", "error", ""), Row("b", "B", "ABC", "error", "")]
    assert marks_for(SimpleNamespace(sr=SimpleNamespace(to_dict=dict)), rows) == {"ABC": "error"}
    assert highlight("ABCD ABC", {"ABC": "error"}).count("<mark") == 1


def test_md_escape():
    from sr_validator.ui_common import md_escape
    assert "![" not in md_escape("![x](http://e/x.png)") and "\\[" in md_escape("![x](http://e/x.png)")
    assert md_escape("**a**") == "\\*\\*a\\*\\*"


def test_fmt_values():
    assert fmt(36289.0) == "36,289" and fmt(38.4) == "38.4" and fmt(350) == "350"
    assert fmt(True) == "예" and fmt(False) == "아니오"
    assert fmt(None) == "—" and fmt("") == "—" and fmt("030617") == "030617"


def test_fmt_container_and_cutoff():
    c = Container("VRTU0951190", "40HC", "SL9245038", 227, 7289.0, 11069.0)
    assert fmt_container(c) == "VRTU0951190 · 40HC · SL9245038 · 227 PKG · 7,289 kg · VGM 11,069 kg"
    assert fmt_container(Container("A", "20GP", None, None, None, None)) == "A · 20GP"
    assert fmt_cutoff("2026-12-14T16:00") == "2026-12-14 16:00"


def test_marks_keep_plain_and_formatted_scalar(env):
    from sr_validator.view import marks_for
    conn, bk, u, case = env
    st = wf.edit_value(conn, case.id, "total_packages", "1127", "t", "doc_error", u, bookings=bk)
    st = wf.edit_value(conn, case.id, "total_gross_weight_kg", "36289", "t", "doc_error", u, bookings=bk)
    rows = build_rows(st)
    for r in rows:
        if r.field in ("total_packages", "total_gross_weight_kg"):
            r.status = "error"
    m = marks_for(st, rows)
    assert "1127" in m and "1,127" in m and "36289" in m and "36,289" in m


def test_fmt_three_decimals():
    assert fmt(0.004) == "0.004" and fmt(12.345) == "12.345" and fmt(38.40) == "38.4"


def test_targets_candidates(env):
    from sr_validator.view import targets
    conn, bk, u, case = env
    st = wf.edit_value(conn, case.id, "total_packages", "1127", "t", "doc_error", u, bookings=bk)
    rows = build_rows(st)
    t = {x.key: x for x in targets(st, rows)}["total_packages"]
    assert "1127" in t.candidates and "1,127" in t.candidates
    assert all(len(c) >= 3 for x in targets(st, rows) if x.key != "dangerous_goods" for c in x.candidates)


def test_targets_omit_empty_candidates(env):
    from sr_validator.view import targets
    conn, bk, u, case = env
    st = wf.edit_value(conn, case.id, "total_packages", "1127", "t", "doc_error", u, bookings=bk)
    rows = build_rows(st)
    assert all(t.candidates for t in targets(st, rows))
    assert "containers" not in {t.key for t in targets(st, rows)}


def test_targets_boolean_candidates_include_yes_no(env):
    from sr_validator.view import targets
    conn, bk, u, case = env
    st = wf.review_state(conn, case.id, bk)
    t = {x.key: x for x in targets(st, build_rows(st))}["dangerous_goods"]
    want = {"NO", "FALSE"} if st.sr.dangerous_goods is False else {"YES", "TRUE"}
    assert want <= set(t.candidates) and t.exact and not {"Y", "N"} & set(t.candidates)
