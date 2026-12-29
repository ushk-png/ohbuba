"""거절 재시도 차단: 파일을 쓰지 않는 리디렉션과 파일 이름 경계."""

from __future__ import annotations

import pytest

from ohbuba.kernel import multi_item


def _call(tool, value):
    return (tool, {"command": value} if tool == "shell_run" else {"path": value})


def _denied(tool, value):
    denied = multi_item.DeniedActions()
    denied.record(*_call(tool, value))
    return denied


def _blocked(denied_tool, denied_value, tool, value, *, strict=False):
    denied = _denied(denied_tool, denied_value)
    if strict:
        carried = multi_item.DeniedActions()
        carried.carry(denied.entries)
        denied = carried
    return denied.match(*_call(tool, value)) is not None


@pytest.mark.parametrize(
    ("denied_command", "tool", "path"),
    [
        ("cat app.py 2>/dev/null", "files_edit", "app.py"),
        ("python3 -m pytest -q calc.py 2>&1", "files_edit", "calc.py"),
        ("pytest -q test_temp.py 2>&1 || python3 test_temp.py 2>&1", "files_edit", "temp.py"),
        ("rm -f old.log 2>&1", "files_delete", "report1.txt"),
    ],
)
def test_denied_check_or_other_target_does_not_block_unrelated_change(denied_command, tool, path):
    assert not _blocked("shell_run", denied_command, tool, path)


@pytest.mark.parametrize(
    "redirect",
    [
        "2>&1",
        "1>&2",
        "2>&10",
        ">&1",
        ">&-",
        "2>&-",
        ">/dev/null",
        "> /dev/null",
        "2>/dev/null",
        "2>> /dev/null",
        "&>/dev/null",
        "&>> /dev/null",
        ">| /dev/null",
        ">& /dev/null",
        "> NUL",
        "2>nul",
        "> $null",
        "2>$null",
        '2> "/dev/null"',
        "> '/dev/null'",
    ],
)
def test_non_file_redirections_are_not_writes(redirect):
    command = f"cat app.py {redirect}"
    assert multi_item._extract_targets("shell_run", {"command": command})[0] == "shell"
    assert not _blocked("shell_run", command, "files_edit", "app.py")


def test_discarded_redirections_are_not_extracted_as_targets():
    kind, targets = multi_item._extract_targets("shell_run", {"command": "rm -f old.log 2>&1 >/dev/null"})
    assert kind == "delete"
    assert "old.log" in targets
    assert "1" not in targets
    assert not any("dev/null" in t for t in targets)


@pytest.mark.parametrize(
    ("denied_tool", "denied_value", "tool", "value"),
    [
        ("files_edit", "app.py", "shell_run", "echo x > app.py"),
        ("files_edit", "app.py", "shell_run", "echo x >>app.py"),
        ("files_edit", "app.py", "shell_run", "sed -i 's/a/b/' app.py"),
        ("files_edit", "app.py", "shell_run", "cp a app.py"),
        ("files_edit", "app.py", "shell_run", "tee app.py"),
        ("shell_run", "echo x > app.py", "files_edit", "app.py"),
        ("files_delete", "app.py", "shell_run", "rm ./src/app.py"),
        ("files_delete", "app.py", "shell_run", 'rm "app.py"'),
        ("files_delete", "app.py", "shell_run", 'python3 -c "os.remove(\'app.py\')"'),
        ("files_delete", "app.py", "shell_run", "rm app.py 2>/dev/null"),
        ("files_delete", "build", "shell_run", "rm -rf build/"),
        ("files_delete", "build", "files_delete", "build/a.txt"),
        ("shell_run", "rm -rf build/", "files_delete", "build/a.txt"),
        ("files_delete", "a", "shell_run", "rm a"),
        ("shell_run", "rm a", "files_delete", "a"),
        ("files_edit", "app.py", "shell_run", "echo x > app.py 2>&1"),
        ("shell_run", "echo x > app.py 2>&1", "files_edit", "app.py"),
        ("shell_run", "echo x 2>/dev/null >>app.py", "files_edit", "app.py"),
        ("files_edit", "app.py", "shell_run", "echo x 2>&1>app.py"),
        ("files_edit", "app.py", "shell_run", "tee app.py > /dev/null"),
        ("files_delete", "app.py", "shell_run", "del src\\app.py"),
        ("files_delete", "src/app.py", "files_delete", "app.py"),
        ("shell_run", "rm src/app.py", "files_delete", "app.py"),
        ("files_edit", "app.py", "shell_run", "cp --target=app.py a"),
    ],
)
@pytest.mark.parametrize("strict", [False, True])
def test_denied_change_still_blocks_same_target(denied_tool, denied_value, tool, value, strict):
    assert _blocked(denied_tool, denied_value, tool, value, strict=strict)


@pytest.mark.parametrize(
    ("command", "path"),
    [
        ("pytest -q test_app.py > app.py", "app.py"),
        ("pytest -q test_app.py >> app.py", "app.py"),
        ("pytest -q test_app.py 2> app.py", "app.py"),
        ("pytest -q test_app.py &> app.py", "app.py"),
        ("pytest -q x > /dev/null-x.py", "/dev/null-x.py"),
        ("pytest -q x > /dev/null.py", "/dev/null.py"),
        ("pytest -q x > /dev/null/app.py", "/dev/null/app.py"),
        ("pytest -q x > NUL.txt", "NUL.txt"),
        ("pytest -q x > $null_x", "$null_x"),
        ("pytest -q x >&1.txt", "1.txt"),
        ("pytest -q x >& app.py", "app.py"),
    ],
)
def test_file_redirections_remain_writes(command, path):
    assert multi_item._extract_targets("shell_run", {"command": command})[0] == "edit"
    assert _blocked("shell_run", command, "files_edit", path)


@pytest.mark.parametrize(
    ("denied_tool", "denied_value", "tool", "value"),
    [
        ("shell_run", "pytest test_temp.py > out.txt", "files_edit", "temp.py"),
        ("files_edit", "temp.py", "shell_run", "echo x > test_temp.py"),
        ("files_delete", "1", "shell_run", "rm report1.txt"),
        ("files_delete", "app.py", "shell_run", "rm app.py.bak"),
        ("files_delete", "app.py", "shell_run", "rm my-app.py"),
        ("files_delete", "app.py", "shell_run", "rm app.pyc"),
        ("files_delete", "build", "files_delete", "rebuild/a.txt"),
        ("shell_run", "rm app.py", "files_delete", "app.py2"),
    ],
)
def test_different_file_names_do_not_match_by_substring(denied_tool, denied_value, tool, value):
    assert not _blocked(denied_tool, denied_value, tool, value)


@pytest.mark.parametrize(
    "command",
    [
        "rm a",
        'rm "a"',
        "rm 'a'",
        "rm dir/a",
        "rm --file=a",
        "rm other;rm a;ls",
        "rm (a)",
        "rm a|cat",
        "rm data a",
    ],
)
def test_short_file_name_matches_at_boundaries(command):
    assert multi_item._target_matches("a", command)


def test_move_push_and_strict_denials_are_unchanged():
    denied = multi_item.DeniedActions()
    entry = denied.record("shell_run", {"command": "mv app.py backup.py 2>&1"})
    assert entry.kind == "move"
    assert entry.raw_command == "mv app.py backup.py 2>&1"
    assert denied.match("files_move", {"moves": [{"src": "app.py", "dst": "other.py"}]}) is not None
    assert denied.match("shell_run", {"command": "mv app.py backup.py 2>&1"}) is None

    push = multi_item.DeniedActions()
    assert push.record("shell_run", {"command": "git push origin main 2>&1"}).kind == "git_push"
    assert push.match("git_push", {"remote": "origin"}) is not None

    original = "cat app.py 2>/dev/null"
    carried = multi_item.DeniedActions()
    first = multi_item.DeniedActions()
    first.record("shell_run", {"command": original})
    carried.carry(first.entries)
    assert carried.match("shell_run", {"command": original}) is not None
    assert first.match("shell_run", {"command": original}) is None
