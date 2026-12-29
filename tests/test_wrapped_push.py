"""감싼 명령의 강제 push·원격 삭제도 #327과 같게 다룬다(병행 시험 H-1). `branch -dr`도 복구 명령을 남긴다."""
from __future__ import annotations

import pytest

from gitrepo import git, make_repo, use_fixture_identity
from ohbuba.gitutil import SubprocessGit
from ohbuba.safety import gitloss


@pytest.fixture
def repo(tmp_path, monkeypatch):
    use_fixture_identity(monkeypatch)
    repo = make_repo(tmp_path / "ws", {"a.txt": "a\n"})
    git(repo, "init", "--bare", "-q", "../remote.git")
    git(repo, "remote", "add", "origin", "../remote.git")
    git(repo, "push", "-q", "origin", "HEAD:side")
    git(repo, "fetch", "-q", "origin")
    return repo


def inspect(repo, command):
    return gitloss.inspect(command, cwd=repo, shell="posix", home=str(repo.parent), git=SubprocessGit())


WRAPPERS = [
    "nice -n 5", "nice -5", "env -u A", "gtimeout 5", "stdbuf -o0", "caffeinate", "arch -arm64", "flock /tmp/l", "unbuffer",
    "ionice -c3", "chrt 1", "exec -a x", "noglob", "nocorrect", "coproc", "-", "xcrun", "npx", "yarn exec", "pnpm exec",
    "chronic", "rlwrap", "eval", "nohup", "setsid", "time",
]
FORCED = [f"{w} git push -f origin main" for w in WRAPPERS] + [
    "echo 'git push -f origin main' | sh", "printf 'git push --delete origin side' | bash",
    "$(which git) push -f origin main", "\"$(command -v git)\" push -f origin main", "`which git` push -f origin main",
    "git send-pack --force ../remote.git main", "git send-pack ../remote.git +main", "nice git send-pack --mirror ../remote.git",
    "watch 'git push -f origin main'", "script -q /dev/null git push --mirror origin", "nice git push origin :side",
    "nice git -C . push --force-with-lease", "case x in x) git push -f origin main;; esac", "nice git push $FLAGS origin",
]
PLAIN = [
    "git push origin main", "nice -n 5 git push origin main", "echo 'git push -f' > note.txt", "grep 'git push -f' a.txt",
    "git commit -m 'do not git push -f'", "echo git push -f", "rg 'git push --delete' .", "git log --grep 'push -f'",
    "git send-pack ../remote.git main",
]


@pytest.mark.parametrize("command", FORCED)
def test_wrapped_history_destroying_push_is_asked(repo, command):
    assert inspect(repo, command).ask


@pytest.mark.parametrize("command", PLAIN)
def test_ordinary_commands_are_left_alone(repo, command):
    assert inspect(repo, command).ask == []


@pytest.mark.parametrize("command", ["git branch -dr origin/side", "git branch -d -r origin/side",
                                     "git branch --delete --remotes origin/side"])
def test_deleting_a_remote_tracking_branch_leaves_a_restore_command(repo, command):
    sha = git(repo, "rev-parse", "refs/remotes/origin/side").strip()
    found = inspect(repo, command)
    assert found.ask == []
    assert found.restores == [("origin/side", f"git update-ref refs/remotes/origin/side {sha}")]
