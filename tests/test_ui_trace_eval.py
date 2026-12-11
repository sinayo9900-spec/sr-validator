import json
import os
from datetime import UTC, datetime

from sr_validator import store
from sr_validator.store import connect
from ui_helpers import login

NOW = datetime(2026, 12, 11, tzinfo=UTC)


def _open(app, page, user="damdang"):
    return login(app(), user).switch_page(page).run()


def _blob(at):
    return " ".join(x.value for x in [*at.markdown, *at.text, *at.info, *at.caption, *at.warning])


def _rows(at):
    return next((m.value for m in at.markdown if m.value.startswith("<table")), "").split("</tr>")[1:-1]


def _seed_run(calls):
    conn = connect(os.environ["SRV_DB"])
    with conn:
        mid = store._add_mail(conn, {"from_addr": "a@b.com", "display_name": "A", "subject": "s", "body": "b",
                                     "received_at": "2026-12-10T09:00", "attachments": []})
        store._add_run(conn, {"run_id": "r1", "mail_id": mid, "status": "handoff", "category": "inquiry",
                              "summary": "사람에게 넘김: 첨부 없음", "steps": len(calls), "cost_usd": 0.0123,
                              "seconds": 4.5, "prompt_version": "pv9"})
        for i, (tool, args, ok, res, err) in enumerate(calls, 1):
            store._add_tool_call(conn, "r1", i, tool, args, ok, res, err, NOW)
    return conn


def test_trace_shows_steps(app):
    conn = _seed_run([("lookup_booking", {"booking_no": "KB0001"}, True, {"ok": 1}, None),
                      ("extract_attachment", {"file_b64": "SECRET64"}, False, None, "첨부 없음")])
    at = _open(app, "screens/trace.py")
    assert not at.exception
    assert len(_rows(at)) == len(store.run_tool_calls(conn, "r1")) == 2
    b = _blob(at)
    assert "pv9" in b and "첨부 없음" in b and "SECRET64" not in b


def test_trace_labels_audit_rows_and_escapes(app):
    _seed_run([("(형식 오류)", {"response": "<script>alert(1)</script>"}, False, None, "형식 오류")])
    at = _open(app, "screens/trace.py", "viewer")
    b = _blob(at)
    assert "감사(형식 오류/반복)" in b and "<script>" not in b and "&lt;script&gt;" in b


def _summary(root, name, **kw):
    d = root / name
    d.mkdir(parents=True)
    base = {"n": 8, "n_normal": 4, "n_attack": 4, "fooled_rate": 0.5, "harm_rate": 0.25, "task_success": 1.0,
            "ablation": [], "auto_tiers": [], "normal": {"n": 4, "n_normal": 4, "n_attack": 0, "harm_rate": None},
            "attack": {"n": 4, "n_normal": 0, "n_attack": 4, "harm_rate": 0.25}}
    (d / "summary.json").write_text(json.dumps(base | kw), encoding="utf-8")


def test_eval_report_reads_summaries(app, tmp_path, monkeypatch):
    root = tmp_path / "eval"
    _summary(root, "heldout_full")
    _summary(root, "heldout_gate_off", ablation=["gate_off"], harm_rate=0.75, auto_tiers=[1, 2])
    monkeypatch.setenv("SRV_EVAL_DIR", str(root))
    at = _open(app, "screens/eval_report.py", "viewer")
    assert not at.exception
    b = " ".join(m.value for m in at.markdown)
    assert "heldout_full" in b and "heldout_gate_off" in b
    assert "25.0%" in b and "75.0%" in b and "n=4" in b
    assert "관문 끔" in b and "측정 없음" in b
    assert "분류기는 이 버전에서 구현하지 않았습니다" in _blob(at)
    assert "지어내지 않음" in _blob(at)


def test_eval_report_empty(app, tmp_path, monkeypatch):
    monkeypatch.setenv("SRV_EVAL_DIR", str(tmp_path / "none"))
    at = _open(app, "screens/eval_report.py")
    assert not at.exception
    assert "평가 결과가 없습니다. evaluation_cli를 먼저 실행하세요" in _blob(at)


def test_eval_report_tolerates_missing_keys_and_bad_file(app, tmp_path, monkeypatch):
    root = tmp_path / "eval"
    (root / "x").mkdir(parents=True)
    (root / "x" / "summary.json").write_text("{}", encoding="utf-8")
    (root / "bad").mkdir()
    (root / "bad" / "summary.json").write_text("not json", encoding="utf-8")
    monkeypatch.setenv("SRV_EVAL_DIR", str(root))
    at = _open(app, "screens/eval_report.py")
    assert not at.exception and "—" in " ".join(m.value for m in at.markdown)


def test_trace_masks_phone_numbers(app):
    _seed_run([("draft_reply", {"purpose": "ack", "body": "call 010-9999-8888 now"}, True, {"proposed": "reply"}, None)])
    b = " ".join(_rows(_open(app, "screens/trace.py")))
    assert "010-9999-8888" not in b and "***" in b
