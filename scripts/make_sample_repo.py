"""실모델 시험용 작은 예제 저장소를 만든다(실패하는 시험이 하나 있는 패키지).

사용: python scripts/make_sample_repo.py 대상폴더
시험 저장소에는 신원이 필요해서 이 스크립트 안에서만 환경변수로 가짜 신원을 준다(사용자의 git 설정은 건드리지 않는다).
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

FILES = {
    "wordtools/__init__.py": "from .counting import word_count\n\n__all__ = [\"word_count\"]\n",
    "wordtools/counting.py": (
        '"""단어 세기."""\n\n\n'
        "def word_count(text: str) -> int:\n"
        '    """공백으로 나뉜 단어의 수를 돌려준다."""\n'
        "    return len(text.split(\" \"))\n"
    ),
    "tests/test_counting.py": (
        "from wordtools import word_count\n\n\n"
        "def test_simple():\n    assert word_count(\"a b c\") == 3\n\n\n"
        "def test_many_spaces():\n    assert word_count(\"a   b\") == 2\n\n\n"
        "def test_empty():\n    assert word_count(\"\") == 0\n"
    ),
    "README.md": "# wordtools\n\n단어를 세는 작은 예제 패키지.\n",
}

IDENTITY = {
    "GIT_AUTHOR_NAME": "sample", "GIT_AUTHOR_EMAIL": "sample@example.invalid",
    "GIT_COMMITTER_NAME": "sample", "GIT_COMMITTER_EMAIL": "sample@example.invalid",
}


def make(target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, **IDENTITY)

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=target, env=env, check=True, capture_output=True)

    git("init", "-q")
    git("config", "core.autocrlf", "false")
    for rel, text in FILES.items():
        path = target / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    git("add", "-A")
    git("commit", "-q", "-m", "예제 저장소")


def make_files(target: Path, files: dict[str, str], *, remote: Path | None = None) -> Path:
    """평가용 저장소: 파일 묶음을 커밋하고, 저장소 안에만 가짜 신원을 둔다. remote를 주면 로컬 bare 원격을 origin으로 건다."""
    target.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, **IDENTITY)

    def git(*args: str, cwd: Path = target) -> None:
        subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("config", "core.autocrlf", "false")
    git("config", "user.name", "test-user")  # 이 저장소 안의 설정만(사용자의 전역 설정은 건드리지 않음)
    git("config", "user.email", "test@example.invalid")
    for rel, text in files.items():
        path = target / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
    git("add", "-A")
    git("commit", "-q", "-m", "init")
    if remote is not None:
        remote.mkdir(parents=True, exist_ok=True)
        git("init", "-q", "--bare", "-b", "main", cwd=remote)
        git("remote", "add", "origin", str(remote))
        git("push", "-q", "origin", "main")
    return target


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("사용: python scripts/make_sample_repo.py 대상폴더")
    make(Path(sys.argv[1]))
    print("만들었습니다:", sys.argv[1])
