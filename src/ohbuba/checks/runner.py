"""테스트와 린트를 자식 프로세스로 돌린다. 판정 자체는 Python 함수가 한다."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from ohbuba.proctree import communicate_bounded, group_kwargs

TIMED_OUT_NOTE = "초 안에 끝나지 않았습니다."  # 시간 초과 문구. 커널은 이 문구로 "검사 못 함"을 가른다


def run_module(module: str, args: list[str], cwd: Path, timeout_sec: int) -> tuple[bool, str]:
    return run_command([sys.executable, "-m", module, *args], cwd, timeout_sec, name=module)


def run_command(argv: list[str], cwd: Path, timeout_sec: int, *, name: str | None = None) -> tuple[bool, str]:
    module = name or Path(argv[0]).name
    try:
        proc = subprocess.Popen(
            argv,
            cwd=cwd,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **group_kwargs(),
        )
    except OSError as exc:
        return False, f"{module}를 실행하지 못했습니다: {type(exc).__name__}"
    done = communicate_bounded(proc, timeout_sec)  # 시간이 넘으면 자손까지 끝낸다(손주가 파이프를 쥐어도 기다리지 않음)
    if done is None:
        return False, f"{module}가 {timeout_sec}{TIMED_OUT_NOTE}"
    out_b, err_b = done
    out = out_b.decode("utf-8", errors="replace")
    err = err_b.decode("utf-8", errors="replace")
    lines = (out + "\n" + err).strip().splitlines()
    summary = "\n".join(lines[-8:]) or f"{module} 종료 코드 {proc.returncode}"
    return proc.returncode == 0, summary
