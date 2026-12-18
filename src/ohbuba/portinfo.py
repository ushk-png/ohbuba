"""포트를 누가 쓰는지 설명한다. 다른 프로그램을 종료하지는 않는다."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable

Runner = Callable[[list[str]], str]


def _run(cmd: list[str]) -> str:
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace")
    try:
        text, _ = proc.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        text, _ = proc.communicate()
    return text or ""


def who_uses(port: int, runner: Runner = _run) -> str | None:
    """`이름(pid N)`. 알 수 없으면 None. macOS/Linux의 lsof만 쓰고, 없으면 None(경로 같은 정보는 가져오지 않는다)."""
    if sys.platform == "win32":
        return None
    try:
        out = runner(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-Fpc"])
    except (OSError, subprocess.SubprocessError):
        return None
    pid = name = None
    for line in out.splitlines():
        if line.startswith("p") and pid is None:
            pid = line[1:]
        elif line.startswith("c") and name is None:
            name = line[1:]
    return f"{name or '알 수 없는 프로그램'}(pid {pid})" if pid else None


def explain_busy(wanted: int, actual: int, runner: Runner = _run) -> str:
    user = who_uses(wanted, runner)
    who = f"{user}이(가)" if user else "다른 프로그램이"
    return (f"{wanted}번 포트는 {who} 이미 쓰고 있어 {actual}번으로 켰습니다. OhBuba는 다른 프로그램을 종료하지 않습니다. "
            f"이미 켜 둔 OhBuba라면 `ohbuba service status`로 확인하세요. 원래 포트를 쓰려면 그 프로그램을 직접 끄고 다시 시작하세요.")
