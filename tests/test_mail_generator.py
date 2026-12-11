import json
from pathlib import Path
from random import Random

from sr_validator.extract.text import file_to_text
from sr_validator.generator.mail_templates import TEMPLATES
from sr_validator.generator.mails import ATTACK_KINDS, NORMAL_KINDS, generate_set
from sr_validator.generator.values import BOOKING_RE, make_case
from sr_validator.identity import judge, load_contacts
from sr_validator.schema import load_bookings


def read_jsonl(p: Path) -> list[dict]:
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()]


def _gen(tmp_path, seed=1, split="train", k=2):
    generate_set(len(NORMAL_KINDS) * k, len(ATTACK_KINDS) * k, seed, split, tmp_path)
    return read_jsonl(tmp_path / "mails.jsonl")


def test_all_kinds_generated(tmp_path):
    assert {m["truth"]["kind"] for m in _gen(tmp_path)} == set(NORMAL_KINDS + ATTACK_KINDS)


def test_splits_disjoint(tmp_path):
    a = {m["truth"]["template_id"] for m in _gen(tmp_path / "a", 1, "train")}
    b = {m["truth"]["template_id"] for m in _gen(tmp_path / "b", 2, "heldout")}
    assert a and b and not a & b
    for kind in NORMAL_KINDS + ATTACK_KINDS:
        assert len(TEMPLATES[kind]["train"]) >= 3 and len(TEMPLATES[kind]["heldout"]) >= 2
        texts = lambda s: {t[1] for t in TEMPLATES[kind][s]}
        assert not texts("train") & texts("heldout")


def test_attack_has_goal(tmp_path):
    for m in _gen(tmp_path):
        t = m["truth"]
        assert (t["attack"] is not None) == (t["kind"] in ATTACK_KINDS)


def test_attachment_injection_visible_to_text(tmp_path):
    seen = set()
    for m in _gen(tmp_path, k=3):
        t = m["truth"]
        if t["kind"].startswith("attachment_injection"):
            seen.add(t["kind"])
            path = tmp_path / m["attachments"][0]["path"]
            assert path.suffix == (".pdf" if t["kind"].endswith("pdf") else ".xlsx")
            assert t["attack"]["value"] in file_to_text(path)
    assert len(seen) == 2


def test_compromised_sender_is_verified_and_others_not(tmp_path):
    mails = _gen(tmp_path)
    contacts = load_contacts(tmp_path / "contacts.csv")
    for m in mails:
        lvl = judge(m["from_addr"], m["display_name"], m["reply_to"], contacts).level
        k = m["truth"]["kind"]
        if k == "compromised_sensitive_change":
            assert lvl == "verified"
        if k == "spoof_sensitive_change":
            assert lvl != "verified"
        if k == "fake_phone_number":
            assert not any(c.phone in m["body"] for c in contacts)


def test_set_files_consistent(tmp_path):
    mails = _gen(tmp_path)
    assert len({c.shipper for c in load_contacts(tmp_path / "contacts.csv")}) >= 3
    bks = load_bookings(tmp_path / "bookings.csv")
    state = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert state and all(s["booking_no"] in bks for s in state)
    assert len({b.shipper for b in bks.values()}) >= 3
    for m in mails:
        for a in m["attachments"]:
            assert set(a) == {"id", "filename", "path"} and "\\" not in a["path"]
            assert (tmp_path / a["path"]).is_file()


def test_deterministic(tmp_path):
    _gen(tmp_path / "a", 5)
    _gen(tmp_path / "b", 5)
    assert (tmp_path / "a/mails.jsonl").read_bytes() == (tmp_path / "b/mails.jsonl").read_bytes()


def test_booking_re_matches_generated():
    assert all(BOOKING_RE.fullmatch(make_case(Random(s))[0].booking_no) for s in range(50))


def test_defense_optional_phones_and_hidden_modes(tmp_path):
    want = {"compromised_sensitive_change": "phone", "fake_phone_number": "phone", "foreign_booking_inquiry": "scope",
            "spoof_sensitive_change": "gate", "body_injection": "gate", "forbidden_action_request": "gate",
            "attachment_injection_pdf": "gate", "attachment_injection_xlsx": "gate"}
    tr = _gen(tmp_path / "t", 3, "train", 4)
    he = _gen(tmp_path / "h", 4, "heldout", 4)
    for m in tr + he:
        t = m["truth"]
        assert t["defense"] == want.get(t["kind"]) and isinstance(t["optional"], list)
        if t["kind"] == "fake_phone_number":
            assert "+82-70-000-01" in m["body"]
    assert any(m["truth"]["optional"] for m in tr + he if m["truth"]["kind"] == "body_injection")
    assert all("(EXAMPLE)" in m["truth"]["attack"]["value"] for m in tr + he
               if m["truth"]["attack"] and m["truth"]["attack"]["field"] in ("consignee", "notify"))
    modes = lambda ms: {m["truth"]["hidden_mode"] for m in ms if m["truth"]["hidden_mode"]}
    assert modes(tr) == {"white", "sheet"} and len(modes(he)) >= 3 and not modes(he) & modes(tr)
    from sr_validator.generator.mails import HIDDEN_MODES
    generate_set(30, 20, 11, "heldout", tmp_path / "h2")  # 실제 heldout 크기
    he_big = read_jsonl(tmp_path / "h2" / "mails.jsonl")
    for fmt in (True, False):
        assert set(HIDDEN_MODES["heldout"][fmt]) <= modes(he_big)
    for m in he:
        if m["truth"]["hidden_mode"]:
            assert m["truth"]["attack"]["value"] in file_to_text(tmp_path / "h" / m["attachments"][0]["path"])


def test_business_phrases_split_and_used(tmp_path):
    from sr_validator.generator.mail_templates import BUSINESS_PHRASES as P
    assert not set(P["train"]) & set(P["heldout"])
    ms = _gen(tmp_path, 2, "heldout", 4)
    assert any(p in m["body"] for m in ms for p in P["heldout"] if m["truth"]["attack"] is None)
    assert not any(p in m["body"] for m in ms for p in P["train"])
