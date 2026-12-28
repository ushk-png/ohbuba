"""git 실행은 인터페이스 뒤에 둔다. 커밋 작성자는 건드리지 않는다(사용자의 git 설정을 따름)."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from ohbuba.proctree import communicate_bounded, group_kwargs


@dataclass(frozen=True)
class GitResult:
    rc: int
    out: str
    err: str


class GitRunner(Protocol):
    def run(self, args: list[str], cwd: Path) -> GitResult: ...


class SubprocessGit:
    def __init__(self, timeout_sec: float = 120) -> None:
        self.timeout_sec = timeout_sec

    def run(self, args: list[str], cwd: Path, *, c_locale: bool = False) -> GitResult:
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
        if c_locale:  # 출력 글을 읽어야 하는 호출(clean -n)은 번역되지 않게
            env["LC_ALL"] = "C"
        try:
            proc = subprocess.Popen(
                # 한글 파일 이름을 8진수로 인용하지 않는다(core.quotepath=false)
                ["git", "-c", "core.quotepath=false", *args], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, **group_kwargs(),
            )
        except FileNotFoundError:
            return GitResult(127, "", "git을 찾을 수 없음")
        done = communicate_bounded(proc, self.timeout_sec)  # 시간이 넘으면 자손(ssh 등)까지 끝낸다
        if done is None:
            return GitResult(124, "", "git 명령이 시간 안에 끝나지 않음")
        out, err = done
        return GitResult(
            proc.returncode, out.decode("utf-8", errors="replace"), err.decode("utf-8", errors="replace")
        )
