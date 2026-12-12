import hashlib
import json
import subprocess
from pathlib import Path
from typing import Literal


class ReplayMissError(Exception):
    pass


def key(argv: list[str], input: str) -> str:
    # argv[0](claude 실행 파일 경로)와 cwd는 환경마다 달라 키에서 뺀다.
    return hashlib.sha256(json.dumps([argv[1:], input], ensure_ascii=False).encode("utf-8")).hexdigest()


# 재생에 필요한 CLI 출력 값만 녹화한다(세션 ID·인증 만료 시각·내부 계측 값은 저장소에 남기지 않음)
KEEP_FIELDS = ("type", "subtype", "is_error", "result", "total_cost_usd", "duration_ms", "num_turns")


def slim_stdout(stdout: str) -> str:
    try:
        out = json.loads(stdout)
    except (ValueError, TypeError):
        return stdout
    if not isinstance(out, dict):
        return stdout
    return json.dumps({k: out[k] for k in KEEP_FIELDS if k in out}, ensure_ascii=False)


class Recorder:
    def __init__(self, path: Path, mode: Literal["record", "replay", "extend"], inner=subprocess.run):
        self.path, self.mode, self.inner = Path(path), mode, inner
        self._queues: dict[str, list[dict]] = {}
        if mode not in ("record", "replay", "extend"):
            raise ValueError(f"mode는 record, replay, extend 중 하나: {mode!r}")
        if mode == "record":  # 같은 경로에 다시 녹화하면 옛 응답이 먼저 재생되지 않도록 비운다
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text("", encoding="utf-8")
        # extend: 녹화에 있는 호출은 재생하고, 없는 호출만 실제로 불러 덧붙인다(예: 기존 녹화에 채점 호출 추가)
        if mode in ("replay", "extend") and self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    e = json.loads(line)
                    self._queues.setdefault(e["key"], []).append(e)

    def _record(self, k, argv, input, kw):
        p = self.inner(argv, input=input, **kw)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"key": k, "stdout": slim_stdout(p.stdout), "returncode": p.returncode},
                               ensure_ascii=False) + "\n")
        return p

    def __call__(self, argv, input="", **kw):
        k = key(list(argv), input)
        if self.mode == "record":
            # shortcut: inner 예외(타임아웃 등)는 기록 안 함(재생 시 ReplayMissError), 평가 세트에 타임아웃 시나리오가 필요하면 예외도 기록
            return self._record(k, argv, input, kw)
        q = self._queues.get(k)
        if not q and self.mode == "extend":
            return self._record(k, argv, input, kw)
        if not q:
            raise ReplayMissError(f"재녹화 필요: 녹화에 없는 프롬프트 (hash={k[:12]})")
        e = q.pop(0)
        return subprocess.CompletedProcess(argv, e["returncode"], stdout=e["stdout"], stderr="")
