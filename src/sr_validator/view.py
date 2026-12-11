"""검토 화면용 순수 함수(Streamlit 없음): 행 만들기·정렬·형광펜·mailto."""
import html
import re
import unicodedata
from dataclasses import dataclass
from typing import Literal
from urllib.parse import quote

from sr_validator.gate import mask_pii
from sr_validator.schema import ShippingRequest, get_path
from sr_validator.workflow import ReviewState

Status = Literal["ok", "error", "warning", "fixed", "acked"]
LABELS = {"booking_no": "Booking No.", "vessel_voyage": "Vessel / Voyage", "shipper": "Shipper",
          "consignee": "Consignee", "notify": "Notify Party", "pol": "POL", "pod": "POD",
          "place_of_delivery": "Place of Delivery", "package_unit": "Package Unit",
          "total_packages": "Total Packages", "description": "Description", "hs_code": "HS Code",
          "total_gross_weight_kg": "Total Gross Weight (kg)", "measurement_cbm": "Measurement (CBM)",
          "dangerous_goods": "Dangerous Goods", "un_number": "UN No.", "freight_term": "Freight Term"}
_ORDER = {"error": 0, "warning": 1, "fixed": 2, "acked": 2, "ok": 3}
_COLORS = {"error": "#fcc", "warning": "#fe9", "fixed": "#cfc"}


@dataclass
class Row:
    field: str
    label: str
    value: str
    status: Status
    reason: str
    confidence: float | None = None  # 1단계에서는 항상 None


def fmt(v) -> str:
    """화면 표시용(저장·검증 값은 그대로): 없음 —, 불리언 예/아니오, 숫자는 천 단위 구분·불필요한 .0 제거."""
    if v is None or v == "":
        return "—"
    if isinstance(v, bool):
        return "예" if v else "아니오"
    if isinstance(v, (int, float)):
        return f"{v:,.3f}".rstrip("0").rstrip(".")
    return str(v)


def fmt_container(c) -> str:
    parts = [(c.no, "{}"), (c.type, "{}"), (c.seal_no, "{}"), (c.packages, "{} PKG"),
             (c.gross_weight_kg, "{} kg"), (c.vgm_kg, "VGM {} kg")]
    return " · ".join(t.format(fmt(x)) for x, t in parts if x is not None) or "—"


def fmt_cutoff(s: str) -> str:
    return s.replace("T", " ")


def _under(path: str, field: str) -> bool:
    return path == field or path.startswith(field + ".") or path.startswith(field + "[")


def row_issues(state: ReviewState, field: str) -> list:
    return [i for i in state.issues if _under(i.field, field)]


def build_rows(state: ReviewState, names: dict[str, str] | None = None) -> list[Row]:
    names, sr = names or {}, state.sr
    scalar = {f: (f, LABELS[f], fmt(getattr(sr, f))) for f in LABELS}
    head = [scalar[f] for f in ("booking_no", "vessel_voyage", "shipper", "consignee", "notify",
                                "pol", "pod", "place_of_delivery")]
    cont = [(f"containers[{n}]", f"Container {n + 1}",
             fmt_container(c)) for n, c in enumerate(sr.containers)]
    if any(i.field == "containers" for i in state.issues):  # 컨테이너 수량 등 목록 전체 문제
        cont.insert(0, ("containers", "Containers", f"{len(sr.containers)}개"))
    tail = [v for k, v in scalar.items() if v not in head]  # 서류 순서: 헤더 → 컨테이너 → 화물
    rows = []
    for f, label, value in head + cont + tail:
        iss = row_issues(state, f)
        errs = [i for i in iss if i.severity == "error"]
        warns = [i for i in iss if i.severity == "warning"]
        acked = [i for i in warns if (i.code, i.field) in state.acked]
        edits = [h for k, h in state.edits.items() if _under(k, f)]
        if errs:
            status, reason = "error", " / ".join(i.message for i in errs)
        elif len(acked) < len(warns):
            status, reason = "warning", " / ".join(i.message for i in warns if i not in acked)
        elif acked:
            status = "acked"
            reason = " / ".join(f"{names.get(state.acked[(i.code, i.field)].username, state.acked[(i.code, i.field)].username)} 확인: "
                                f"{state.acked[(i.code, i.field)].reason}" for i in acked)
        elif edits:
            status = "fixed"
            reason = " / ".join(f"{names.get(h.username, h.username)}가 {h.old_value}→{h.new_value} 수정 ({h.reason})"
                                for h in edits)
        else:
            status, reason = "ok", ""
        rows.append(Row(f, label, value, status, reason, None))
    return rows


def sort_rows(rows: list[Row], mode: Literal["problems_first", "document"]) -> list[Row]:
    return sorted(rows, key=lambda r: _ORDER[r.status]) if mode == "problems_first" else list(rows)


def word_re(k: str, exact: bool = False) -> str:
    """값이 글자·숫자로 시작/끝나면 단어 경계에서만 맞춘다(짧은 값이 다른 낱말 속에 걸리지 않게). exact면 대소문자 구분."""
    # shortcut: 점 없는 대문자 라벨(NO OF PKGS 등)에 먼저 걸릴 수 있음, 실서류에서 보이면 라벨 인접 검사로
    p = (r"\b" if k[0].isalnum() else "") + re.escape(k) + (r"\b" if k[-1].isalnum() else "")
    return f"(?-i:{p}(?![.:#]))" if exact else p  # exact: "CONTAINER NO." 같은 라벨 제외


def highlight(text: str, marks: dict[str, Literal["error", "warning", "fixed"]],
              exact: frozenset[str] = frozenset()) -> str:
    esc = {html.escape(k): v for k, v in marks.items() if k}
    out = html.escape(text)
    if not esc:
        return out
    ex = {html.escape(k) for k in exact}
    alt = lambda k: word_re(k, k in ex)  # noqa: E731
    keys = sorted(esc, key=len, reverse=True)  # 매치 글자를 다시 찾지 않고 그룹 번호로 상태를 찾는다(유니코드 대소문자 안전)
    pat = re.compile("|".join(f"(?P<g{i}>{alt(k)})" for i, k in enumerate(keys)), re.I)
    return pat.sub(lambda m: f'<mark style="background:{_COLORS[esc[keys[int(m.lastgroup[1:])]]]}">{m.group(0)}</mark>', out)


@dataclass
class Target:
    key: str
    label: str
    severity: Literal["error", "warning", "fixed", "ok"]
    candidates: tuple[str, ...]
    exact: bool = False  # 대소문자 구분(예/아니오 값: "NO"가 "No."에 걸리지 않게)


def targets(state: ReviewState, rows: list[Row]) -> list[Target]:
    """원문에서 찾을 값. 고친 항목(fixed)은 원문에 남은 옛 값, 나머지는 현재 값(평문·표시 값)."""
    out = []
    for r in rows:
        if r.status == "fixed":
            cands = [h.old_value for k, h in state.edits.items() if _under(k, r.field) and h.old_value]
        elif r.field == "containers":
            cands = []
        elif r.field.startswith("containers"):
            cands = [r.value.split(" · ")[0]]
        else:
            try:
                plain = get_path(state.sr.to_dict(), r.field)  # 원문엔 천 단위 구분 없는 값이 있을 수 있다
            except (KeyError, IndexError, TypeError):
                plain = None
            if isinstance(plain, float) and plain.is_integer():
                plain = int(plain)
            cands = [r.value] + ([str(plain)] if plain is not None and not isinstance(plain, (dict, list)) else [])
        flag = (r.value == "예") - (r.value == "아니오")  # 불리언: 서류엔 YES/NO 같은 짧은 표기로 나온다
        extra = {1: ["YES", "TRUE"], -1: ["NO", "FALSE"]}.get(flag, [])
        cands = tuple(dict.fromkeys([c for c in cands if len(c) >= 3] + extra))
        sev = r.status if r.status in ("error", "warning", "fixed") else "ok"
        if cands:  # 찾을 값이 없는 행은 "못 찾음"으로 세지 않는다
            out.append(Target(r.field, r.label, sev, cands, bool(flag)))
    return out


def exact_for(state: ReviewState, rows: list[Row]) -> frozenset[str]:
    return frozenset(c for t in targets(state, rows) if t.exact for c in t.candidates)


def marks_for(state: ReviewState, rows: list[Row]) -> dict[str, str]:
    """원문에서 찾을 값 → 상태(ok 제외)."""
    return {c: t.severity for t in targets(state, rows) if t.severity != "ok" for c in t.candidates}


def mailto_link(to: str, subject: str, body: str) -> str:
    return f"mailto:{quote(to, safe='@,')}?subject={quote(subject)}&body={quote(body)}"


def evidence_html(text: str, evidences: list[str], allow: set[str]) -> str:
    """메일 글을 NFKC로 정규화한 채 보여 주고(관문이 NFKC로 비교하므로 근거 인용이 여기서도 찾아진다),
    개인정보를 가린 뒤 근거 인용을 형광펜으로 칠한다. 표시 글은 원문과 전각·호환 문자만 다르다. 이스케이프는 highlight가 한다."""
    nf = lambda s: mask_pii(unicodedata.normalize("NFKC", s), allow)  # noqa: E731
    # shortcut: 인용문 속 줄바꿈·연속 공백은 그대로 비교(공백 변형은 못 찾음), 실데이터에서 보이면 \s+로 완화
    return highlight(nf(text), {nf(e).strip(): "warning" for e in evidences if e and nf(e).strip()})
