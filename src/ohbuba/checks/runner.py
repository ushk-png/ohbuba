"""테스트와 린트를 자식 프로세스로 돌린다. 판정 자체는 Python 함수가 한다."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from ohbuba.proctree import communicate_bounded, group_kwargs

TIMED_OUT_NOTE = "초 안에 끝나지 않았습니다."  # 시간 초과 문구. 커널은 이 문구로 "검사 못 함"을 가른다


def _child_env() -> dict[str, str]:
    """자식 파이썬의 표준 출력을 UTF-8로 맞춘다. 출력은 UTF-8로 풀기 때문이다(한국어 Windows 기본은 cp949).

    A2 4.1.4: 검사 명령도 어부바가 실행하므로 비밀·어부바 설정 변수를 뺀 깨끗한 환경을 쓴다."""
    from ohbuba.tools.shell_run import clean_env

    return {**clean_env(os.environ), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"}


def run_module(module: str, args: list[str], cwd: Path, timeout_sec: int) -> tuple[bool, str]:
    return run_command([sys.executable, "-m", module, *args], cwd, timeout_sec, name=module)


def run_command(argv: list[str], cwd: Path, timeout_sec: int, *, name: str | None = None) -> tuple[bool, str]:
    module = name or Path(argv[0]).name
    try:
        proc = subprocess.Popen(
            argv,
            cwd=cwd,
            env=_child_env(),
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


def run_module_full(module: str, args: list[str], cwd: Path, timeout_sec: int) -> tuple[int | None, str]:
    """(종료 코드, 출력 전체). 실행하지 못했거나 시간이 넘으면 종료 코드는 None이고 출력 자리에 이유가 온다."""
    try:
        proc = subprocess.Popen(
            [sys.executable, "-m", module, *args],
            cwd=cwd,
            env=_child_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **group_kwargs(),
        )
    except OSError as exc:
        return None, f"{module}를 실행하지 못했습니다: {type(exc).__name__}"
    done = communicate_bounded(proc, timeout_sec)
    if done is None:
        return None, f"{module}가 {timeout_sec}{TIMED_OUT_NOTE}"
    out_b, err_b = done
    return proc.returncode, out_b.decode("utf-8", errors="replace") + "\n" + err_b.decode("utf-8", errors="replace")
