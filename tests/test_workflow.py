from functools import partial
from datetime import UTC, datetime, timedelta

import pytest

from sr_validator import workflow as wf
from sr_validator.extract.claude_cli import ExtractionError, ExtractionResult
from sr_validator.extract.text import ScannedPdfError, UnsupportedFileError
from sr_validator.store import (add_user, connect, get_case, get_user, latest_version, list_cases,
                                list_history)

NOW = datetime(2026, 12, 11, 0, 0, tzinfo=UTC)  # 09:00 Asia/Seoul


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path / "a.db")
    add_user(c, "damdang", "pw", "담당자", "담당")
    add_user(c, "admin", "pw", "관리자", "관리")
    add_user(c, "viewer", "pw", "조회 전용", "조회")
    return c


@pytest.fixture
def users(conn):
    return {n: get_user(conn, n, "pw") for n in ("damdang", "admin", "viewer")}


def fake(raw):
    def fake(text):
        return ExtractionResult(raw, 0.01, 1.0)
    return fake


def mkfile(tmp_path, name="a.txt"):
    p = tmp_path / name
    p.write_text("dummy S/R", encoding="utf-8")
    return p


def register(conn, tmp_path, raw, user, bookings, link=False, name="a.txt"):
    p = wf.prepare_registration(mkfile(tmp_path, name), user, extractor=fake(raw), conn=conn)
    return p, wf.commit_registration(conn, p, user, bookings, link=link, now=NOW)


@pytest.fixture
def hs_case(conn, tmp_path, users, clean_sr, bookings):
    raw = {**clean_sr.to_dict(), "hs_code": "0306"}
    _, (cid, _) = register(conn, tmp_path, raw, users["damdang"], bookings)
    return cid, raw


def test_register_new_then_link(conn, tmp_path, users, clean_sr, bookings):
    raw = clean_sr.to_dict()
    p, (cid, v) = register(conn, tmp_path, raw, users["damdang"], bookings)
    assert v == 1 and p.booking_no == "KB0001" and p.existing_case_id is None
    c = get_case(conn, cid)
    assert c.si_cutoff == "2026-12-14T16:00" and c.shipper == "HANBIT TRADING CO., LTD."
    p2 = wf.prepare_registration(mkfile(tmp_path, "b.txt"), users["damdang"], extractor=fake(raw), conn=conn)
    assert p2.existing_case_id == cid
    assert wf.commit_registration(conn, p2, users["damdang"], bookings, link=True, now=NOW) == (cid, 2)
    assert any(h.kind == "new_version" for h in list_history(conn, cid))
    assert get_case(conn, cid).status == "검토 대기"


def test_unknown_booking_creates_case(conn, tmp_path, users, clean_sr, bookings):
    raw = {**clean_sr.to_dict(), "booking_no": "NOPE"}
    _, (cid, _) = register(conn, tmp_path, raw, users["damdang"], bookings)
    st = wf.review_state(conn, cid, bookings)
    assert [i.code for i in st.issues] == ["BOOKING_NOT_FOUND"]
    assert get_case(conn, cid).si_cutoff == "2026-12-12T09:00"  # now + 24h, Seoul local


@pytest.mark.parametrize("exc", [UnsupportedFileError("x"), ScannedPdfError("x"), ExtractionError("x")])
def test_failures_write_nothing(conn, tmp_path, users, exc):
    def boom(text):
        raise exc
    with pytest.raises(type(exc)):
        wf.prepare_registration(mkfile(tmp_path), users["damdang"], extractor=boom, conn=conn)
    with pytest.raises(UnsupportedFileError):
        wf.prepare_registration(tmp_path / "x.docx", users["damdang"], conn=conn)
    assert list_cases(conn) == [] and list_history(conn) == []


def test_edit_overlays_and_revalidates(conn, users, hs_case, bookings):
    cid, _ = hs_case
    assert "HS_FORMAT" in [i.code for i in wf.review_state(conn, cid, bookings).issues]
    st = wf.edit_value(conn, cid, "hs_code", "030617", "화주 전화", "doc_error", users["damdang"],
                       bookings=bookings)
    assert "HS_FORMAT" not in [i.code for i in st.issues]
    assert st.edits["hs_code"].old_value == "0306"
    assert st.raw["hs_code"] == "030617"


def test_edit_rejects_unknown_field(conn, users, hs_case, bookings):
    cid, _ = hs_case
    n = len(list_history(conn, cid))
    for f in ("nope", "containers[9].no"):
        with pytest.raises(ValueError):
            wf.edit_value(conn, cid, f, "x", "r", "doc_error", users["damdang"], bookings=bookings)
    assert len(list_history(conn, cid)) == n


def test_edit_rejects_non_leaf(conn, users, hs_case, bookings):
    cid, _ = hs_case
    n = len(list_history(conn, cid))
    for f in ("containers", "containers[0]"):
        with pytest.raises(ValueError):
            wf.edit_value(conn, cid, f, "x", "r", "doc_error", users["damdang"], bookings=bookings)
    assert len(list_history(conn, cid)) == n


def test_new_case_logs_new_version_and_extractor(conn, hs_case):
    cid, _ = hs_case
    h = list_history(conn, cid)
    assert [(x.kind, x.new_value, x.username) for x in h] == [("new_version", "v1", "damdang")]
    assert latest_version(conn, cid).extractor == "fake"


def test_duplicate_and_mismatched_link(conn, tmp_path, users, hs_case, bookings, clean_sr):
    cid, raw = hs_case
    p = wf.prepare_registration(mkfile(tmp_path, "b.txt"), users["damdang"], extractor=fake(raw), conn=conn)
    with pytest.raises(ValueError, match="이미 등록된 부킹번호"):
        wf.commit_registration(conn, p, users["damdang"], bookings, link=False, now=NOW)
    p.booking_no = "OTHER"
    with pytest.raises(ValueError, match="부킹번호가"):
        wf.commit_registration(conn, p, users["damdang"], bookings, link=True, now=NOW)
    assert len(list_cases(conn)) == 1 and len(list_history(conn)) == 1


def test_commit_rolls_back(conn, tmp_path, users, clean_sr, bookings, monkeypatch):
    p = wf.prepare_registration(mkfile(tmp_path), users["damdang"], extractor=fake(clean_sr.to_dict()), conn=conn)
    def boom(*a, **k):
        raise RuntimeError("fail")
    monkeypatch.setattr(wf, "_add_version", boom)
    with pytest.raises(RuntimeError):
        wf.commit_registration(conn, p, users["damdang"], bookings, link=False, now=NOW)
    assert list_cases(conn) == []


def test_naive_now_rejected(conn, tmp_path, users, clean_sr, bookings):
    p = wf.prepare_registration(mkfile(tmp_path), users["damdang"], extractor=fake(clean_sr.to_dict()), conn=conn)
    with pytest.raises(ValueError):
        wf.commit_registration(conn, p, users["damdang"], bookings, link=False, now=NOW.replace(tzinfo=None))
    with pytest.raises(ValueError):
        wf.time_left(type("C", (), {"si_cutoff": "2026-12-11T09:00"})(), NOW.replace(tzinfo=None))
    assert list_cases(conn) == []


def test_edit_only_applies_to_its_version(conn, tmp_path, users, hs_case, bookings):
    cid, raw = hs_case
    wf.edit_value(conn, cid, "hs_code", "030617", "r", "doc_error", users["damdang"], bookings=bookings)
    p = wf.prepare_registration(mkfile(tmp_path, "b.txt"), users["damdang"], extractor=fake(raw), conn=conn)
    wf.commit_registration(conn, p, users["damdang"], bookings, link=True, now=NOW)
    st = wf.review_state(conn, cid, bookings)
    assert st.version.version_no == 2 and st.raw["hs_code"] == "0306" and st.edits == {}


def _vgm_case(conn, tmp_path, users, clean_sr, bookings):
    raw = clean_sr.to_dict()
    raw["containers"][0]["vgm_kg"] += 5000
    return register(conn, tmp_path, raw, users["damdang"], bookings)[1][0]


def test_ack_warning(conn, tmp_path, users, clean_sr, bookings):
    cid = _vgm_case(conn, tmp_path, users, clean_sr, bookings)
    st = wf.review_state(conn, cid, bookings)
    w = next(i for i in st.issues if i.code == "VGM_MISMATCH")
    assert w in st.unresolved
    st = wf.acknowledge(conn, cid, w.code, w.field, "확인함", users["damdang"], bookings=bookings)
    assert st.unresolved == [] and (w.code, w.field) in st.acked


def test_ack_error_or_absent_rejected(conn, users, hs_case, bookings):
    cid, _ = hs_case
    n = len(list_history(conn, cid))
    for code, f in (("HS_FORMAT", "hs_code"), ("VGM_MISMATCH", "containers[0].vgm_kg")):
        with pytest.raises(ValueError):
            wf.acknowledge(conn, cid, code, f, "r", users["damdang"], bookings=bookings)
    assert len(list_history(conn, cid)) == n


def test_complete_rules(conn, users, hs_case, bookings):
    cid, _ = hs_case
    with pytest.raises(wf.IncompleteError, match="오류 1건·미확인 경고 0건"):
        wf.complete(conn, cid, users["damdang"], bookings)
    assert get_case(conn, cid).status != "완료"
    wf.complete(conn, cid, users["damdang"], bookings, reason="화주 요청")
    h = list_history(conn, cid)[0]
    assert h.kind == "force_complete" and "오류 1건" in h.new_value
    assert get_case(conn, cid).status == "완료"


def test_complete_clean(conn, tmp_path, users, clean_sr, bookings):
    _, (cid, _) = register(conn, tmp_path, clean_sr.to_dict(), users["damdang"], bookings)
    wf.complete(conn, cid, users["damdang"], bookings)
    assert list_history(conn, cid)[0].kind == "complete" and get_case(conn, cid).status == "완료"


def test_assign_and_contact(conn, users, hs_case):
    cid, _ = hs_case
    wf.assign(conn, cid, "admin", users["damdang"])
    assert get_case(conn, cid).assignee == "admin"
    with pytest.raises(ValueError):
        wf.assign(conn, cid, "ghost", users["damdang"])
    wf.assign(conn, cid, None, users["damdang"])
    wf.record_contact(conn, cid, "화주에 전화", users["damdang"])
    assert get_case(conn, cid).status == "화주 확인 중" and get_case(conn, cid).assignee is None
    assert {h.kind for h in list_history(conn, cid)} >= {"assign", "contact"}


def test_viewer_cannot_change(conn, tmp_path, users, hs_case, bookings):
    cid, raw = hs_case
    v = users["viewer"]
    before_h, before_c = list_history(conn), get_case(conn, cid)
    calls = [
        lambda: wf.edit_value(conn, cid, "hs_code", "030617", "r", "doc_error", v, bookings=bookings),
        lambda: wf.acknowledge(conn, cid, "X", "y", "r", v, bookings=bookings),
        lambda: wf.complete(conn, cid, v, bookings, reason="r"),
        lambda: wf.assign(conn, cid, "admin", v),
        lambda: wf.record_contact(conn, cid, "s", v),
        lambda: wf.prepare_registration(mkfile(tmp_path), v, extractor=fake(raw), conn=conn),
        lambda: wf.commit_registration(conn, wf.Pending("a", "txt", "t", ExtractionResult(raw, None, 0), "x", "KB0001", cid),
                                       v, bookings, link=True, now=NOW),
    ]
    for c in calls:
        with pytest.raises(PermissionError, match="권한"):
            c()
    assert list_history(conn) == before_h and get_case(conn, cid) == before_c
    assert len(conn.execute("SELECT 1 FROM versions").fetchall()) == 1


def test_urgency():
    def case(delta, naive=False):
        t = (NOW + delta).astimezone(wf.SEOUL).replace(tzinfo=None)
        return type("C", (), {"si_cutoff": t.isoformat(timespec="minutes")})()
    assert wf.urgency(case(timedelta(hours=1)), NOW) == "red"
    assert wf.urgency(case(timedelta(hours=5)), NOW) == "orange"
    assert wf.urgency(case(timedelta(hours=10)), NOW) == "normal"
    assert wf.urgency(case(timedelta(hours=-1)), NOW) == "past"
    assert wf.time_left(case(timedelta(hours=3)), NOW) == timedelta(hours=3)


def test_time_left_is_seoul_local():
    c = type("C", (), {"si_cutoff": "2026-12-11T09:00"})()  # == NOW in Seoul
    assert wf.time_left(c, NOW) == timedelta(0)


def test_commits_visible_to_new_connection(tmp_path, conn, users, hs_case, bookings):
    cid, _ = hs_case
    wf.edit_value(conn, cid, "hs_code", "030617", "r", "doc_error", users["damdang"], bookings=bookings)
    other = connect(tmp_path / "a.db")
    assert get_case(other, cid).booking_no == "KB0001"
    assert [h.kind for h in list_history(other, cid)] == ["edit", "new_version"]


def test_extractor_name(conn, tmp_path, users, clean_sr):
    raw = clean_sr.to_dict()
    def ext(text, tag=0):
        return ExtractionResult(raw, None, 0.0)
    f = mkfile(tmp_path)
    assert wf.prepare_registration(f, users["damdang"], extractor=partial(ext, tag=1),
                                   conn=conn).extractor == "ext"
    assert wf.prepare_registration(f, users["damdang"], extractor=ext, conn=conn,
                                   extractor_name="x").extractor == "x"


def _completed(conn, users, bookings, hs_case):
    cid, _ = hs_case
    wf.complete(conn, cid, users["damdang"], bookings, "t")
    return cid


@pytest.mark.parametrize("act", ["edit", "ack", "contact"])
def test_completed_case_is_locked(conn, users, bookings, hs_case, act):
    cid = _completed(conn, users, bookings, hs_case)
    n = len(list_history(conn, cid))
    u = users["damdang"]
    call = {"edit": lambda: wf.edit_value(conn, cid, "hs_code", "030617", "r", "ai_misread", u, bookings=bookings),
            "ack": lambda: wf.acknowledge(conn, cid, "X", "hs_code", "r", u, bookings=bookings),
            "contact": lambda: wf.record_contact(conn, cid, "메일", u)}[act]
    with pytest.raises(ValueError, match="완료된 건입니다"):
        call()
    assert len(list_history(conn, cid)) == n and get_case(conn, cid).status == "완료"


def test_booking_no_not_editable(conn, users, bookings, hs_case):
    cid, _ = hs_case
    n = len(list_history(conn, cid))
    with pytest.raises(ValueError):
        wf.edit_value(conn, cid, "booking_no", "KB9999", "r", "doc_error", users["damdang"], bookings=bookings)
    assert len(list_history(conn, cid)) == n


def test_draft_email_requires_contact_permission(conn, users, bookings, hs_case):
    cid, _ = hs_case
    st = wf.review_state(conn, cid, bookings)
    calls = []
    with pytest.raises(PermissionError):
        wf.draft_email_with_claude(users["viewer"], st.sr, st.unresolved, runner=lambda *a, **k: calls.append(1))
    assert not calls


def test_complete_twice_rejected(conn, users, bookings, hs_case):
    cid = _completed(conn, users, bookings, hs_case)
    n = len(list_history(conn, cid))
    with pytest.raises(ValueError, match="완료된 건입니다"):
        wf.complete(conn, cid, users["damdang"], bookings, "again")
    assert len(list_history(conn, cid)) == n


def test_commit_stores_original_bytes(conn, users, bookings, tmp_path):
    from sr_validator.store import get_version_file
    f = tmp_path / "sr.txt"
    f.write_bytes(b"S/R KB0001 \xed\x95\x9c")
    p = wf.prepare_registration(f, users["damdang"], fake({"booking_no": "KB0001"}), conn=conn)
    cid, v = wf.commit_registration(conn, p, users["damdang"], bookings, False, NOW)
    assert get_version_file(conn, cid, v) == ("sr.txt", "txt", b"S/R KB0001 \xed\x95\x9c")


def test_prepare_rejects_over_10mb_before_extractor(conn, users, tmp_path):
    f = tmp_path / "big.txt"
    f.write_bytes(b"x" * (wf.MAX_FILE_BYTES + 1))
    calls = []
    with pytest.raises(ValueError, match=r"파일이 너무 큽니다\(10MB 이하\)"):
        wf.prepare_registration(f, users["damdang"], lambda t: calls.append(t), conn=conn)
    assert calls == []


def test_commit_without_bytes_gives_no_file(conn, users, bookings):
    from sr_validator.store import get_version_file
    p = wf.Pending("a.txt", "txt", "t", ExtractionResult({"booking_no": "KB0001"}, None, 0), "x", "KB0001", None)
    cid, v = wf.commit_registration(conn, p, users["damdang"], bookings, False, NOW)
    assert get_version_file(conn, cid, v) is None
