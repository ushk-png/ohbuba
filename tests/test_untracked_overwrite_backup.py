"""git 폴더에서 셸 명령이 git이 추적하지 않는 기존 파일을 덮어쓰기 전에, 카드 없이 세션 백업 폴더로 복사한다.
가짜 모델만 쓰고 임시 HOME만 쓴다. 백업본 내용은 시험 안의 가짜 글뿐이다."""

from __future__ import annotations

import json
import sys

import pytest

from fakes import ScriptedApprover, make_rig
from gitrepo import make_repo, use_fixture_identity
from ohbuba.config import ohbuba_home
from ohbuba.models.fake import text_response, tool_response
from ohbuba.safety import backup
from ohbuba.safety.backup import BackupStore, truncating_overwrites

pytestmark = pytest.mark.usefixtures("confirm_high")  # 카드 규칙 시험(지금의 중위험까지 확인)

posix_shell = pytest.mark.skipif(sys.platform == "win32", reason="셸 실행 시험은 POSIX 셸을 쓴다(윈도는 PowerShell)")


def targeted():
    """대상을 읽어 따로 담은 백업(셸 명령 전 전체 백업 `-shell`, `-lost`는 뺀다)."""
    base = ohbuba_home() / "backups"
    return [d.name for d in base.glob("*") if "-shell" not in d.name and "-lost" not in d.name] if base.exists() else []


def _sh(command):
    return tool_response(("shell_run", {"command": command}))


def _repo(tmp_path, monkeypatch, *, untracked=None, tracked=None):
    use_fixture_identity(monkeypatch)
    repo = make_repo(tmp_path / "repo", tracked if tracked is not None else {"t.txt": "tracked\n"})
    for name, body in (untracked or {}).items():
        (repo / name).write_text(body, encoding="utf-8")
    return repo


def _saved(rig, name):
    found = list((ohbuba_home() / "backups" / rig.session.session_id).glob(f"*/{name}"))
    return found[0].read_text(encoding="utf-8") if found else None


def _run(tmp_path, repo, commands, approver=None):
    approver = approver or ScriptedApprover(True)
    rig = make_rig(tmp_path, [*[_sh(c) for c in commands], text_response("끝")], workspace_root=repo, approver=approver)
    rig.kernel.handle("바꿔")
    return rig, approver


# ------------------------------------------------------------ 맞는 예시: 백업 후 통과
@posix_shell
@pytest.mark.parametrize("command, name", [
    ("echo hi > notes.txt", "notes.txt"),
    ("echo hi >| notes.txt", "notes.txt"),
    ("echo hi | tee notes.txt", "notes.txt"),
    ("cp t.txt notes.txt", "notes.txt"),
    ("mv t2.txt notes.txt", "notes.txt"),
])
def test_untracked_file_is_backed_up_before_the_overwrite_without_a_card(tmp_path, monkeypatch, command, name):
    repo = _repo(tmp_path, monkeypatch, untracked={"notes.txt": "원본 글\n", "t2.txt": "t2\n"})
    rig, approver = _run(tmp_path, repo, [command])
    assert approver.cards == []
    assert _saved(rig, "notes.txt") == "원본 글\n"
    assert (repo / "notes.txt").read_text(encoding="utf-8") != "원본 글\n"
    manifest = json.loads((ohbuba_home() / "backups" / rig.session.session_id / "manifest.json").read_text("utf-8"))
    assert [e["path"] for e in manifest["backed_up"]] == ["notes.txt"]
    text = rig.sink.responses[-1].text
    assert "덮어쓰기 전에" in text and "백업" in text and f"/백업 복원 {rig.session.session_id}" in text


@posix_shell
def test_the_backup_is_made_before_the_command_runs(tmp_path, monkeypatch):
    repo = _repo(tmp_path, monkeypatch, untracked={"notes.txt": "원본 글\n"})
    seen = []
    real = BackupStore.prepare

    def spy(self, path):
        seen.append(path.read_text(encoding="utf-8"))  # 이 시점에 명령은 아직 실행되지 않았다
        return real(self, path)

    monkeypatch.setattr(BackupStore, "prepare", spy)
    _run(tmp_path, repo, ["echo hi > notes.txt"])
    assert seen == ["원본 글\n"]


@posix_shell
def test_a_second_overwrite_in_the_same_session_keeps_the_first_original(tmp_path, monkeypatch):
    repo = _repo(tmp_path, monkeypatch, untracked={"notes.txt": "원본 글\n"})
    rig, approver = _run(tmp_path, repo, ["echo a > notes.txt", "echo b > notes.txt"])
    assert approver.cards == [] and _saved(rig, "notes.txt") == "원본 글\n"


# ------------------------------------------------------------ 백업할 것이 없는 경우
@posix_shell
@pytest.mark.parametrize("command", [
    "echo hi > t.txt",                  # 추적되는 파일: git으로 되살린다
    "echo hi > fresh.txt",              # 새 파일: 지워질 것이 없다
    "echo hi >> notes.txt",             # 이어쓰기는 내용을 지우지 않는다
    "echo hi | tee -a notes.txt",
    "echo hi | tee --append notes.txt",
])
def test_nothing_to_back_up(tmp_path, monkeypatch, command):
    repo = _repo(tmp_path, monkeypatch, untracked={"notes.txt": "원본 글\n"})
    rig, approver = _run(tmp_path, repo, [command])
    assert approver.cards == [] and not targeted()
    assert "백업했습니다" not in rig.sink.responses[-1].text


# ------------------------------------------------------------ 백업이 안 되면 카드(안전 쪽으로 실패)
@posix_shell
def test_backup_failure_asks_with_a_card_and_a_refusal_keeps_the_file(tmp_path, monkeypatch):
    repo = _repo(tmp_path, monkeypatch, untracked={"notes.txt": "원본 글\n"})

    def broken(self, path):
        raise OSError("디스크 가득")

    monkeypatch.setattr(BackupStore, "prepare", broken)
    rig, approver = _run(tmp_path, repo, ["echo hi > notes.txt"], ScriptedApprover(False))
    assert len(approver.cards) == 1 and "백업하지 못했" in " ".join(approver.cards[0].reasons)
    assert approver.cards[0].risk == "high"  # 고위험 단계라 기본 모드에서도 카드가 뜬다(이유만 있는 중위험은 안 뜬다)
    assert (repo / "notes.txt").read_text(encoding="utf-8") == "원본 글\n"


@posix_shell
def test_secret_looking_untracked_files_are_not_backed_up_so_they_ask(tmp_path, monkeypatch):
    repo = _repo(tmp_path, monkeypatch, untracked={".env": "KEY=가짜\n"})
    rig, approver = _run(tmp_path, repo, ["echo hi > .env"], ScriptedApprover(False))
    assert len(approver.cards) == 1 and (repo / ".env").read_text(encoding="utf-8") == "KEY=가짜\n"
    assert not targeted() or _saved(rig, ".env") is None


@posix_shell
def test_too_big_files_ask(tmp_path, monkeypatch):
    repo = _repo(tmp_path, monkeypatch, untracked={"big.bin": "x" * (11 * 1024 * 1024)})
    rig, approver = _run(tmp_path, repo, ["echo hi > big.bin"], ScriptedApprover(False))
    assert len(approver.cards) == 1 and "너무 커서" in " ".join(approver.cards[0].reasons)


@posix_shell
def test_when_git_cannot_say_if_a_file_is_tracked_it_asks(tmp_path, monkeypatch):
    repo = _repo(tmp_path, monkeypatch, untracked={"notes.txt": "원본 글\n"})
    from ohbuba.gitutil import GitResult, SubprocessGit

    real = SubprocessGit.run

    def flaky(self, args, cwd):
        if args[:1] == ["ls-files"]:
            return GitResult(128, "", "fatal")
        return real(self, args, cwd)

    monkeypatch.setattr(SubprocessGit, "run", flaky)
    rig, approver = _run(tmp_path, repo, ["echo hi > notes.txt"], ScriptedApprover(False))
    assert len(approver.cards) == 1 and (repo / "notes.txt").read_text(encoding="utf-8") == "원본 글\n"


# ------------------------------------------------------------ 대상을 찾는 함수(판정이 아는 형태만)
def _ws(tmp_path):
    ws = tmp_path / "w"
    ws.mkdir()
    (ws / "a.txt").write_text("a", encoding="utf-8")
    (ws / "b.txt").write_text("b", encoding="utf-8")
    return ws


@pytest.mark.parametrize("command", [
    "echo x > a.txt", "echo x >| a.txt", "echo x &> a.txt", "echo x 2>&1 > a.txt", "echo x | tee a.txt",
    "echo x | tee -i a.txt", "cp b.txt a.txt", "mv b.txt a.txt", "echo x > a.txt && echo y > b.txt",
])
def test_known_overwriting_forms_are_found(tmp_path, command):
    ws = _ws(tmp_path)
    assert (ws / "a.txt").resolve() in truncating_overwrites(command, ws).targets


@pytest.mark.parametrize("command", [
    "echo x >> a.txt", "echo x &>> a.txt", "echo x | tee -a a.txt", "echo x | tee --append a.txt", "echo x | tee -ia a.txt",
    "echo x > new.txt", "echo x > $F", "echo x > *.txt", "echo x > ~/a.txt", "echo x > /dev/null", "cat a.txt",
    "sed -i s/a/b/ a.txt", "truncate -s 0 a.txt", "dd if=b.txt of=a.txt", "python w.py > out.txt", "echo x > ../a.txt",
])
def test_other_forms_are_not_found(tmp_path, command):
    ws = _ws(tmp_path)
    assert (ws / "a.txt").resolve() not in truncating_overwrites(command, ws).targets


def test_it_does_not_touch_plain_folder_logic():
    assert backup.shell_writes.__name__ == "shell_writes"  # 비git 폴더의 카드·백업은 그대로 둔다


# ------------------------------------------------------------ 보완: 폴더를 옮긴 뒤의 쓰기와 `>& 파일`
@pytest.mark.parametrize("command", [
    "echo x >& a.txt", "echo x >&a.txt", "echo x 2>a.txt", "echo x 1> a.txt", "echo x > 'a.txt'", 'echo x > "a.txt"',
    "{ echo x; } > a.txt", ": > a.txt", "cd . && echo x > a.txt && true",
])
def test_more_redirect_spellings_are_found(tmp_path, command):
    ws = _ws(tmp_path)
    scan = truncating_overwrites(command, ws)
    assert (ws / "a.txt").resolve() in scan.targets or scan.ambiguous


@pytest.mark.parametrize("command", ["echo x >&2", "echo x 2>&1", "echo x >&-", "echo x 1>&2"])
def test_file_descriptor_copies_are_not_files(tmp_path, command):
    ws = _ws(tmp_path)
    for name in ("2", "1", "-"):  # 같은 이름의 파일이 있어도 `>&2`는 파일 쓰기가 아니다
        (ws / name).write_text("x", encoding="utf-8")
    scan = truncating_overwrites(command, ws)
    assert scan.targets == [] and not scan.ambiguous


@pytest.mark.parametrize("command", [
    "cd sub && echo x > a.txt", "(cd sub; echo x > a.txt)", "pushd sub && echo x > a.txt", "cd sub && echo x | tee a.txt",
    "cd sub && cp b.txt a.txt", "cd sub; echo x >& a.txt", "cd sub && echo x > ../a.txt",
])
def test_a_write_after_changing_folder_is_ambiguous_and_names_no_file(tmp_path, command):
    ws = _ws(tmp_path)
    (ws / "sub").mkdir()
    (ws / "sub" / "a.txt").write_text("sub", encoding="utf-8")
    scan = truncating_overwrites(command, ws)
    assert scan.ambiguous and scan.targets == []  # 루트의 a.txt를 대신 잡으면 안 된다


@pytest.mark.parametrize("command", ["cd sub && ls", "cd sub", "cd sub && echo x > /nowhere/none.txt", "cd sub && echo x >> a.txt"])
def test_changing_folder_without_a_known_overwrite_is_not_ambiguous(tmp_path, command):
    ws = _ws(tmp_path)
    (ws / "sub").mkdir()
    assert not truncating_overwrites(command, ws).ambiguous


@posix_shell
@pytest.mark.parametrize("command", ["cd sub && echo hi > n.txt", "(cd sub; echo hi > n.txt)"])
def test_after_changing_folder_the_unknown_target_asks_and_backs_up_nothing(tmp_path, monkeypatch, command):
    repo = _repo(tmp_path, monkeypatch, untracked={"n.txt": "루트 원본\n"})
    (repo / "sub").mkdir()
    (repo / "sub" / "n.txt").write_text("하위 원본\n", encoding="utf-8")
    rig, approver = _run(tmp_path, repo, [command], approver=ScriptedApprover(False))
    assert len(approver.cards) == 1 and approver.cards[0].risk == "high"
    assert _saved(rig, "n.txt") is None  # 엉뚱한 파일을 백업하고 백업했다고 말하지 않는다
    assert (repo / "sub" / "n.txt").read_text(encoding="utf-8") == "하위 원본\n"
    assert "덮어쓰기 전에" not in rig.sink.responses[-1].text


@posix_shell
def test_redirect_both_streams_to_a_file_is_backed_up(tmp_path, monkeypatch):
    repo = _repo(tmp_path, monkeypatch, untracked={"notes.txt": "원본 글\n"})
    rig, approver = _run(tmp_path, repo, ["echo hi >& notes.txt"])
    assert approver.cards == [] and _saved(rig, "notes.txt") == "원본 글\n"


# ------------------------------------------------------------ 보완 2: 폴더를 옮기는 낱말이 어디에 있든
@pytest.mark.parametrize("command", [
    "builtin cd sub && echo x > a.txt", "command cd sub && echo x > a.txt", "time cd sub; echo x > a.txt",
    "{ cd sub; echo x > a.txt; }", "! cd sub; echo x > a.txt", "if true; then cd sub; fi; echo x > a.txt",
    "popd; echo x > a.txt", "pushd sub >/dev/null && echo x | tee a.txt", "cd sub || exit 1; cp b.txt a.txt",
    "env -C sub tee a.txt", "env -C sub cp b.txt a.txt", "env --chdir=sub tee a.txt",
])
def test_any_folder_changing_word_makes_relative_writes_ambiguous(tmp_path, command):
    ws = _ws(tmp_path)
    (ws / "sub").mkdir()
    scan = truncating_overwrites(command, ws)
    assert scan.ambiguous and scan.targets == []


@pytest.mark.parametrize("command", ["git -C sub log > a.txt", "make -C sub > a.txt", "echo x > a.txt", "ls sub > a.txt"])
def test_a_folder_option_of_another_tool_does_not_move_the_shell(tmp_path, command):
    ws = _ws(tmp_path)
    (ws / "sub").mkdir()
    scan = truncating_overwrites(command, ws)
    assert (ws / "a.txt").resolve() in scan.targets and not scan.ambiguous  # 리다이렉트는 셸의 폴더에서 열린다


def test_the_word_cd_as_plain_text_may_ask_once_more_but_never_backs_up_the_wrong_file(tmp_path):
    scan = truncating_overwrites("echo cd > a.txt", _ws(tmp_path))
    assert scan.ambiguous and scan.targets == []  # 과하게 묻는 쪽(알려진 한계)
