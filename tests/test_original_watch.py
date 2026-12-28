"""원본이 바뀌었거나 바뀌었을 수 있으면 패치 안내가 "아무것도 바뀌지 않았습니다"라고 하지 않는다."""

from __future__ import annotations

import sys

import pytest

from fakes import ScriptedApprover, make_rig
from gitrepo import make_repo, use_fixture_identity
from ohbuba.models.fake import text_response, tool_response

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX 셸 명령(rm, mv, sed)으로 확인한다")

UNTOUCHED = "원본에는 아무것도 바뀌지 않았습니다"
WARNING = "원본 폴더가 바뀌었거나 바뀌었을 수 있습니다"
FILES = {"a.py": "x = 1\n", "old.txt": "old\n", "b.txt": "b\n"}
EDIT = ("files_edit", {"path": "a.py", "start_line": 1, "end_line": 1, "old_text": "x = 1", "new_text": "x = 2"})


@pytest.fixture
def run(tmp_path, monkeypatch):
    use_fixture_identity(monkeypatch)
    rigs = []

    def _run(*turns):
        repo = make_repo(tmp_path / "ws", FILES)
        steps = []
        for calls in turns:
            steps += [tool_response(c) for c in calls] + [text_response("했습니다")]
        rig = make_rig(tmp_path, steps, approver=ScriptedApprover(True))
        rigs.append(rig)
        for _ in turns:
            rig.kernel.handle("해 줘")
        return repo, [r.text for r in rig.sink.responses]

    yield _run
    for rig in rigs:
        rig.audit.close()
        rig.ledger.close()
        rig.observer.close()


def shell(command):
    return ("shell_run", {"command": command})


@pytest.mark.parametrize(("command", "found"), [
    ("rm old.txt", "old.txt(지워짐)"),
    ("mv old.txt moved.txt", "moved.txt(새로 생김), old.txt(지워짐)"),
    ("echo new > old.txt", "old.txt(바뀜)"),
    ("echo more >> old.txt", "old.txt(바뀜)"),
    ("sed -i.bak s/old/new/ old.txt && rm old.txt.bak", "old.txt(바뀜)"),
    ("cp b.txt old.txt", "old.txt(바뀜)"),
])
def test_command_before_the_worktree_is_reported(run, command, found):
    _, texts = run([shell(command), EDIT])
    assert UNTOUCHED not in texts[0] and WARNING in texts[0]
    assert f"`{command}`" in texts[0] and found in texts[0]


def test_command_before_the_worktree_with_no_visible_change_is_not_asserted(run):
    _, texts = run([shell("touch old.txt"), EDIT])
    assert UNTOUCHED not in texts[0] and "확인할 수 없습니다" in texts[0]


def test_command_from_the_worktree_that_reaches_the_original_is_reported(run, tmp_path):
    _, texts = run([EDIT, shell(f"rm {tmp_path / 'ws' / 'old.txt'}")])
    assert not (tmp_path / "ws" / "old.txt").exists()
    assert UNTOUCHED not in texts[0] and "old.txt(지워짐)" in texts[0]


def test_relative_path_out_of_the_worktree_is_reported(run, tmp_path):
    _, texts = run([EDIT, shell("rm ../../../old.txt")])
    assert not (tmp_path / "ws" / "old.txt").exists()
    assert UNTOUCHED not in texts[0] and "old.txt(지워짐)" in texts[0]


def test_later_run_still_reports_an_earlier_change(run):
    _, texts = run([shell("rm old.txt")], [EDIT])
    assert "변경 패치" not in texts[0]
    assert UNTOUCHED not in texts[1] and "old.txt(지워짐)" in texts[1]


@pytest.mark.parametrize("turn", [
    [EDIT],
    [shell("cat old.txt"), EDIT],  # 읽기 전용
    [EDIT, shell("rm old.txt && echo new > made.txt")],  # 작업 복사본 안에서만
])
def test_untouched_original_keeps_the_sentence(run, turn):
    repo, texts = run(turn)
    assert (repo / "old.txt").read_text(encoding="utf-8") == "old\n"
    assert UNTOUCHED in texts[0] and WARNING not in texts[0]


@pytest.mark.parametrize("command", ["touch ../../../old.txt", "touch {root}/old.txt"])
def test_outward_command_with_no_visible_change_is_not_asserted(run, tmp_path, command):
    _, texts = run([EDIT, shell(command.format(root=tmp_path / "ws"))])
    assert UNTOUCHED not in texts[0] and "확인할 수 없습니다" in texts[0]
