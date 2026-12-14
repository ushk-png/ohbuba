"""`ohbuba dev`: 전체(커널, 웹, 설정된 Telegram)를 자식 프로세스로 띄우고 파일이 바뀌면 자동으로 다시 시작한다.

감시 대상은 소스 폴더(웹 정적 파일 포함)와 설정 파일이다. 변경은 `debounce`초 동안 더 바뀌지 않을 때까지 묶어서
한 번만 다시 시작한다. 재시작으로 끊긴 작업은 자식이 내려가면서 표시를 남기고, 다시 켜질 때 사용자에게 알린다.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol, TextIO

from ohbuba.restart import ENV_DEV, request_file

WATCH_SUFFIXES = {".py", ".html", ".js", ".css", ".md", ".txt", ".yaml", ".yml", ".json", ".toml"}
IGNORED_DIRS = {"__pycache__", ".git", ".venv", "node_modules", ".pytest_cache", ".ruff_cache"}
STOP_WAIT_SEC = 10.0


class Proc(Protocol):
    def poll(self) -> int | None: ...
    def terminate(self) -> None: ...
    def kill(self) -> None: ...
    def wait(self, timeout: float | None = None) -> int: ...


Snapshot = dict[str, tuple[int, int]]


def snapshot(roots: list[Path], files: list[Path] = ()) -> Snapshot:  # type: ignore[assignment]
    """파일별 (수정 시각, 크기). 바뀌었는지만 비교한다."""
    out: Snapshot = {}
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in IGNORED_DIRS]
            for name in filenames:
                p = Path(dirpath) / name
                if p.suffix in WATCH_SUFFIXES:
                    _stat(out, p)
    for p in files:
        _stat(out, p)
    return out


def _stat(out: Snapshot, p: Path) -> None:
    try:
        st = p.stat()
    except OSError:
        return
    out[str(p)] = (st.st_mtime_ns, st.st_size)


def changed(old: Snapshot, new: Snapshot) -> list[str]:
    return sorted({*(k for k in new if old.get(k) != new[k]), *(k for k in old if k not in new)})


class Supervisor:
    def __init__(self, spawn: Callable[[], Proc], take_snapshot: Callable[[], Snapshot], out: TextIO, *,
                 request_path: Path | None = None, sleep: Callable[[float], None] = time.sleep,
                 now: Callable[[], float] = time.monotonic, debounce: float = 1.0, interval: float = 0.5,
                 base: Path | None = None) -> None:
        self._spawn = spawn
        self._snap = take_snapshot
        self._out = out
        self._request = request_path
        self._sleep = sleep
        self._now = now
        self.debounce = debounce
        self.interval = interval
        self._base = base
        self.restarts = 0
        self.proc: Proc | None = None

    def _say(self, text: str) -> None:
        self._out.write(f"[dev] {text}\n")
        self._out.flush()

    def _label(self, paths: list[str]) -> str:
        names = []
        for p in paths[:3]:
            try:
                names.append(Path(p).relative_to(self._base).as_posix() if self._base else Path(p).name)
            except ValueError:
                names.append(Path(p).name)
        return ", ".join(names) + (f" 외 {len(paths) - 3}개" if len(paths) > 3 else "")

    def stop_child(self) -> None:
        proc = self.proc
        if proc is None or proc.poll() is not None:
            return
        proc.terminate()  # 자식은 SIGTERM을 받으면 진행 중이던 작업을 끊고 표시를 남긴 뒤 내려간다
        deadline = self._now() + STOP_WAIT_SEC
        while proc.poll() is None and self._now() < deadline:
            self._sleep(0.1)
        if proc.poll() is None:
            self._say("자식 프로세스가 내려가지 않아 강제로 끝냅니다.")
            proc.kill()
            proc.wait(5)

    def _start(self) -> None:
        self.proc = self._spawn()

    def run(self, until: Callable[[], bool] = lambda: False) -> int:
        self._say("파일을 고치면 자동으로 다시 시작합니다. 끝내려면 Ctrl+C")
        self._start()
        prev = self._snap()
        pending_since: float | None = None
        pending: list[str] = []
        exit_reported = False
        try:
            while not until():
                self._sleep(self.interval)
                cur = self._snap()
                diff = changed(prev, cur)
                if diff:
                    pending = sorted({*pending, *diff})
                    pending_since = self._now()
                    prev = cur
                requested = bool(self._request and self._request.exists())
                due = pending_since is not None and self._now() - pending_since >= self.debounce
                code = self.proc.poll() if self.proc else None
                if code is not None and not exit_reported and not (requested or due):
                    exit_reported = True
                    self._say(f"프로세스가 끝났습니다(종료 코드 {code}). 파일을 고치면 다시 시작합니다.")
                if requested or due:
                    if requested and self._request is not None:
                        self._request.unlink(missing_ok=True)
                        reason = "화면의 다시 시작 요청"
                    else:
                        reason = f"변경됨: {self._label(pending)}"
                    self._say(f"{reason} → 다시 시작합니다.")
                    self.stop_child()
                    self._start()
                    self.restarts += 1
                    pending, pending_since, exit_reported = [], None, False
                    prev = self._snap()
        except KeyboardInterrupt:
            pass
        self._say("끕니다.")
        self.stop_child()
        return 0


def child_command(passthrough: list[str], top: list[str]) -> list[str]:
    return [sys.executable, "-m", "ohbuba", *top, "web", *passthrough]


def run_dev(passthrough: list[str], top: list[str], out: TextIO, config_path: Path | None = None,
            home: Path | None = None) -> int:
    import ohbuba
    from ohbuba.config import ohbuba_home

    base = Path(ohbuba.__file__).resolve().parent
    config_file = config_path or ohbuba_home() / "config.yaml"
    request = request_file()
    request.unlink(missing_ok=True)
    env: dict[str, Any] = {**os.environ, ENV_DEV: "1", "OHBUBA_PERSIST_SESSIONS": "1", "PYTHONUNBUFFERED": "1"}

    def spawn() -> Proc:
        return subprocess.Popen(child_command(passthrough, top), env=env)  # type: ignore[return-value]

    sup = Supervisor(spawn, lambda: snapshot([base], [config_file]), out, request_path=request, base=base.parent)

    def on_term(signum: int, frame: Any) -> None:  # `kill`로 끝내도 자식(웹 프로세스)이 남지 않게 같은 정리 경로를 탄다
        raise KeyboardInterrupt

    old = None
    if threading.current_thread() is threading.main_thread() and hasattr(signal, "SIGTERM"):
        old = signal.signal(signal.SIGTERM, on_term)
    try:
        return sup.run()
    finally:
        if old is not None:
            signal.signal(signal.SIGTERM, old)
