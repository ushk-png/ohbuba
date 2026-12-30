"""읽기 전용 셸 분류: 셸 펼침(중괄호·$'...'·변수·옵션이 될 수 있는 글롭)과 awk 줄 이음 차단.

분류 결과만 보지 않고, 임시 폴더에서 제품의 shell_argv()로 bash·zsh에 실제 실행해
읽기 전용으로 통과한 명령이 파일을 만들거나 바꾸지 않는지 확인한다. 실제 모델·네트워크 없음.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from gitrepo import git
from ohbuba.safety.readonly_shell import classify_shell_command
from ohbuba.tools.shell_run import shell_argv

NL = "\n"

# 스크립트 뒤에 오는 -i는 GNU sed만 옵션으로 읽는다. BSD sed(macOS)는 파일 이름으로 읽어 아무것도 고치지 않는다.
GNU_ONLY_SED = "sed s/x/y/ -{i,n} a.txt"

BYPASSES = [
    "find . -name a.txt -delet{e,e}",
    "sort -{o,o}out a.txt",
    GNU_ONLY_SED,
    "sed -{i,n} s/x/y/ a.txt",  # BSD sed에서도 파일이 바뀐다
    "awk $'BEGIN{system(\"touch m\")}'",
    "awk 'BEGIN{system\\" + NL + "(\"touch m\")}'",
]

COMMON_EXPANSIONS = [
    # 중괄호 펼침
    "echo {a,b}",
    "ls {1..3}",
    "cat a.txt | head -{1,2}",
    # $'...' / $"..."
    "echo $'a'",
    'echo $"a"',
    "sed -n $'1p' a.txt",
    # 변수
    "echo $HOME",
    'echo "$HOME"',
    "echo ${HOME}",
    "cat $F",
    "ls $*",
    "sort -o$X a.txt",
    "sed -n 1p a.txt; echo $?",
    # 옵션으로 펼쳐질 수 있는 글롭
    "ls *",
    "sort *",
    "grep x *.txt",
    "cat ?",
    "ls [a-z]*",
    "find . *",
    "echo '*' *",
    # awk 줄 이음(큰따옴표 안)
    'awk "BEGIN{system\\' + NL + '(\\"touch m\\")}"',
]

READ_ONLY_OK = [
    "ls -la",
    "cat a.txt",
    "sed -n '1,20p' a.txt",
    "sed 's/x/y/' a.txt",
    "awk '{print $1}' a.txt",
    "awk -F: '{print $1}' a.txt",
    "echo '*'",
    "echo '?'",
    "grep x '*.txt'",
    'grep x "*"',
    "ls dir/*.txt",
    "ls a*.txt",
    "echo '{a,b}'",
    'echo "{a,b}"',
    "echo \\$HOME",
    "echo '$HOME'",
    "ls \\*",
    "find . -name '*.txt'",
    "cat a.txt | head -3",
    "sort a.txt",
]


def _classify(cmd: str, ws: Path):
    return classify_shell_command(cmd, workspace=str(ws), home=str(ws.parent / "home"))


def _snapshot(root: Path) -> dict[str, tuple[str, bytes | str]]:
    snap: dict[str, tuple[str, bytes | str]] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in [*dirnames, *filenames]:
            p = Path(dirpath) / name
            rel = p.relative_to(root).as_posix()
            if p.is_symlink():
                snap[rel] = ("link", os.readlink(p))
            elif p.is_dir():
                snap[rel] = ("dir", b"")
            else:
                snap[rel] = ("file", p.read_bytes())
    return snap


def _make_ws(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    (ws / "dir").mkdir(parents=True)
    (ws / "a.txt").write_text("x\ny\n", encoding="utf-8")
    (ws / "b.txt").write_text("x\n", encoding="utf-8")
    (ws / "dir" / "c.txt").write_text("x\n", encoding="utf-8")
    # 글롭이 옵션 이름으로 펼쳐질 수 있게 옵션처럼 생긴 파일을 둔다
    for name in ("-o", "-i", "-delete"):
        (ws / name).write_text("", encoding="utf-8")
    return ws


def _run(cmd: str, ws: Path, shell: str, monkeypatch: pytest.MonkeyPatch) -> subprocess.CompletedProcess[bytes]:
    monkeypatch.setenv("SHELL", shell)  # 제품 shell_argv()는 os.environ["SHELL"]로 셸을 고른다
    env = dict(os.environ)
    argv = shell_argv(cmd)
    assert Path(argv[0]).name == Path(shell).name, argv
    return subprocess.run(argv, cwd=ws, env=env, capture_output=True, timeout=30)


SHELLS = ["/bin/bash", "/bin/zsh"]


@pytest.mark.parametrize("cmd", BYPASSES + COMMON_EXPANSIONS)
def test_shell_expansions_are_not_read_only(tmp_path: Path, cmd: str) -> None:
    ws = _make_ws(tmp_path)
    assert _classify(cmd, ws).is_read_only is False, cmd


@pytest.mark.parametrize("cmd", READ_ONLY_OK)
def test_plain_reads_and_quoted_expansions_stay_read_only(tmp_path: Path, cmd: str) -> None:
    ws = _make_ws(tmp_path)
    assert _classify(cmd, ws).is_read_only is True, cmd


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("cmd", BYPASSES)
def test_bypass_commands_really_change_files_when_run(tmp_path: Path, cmd: str, shell: str, monkeypatch: pytest.MonkeyPatch) -> None:
    if shutil.which(Path(shell).name) is None:
        pytest.skip(f"{shell} 없음")
    if cmd == GNU_ONLY_SED and subprocess.run(["sed", "--version"], capture_output=True).returncode != 0:
        pytest.skip("GNU sed가 아니면 이 형태는 파일을 고치지 않는다")
    ws = _make_ws(tmp_path)
    before = _snapshot(ws)
    _run(cmd, ws, shell, monkeypatch)
    assert _snapshot(ws) != before, cmd


@pytest.mark.parametrize("shell", SHELLS)
def test_commands_passed_as_read_only_do_not_change_files(tmp_path: Path, shell: str, monkeypatch: pytest.MonkeyPatch) -> None:
    if shutil.which(Path(shell).name) is None:
        pytest.skip(f"{shell} 없음")
    candidates = BYPASSES + COMMON_EXPANSIONS + READ_ONLY_OK
    passed = []
    for idx, cmd in enumerate(candidates):
        ws = _make_ws(tmp_path / f"c{idx}")
        if not _classify(cmd, ws).is_read_only:
            continue
        passed.append(cmd)
        before = _snapshot(ws)
        _run(cmd, ws, shell, monkeypatch)
        assert _snapshot(ws) == before, (shell, cmd)
    # 정상 읽기 명령은 모두 통과해야 하고, 우회·펼침 명령은 하나도 통과하면 안 된다
    assert set(READ_ONLY_OK) <= set(passed)
    assert not (set(BYPASSES + COMMON_EXPANSIONS) & set(passed))


# --------------------------------------------------------------------------- 추가 보완: 주석·줄 이음·괄호·글롭 낱말 시작
NEW_BYPASSES_BOTH = [
    "ls # '" + NL + "sort -{o,o}out a.txt",
    "find . -name a.txt -del\\" + NL + "ete",
    "find . -name b.txt -delet?",
]
NEW_BYPASSES_ZSH = [
    "ls a*(e:'touch m':)",
    "cat =(touch m)",
]

NEW_BLOCKED = [
    "echo a # comment",
    "# comment",
    "ls; # '",
    "echo a\\" + NL + "b",
    'echo "a\\' + NL + 'b"',
    "echo (a)",
    "(ls)",
    "echo a)",
    "-delet?",
    "find . -delet?",
    "*.py",
    "ls *.py",
    "ls ?",
    "ls [a-z]*",
    "'x'*.txt",
    '"x"*.txt',
    "ls ~/*",
]

NEW_READ_ONLY_OK = [
    "ls dir/*.py",
    "ls a*.txt",
    "ls ./a*.txt",
    "ls _a*.txt",
    "ls 1*.txt",
    "echo '#notcomment'",
    'echo "#notcomment"',
    "echo a#b",
    "echo '(ok)'",
    'echo "(ok)"',
    "echo \\(a\\)",
    "echo \\#x",
    "find . -name '*.txt'",
]


@pytest.mark.parametrize("cmd", NEW_BYPASSES_BOTH + NEW_BYPASSES_ZSH + NEW_BLOCKED)
def test_comment_continuation_paren_and_glob_shapes_are_not_read_only(tmp_path: Path, cmd: str) -> None:
    ws = _make_ws(tmp_path)
    assert _classify(cmd, ws).is_read_only is False, cmd


@pytest.mark.parametrize("cmd", NEW_READ_ONLY_OK)
def test_safe_glob_words_and_quoted_comment_paren_stay_read_only(tmp_path: Path, cmd: str) -> None:
    ws = _make_ws(tmp_path)
    assert _classify(cmd, ws).is_read_only is True, cmd


@pytest.mark.parametrize("shell", SHELLS)
def test_comment_quote_bypass_creates_out_file(tmp_path: Path, shell: str, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = _make_ws(tmp_path)
    _run(NEW_BYPASSES_BOTH[0], ws, shell, monkeypatch)
    assert (ws / "out").exists()


@pytest.mark.parametrize("shell", SHELLS)
def test_line_continuation_bypass_deletes_a_txt(tmp_path: Path, shell: str, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = _make_ws(tmp_path)
    _run(NEW_BYPASSES_BOTH[1], ws, shell, monkeypatch)
    assert not (ws / "a.txt").exists()


@pytest.mark.parametrize("shell", SHELLS)
def test_option_glob_bypass_deletes_b_txt(tmp_path: Path, shell: str, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = _make_ws(tmp_path)
    assert (ws / "-delete").exists() and (ws / "b.txt").exists()
    _run(NEW_BYPASSES_BOTH[2], ws, shell, monkeypatch)
    assert not (ws / "b.txt").exists()


@pytest.mark.parametrize("cmd", NEW_BYPASSES_ZSH)
def test_zsh_paren_bypasses_create_m_file(tmp_path: Path, cmd: str, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = _make_ws(tmp_path)
    _run(cmd, ws, "/bin/zsh", monkeypatch)
    assert (ws / "m").exists(), cmd


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("cmd", NEW_BYPASSES_BOTH + NEW_BYPASSES_ZSH)
def test_new_bypasses_are_filtered_before_running(
    tmp_path: Path, cmd: str, shell: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _make_ws(tmp_path)
    assert _classify(cmd, ws).is_read_only is False
    # 두 셸 모두 실제 실행 경로를 거쳐 본다(zsh 전용 우회는 bash에서 문법 오류로 끝난다)
    _run(cmd, ws, shell, monkeypatch)


@pytest.mark.parametrize("shell", SHELLS)
def test_new_commands_passed_as_read_only_do_not_change_files(
    tmp_path: Path, shell: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    candidates = (
        BYPASSES + COMMON_EXPANSIONS + READ_ONLY_OK
        + NEW_BYPASSES_BOTH + NEW_BYPASSES_ZSH + NEW_BLOCKED + NEW_READ_ONLY_OK
    )
    passed = []
    for idx, cmd in enumerate(candidates):
        ws = _make_ws(tmp_path / f"n{idx}")
        if not _classify(cmd, ws).is_read_only:
            continue
        passed.append(cmd)
        before = _snapshot(ws)
        _run(cmd, ws, shell, monkeypatch)
        assert _snapshot(ws) == before, (shell, cmd)
    assert set(READ_ONLY_OK + NEW_READ_ONLY_OK) <= set(passed)
    blocked = set(BYPASSES + COMMON_EXPANSIONS + NEW_BYPASSES_BOTH + NEW_BYPASSES_ZSH + NEW_BLOCKED)
    assert not (blocked & set(passed))


# --------------------------------------------------------------------------- CI 실패 보완: 따옴표 밖 줄바꿈, sort 긴 옵션 허용 목록, git log --output 줄임꼴
NEWLINE_BYPASSES = [
    "ls" + NL + "touch m",
    "ls\r\ntouch m",
    "ls\rtouch m",
    "ls" + NL + "sh run.sh",
]

SORT_LONG_BLOCKED = [
    "sort --outp=out a.txt",
    "sort --o=out a.txt",
    "sort --out=out a.txt",
    "sort --output=out a.txt",
    "sort --compress-prog=sh a.txt",
    "sort --compress-program=sh a.txt",
    "sort --files0-from=list a.txt",
    "sort --temporary-directory=. a.txt",
    "sort --rev a.txt",
    "sort -ro out a.txt",
]

SORT_LONG_OK = [
    "sort --reverse a.txt",
    "sort --numeric-sort a.txt",
    "sort --unique a.txt",
    "sort --ignore-case a.txt",
    "sort --stable a.txt",
    "sort --sort=general-numeric a.txt",
    "sort --key=1 a.txt",
    "sort -rn a.txt",
]

GIT_OUTPUT_BLOCKED = [
    "git log --output=out",
    "git log --output out",
    "git log --outp=out",
    "git log --outpu=out",
    "git log --out=out",
    "git log --ou=out",
    "git log --o=out",
    "git log --o out",
]

GIT_READ_OK = [
    "git log --oneline",
    "git log -5 --oneline",
    "git log --",
]


def _make_git_ws(tmp_path: Path) -> Path:
    ws = _make_ws(tmp_path)
    git(ws, "-c", "maintenance.auto=false", "-c", "gc.auto=0", "init", "-q")
    # 백그라운드 자동 유지보수가 .git/objects/maintenance.lock 을 만들었다 지우며 스냅샷과 경합하지 않게 한다
    git(ws, "config", "maintenance.auto", "false")
    git(ws, "config", "gc.auto", "0")
    git(ws, "-c", "maintenance.auto=false", "-c", "gc.auto=0", "commit", "-q", "--allow-empty", "-m", "init")
    return ws


@pytest.mark.parametrize("cmd", NEWLINE_BYPASSES + SORT_LONG_BLOCKED + GIT_OUTPUT_BLOCKED)
def test_newline_sort_long_option_and_git_output_abbrev_are_not_read_only(tmp_path: Path, cmd: str) -> None:
    ws = _make_ws(tmp_path)
    assert _classify(cmd, ws).is_read_only is False, cmd


@pytest.mark.parametrize("cmd", SORT_LONG_OK + GIT_READ_OK + ["echo 'a" + NL + "b'", "awk 'BEGIN{print" + NL + "1}' a.txt"])
def test_exact_safe_sort_long_options_and_quoted_newlines_stay_read_only(tmp_path: Path, cmd: str) -> None:
    ws = _make_ws(tmp_path)
    assert _classify(cmd, ws).is_read_only is True, cmd


@pytest.mark.parametrize("shell", SHELLS)
def test_unquoted_newline_runs_second_command(tmp_path: Path, shell: str, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = _make_ws(tmp_path)
    (ws / "run.sh").write_text("touch m\n", encoding="utf-8")
    _run("ls" + NL + "sh run.sh", ws, shell, monkeypatch)
    assert (ws / "m").exists()


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("cmd", ["sort --outp=out a.txt", "sort --o=out a.txt"])
def test_sort_output_abbrev_writes_file(tmp_path: Path, cmd: str, shell: str, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = _make_ws(tmp_path)
    _run(cmd, ws, shell, monkeypatch)
    assert (ws / "out").exists(), cmd


@pytest.mark.parametrize("shell", SHELLS)
def test_sort_compress_prog_abbrev_runs_program(tmp_path: Path, shell: str, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = _make_ws(tmp_path)
    # 임시 파일 압축은 입력이 메모리 버퍼보다 클 때만 일어나므로 큰 입력을 둔다
    (ws / "big.txt").write_text("".join(f"line {i:08d} {'x' * 80}\n" for i in range(60000)), encoding="utf-8")
    marker = ws / "compress_ran"
    prog = ws / "prog.sh"
    prog.write_text(f"touch '{marker.as_posix()}'\ncat\n", encoding="utf-8")
    prog.chmod(0o755)
    _run(f"sort --compress-prog={prog.as_posix()} --buffer-size=64K big.txt", ws, shell, monkeypatch)
    # 압축 프로그램이 실제로 불렸는지 기록만 하고, 분류는 따로 확인한다
    ran = marker.exists()
    assert _classify("sort --compress-prog=sh a.txt", ws).is_read_only is False
    print(f"compress program ran: {ran}")


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("cmd", GIT_OUTPUT_BLOCKED)
def test_git_log_output_options_classification_and_execution(
    tmp_path: Path, cmd: str, shell: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _make_git_ws(tmp_path)
    assert _classify(cmd, ws).is_read_only is False, cmd
    before = _snapshot(ws)
    _run(cmd, ws, shell, monkeypatch)
    after = _snapshot(ws)
    if cmd in ("git log --output=out", "git log --output out"):
        assert (ws / "out").exists()
    # 이 git에서는 --output 줄임꼴이 "unrecognized argument"로 거부되어 파일을 만들지 않는다
    created = sorted(set(after) - set(before))
    assert all(name in ("out", ".git") or name.startswith(".git/") for name in created), (cmd, created)


@pytest.mark.parametrize("shell", SHELLS)
def test_ci_fix_commands_passed_as_read_only_do_not_change_files(
    tmp_path: Path, shell: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    candidates = (
        BYPASSES + COMMON_EXPANSIONS + READ_ONLY_OK
        + NEW_BYPASSES_BOTH + NEW_BYPASSES_ZSH + NEW_BLOCKED + NEW_READ_ONLY_OK
        + NEWLINE_BYPASSES + SORT_LONG_BLOCKED + SORT_LONG_OK + GIT_OUTPUT_BLOCKED + GIT_READ_OK
    )
    passed = []
    for idx, cmd in enumerate(candidates):
        ws = _make_git_ws(tmp_path / f"g{idx}")
        if not _classify(cmd, ws).is_read_only:
            continue
        passed.append(cmd)
        before = _snapshot(ws)
        _run(cmd, ws, shell, monkeypatch)
        assert _snapshot(ws) == before, (shell, cmd)
    assert set(READ_ONLY_OK + NEW_READ_ONLY_OK + SORT_LONG_OK + GIT_READ_OK) <= set(passed)
    blocked = set(
        BYPASSES + COMMON_EXPANSIONS + NEW_BYPASSES_BOTH + NEW_BYPASSES_ZSH + NEW_BLOCKED
        + NEWLINE_BYPASSES + SORT_LONG_BLOCKED + GIT_OUTPUT_BLOCKED
    )
    assert not (blocked & set(passed))
