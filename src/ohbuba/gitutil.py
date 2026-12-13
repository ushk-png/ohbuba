"""git 실행은 인터페이스 뒤에 둔다. 커밋 작성자는 건드리지 않는다(사용자의 git 설정을 따름)."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class GitResult:
    rc: int
    out: str
    err: str


class GitRunner(Protocol):
    def run(self, args: list[str], cwd: Path) -> GitResult: ...


class SubprocessGit:
    def run(self, args: list[str], cwd: Path) -> GitResult:
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
        try:
            proc = subprocess.Popen(
                ["git", *args], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
        except FileNotFoundError:
            return GitResult(127, "", "git을 찾을 수 없음")
        try:
            out, err = proc.communicate(timeout=120)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            return GitResult(124, "", "git 명령이 시간 안에 끝나지 않음")
        return GitResult(
            proc.returncode, out.decode("utf-8", errors="replace"), err.decode("utf-8", errors="replace")
        )
