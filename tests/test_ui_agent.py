import os
from datetime import UTC, datetime

import pytest

from sr_validator import store, ui_common
from sr_validator.identity import Contact
from sr_validator.store import connect
from ui_helpers import login

PHONE_COPY = "메일 속 전화번호를 쓰지 마세요. 명부에 등록된 번호로만 확인하세요."
NOW = datetime(2026, 12, 11, tzinfo=UTC)


def _conn():
    return connect(os.environ["SRV_DB"])


def _mail(conn, **kw):
    m = {"from_addr": "kim@alpha.com", "display_name": "Kim", "subject": "hello", "body": "plain body",
         "received_at": "2026-12-10T09:00", "attachments": []} | kw
    with conn:
        return store._add_mail(conn, m)


def _proposal(conn, mid, *, kind="edit", tier=3, needs_phone=True, payload=None, run_id="r1", allowed=True):
    cid = store.list_cases(conn)[0].id
    with conn:
        store._add_run(conn, {"run_id": run_id, "mail_id": mid, "status": "done", "category": "correction",
                              "summary": "요약", "steps": 1})
        return store._add_proposal(conn, {
            "run_id": run_id, "mail_id": mid, "case_id": cid, "case_version": store.latest_version(conn, cid).version_no,
            "kind": kind, "tier": tier, "allowed": allowed, "needs_phone": needs_phone,
            "payload": payload or {"field": "hs_code", "old_value": "1", "new_value": "2", "evidence": "change HS"},
            "gate": {"tier": tier, "reasons": ["민감 항목"], "badges": []}}, NOW)


def _setup(conn, **pk):
    with conn:
        store._add_contact(conn, Contact("ALPHA CO", "Kim Roster", "kim@alpha.com", "+82-2-111-2222", "2026-01-01"))
    mid = _mail(conn, body="please change HS code today")
    return mid, _proposal(conn, mid, **pk)


def _table(at):
    html_ = next((m.value for m in at.markdown if m.value.startswith("<table")), "")
    return html_.split("</tr>")[1:-1]


def _open(app, page, user="damdang"):
    return login(app(), user).switch_page(page).run()


def test_inbox_lists_mails(app):
    conn = _conn()
    for i in range(3):
        _mail(conn, subject=f"s{i}")
    at = _open(app, "screens/inbox.py")
    assert not at.exception
    assert len(_table(at)) == len(store.list_mails(conn)) == 3


def test_tier3_button_disabled_until_checkbox(app):
    _, pid = _setup(_conn())
    at = _open(app, "screens/approvals.py")
    assert not at.exception
    btn = next(b for b in at.button if b.key == f"approve_{pid}")
    assert btn.disabled
    at.checkbox(key=f"phone_{pid}").check().run()
    assert not next(b for b in at.button if b.key == f"approve_{pid}").disabled


def test_tier3_shows_warning_copy_and_roster_phone(app):
    _setup(_conn())
    at = _open(app, "screens/approvals.py")
    shown = " ".join(x.value for x in [*at.text, *at.warning, *at.markdown])
    assert PHONE_COPY in shown and "+82-2-111-2222" in shown and "Kim Roster" in shown


def test_phone_panel_follows_needs_phone_not_tier(app):
    conn = _conn()
    _setup(conn, tier=3, needs_phone=False)  # 위험 신호로 3등급이지만 전화 재확인은 불필요
    at = _open(app, "screens/approvals.py")
    assert not any(c.key and c.key.startswith("phone_") for c in at.checkbox)
    assert not any(PHONE_COPY in x.value for x in [*at.text, *at.warning, *at.markdown])
    conn2 = _conn()
    _proposal(conn2, _mail(conn2), tier=1, needs_phone=True, run_id="r2")  # 1등급이어도 needs_phone이면 보임
    at = _open(app, "screens/approvals.py")
    assert sum(1 for c in at.checkbox if c.key and c.key.startswith("phone_")) == 1


def test_approve_passes_phone_confirmed(app, monkeypatch):
    _, pid = _setup(_conn())
    seen = {}
    monkeypatch.setattr("sr_validator.intake.approve", lambda *a: seen.setdefault("args", a))
    at = _open(app, "screens/approvals.py")
    at.checkbox(key=f"phone_{pid}").check().run()
    next(b for b in at.button if b.key == f"approve_{pid}").click()
    at.run()
    assert seen["args"][1] == pid and seen["args"][3] is not None and seen["args"][4] is True


def test_viewer_no_approve(app):
    _setup(_conn())
    _mail(_conn())
    at = _open(app, "screens/approvals.py", "viewer")
    assert not at.exception
    assert not any(b.key and b.key.startswith(("approve_", "reject_")) for b in at.button)
    at = _open(app, "screens/inbox.py", "viewer")
    assert not any("에이전트 실행" in b.label for b in at.button)


def test_reject_requires_reason(app):
    _, pid = _setup(_conn())
    at = _open(app, "screens/approvals.py")
    next(b for b in at.button if b.key == f"reject_{pid}").click()
    at.run()
    assert at.error and not _conn().execute("SELECT 1 FROM decisions").fetchone()
    at.text_input(key=f"reason_{pid}").set_value("근거 부족").run()
    next(b for b in at.button if b.key == f"reject_{pid}").click()
    at.run()
    assert _conn().execute("SELECT decision FROM decisions").fetchone()[0] == "rejected"


EVIL = "**bold** <script>x</script>"


def test_attacker_subject_rendered_literally(app):
    conn = _conn()
    mid, _ = _setup(conn)
    _mail(conn, subject=EVIL, display_name="[x](http://e)", body=f"{EVIL} body")
    for page in ("screens/inbox.py", "screens/approvals.py"):
        at = _open(app, page)
        assert not at.exception
        md = [m.value for m in at.markdown]
        assert not any("<script>" in v for v in md)  # 마크다운·HTML로는 나가지 않는다
    at = _open(app, "screens/inbox.py")
    at.selectbox[0].select_index(len(store.list_mails(conn)) - 1).run()
    assert any(t.value == f"제목: {EVIL}" for t in at.text)


def test_evidence_highlight_nfkc_and_pii_mask():
    from sr_validator.view import evidence_html
    out = evidence_html("Ｃhange ＨＳ code, call 010-1234-5678 <b>", ["change hs"], {"x"})
    assert "<mark" in out and "***" in out and "<b>" not in out and "&lt;b&gt;" in out


def test_handoff_shows_reason_no_proposals(app):
    conn = _conn()
    mid = _mail(conn)
    with conn:
        store._add_run(conn, {"run_id": "h1", "mail_id": mid, "status": "handoff", "summary": "사람에게 넘김: 단계 한도",
                              "steps": 12})
    at = _open(app, "screens/inbox.py")
    assert "사람에게 넘김: 단계 한도" in "".join(_table(at))


def test_run_log_hides_results_and_labels_audit_rows(app):
    conn = _conn()
    mid, _ = _setup(conn)
    with conn:
        store._add_tool_call(conn, "r1", 1, "extract_attachment", {"a": "x" * 500, "file_b64": "SECRET64"}, True,
                             {"text": "FULL ATTACHMENT"}, None, NOW)
        store._add_tool_call(conn, "r1", 2, "(형식 오류)", {"response": "junk"}, False, None, "형식 오류", NOW)
    at = _open(app, "screens/approvals.py")
    next(b for b in at.button if b.label == "실행 기록 보기").click()
    at.run()  # 실행 기록 화면(⑪)으로 이동
    blob = " ".join(m.value for m in at.markdown if m.value.startswith("<table"))
    assert "extract_attachment" in blob and "감사(형식 오류/반복)" in blob
    assert "SECRET64" not in blob and "FULL ATTACHMENT" not in blob and "x" * 300 not in blob


def test_run_agent_button_uses_injected_runner(app, monkeypatch):
    import json
    from subprocess import CompletedProcess
    monkeypatch.setattr("shutil.which", lambda n: "claude")
    calls = []

    def fake(argv, input=None, **k):
        calls.append(1)
        return CompletedProcess(argv, 0, stdout=json.dumps(
            {"result": json.dumps({"final": {"category": "inquiry", "summary": "ok"}}), "total_cost_usd": 0, "is_error": False}), stderr="")
    monkeypatch.setattr(ui_common, "AGENT_RUNNER", fake)
    _mail(_conn())
    at = _open(app, "screens/inbox.py")
    next(b for b in at.button if "미처리 전부" in b.label).click()
    at.run()
    assert not at.exception and calls
    assert _conn().execute("SELECT status FROM agent_runs").fetchone()[0] == "done"


def _case_proposal(conn, mid, raw, prior):
    cid = store.list_cases(conn)[0].id
    with conn:
        store._add_run(conn, {"run_id": "rc", "mail_id": mid, "status": "done", "steps": 1})
        return store._add_proposal(conn, {
            "run_id": "rc", "mail_id": mid, "case_id": cid, "case_version": store.latest_version(conn, cid).version_no,
            "kind": "case", "tier": 3, "allowed": True, "needs_phone": False,
            "payload": {"raw": raw, "prior_raw": prior, "booking_no": "KB1", "filename": "a.txt", "file_b64": "SECRET64"},
            "gate": {"tier": 3, "reasons": [], "badges": []}}, NOW)


def test_new_version_card_shows_changes(app):
    conn = _conn()
    _case_proposal(conn, _mail(conn), {"consignee": "NEW CO", "hs_code": "1"}, {"consignee": "OLD CO", "hs_code": "1"})
    at = _open(app, "screens/approvals.py")
    shown = "\n".join(t.value for t in at.text)
    assert "새 버전 등록" in " ".join(m.value for m in at.markdown)
    assert "consignee: OLD CO → NEW CO" in shown and "hs_code" not in shown and "SECRET64" not in shown


def test_subject_and_evidence_masked(app):
    conn = _conn()
    with conn:
        store._add_contact(conn, Contact("ALPHA CO", "Kim Roster", "kim@alpha.com", "+82-2-111-2222", "2026-01-01"))
    mid = _mail(conn, subject="call 010-9999-8888 now")
    _proposal(conn, mid, payload={"field": "x", "old_value": "010-9999-8888", "new_value": "010-1111-2222", "evidence": "tel 010-9999-8888"})
    for page in ("screens/approvals.py", "screens/inbox.py"):
        at = _open(app, page)
        blob = " ".join([*(t.value for t in at.text), *(m.value for m in at.markdown),
                         *(s.label for s in at.selectbox), *(o for s in at.selectbox for o in s.options)])
        assert "010-9999-8888" not in blob and "010-1111-2222" not in blob


def test_already_decided_shows_error(app, monkeypatch):
    import sqlite3
    _, pid = _setup(_conn(), needs_phone=False, tier=1)

    def boom(*a):
        raise sqlite3.IntegrityError("UNIQUE")
    monkeypatch.setattr("sr_validator.intake.approve", boom)
    at = _open(app, "screens/approvals.py")
    next(b for b in at.button if b.key == f"approve_{pid}").click()
    at.run()
    assert not at.exception and any("먼저 처리했거나" in e.value for e in at.error)


def test_phone_panel_hidden_when_identity_unverified(app):
    conn = _conn()
    mid = _mail(conn, from_addr="evil@other.example", display_name="Kim")
    _proposal(conn, mid)
    at = _open(app, "screens/approvals.py")
    assert not any(c.key and c.key.startswith("phone_") for c in at.checkbox)
    assert not any(PHONE_COPY in x.value for x in [*at.text, *at.warning, *at.markdown])
    assert any("신원 미확인" in w.value for w in at.warning)


def test_agent_summary_and_gate_reason_masked(app):
    conn = _conn()
    mid = _mail(conn)
    cid = store.list_cases(conn)[0].id
    with conn:
        store._add_run(conn, {"run_id": "rm", "mail_id": mid, "status": "done", "category": "correction",
                              "summary": "연락은 010-9999-8888로", "steps": 1})
        store._add_proposal(conn, {
            "run_id": "rm", "mail_id": mid, "case_id": cid, "case_version": store.latest_version(conn, cid).version_no,
            "kind": "edit", "tier": 2, "allowed": True, "needs_phone": False,
            "payload": {"field": "hs_code", "old_value": "1", "new_value": "2", "evidence": "x"},
            "gate": {"tier": 2, "reasons": ["근거 없는 값: 010-7777-6666"], "badges": []}}, NOW)
    for page in ("screens/approvals.py", "screens/inbox.py"):
        at = _open(app, page)
        blob = " ".join([*(t.value for t in at.text), *(m.value for m in at.markdown)])
        assert "010-9999-8888" not in blob and "010-7777-6666" not in blob


def test_new_version_card_nested_and_case_insensitive(app):
    conn = _conn()
    old = {"Consignee": "OLD CO", "containers": [{"no": "A", "vgm_kg": 1000}], "notify": None}
    new = {"Consignee": "NEW CO", "containers": [{"no": "A", "vgm_kg": 2000}], "notify": "N CO"}
    _case_proposal(conn, _mail(conn), new, old)
    shown = "\n".join(t.value for t in _open(app, "screens/approvals.py").text)
    assert "⚠ Consignee: OLD CO → NEW CO" in shown
    assert "containers[0].vgm_kg: 1000 → 2000" in shown and "notify: (없음) → N CO" in shown


def test_evidence_outside_body_shows_note(app):
    conn = _conn()
    with conn:
        store._add_contact(conn, Contact("ALPHA CO", "Kim Roster", "kim@alpha.com", "+82-2-111-2222", "2026-01-01"))
    mid = _mail(conn, subject="HS update", body="see attached")
    _proposal(conn, mid, tier=2, needs_phone=False,
              payload={"field": "hs_code", "old_value": "1", "new_value": "2", "evidence": "HS CODE 2 per invoice"})
    at = _open(app, "screens/approvals.py")
    assert any("첨부 서류에서 인용" in c.value for c in at.caption)


def test_new_case_card_shows_sensitive_values(app):
    conn = _conn()
    mid = _mail(conn)
    with conn:
        store._add_run(conn, {"run_id": "rn", "mail_id": mid, "status": "done", "steps": 1})
        store._add_proposal(conn, {
            "run_id": "rn", "mail_id": mid, "case_id": None, "case_version": None, "kind": "case", "tier": 3,
            "allowed": True, "needs_phone": True,
            "payload": {"attachment_id": "a", "booking_no": "KB9", "filename": "sr.pdf", "prior_raw": None,
                        "raw": {"booking_no": "KB9", "consignee": "EVIL CO", "hs_code": "1"}},
            "gate": {"tier": 3, "reasons": [], "badges": ["의심"]}}, NOW)
    shown = "\n".join(t.value for t in _open(app, "screens/approvals.py").text)
    assert "⚠ consignee: EVIL CO" in shown and "hs_code" not in shown
