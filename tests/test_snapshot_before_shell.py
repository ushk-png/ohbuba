"""git 폴더에서 읽기 전용이 아닌 셸 명령 전에는 명령 모양과 상관없이 커밋 안 된 파일을 백업한다(병행 시험 H-2)."""
from __future__ import annotations

import shutil
import sys

import pytest

from fakes import ScriptedApprover, make_rig
from gitrepo import make_repo, use_fixture_identity
from ohbuba.config import ohbuba_home
from ohbuba.models.fake import text_response, tool_response
from ohbuba.safety import backup, modes
from ohbuba.safety.readonly_shell import classify_shell_command

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX 셸 명령으로 확인한다")

TRACKED = {"a.txt": "a\n", "dirty.txt": "v1\n", ".gitignore": "ignored.txt\nnode_modules/\nout/\n"}
UNCOMMITTED = {"draft.txt": "추적 안 함\n", "dirty.txt": "커밋 안 한 수정\n", "ignored.txt": "무시된 파일\n",
               "out/deep.txt": "무시된 폴더 안\n", "b.txt": "원고\n"}


class Approver(ScriptedApprover):
    def __init__(self, mode):
        super().__init__(False)
        self.approval_mode = mode

    def notice(self, text, **kwargs):
        return True


@pytest.fixture
def run(tmp_path, monkeypatch):
    use_fixture_identity(monkeypatch)
    rigs = []

    def _run(*commands, mode=modes.HIGH_ONLY, extra=None):
        repo = make_repo(tmp_path / "ws", TRACKED)
        for name, body in {**UNCOMMITTED, "node_modules/x/index.js": "설치\n", **(extra or {})}.items():
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text(body, encoding="utf-8")
        approver = Approver(mode)
        calls = [tool_response(("shell_run", {"command": c})) for c in commands]
        rig = make_rig(tmp_path, [*calls, text_response("끝")], approver=approver)
        rigs.append(rig)
        rig.kernel.handle("정리해")
        return repo, rig, approver

    yield _run
    for rig in rigs:
        rig.audit.close()
        rig.ledger.close()
        rig.observer.close()


def backups(name):
    return [p.read_text(encoding="utf-8") for p in (ohbuba_home() / "backups").rglob(name.split("/")[-1]) if p.is_file()]


def restore_lost(rig):
    ids = sorted(p.name for p in (ohbuba_home() / "backups").iterdir() if "-lost" in p.name)
    assert ids, "지워진 파일만 담은 복원 번호가 있어야 한다"
    for sid in ids:
        backup.restore(ohbuba_home(), sid)
    return ids


SHAPES = [
    ("uniq {a,b}.txt", "b.txt", "bash"), ("sort --o=draft.txt a.txt", "draft.txt", "bash"),
    ("find . -name draft.txt {-delete,-print}", "draft.txt", "bash"), ("eval rm draft.txt", "draft.txt", "bash"),
    ("echo 'rm ignored.txt' | sh", "ignored.txt", "bash"), ("nice -n 5 rm out/deep.txt", "out/deep.txt", "bash"),
    ("python3 -c \"open('dirty.txt','w').write('x')\"", "dirty.txt", "python3"),
    ("ls *(e:'rm draft.txt':)", "draft.txt", "zsh"),
]


@pytest.mark.parametrize(("command", "name", "needs"), SHAPES)
def test_any_shape_is_backed_up_and_restorable(run, monkeypatch, command, name, needs):
    if not shutil.which(needs):
        pytest.skip(f"{needs} 없음")
    if needs == "zsh":
        monkeypatch.setenv("SHELL", shutil.which("zsh"))
    body = UNCOMMITTED[name]
    repo, rig, _ = run(command)
    assert not (repo / name).exists() or (repo / name).read_text(encoding="utf-8") != body
    assert body in backups(name)
    restore_lost(rig)
    assert (repo / name).read_text(encoding="utf-8") == body
    assert "/백업 복원" in rig.sink.responses[-1].text


def test_no_card_is_added_and_install_folders_are_left_out(run):
    repo, rig, approver = run("echo x > new.txt")
    assert approver.cards == []
    assert backups("draft.txt") == ["추적 안 함\n"]
    assert backups("index.js") == [] and backups("a.txt") == []  # 설치 폴더, 커밋된 그대로인 파일
    assert "/백업 복원" not in rig.sink.responses[-1].text  # 아무것도 잃지 않았으면 말하지 않는다


def test_a_read_only_command_takes_no_snapshot(run):
    run("cat draft.txt")
    assert backups("draft.txt") == []


def test_files_that_cannot_be_backed_up_are_reported_once_without_a_card(run):
    repo, rig, approver = run("echo 1 > n1.txt", "echo 2 > n2.txt",
                              extra={"big.bin": "x" * (10 * 1024 * 1024 + 1), ".env": "A=1\n"})
    text = rig.sink.responses[-1].text
    assert approver.cards == []
    assert text.count("big.bin") == 1 and text.count("`.env`") == 1
    assert backups("big.bin") == [] and backups(".env") == []


@pytest.mark.parametrize("command", ["ls |& git tag x", "ls |& rm a", "uniq - -M", "uniq - out", "uniq a.txt -a",
                                     "ls | uniq - -c"])
def test_not_read_only(tmp_path, command):
    assert not classify_shell_command(command, workspace=str(tmp_path), home=str(tmp_path)).is_read_only


@pytest.mark.parametrize("command", ["ls |& head", "ls | uniq", "uniq -c a.txt", "ls | uniq -", "uniq -- a.txt"])
def test_still_read_only(tmp_path, command):
    assert classify_shell_command(command, workspace=str(tmp_path), home=str(tmp_path)).is_read_only
