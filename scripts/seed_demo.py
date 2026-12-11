"""데모 DB 채우기. 추출 결과는 extract_demo.py가 만든 실제 Claude 결과만 쓴다."""
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from demo_hash import text_digest
from sr_validator import store
from sr_validator import workflow as wf
from sr_validator.identity import load_contacts
from sr_validator.extract.claude_cli import ExtractionResult
from sr_validator.extract.text import file_to_text
from sr_validator.normalize import to_shipping_request
from sr_validator.pipeline import check_raw
from sr_validator.schema import load_bookings
from sr_validator.store import add_user, connect, get_user

ROOT = Path(__file__).resolve().parent.parent
USERS = [("damdang", "담당자", "김서류"), ("admin", "관리자", "최팀장"), ("viewer", "조회 전용", "정영업")]


def _leaves(v, path=""):
    if isinstance(v, dict):
        for k, x in v.items():
            yield from _leaves(x, f"{path}.{k}" if path else k)
    elif isinstance(v, list):
        for i, x in enumerate(v):
            yield from _leaves(x, f"{path}[{i}]")
    else:
        yield path, v


def _cutoff(i: int, n: int, now: datetime) -> str:
    """Asia/Seoul 현지 'YYYY-MM-DDTHH:MM'. 2시간 이내 2건, 6시간 이내 2건, 내일 다수, 마지막 2건은 어제 마감(완료)."""
    local = now.astimezone(wf.SEOUL)
    if i >= max(n - 2, 4):
        day = (local - timedelta(days=1)).strftime("%Y-%m-%d")
        return f"{day}T{'10:00' if i == max(n - 2, 4) else '16:00'}"
    hours = 1 + i * 0.5 if i < 2 else 4 + i - 2 if i < 4 else 20 + i
    return (now + timedelta(hours=hours)).astimezone(wf.SEOUL).strftime("%Y-%m-%dT%H:%M")


def seed(db_path: Path, demo_dir: Path, now: datetime, mails_dir: Path | None = None,
         cassette: Path | None = None) -> None:
    demo_dir = Path(demo_dir)
    ext_file = demo_dir / "extractions.jsonl"
    if not ext_file.exists():
        raise SystemExit("먼저 scripts/extract_demo.py로 실제 추출을 실행하세요")
    exts = {e["id"]: e for e in map(json.loads, ext_file.read_text(encoding="utf-8").splitlines()) if e}
    truth = [json.loads(x) for x in (demo_dir / "truth.jsonl").read_text(encoding="utf-8").splitlines() if x]
    missing = [t["id"] for t in truth if t["id"] not in exts]
    if missing:
        raise SystemExit(f"추출 결과가 없는 파일이 있습니다: {', '.join(missing)}. extract_demo.py를 다시 실행하세요")
    for t in truth:  # 기존 DB를 지우기 전에 확인
        digest = text_digest(file_to_text(demo_dir / t["file"]))
        if exts[t["id"]].get("text_sha256") != digest:
            raise SystemExit(f"{t['id']}: 추출 결과가 현재 파일 내용과 맞지 않습니다(해시 없음 포함). "
                             "extract_demo.py를 다시 실행하세요")
    db_path = Path(db_path)
    try:
        for suffix in ("", "-wal", "-shm"):
            Path(str(db_path) + suffix).unlink(missing_ok=True)
    except PermissionError:
        raise SystemExit(f"{db_path}가 사용 중입니다. 앱을 먼저 종료하세요") from None
    conn = connect(db_path)
    for name, role, disp in USERS:
        add_user(conn, name, "demo1234", role, disp)
    dam, adm = (get_user(conn, u, "demo1234") for u in ("damdang", "admin"))
    if mails_dir:  # 건 번호가 eval의 새 DB와 같도록 데모 건보다 먼저 넣는다
        seed_mails(conn, Path(mails_dir), now, cassette=cassette)
    bookings = load_bookings(demo_dir / "bookings.csv")
    n, warn_cases = len(truth), 0
    for i, t in enumerate(truth):
        e = exts[t["id"]]
        local = _cutoff(i, n, now)
        bk = {k: replace(b, si_cutoff=local) for k, b in bookings.items()}
        raw = e["raw"]
        text = file_to_text(demo_dir / t["file"])
        pending = wf.Pending(t["file"], Path(t["file"]).suffix.lstrip("."), text,
                             ExtractionResult(raw, e["cost_usd"], e["seconds"]), "claude-cli",
                             check_raw(raw, {})[0].booking_no, None,
                             (demo_dir / t["file"]).read_bytes())
        cid, _ = wf.commit_registration(conn, pending, dam, bk, False, now)
        # 실제 차이(양쪽 모두 정규화해 비교: 정규화 때문에 생기는 가짜 차이 방지)만 '원문 대조' 수정으로 남긴다
        got = dict(_leaves(to_shipping_request(raw).to_dict()))
        for field, want in _leaves(to_shipping_request(t["sr"]).to_dict()):
            if got.get(field) != want:
                try:
                    wf.edit_value(conn, cid, field, "" if want is None else str(want), "원문 대조",
                                  "ai_misread", dam, bookings=bk)
                except ValueError:  # 구조가 달라 수정할 수 없는 항목은 건너뜀(꾸며내지 않음)
                    print(f"{t['id']}: 구조가 달라 수정할 수 없어 건너뜀 - {field}")
        st = wf.review_state(conn, cid, bk)
        warns = [x for x in st.issues if x.severity == "warning"]
        if warns:  # 경고 있는 건 중 1번째, 3번째… 만 확인한다
            if warn_cases % 2 == 0:
                wf.acknowledge(conn, cid, warns[0].code, warns[0].field, "화주 확인: 계측값 정상", dam,
                               bookings=bk)
            warn_cases += 1
        if i % 3 == 0:
            wf.assign(conn, cid, "damdang", adm)  # 나머지는 미배정으로 둔다(배정 시연용)
        if local < now.astimezone(wf.SEOUL).strftime("%Y-%m-%dT%H:%M"):
            try:
                wf.complete(conn, cid, dam, bk)
            except wf.IncompleteError:
                wf.complete(conn, cid, dam, bk, "SI 마감 경과로 강제 완료")


def seed_mails(conn, mails_dir: Path, now: datetime, limit: int = 12, cassette: Path | None = None) -> None:
    """보류(heldout) 메일 일부와 명부. 녹화(cassette)가 있으면 eval과 같은 상태(건·명부)를 깔고 읽기 전용 재생으로 처리 결과를 채운다.
    승인은 하지 않으므로 상태는 녹화 때와 같다. 녹화에 없는 메일은 '녹화 없음'으로 표시하고 계속한다."""
    import functools
    import uuid

    from sr_validator import intake
    from sr_validator.agent import AgentConfig
    from sr_validator.extract.claude_cli import ExtractionResult, extract_with_claude
    from sr_validator.recording import Recorder, ReplayMissError
    mails_dir = Path(mails_dir)
    cassette = Path(cassette) if cassette else ROOT / "data" / "eval" / "cassettes" / "heldout.jsonl"
    replay = cassette.exists()
    bookings = load_bookings(mails_dir / "bookings.csv")
    with conn:
        for c in load_contacts(mails_dir / "contacts.csv"):
            store._add_contact(conn, c)
        if replay:  # 녹화가 없으면 메일·명부만(처리 결과를 꾸며 넣지 않는다)
            for st_ in json.loads((mails_dir / "state.json").read_text(encoding="utf-8")):
                b = bookings[st_["booking_no"]]
                cid = store._create_case(conn, b.booking_no, b.vessel_voyage, b.shipper, b.pol, b.pod, b.si_cutoff)
                store._add_version(conn, cid, "seed.txt", "txt", "", ExtractionResult(st_["raw"], 0.0, 0.0), "seed", now)
        ids = [store._add_mail(conn, {k: m.get(k) for k in ("thread_id", "from_addr", "display_name", "reply_to", "to_addr",
                                                              "subject", "body", "received_at", "attachments")})
               for m in map(json.loads, (mails_dir / "mails.jsonl").read_text(encoding="utf-8").splitlines()[:limit])]
    if not replay:
        return
    runner = Recorder(cassette, "replay")
    for mid in ids:
        try:
            intake.process_mail(conn, mid, bookings, runner, functools.partial(extract_with_claude, runner=runner),
                                AgentConfig(), now, base_dir=mails_dir)
        except ReplayMissError:
            with conn:
                store._add_run(conn, {"run_id": uuid.uuid4().hex, "mail_id": mid, "status": "error", "summary": "녹화 없음",
                                      "steps": 0, "started_at": store.utc_iso(now)})


if __name__ == "__main__":
    seed(ROOT / "data" / "app.db", ROOT / "data" / "demo", datetime.now(UTC), ROOT / "data" / "mails" / "heldout")
    print("데모 DB를 만들었습니다: data/app.db")
