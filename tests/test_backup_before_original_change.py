"""git 폴더의 원본에서 지우거나 덮어쓰면 되살릴 수 없는 파일은 실행 전에 백업한다. 백업할 수 없으면 자동이 아닌 한 묻는다."""

from __future__ import annotations

import sys

import pytest

from fakes import ScriptedApprover, make_rig
from gitrepo import git, make_repo, use_fixture_identity
from ohbuba.config import ohbuba_home
from ohbuba.models.fake import text_response, tool_response
from ohbuba.safety import backup, modes

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX 셸 명령으로 확인한다")

TRACKED = {"a.py": "x = 1\n", "clean.txt": "clean\n", "dirty.txt": "v1\n", "src.txt": "src\n"}
EDIT = ("files_edit", {"path": "a.py", "start_line": 1, "end_line": 1, "old_text": "x = 1", "new_text": "x = 2"})
DIRTY, LOOSE = "v2 커밋 안 함\n", "추적 안 함\n"


def targeted():
    """대상을 읽어 따로 담은 백업(셸 명령 전 전체 백업 `-shell`, `-lost`는 뺀다)."""
    base = ohbuba_home() / "backups"
    return [d.name for d in base.glob("*") if "-shell" not in d.name and "-lost" not in d.name] if base.exists() else []


class Approver(ScriptedApprover):
    last_local = True  # 이 컴퓨터의 카드 [허용]: 같은 행동 재승인 기억이 켜지는 조건

    def __init__(self, mode, answer):
        super().__init__(answer)
        self.approval_mode, self.notices = mode, []

    def notice(self, text, **kwargs):
        self.notices.append(text)
        return True


@pytest.fixture
def run(tmp_path, monkeypatch):
    use_fixture_identity(monkeypatch)
    rigs = []

    def _run(*commands, mode=modes.HIGH_ONLY, answer=False, message="정리해", extra=None, before=(), setup=None):
        repo = make_repo(tmp_path / "ws", TRACKED)
        (repo / "dirty.txt").write_text(DIRTY, encoding="utf-8")
        (repo / "loose.txt").write_text(LOOSE, encoding="utf-8")
        for name, body in (extra or {}).items():
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text(body, encoding="utf-8")
        if setup:
            setup(repo)
        calls = [*before, *[("shell_run", {"command": c.format(repo=repo)}) for c in commands]]
        approver = Approver(mode, answer)
        rig = make_rig(tmp_path, [*[tool_response(c) for c in calls], text_response("끝")], approver=approver)
        rigs.append(rig)
        rig.kernel.handle(message)
        return repo, rig, approver

    yield _run
    for rig in rigs:
        rig.audit.close()
        rig.ledger.close()
        rig.observer.close()


def saved(rig, name, number=1):
    sid = rig.session.session_id + ("" if number == 1 else f"-{number}")
    found = list((ohbuba_home() / "backups" / sid).glob(f"*/{name}"))
    return found[0].read_text(encoding="utf-8") if found else None


@pytest.mark.parametrize(("command", "name", "body"), [
    ("rm loose.txt", "loose.txt", LOOSE),
    ("rm -f dirty.txt", "dirty.txt", DIRTY),
    ("rm -- loose.txt && ls", "loose.txt", LOOSE),
    ("rm *.txt", "dirty.txt", DIRTY),
    ("mv src.txt dirty.txt", "dirty.txt", DIRTY),
    ("cp src.txt loose.txt 2>/dev/null", "loose.txt", LOOSE),
    ("echo n > dirty.txt", "dirty.txt", DIRTY),
    ("sed -i.bak s/v2/v3/ dirty.txt", "dirty.txt", DIRTY),
    ("truncate -s 0 loose.txt", "loose.txt", LOOSE),
    ("rm -rf sub", "sub/deep.txt", "깊은 파일\n"),
])
def test_unrecoverable_content_is_backed_up_and_restorable(run, command, name, body):
    repo, rig, approver = run(command, extra={"sub/deep.txt": "깊은 파일\n"})
    assert approver.cards == []
    assert saved(rig, name) == body
    text = rig.sink.responses[-1].text
    assert "백업했습니다" in text and name in text and f"/백업 복원 {rig.session.session_id}" in text
    backup.restore(ohbuba_home(), rig.session.session_id)
    assert (repo / name).read_text(encoding="utf-8") == body


@pytest.mark.parametrize("command", [
    "rm clean.txt", "rm a.py src.txt", "cat loose.txt", "echo x >> loose.txt", "echo x > new.txt", "mv loose.txt moved.txt",
    "rm -rf __pycache__", "rm missing.txt",
])
def test_nothing_to_lose_means_no_backup_and_no_card(run, command):
    _, rig, approver = run(command, extra={"__pycache__/m.pyc": "c"})
    assert approver.cards == [] and not targeted()
    assert "백업" not in rig.sink.responses[-1].text


@pytest.mark.parametrize("command", ["rm {repo}/dirty.txt", "rm ../../../dirty.txt", "cd {repo} && rm {repo}/dirty.txt",
                                     "echo n > ../../../dirty.txt"])
def test_from_the_worktree_the_original_is_still_protected(run, command):
    _, rig, approver = run(command, before=[EDIT])
    assert approver.cards == [] and saved(rig, "dirty.txt") == DIRTY


@pytest.mark.parametrize("command", ["rm src.txt", "rm *.txt", "find . -name '*.txt' -delete"])
def test_commands_inside_the_worktree_are_left_alone(run, command):
    repo, rig, approver = run(command, before=[EDIT])
    assert approver.cards == [] and not targeted()
    assert (repo / "loose.txt").exists()


def test_a_later_different_content_goes_to_the_next_backup_number(run):
    repo, rig, _ = run("echo n > loose.txt", "rm loose.txt")
    assert saved(rig, "loose.txt") == LOOSE and saved(rig, "loose.txt", 2) == "n\n"
    assert f"/백업 복원 {rig.session.session_id}-2" in rig.sink.responses[-1].text
    backup.restore(ohbuba_home(), f"{rig.session.session_id}-2")
    assert (repo / "loose.txt").read_text(encoding="utf-8") == "n\n"


BIG = {"big.bin": "x" * (11 * 1024 * 1024)}
CANNOT = [
    ("rm big.bin", BIG), ("rm .env", {".env": "KEY=가짜\n"}), ("rm $TARGET", {}), ("rm $(echo loose.txt)", {}),
    ("find . -name 'loose*' -delete", {}), ("echo loose.txt | xargs rm", {}),
    ("bash -c 'rm loose.txt'", {}), ("python3 -c \"import os; os.remove('loose.txt')\"", {}),
    ("cd sub && rm x.txt", {"sub/x.txt": "x"}), ("rm -rf .", {}),
]


@pytest.mark.parametrize(("command", "extra"), CANNOT)
def test_without_a_backup_the_default_mode_asks_and_a_refusal_keeps_files(run, command, extra):
    repo, rig, approver = run(command, extra=extra)
    assert len(approver.cards) == 1 and "되살릴 수 없습니다" in approver.cards[0].reasons[0]
    assert approver.cards[0].risk == "high"
    assert (repo / "loose.txt").exists() and (repo / "dirty.txt").read_text(encoding="utf-8") == DIRTY


@pytest.mark.parametrize("message", ["정리해", "rm big.bin 해 줘"])
@pytest.mark.parametrize("mode", [modes.HIGH_ONLY, modes.MEDIUM_UP])
def test_asks_in_both_card_modes_even_when_the_user_named_the_command(run, mode, message):
    repo, _, approver = run("rm big.bin", extra=BIG, mode=mode, message=message)
    assert len(approver.cards) == 1 and (repo / "big.bin").exists()


def test_backup_turned_off_asks(run, monkeypatch):
    monkeypatch.setattr(backup.BackupConfig, "from_raw", classmethod(lambda cls, raw: cls(backup=False)))
    repo, _, approver = run("rm loose.txt")
    assert len(approver.cards) == 1 and (repo / "loose.txt").exists()


@pytest.mark.parametrize("command", ["rm $TARGET", "echo n > .env"])
def test_an_allowed_card_is_not_reused_for_the_same_command(run, command):
    _, rig, approver = run(command, command, answer=True, extra={".env": "KEY=가짜\n"})
    assert len(approver.cards) == 2
    assert "백업하지 못한 채 실행합니다" in rig.sink.responses[-1].text


@pytest.mark.parametrize(("command", "extra"), [("rm big.bin", BIG), ("rm $TARGET", {}), ("find . -name 'loose*' -delete", {})])
def test_auto_mode_runs_and_says_it_cannot_be_recovered(run, command, extra):
    _, rig, approver = run(command, extra=extra, mode=modes.AUTO)
    assert approver.cards == []
    assert any("백업하지 못한 채 실행합니다" in n for n in approver.notices)
    assert "백업하지 못한 채 실행합니다" in rig.sink.responses[-1].text


# ---------------------------------------------------------------- 작업 파일을 버리는 git 명령: 카드 대신 백업
def _exclude(repo, *patterns):
    with (repo / ".git" / "info" / "exclude").open("a", encoding="utf-8") as file:
        file.write("".join(f"{p}\n" for p in patterns))


def _other_branch(repo):
    """지금 파일은 그대로 두고, loose.txt를 커밋한 `other` 브랜치를 만든다."""
    git(repo, "checkout", "-q", "-b", "other")
    git(repo, "add", "loose.txt")
    git(repo, "commit", "-q", "-m", "other", "--", "loose.txt")
    git(repo, "checkout", "-q", "-")
    (repo / "loose.txt").write_text(LOOSE, encoding="utf-8")


@pytest.mark.parametrize(("command", "names"), [
    ("git reset --hard", ["dirty.txt"]),
    ("git restore .", ["dirty.txt"]),
    ("git restore dirty.txt", ["dirty.txt"]),
    ("git restore --source=HEAD -SW dirty.txt", ["dirty.txt"]),
    ("git checkout -- dirty.txt", ["dirty.txt"]),
    ("git checkout dirty.txt", ["dirty.txt"]),
    ("git checkout .", ["dirty.txt"]),
    ("git checkout -qf HEAD", ["dirty.txt"]),
    ("git rm -f dirty.txt", ["dirty.txt"]),
    ("git clean -fd", ["loose.txt", "new/inner.txt"]),
    ("git clean -f loose.txt", ["loose.txt"]),
    ("git reset --hard && git clean -fd", ["dirty.txt", "loose.txt"]),
    ("git -C {repo} reset --hard", ["dirty.txt"]),
])
def test_discarding_git_commands_back_up_and_run_without_a_card(run, command, names):
    repo, rig, approver = run(command, extra={"new/inner.txt": "새 폴더 파일\n"})
    assert approver.cards == []
    bodies = {"dirty.txt": DIRTY, "loose.txt": LOOSE, "new/inner.txt": "새 폴더 파일\n"}
    for name in names:
        assert saved(rig, name) == bodies[name]
    backup.restore(ohbuba_home(), rig.session.session_id)
    for name in names:
        assert (repo / name).read_text(encoding="utf-8") == bodies[name]


@pytest.mark.parametrize(("command", "kept", "left"), [
    ("git clean -fdx", ["loose.txt", "debug.log"], []),
    ("git clean -fdX", ["debug.log"], ["loose.txt"]),
    ("git clean -fd", ["loose.txt"], ["debug.log"]),
    ("git clean -fdx -e loose.txt", ["debug.log"], ["loose.txt"]),
])
def test_clean_backs_up_exactly_what_the_same_options_would_remove(run, command, kept, left):
    repo, rig, approver = run(command, extra={"debug.log": "로그\n"}, setup=lambda r: _exclude(r, "*.log"))
    assert approver.cards == []
    assert all(saved(rig, name) is not None and not (repo / name).exists() for name in kept)
    assert all(saved(rig, name) is None and (repo / name).exists() for name in left)


@pytest.mark.parametrize("command", ["git switch -f other", "git checkout -f other", "git reset --hard other",
                                     "git restore --source=other loose.txt dirty.txt"])
def test_an_untracked_file_the_target_commit_would_overwrite_is_backed_up(run, command):
    def diverge(repo):
        _other_branch(repo)
        (repo / "loose.txt").write_text("새로 쓴 것\n", encoding="utf-8")

    _, rig, approver = run(command, setup=diverge)
    assert approver.cards == [] and saved(rig, "loose.txt") == "새로 쓴 것\n"


@pytest.mark.parametrize("command", [
    "git restore --staged dirty.txt", "git checkout -b topic", "git reset", "git clean -n", "git stash", "git status",
    "git rm --cached -f dirty.txt",
])
def test_git_commands_that_discard_no_working_file_back_up_nothing(run, command):
    repo, _, approver = run(command)
    assert not targeted()
    assert (repo / "loose.txt").exists()


def _staged_then_changed(repo):
    git(repo, "add", "dirty.txt")
    (repo / "dirty.txt").write_text("v3\n", encoding="utf-8")


@pytest.mark.parametrize(("command", "extra", "setup"), [
    ("git add loose.txt && git reset --hard", {}, None),
    ("mv dirty.txt moved.txt && git clean -fd", {}, None),
    ("cd sub && git reset --hard", {"sub/x.txt": "x"}, None),
    ("git -c core.excludesFile=none clean -fd", {}, None),
    ("git clean -ffd", {}, None),
    ("git reset --hard $REV", {}, None),
    ("git reset --hard no-such-commit", {}, None),
    ("git reset --hard", {}, _staged_then_changed),
    ("git clean -fd", {"big.bin": "x" * (11 * 1024 * 1024)}, None),
    ("git clean -fdx", {".env": "KEY=가짜\n"}, None),
])
def test_when_the_discarded_files_cannot_be_saved_exactly_it_still_asks(run, command, extra, setup):
    repo, _, approver = run(command, extra=extra, setup=setup)
    assert len(approver.cards) == 1 and "되살릴 수 없습니다" in approver.cards[0].reasons[0]
    assert (repo / "loose.txt").exists()


def test_a_reset_from_the_worktree_on_the_original_is_backed_up(run):
    _, rig, approver = run("git -C {repo} reset --hard", before=[EDIT])
    assert approver.cards == [] and saved(rig, "dirty.txt") == DIRTY


# ---------------------------------------------------------------- 설치 폴더: 백업 없이 지우고 알린다
INSTALLED = {"node_modules/p/index.js": "js", ".venv/bin/x": "x", "venv/y": "y", "sub/node_modules/z.js": "z"}
REINSTALL = "다시 설치해야 합니다"


@pytest.mark.parametrize(("command", "gone"), [
    ("rm -rf node_modules", "node_modules"), ("rm -rf .venv venv", ".venv"), ("rm -rf sub/node_modules/", "sub/node_modules"),
    ("rm -rf sub", "sub"), ("git clean -fdx -e loose.txt", "node_modules"),
])
def test_untracked_install_folders_are_removed_without_backup_or_card(run, command, gone):
    repo, rig, approver = run(command, extra=INSTALLED)
    assert approver.cards == [] and not (repo / gone).exists()
    assert not targeted()
    assert "백업하지 않고" in rig.sink.responses[-1].text and REINSTALL in rig.sink.responses[-1].text


@pytest.mark.parametrize(("command", "name"), [
    ("rm -rf node_modules2", "node_modules2/a"), ("rm -rf my_venv", "my_venv/a"), ("rm -rf Venv2", "Venv2/a"),
    ("rm -rf node_modules/p", "node_modules/p/index.js"),
])
def test_only_the_exact_folder_name_skips_the_backup(run, command, name):
    _, rig, _ = run(command, extra={**INSTALLED, "node_modules2/a": "a", "my_venv/a": "a", "Venv2/a": "a"})
    assert saved(rig, name) is not None and REINSTALL not in rig.sink.responses[-1].text


def test_an_install_folder_with_a_tracked_file_is_handled_as_usual(run):
    def track(repo):
        git(repo, "add", "venv/y")
        git(repo, "commit", "-q", "-m", "venv", "--", "venv/y")
        (repo / "venv" / "y").write_text("커밋 안 한 수정", encoding="utf-8")

    _, rig, _ = run("rm -rf venv", extra={"venv/y": "y", "venv/z": "z"}, setup=track)
    assert saved(rig, "venv/y") == "커밋 안 한 수정" and saved(rig, "venv/z") == "z"
    assert REINSTALL not in rig.sink.responses[-1].text


@pytest.mark.parametrize(("command", "asks"), [("rm -rf node_modules", 0), ("rm -rf node_modules/", 1)])
def test_a_linked_install_folder_is_not_followed_outside(run, tmp_path, command, asks):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.js").write_text("밖", encoding="utf-8")
    _, rig, approver = run(command, setup=lambda r: (r / "node_modules").symlink_to(outside))
    assert len(approver.cards) == asks and (outside / "keep.js").exists()
    assert REINSTALL not in rig.sink.responses[-1].text


def test_a_prohibited_install_folder_is_still_not_removed(run):
    repo, rig, _ = run("rm -rf node_modules", extra=INSTALLED, message="정리해. node_modules는 지우지 마")
    assert (repo / "node_modules" / "p" / "index.js").exists()
    assert REINSTALL not in rig.sink.responses[-1].text


# ---------------------------------------------------------------- .ohbuba는 작업 복사본만 뺀다
@pytest.mark.parametrize("name", [".ohbuba/tmp/note.txt", ".ohbuba/patches/old.patch"])
def test_other_ohbuba_files_are_backed_up(run, name):
    _, rig, approver = run(f"rm {name}", extra={name: "글\n"}, setup=lambda r: _exclude(r, ".ohbuba/"))
    assert approver.cards == [] and saved(rig, name) == "글\n"


@pytest.mark.parametrize("command", ["rm -rf .ohbuba/worktrees/old", "rm -rf .ohbuba"])
def test_worktree_copies_are_not_backed_up(run, command):
    _, rig, _ = run(command, extra={".ohbuba/worktrees/old/f.txt": "복사본"}, setup=lambda r: _exclude(r, ".ohbuba/"))
    assert saved(rig, ".ohbuba/worktrees/old/f.txt") is None
