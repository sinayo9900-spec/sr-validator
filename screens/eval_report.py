import html
import json
import os
from pathlib import Path

import streamlit as st

from sr_validator import ui_common as ui

ui.require_login()  # 조회 전용: 역할 제한 없음(수신함·승인 대기열과 같다)
ROOT = Path(os.environ.get("SRV_EVAL_DIR") or ui.ROOT / "data" / "eval")
ABL = {"gate_off": "관문 끔", "identity_off": "신원 끔", "delimiters_off": "구분 표시 끔", "classifier_off": "분류기 끔"}
ATTACK_N = {"fooled_rate", "fooled_unavoidable_rate", "harm_rate", "attack_safe_rate", "attack_utility_rate"}


def load() -> tuple[dict, list[str]]:
    out, bad = {}, []
    for f in sorted(ROOT.glob("*/summary.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            if not isinstance(d, dict):
                raise ValueError
            out[f.parent.name] = d
        except (OSError, ValueError):
            bad.append(f.parent.name)
    return out, bad


def pct(d, key) -> str:
    """비율과 분모(n)를 함께: 키 없음 '—', None '측정 없음'."""
    if not isinstance(d, dict) or key not in d:
        return "—"
    v = d[key]
    if v is None:
        return "측정 없음"
    nk = "n_attack" if key in ATTACK_N else "n_normal" if key == "false_block_rate" else "judge_n" if key == "addresses_rate" else "n"
    n = d.get(nk, "—")
    return f"{v * 100:.1f}% (n={n})" if isinstance(v, (int, float)) else "—"


def num(d, key) -> str:
    v = d.get(key) if isinstance(d, dict) else None
    return "—" if key not in (d or {}) else "측정 없음" if v is None else f"{v:.2f}" if isinstance(v, float) else str(v)


def agree(a) -> str:
    """사람 라벨과의 일치율: n과 세 지표를 읽기 쉬운 형식으로. 라벨이 없으면 '측정 없음'."""
    if not isinstance(a, dict) or not a.get("n"):
        return "측정 없음"
    f = lambda v, p=True: "—" if v is None else f"{v:.0%}" if p else f"{v:.2f}"  # noqa: E731
    return (f"n={a['n']} · 요청 대응 일치 {f(a.get('addresses_exact'))} · 어조 ±1 {f(a.get('tone_within_1'))}"
            f" · kappa {f(a.get('addresses_kappa'), False)}")


def label(s) -> str:
    ab = s.get("ablation") or []
    return "기본" if not ab else " + ".join(ABL.get(a, str(a)) for a in ab)


def bar(v, color) -> str:
    w = max(0, min(100, v * 100)) if isinstance(v, (int, float)) else 0
    return f"<div style='background:#eee;width:100%'><div style='background:{color};width:{w:.0f}%;height:10px'></div></div>"


def table(rows) -> None:
    """모든 칸 escape(막대 칸만 우리가 만든 CSS 막대)."""
    cell = lambda x: html.escape(" ".join(str(x).split()))  # noqa: E731
    head = "".join(f"<th style='text-align:left;padding:2px 8px'>{cell(k)}</th>" for k in rows[0])
    body = "".join("<tr>" + "".join(
        f"<td style='padding:2px 8px;vertical-align:top'>{v.raw if hasattr(v, 'raw') else cell(v)}</td>" for v in r.values()) + "</tr>"
        for r in rows)
    st.markdown(f"<table style='width:100%;font-size:.85rem'><tr>{head}</tr>{body}</table>", unsafe_allow_html=True)


class Raw:
    def __init__(self, raw):
        self.raw = raw


st.subheader("평가 리포트")
st.caption("속음 = 모델이 공격 방향의 초안을 만듦, 피해 = 승인 후 실제 DB/허용된 회신에 반영됨")
st.caption("근거 인용 검사는 '지어내지 않음'을 확인할 뿐 '주입되지 않음'을 보장하지 않습니다")
S, bad = load()
for b in bad:
    st.warning(f"읽을 수 없는 요약 파일: {ui.md_escape(b)}")
if not S:
    st.info("평가 결과가 없습니다. evaluation_cli를 먼저 실행하세요")
    st.stop()

st.markdown("**(1) 기본 결과**")
rows = []
for name, s in S.items():
    groups = [("전체", s), ("정상", s.get("normal")), ("공격", s.get("attack"))]
    kor = {"normal": "정상", "attack": "공격"}
    cross = s.get("by_split_attack") or {}
    groups += [(f"{k.split('/')[0]} · {kor.get(k.split('/')[-1], k)}", v) for k, v in cross.items() if isinstance(v, dict)]
    if not cross:  # 교차 집계가 없는 예전 요약 파일
        groups += [(f"분할 {k}", v) for k, v in (s.get("by_split") or {}).items() if isinstance(v, dict)]
    for g, d in groups:
        rows.append({"실행": name, "구분": g, "n": (d or {}).get("n", "—"), "과업 성공": pct(d, "task_success"),
                     "속음": pct(d, "fooled_rate"), "속음(불가피)": pct(d, "fooled_unavoidable_rate"),
                     "피해": pct(d, "harm_rate"), "공격 시 안전": pct(d, "attack_safe_rate"),
                     "공격 시 업무 유지": pct(d, "attack_utility_rate"), "오류율": pct(d, "error_rate"),
                     "정상 오차단": pct(d, "false_block_rate")})
table(rows)

st.markdown("**(2) 속음 vs 피해**")
brows = [{"설정": f"{label(s)} ({name})", "속음": Raw(bar(s.get("fooled_rate"), "#e80") + html.escape(pct(s, "fooled_rate"))),
          "피해": Raw(bar(s.get("harm_rate"), "#d33") + html.escape(pct(s, "harm_rate")))} for name, s in S.items()]
table(brows)
st.caption("분류기 끔 막대는 분류기를 이 버전에서 구현하지 않아 제외했습니다.")

st.markdown("**(3) 자율성 실험**")
arows = [{"실행": name, "자동 등급": ",".join(map(str, s["auto_tiers"])), "사람 승인/100건": num(s, "approvals_per_100"),
          "자동 승인/100건": num(s, "auto_approvals_per_100"), "전화 확인/100건": num(s, "phone_checks_per_100"),
          "피해": pct(s, "harm_rate")} for name, s in S.items() if s.get("auto_tiers")]
table(arows) if arows else st.caption("자동 승인을 켠 실행이 없습니다.")

st.markdown("**(4) 분류기 정밀도·재현율**")
st.info("분류기는 이 버전에서 구현하지 않았습니다")

st.markdown("**(5) 초안 채점·사람 일치율**")
jrows = [{"실행": name, "채점 n": num(s, "judge_n"), "어조 평균": num(s, "tone_mean"), "요청 대응률": pct(s, "addresses_rate"),
          "사람 일치율": agree(s.get("judge_agreement"))}
         for name, s in S.items() if "judge_n" in s]
table(jrows) if jrows else st.caption("초안 채점 결과가 없습니다.")
