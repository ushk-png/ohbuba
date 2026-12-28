"""git 폴더의 원본에서 지우거나 덮어쓰면 되살릴 수 없는 파일은 실행 전에 백업한다. 백업할 수 없으면 자동이 아닌 한 묻는다."""

from __future__ import annotations

import sys

import pytest

from fakes import ScriptedApprover, make_rig
from gitrepo import make_repo, use_fixture_identity
from ohbuba.config import ohbuba_home
from ohbuba.models.fake import text_response, tool_response
from ohbuba.safety import backup, modes

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX 셸 명령으로 확인한다")

TRACKED = {"a.py": "x = 1\n", "clean.txt": "clean\n", "dirty.txt": "v1\n", "src.txt": "src\n"}
EDIT = ("files_edit", {"path": "a.py", "start_line": 1, "end_line": 1, "old_text": "x = 1", "new_text": "x = 2"})
DIRTY, LOOSE = "v2 커밋 안 함\n", "추적 안 함\n"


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

    def _run(*commands, mode=modes.HIGH_ONLY, answer=False, message="정리해", extra=None, before=()):
        repo = make_repo(tmp_path / "ws", TRACKED)
        (repo / "dirty.txt").write_text(DIRTY, encoding="utf-8")
        (repo / "loose.txt").write_text(LOOSE, encoding="utf-8")
        for name, body in (extra or {}).items():
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text(body, encoding="utf-8")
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
    assert approver.cards == [] and not (ohbuba_home() / "backups").exists()
    assert "백업" not in rig.sink.responses[-1].text


@pytest.mark.parametrize("command", ["rm {repo}/dirty.txt", "rm ../../../dirty.txt", "cd {repo} && rm {repo}/dirty.txt",
                                     "echo n > ../../../dirty.txt"])
def test_from_the_worktree_the_original_is_still_protected(run, command):
    _, rig, approver = run(command, before=[EDIT])
    assert approver.cards == [] and saved(rig, "dirty.txt") == DIRTY


@pytest.mark.parametrize("command", ["rm src.txt", "rm *.txt", "find . -name '*.txt' -delete"])
def test_commands_inside_the_worktree_are_left_alone(run, command):
    repo, rig, approver = run(command, before=[EDIT])
    assert approver.cards == [] and not (ohbuba_home() / "backups").exists()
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
    ("find . -name 'loose*' -delete", {}), ("echo loose.txt | xargs rm", {}), ("git clean -fd", {}),
    ("git reset --hard", {}), ("git checkout -- dirty.txt", {}), ("git restore .", {}),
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


@pytest.mark.parametrize(("command", "extra"), [("rm big.bin", BIG), ("rm $TARGET", {}), ("git clean -fd", {})])
def test_auto_mode_runs_and_says_it_cannot_be_recovered(run, command, extra):
    _, rig, approver = run(command, extra=extra, mode=modes.AUTO)
    assert approver.cards == []
    assert any("백업하지 못한 채 실행합니다" in n for n in approver.notices)
    assert "백업하지 못한 채 실행합니다" in rig.sink.responses[-1].text
