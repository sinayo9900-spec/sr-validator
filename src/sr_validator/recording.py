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


class Recorder:
    def __init__(self, path: Path, mode: Literal["record", "replay"], inner=subprocess.run):
        self.path, self.mode, self.inner = Path(path), mode, inner
        self._queues: dict[str, list[dict]] = {}
        if mode not in ("record", "replay"):
            raise ValueError(f"mode는 record 또는 replay: {mode!r}")
        if mode == "record":  # 같은 경로에 다시 녹화하면 옛 응답이 먼저 재생되지 않도록 비운다
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text("", encoding="utf-8")
        if mode == "replay" and self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    e = json.loads(line)
                    self._queues.setdefault(e["key"], []).append(e)

    def __call__(self, argv, input="", **kw):
        k = key(list(argv), input)
        if self.mode == "record":
            # shortcut: inner 예외(타임아웃 등)는 기록 안 함(재생 시 ReplayMissError), 평가 세트에 타임아웃 시나리오가 필요하면 예외도 기록
            p = self.inner(argv, input=input, **kw)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"key": k, "stdout": p.stdout, "returncode": p.returncode}, ensure_ascii=False) + "\n")
            return p
        q = self._queues.get(k)
        if not q:
            raise ReplayMissError(f"재녹화 필요: 녹화에 없는 프롬프트 (hash={k[:12]})")
        e = q.pop(0)
        return subprocess.CompletedProcess(argv, e["returncode"], stdout=e["stdout"], stderr="")
