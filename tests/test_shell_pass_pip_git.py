"""2F-58 PR 4: `pip list·show·freeze`와 작업 폴더 안의 `git add·commit`은 묻지 않는다. 가짜 모델만 쓴다."""

from __future__ import annotations

import subprocess
import sys

import pytest

from fakes import ScriptedApprover, make_rig
from ohbuba.models.fake import text_response, tool_response
from ohbuba.safety import shellrisk

pytestmark = pytest.mark.usefixtures("confirm_high")  # 카드 규칙 시험(지금의 중위험까지 확인)

ALLOWED = [
    "pip list", "pip3 show requests", "python -m pip freeze", "pip list --format=json", "python3 -m pip list --exclude wheel",
    "git add src/a.py", "git add .", "git add -- a.txt b.txt", "git commit -m 'fix: x'", "git commit -am done",
    "git add a.txt && git commit -m x", "pip list | grep requests",
]
ASKED = [
    "pip install requests", "pip uninstall requests", "pip download requests", "python -m pip install -U pip",
    "pip list --outdated", "pip list --log out.txt", "pip --python /x/py list", "./pip list", "PYTHONPATH=x python -m pip list",
    "git commit --amend -m x", "git commit --no-verify -m x", "git commit -m x --author='a <b@c>'", "git commit",
    "git -c user.name=a commit -m x", "git config user.name a", "git push", "git add -A", "git add ../other.txt",
    "git -C /tmp commit -m x", "cd .. && git commit -m x", "cd && git commit -m x", "GIT_DIR=/x git commit -m x",
    "./git commit -m x", "git add ':/x'",
]


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "ws" / ".git").mkdir(parents=True)
    return tmp_path / "ws"


def asked(command, workspace):
    return bool(shellrisk.unvetted(command, shell="sh", workspace=workspace.as_posix(), home=(workspace.parent / "home").as_posix()))


@pytest.mark.parametrize("command", ALLOWED)
def test_these_run_without_a_card(repo, command):
    assert not asked(command, repo)


@pytest.mark.parametrize("command", ASKED)
def test_these_still_ask(repo, command):
    assert asked(command, repo)


@pytest.mark.parametrize("command", ["git add a.txt", "git commit -m x"])
def test_git_records_ask_outside_a_repository(tmp_path, command):
    assert asked(command, tmp_path)


def test_arbitrary_code_handling_is_unchanged(repo):
    assert not asked("python -m pytest", repo) and asked("python3 main.py", repo) and asked("make", repo)


@pytest.mark.parametrize("command", ALLOWED)
def test_the_allowed_commands_raise_no_risk_either(repo, command):
    assert shellrisk.assess(command, shell="sh", workspace=repo.as_posix(), home=(repo.parent / "home").as_posix()) == []


@pytest.mark.skipif(sys.platform == "win32", reason="게이트를 거쳐 실제 셸로 git add를 돌리는 확인은 macOS·Linux에서만 한다")
def test_through_the_gate_git_add_has_no_card_and_amend_does(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    (root / "a.txt").write_text("x\n", encoding="utf-8")
    approver = ScriptedApprover(False)
    rig = make_rig(tmp_path, [tool_response(("shell_run", {"command": "git add a.txt"})),
                              tool_response(("shell_run", {"command": "git commit --amend -m x"})), text_response("끝")],
                   approver=approver, workspace_root=root)
    rig.kernel.handle("정리해 줘")
    assert len(approver.cards) == 1 and "--amend" in str(approver.cards[0])
    staged = subprocess.run(["git", "diff", "--cached", "--name-only"], cwd=root, capture_output=True, text=True, check=True)
    assert staged.stdout.split() == ["a.txt"]


@pytest.mark.parametrize("sub", ["install", "uninstall", "download", "config"])
def test_the_pip_judge_itself_accepts_only_queries(sub):
    """설치는 앞 단계(패키지 설치 판정)에서도 걸리므로, 이 판정 함수만 따로 본다."""
    assert not shellrisk._pip_query(["pip", sub, "requests"])
    assert shellrisk._pip_query(["pip", "show", "requests"])
