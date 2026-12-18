"""시간 제한은 손주 프로세스가 출력 파이프를 쥐고 있어도 지켜진다(점검A 6: checks/runner, gitutil)."""

from __future__ import annotations

import shutil
import sys
import time
from pathlib import Path

import pytest

from ohbuba.checks.runner import run_command
from ohbuba.gitutil import SubprocessGit

MARGIN_SEC = 4.0  # 프로세스 묶음 종료와 정리에 주는 여유(제한 + 여유 안에 돌아와야 한다)
GRANDCHILD_SLEEP_SEC = 20


def _spawner(tmp_path: Path) -> Path:
    """손주(오래 자는 Python)를 띄워 출력 파이프를 물려준 뒤 자기도 오래 자는 스크립트. 셸 도구는 쓰지 않는다."""
    script = tmp_path / "spawn_grandchild.py"
    script.write_text(
        "import subprocess, sys, time\n"
        f"subprocess.Popen([sys.executable, '-c', 'import time; time.sleep({GRANDCHILD_SLEEP_SEC})'])\n"
        "print('started', flush=True)\n"
        f"time.sleep({GRANDCHILD_SLEEP_SEC})\n",
        encoding="utf-8",
    )
    return script


def test_check_command_timeout_is_kept_even_with_a_sleeping_grandchild(tmp_path):
    script = _spawner(tmp_path)
    started = time.monotonic()
    ok, summary = run_command([sys.executable, str(script)], tmp_path, 1, name="손주 시험")
    elapsed = time.monotonic() - started
    assert not ok and "1초 안에 끝나지 않았습니다" in summary
    assert elapsed < 1 + MARGIN_SEC, elapsed


def test_check_command_still_returns_output_when_it_finishes(tmp_path):
    ok, summary = run_command([sys.executable, "-c", "print('끝')"], tmp_path, 30, name="빠른 명령")
    assert ok and "끝" in summary


@pytest.mark.skipif(shutil.which("git") is None, reason="git 없음")
def test_git_timeout_is_kept_even_with_a_sleeping_grandchild(tmp_path):
    script = _spawner(tmp_path)
    python = Path(sys.executable).as_posix()
    alias = f'!"{python}" "{script.as_posix()}"'  # git 별칭이 Python 스크립트를 띄운다(git이 묶음 안에서 손주를 둔다)
    git = SubprocessGit(timeout_sec=1)
    started = time.monotonic()
    result = git.run(["-c", f"alias.hang={alias}", "hang"], tmp_path)
    elapsed = time.monotonic() - started
    assert result.rc == 124 and "시간 안에 끝나지 않음" in result.err
    assert elapsed < 1 + MARGIN_SEC, elapsed
