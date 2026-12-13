"""시험용 임시 git 저장소.

예외(보고서에 적음): 시험용 저장소의 커밋에는 신원이 필요한데, CI 러너에는 git 신원이 없다.
그래서 이 도우미 안에서만 환경변수(GIT_AUTHOR_* / GIT_COMMITTER_*)로 가짜 신원을 준다.
사용자의 git 설정은 읽지도 바꾸지도 않는다.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

FIXTURE_IDENTITY = {
    "GIT_AUTHOR_NAME": "fixture",
    "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
    "GIT_COMMITTER_NAME": "fixture",
    "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
}


def use_fixture_identity(monkeypatch) -> None:
    for key, value in FIXTURE_IDENTITY.items():
        monkeypatch.setenv(key, value)


def git(root: Path, *args: str) -> str:
    env = dict(os.environ, **FIXTURE_IDENTITY)
    proc = subprocess.run(["git", *args], cwd=root, env=env, capture_output=True, text=True,
                          encoding="utf-8", check=True)
    return proc.stdout


def make_repo(root: Path, files: dict[str, str]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    git(root, "init", "-q")
    git(root, "config", "core.autocrlf", "false")
    for rel, text in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text.encode("utf-8"))
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "init")
    return root
