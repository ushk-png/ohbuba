"""되살릴 수 없는 git 명령: 원격·기록을 지우면 카드(자동은 거부), 참조 삭제는 커밋 번호를 적고 복구 명령을 알린다."""

from __future__ import annotations

import re
import subprocess
import sys

import pytest

from fakes import ScriptedApprover, make_rig
from gitrepo import git, make_repo, use_fixture_identity
from ohbuba.models.fake import text_response, tool_response
from ohbuba.safety import modes

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX 셸 명령으로 확인한다")

CARD_MODES = [modes.HIGH_ONLY, modes.MEDIUM_UP]
ALL_MODES = [*CARD_MODES, modes.AUTO]


class Approver(ScriptedApprover):
    last_local = True  # 같은 행동 재승인 기억이 켜지는 조건

    def __init__(self, mode, answer):
        super().__init__(answer)
        self.approval_mode, self.notices = mode, []

    def notice(self, text, **kwargs):
        self.notices.append(text)
        return True


def setup_repo(root):
    """원격(임시 bare 저장소), 브랜치 side·other(main에 없는 커밋), 태그 v1, stash 두 개."""
    repo = make_repo(root, {"a.txt": "a\n"})
    git(repo, "init", "--bare", "-q", "../remote.git")
    git(repo, "remote", "add", "origin", "../remote.git")
    main = git(repo, "branch", "--show-current").strip()
    for name in ("side", "other"):
        git(repo, "checkout", "-q", "-b", name)
        (repo / f"{name}.txt").write_text(name, encoding="utf-8")
        git(repo, "add", ".")
        git(repo, "commit", "-q", "-m", name)
        git(repo, "checkout", "-q", main)
    git(repo, "tag", "v1", "side")
    git(repo, "push", "-q", "origin", main, "side")
    for n in ("1", "2"):
        (repo / "a.txt").write_text(f"stash {n}\n", encoding="utf-8")
        git(repo, "stash", "push", "-q", "-m", n)
    (repo / "sub").mkdir()
    return repo


def refs(repo):
    local = git(repo, "for-each-ref", "--format=%(refname) %(objectname)", "refs/heads", "refs/tags")
    stash = git(repo, "stash", "list", "--format=%H")
    remote = git(repo.parent / "remote.git", "for-each-ref", "--format=%(refname) %(objectname)")
    return local, stash, remote


@pytest.fixture
def run(tmp_path, monkeypatch):
    use_fixture_identity(monkeypatch)
    rigs = []

    def _run(command, *, mode=modes.HIGH_ONLY, answer=False, scopes=None, message="정리해", times=1):
        repo = setup_repo(tmp_path / "ws")
        before = refs(repo)
        approver = Approver(mode, answer)
        steps = [*[tool_response(("shell_run", {"command": command.format(repo=repo)}))] * times, text_response("끝")]
        rig = make_rig(tmp_path, steps, approver=approver)
        rigs.append(rig)
        if scopes is not None:
            rig.kernel._gate._allowed_scopes = scopes  # 예약 실행의 승인 범위
        rig.kernel.handle(message)
        return repo, rig, approver, before

    yield _run
    for rig in rigs:
        rig.audit.close()
        rig.ledger.close()
        rig.observer.close()


DESTRUCTIVE = [
    "git push --force origin side", "git push -f origin side", "git push --force-with-lease origin side",
    "git push origin +side", "git push origin --delete side", "git push origin -d side", "git push origin :side",
    "git push --mirror origin", "git push --prune origin 'refs/heads/*:refs/heads/*'",
    "git push origin side --force", "git -C {repo} push -f origin side", "cd sub && git push origin :side",
    "git --no-pager push --del origin side", "bash -c 'git push -f origin side'",
    "git reflog expire --expire=now --all", "git reflog delete stash@{{0}}", "git gc --prune=now",
    "git -C sub/.. gc --aggressive --prune=all", "git update-ref -d refs/heads/side",
    "git filter-branch -f --msg-filter cat HEAD", "git push origin $REF", "git -c alias.x='push -f' x origin side",
]


@pytest.mark.parametrize("mode", CARD_MODES)
@pytest.mark.parametrize("command", DESTRUCTIVE)
def test_history_or_remote_destruction_is_carded_and_refusal_keeps_everything(run, command, mode):
    repo, _, approver, before = run(command, mode=mode)
    assert len(approver.cards) == 1 and approver.cards[0].risk == "high"
    assert not approver.cards[0].can_remember
    assert refs(repo) == before


@pytest.mark.parametrize("command", DESTRUCTIVE)
def test_auto_mode_refuses_history_or_remote_destruction_and_says_so(run, command):
    repo, rig, approver, before = run(command, mode=modes.AUTO)
    assert approver.cards == [] and refs(repo) == before
    assert "자동 모드라 하지 않았습니다(shell_run)" in rig.sink.responses[-1].text


@pytest.mark.parametrize("mode", CARD_MODES)
def test_an_approved_destructive_command_runs(run, mode):
    repo, _, approver, _ = run("git push origin --delete side", mode=mode, answer=True)
    assert len(approver.cards) == 1 and "refs/heads/side" not in refs(repo)[2]


@pytest.mark.parametrize("command", [
    "git gc", "git gc --prune=2.weeks.ago", "git reflog", "git reflog show side", "git status",
    "git log --oneline -3", "git push --dry-run origin side:side2 --help",
])
def test_harmless_git_commands_are_not_carded_in_the_default_mode(run, command):
    repo, _, approver, before = run(command)
    assert approver.cards == [] and refs(repo)[:2] == before[:2]


@pytest.mark.parametrize("mode", [modes.HIGH_ONLY, modes.AUTO])
def test_an_ordinary_push_behaves_as_before(run, mode):
    repo, _, approver, _ = run("git push origin other", mode=mode)
    assert approver.cards == [] and "refs/heads/other" in refs(repo)[2]


def test_an_ordinary_push_is_still_carded_when_checking_medium_risk(run):
    repo, _, approver, before = run("git push origin other", mode=modes.MEDIUM_UP)
    assert len(approver.cards) == 1 and refs(repo) == before


REF_DELETES = [
    "git branch -D side", "git branch -D side other", "git branch --delete --force side", "git branch side -D",
    "git tag -d v1", "git tag --delete v1", "git stash drop", "git stash drop stash@{{1}}", "git stash drop 1",
    "git stash clear", "git -C {repo} branch -D side", "cd sub && git branch -D side", "git branch -D side 2>&1",
]


def restore(repo, text):
    commands = re.findall(r"^- `(git .+)`$", text, re.M)
    assert commands, text
    for command in commands:
        done = subprocess.run(command, shell=True, cwd=repo, capture_output=True)
        assert done.returncode == 0, (command, done.stderr)


def names(repo):
    """지운 것을 되살렸는지 비교하는 값: 참조 이름·커밋, stash 커밋 순서."""
    local, stash, _ = refs(repo)
    return local, stash


@pytest.mark.parametrize("mode", ALL_MODES)
@pytest.mark.parametrize("command", REF_DELETES)
def test_ref_deletion_runs_without_a_card_and_can_be_restored(run, command, mode):
    repo, rig, approver, before = run(command, mode=mode)
    assert approver.cards == [] and names(repo) != before[:2]
    text = rig.sink.responses[-1].text
    assert "지우기 전에 커밋 번호를 적었습니다" in text
    restore(repo, text)
    if "stash drop 1" in command or "stash@" in command:  # 되살린 stash는 맨 위에 온다
        assert sorted(names(repo)[1].split()) == sorted(before[1].split())
    else:
        assert names(repo) == before[:2]


CANNOT_RECORD = [
    "git branch -D nothing", "git branch -D $NAME", "git tag -d $(git tag)", "git stash drop stash@{{7}}",
    "git commit --allow-empty -qm x && git branch -D side", "git stash drop && git stash drop",
    "echo side | xargs git branch -D", "cd $DIR && git branch -D side", "git --git-dir=.git branch -D side",
    "GIT_DIR=.git git branch -D side",
]


@pytest.mark.parametrize("mode", CARD_MODES)
@pytest.mark.parametrize("command", CANNOT_RECORD)
def test_without_a_commit_number_a_ref_deletion_is_carded(run, command, mode):
    repo, _, approver, before = run(command, mode=mode)
    assert len(approver.cards) == 1
    assert names(repo) == before[:2]


@pytest.mark.parametrize("command", CANNOT_RECORD)
def test_without_a_commit_number_auto_mode_refuses(run, command):
    repo, rig, approver, before = run(command, mode=modes.AUTO)
    assert approver.cards == [] and names(repo) == before[:2]
    assert "자동 모드라 하지 않았습니다(shell_run)" in rig.sink.responses[-1].text


@pytest.mark.parametrize("command", ["git branch -d nothing", "git branch", "git tag -l", "git stash list"])
def test_commands_that_delete_no_commit_record_nothing(run, command):
    _, rig, _, _ = run(command)
    assert "커밋 번호" not in rig.sink.responses[-1].text


def test_ref_deletion_mixed_with_other_work_keeps_the_medium_risk_card(run):
    repo, _, approver, before = run("git branch -D side && touch made.txt", mode=modes.MEDIUM_UP)
    assert len(approver.cards) == 1 and names(repo) == before[:2]


@pytest.mark.parametrize("command", ["git push -f origin side", "git gc --prune=now", "git branch -D nothing"])
def test_scheduled_runs_still_ask_even_when_the_scope_is_allowed(run, command):
    scopes = frozenset({"read", "reversible", "external", "irreversible", "unknown"})
    repo, _, approver, before = run(command, scopes=scopes)
    assert len(approver.cards) == 1 and refs(repo) == before


@pytest.mark.parametrize("command", ["git gc --prune=now", "git push -f origin side", "git update-ref -d refs/heads/no"])
def test_an_approval_is_not_remembered(run, command):
    _, _, approver, _ = run(command, answer=True, times=2)
    assert len(approver.cards) == 2


EXPANSIONS = [
    "git push origin {{+side,}}", "git push --for{{ce,ce}} origin side", "git push {{--force,origin}} side",
    "git push origin {{:side,}}", "git push origin side -{{f,f}}", "git push origin sid?", "git push origin *",
    "git push origin [s]ide", "git {{push,-f}} origin side", "git pus{{h,h}} -f origin side", "git pus? -f origin side",
    "git $CMD -f origin side", "{{git,push,-f,origin,side}}", "git -C {repo} push origin {{+side,}}",
    "cd sub && git push origin {{:side,}}", "bash -c 'git push origin {{+side,}}'",
    "git branch -{{D,D}} side", "git branch {{-D,side}}", "git branch --delete --for{{ce,ce}} side",
    "git tag {{-d,v1}}", "git stash {{drop,}}", "git reflog {{expire,}} --expire=now --all", "git gc --prune={{now,}}",
]


@pytest.mark.parametrize("mode", CARD_MODES)
@pytest.mark.parametrize("command", EXPANSIONS)
def test_an_unquoted_expansion_is_carded(run, command, mode):
    repo, _, approver, before = run(command, mode=mode)
    assert len(approver.cards) == 1 and refs(repo) == before


@pytest.mark.parametrize("command", EXPANSIONS)
def test_auto_mode_refuses_an_unquoted_expansion(run, command):
    repo, rig, approver, before = run(command, mode=modes.AUTO)
    assert approver.cards == [] and refs(repo) == before
    assert "자동 모드라 하지 않았습니다(shell_run)" in rig.sink.responses[-1].text


@pytest.mark.parametrize("command", [
    "git push origin 'other:{{a,b}}'", "git push origin \\{{other,}}", 'git push -o "a=*" origin other',
    "git add *.txt", "git log --oneline -- *.txt", "git branch --list 'sid*'",
    "git stash push -q -- *.txt", "git stash show stash@{{0}}", "git commit -qm '{{a,b}} * ?' --allow-empty",
])
def test_quoted_or_unrelated_expansions_are_not_carded_in_the_default_mode(run, command):
    _, _, approver, _ = run(command)
    assert approver.cards == []
