from __future__ import annotations

import json
from pathlib import Path

import pytest

from gitrepo import git, make_repo, use_fixture_identity
from ohbuba.tools.base import ToolEnv, ToolRegistry
from ohbuba.tools.files_edit import FilesEdit
from ohbuba.tools.files_read import FilesRead
from ohbuba.tools.workspace import Workspace


@pytest.fixture(autouse=True)
def _identity(monkeypatch):
    use_fixture_identity(monkeypatch)


@pytest.fixture
def repo(tmp_path):
    return make_repo(tmp_path / "repo", {"a.py": "one\ntwo\nthree\n", "k.txt": "안녕\n세상\n"})


def make_env(repo: Path) -> ToolEnv:
    return ToolEnv(Workspace([repo]), session_id="s" * 32)


def edit(env: ToolEnv, **args):
    return ToolRegistry([FilesEdit(), FilesRead()]).execute("files_edit", json.dumps(args), env)


def read(env: ToolEnv, **args):
    return ToolRegistry([FilesEdit(), FilesRead()]).execute("files_read", json.dumps(args), env)


def wt_file(env: ToolEnv, rel: str) -> Path:
    return env.workspace.primary / rel


# ---- 정상 수정
def test_replace_lines_in_worktree_not_in_original(repo):
    env = make_env(repo)
    r = edit(env, path="a.py", start_line=2, end_line=2, old_text="two", new_text="TWO")
    assert r.ok, r.text
    assert wt_file(env, "a.py").read_text(encoding="utf-8") == "one\nTWO\nthree\n"
    assert (repo / "a.py").read_text(encoding="utf-8") == "one\ntwo\nthree\n"  # 원본 그대로
    assert env.workspace.primary != repo and ".ohbuba" in env.workspace.primary.as_posix()


def test_insert_and_delete_and_new_file(repo):
    env = make_env(repo)
    assert edit(env, path="a.py", start_line=2, end_line=1, old_text="", new_text="mid").ok
    assert wt_file(env, "a.py").read_text(encoding="utf-8") == "one\nmid\ntwo\nthree\n"
    assert edit(env, path="a.py", start_line=2, end_line=2, old_text="mid", new_text="").ok
    assert wt_file(env, "a.py").read_text(encoding="utf-8") == "one\ntwo\nthree\n"
    assert edit(env, path="new/b.txt", start_line=1, end_line=0, old_text="", new_text="hello").ok
    assert wt_file(env, "new/b.txt").read_text(encoding="utf-8") == "hello\n"


def test_append_at_end_of_file(repo):
    env = make_env(repo)
    assert edit(env, path="a.py", start_line=4, end_line=3, old_text="", new_text="four").ok
    assert wt_file(env, "a.py").read_text(encoding="utf-8") == "one\ntwo\nthree\nfour\n"


def test_korean_content(repo):
    env = make_env(repo)
    assert edit(env, path="k.txt", start_line=2, end_line=2, old_text="세상", new_text="세계").ok
    assert wt_file(env, "k.txt").read_text(encoding="utf-8") == "안녕\n세계\n"


def test_preserves_crlf_no_trailing_newline_and_bom(tmp_path):
    repo = make_repo(tmp_path / "r", {"x.txt": "a\nb\n"})
    (repo / "crlf.txt").write_bytes(b"a\r\nb\r\n")
    (repo / "nonl.txt").write_bytes(b"a\nb")
    (repo / "bom.txt").write_bytes(b"\xef\xbb\xbfa\nb\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "more")
    env = make_env(repo)
    assert edit(env, path="crlf.txt", start_line=2, end_line=2, old_text="b", new_text="B").ok
    assert edit(env, path="nonl.txt", start_line=2, end_line=2, old_text="b", new_text="B").ok
    assert edit(env, path="bom.txt", start_line=2, end_line=2, old_text="b", new_text="B").ok
    assert wt_file(env, "crlf.txt").read_bytes() == b"a\r\nB\r\n"
    assert wt_file(env, "nonl.txt").read_bytes() == b"a\nB"
    assert wt_file(env, "bom.txt").read_bytes() == b"\xef\xbb\xbfa\nB\n"


# ---- 쓰기 전 거절
@pytest.mark.parametrize(
    "args",
    [
        dict(start_line=2, end_line=2, old_text="two", new_text="two"),  # 빈 수정
        dict(start_line=2, end_line=2, old_text="", new_text=""),  # 둘 다 빔 + 줄 수 불일치
        dict(start_line=1, end_line=0, old_text="", new_text=""),  # 끼워 넣기인데 내용 없음
        dict(start_line=5, end_line=5, old_text="x", new_text="y"),  # 범위 밖
        dict(start_line=1, end_line=9, old_text="one\ntwo\nthree", new_text="z"),  # 끝 넘음
        dict(start_line=3, end_line=1, old_text="", new_text="z"),  # 거꾸로
        dict(start_line=2, end_line=2, old_text="TWO", new_text="x"),  # 현재 내용과 다름
        dict(start_line=1, end_line=2, old_text="one", new_text="x"),  # 줄 수 불일치
    ],
)
def test_bad_edits_are_rejected_without_writing(repo, args):
    env = make_env(repo)
    r = edit(env, path="a.py", **args)
    assert not r.ok and r.text.startswith("오류: ") and "\n다음: " in r.text
    assert wt_file(env, "a.py").read_text(encoding="utf-8") == "one\ntwo\nthree\n"


def test_mismatch_error_shows_current_content(repo):
    env = make_env(repo)
    r = edit(env, path="a.py", start_line=2, end_line=2, old_text="nope", new_text="x")
    assert "2\ttwo" in r.text


def test_new_file_only_with_creation_form(repo):
    env = make_env(repo)
    r = edit(env, path="ghost.py", start_line=2, end_line=2, old_text="a", new_text="b")
    assert not r.ok and not (env.workspace.primary / "ghost.py").exists()


def test_binary_and_non_utf8_files_are_refused(tmp_path):
    repo = make_repo(tmp_path / "r", {"x.txt": "a\n"})
    (repo / "bin.dat").write_bytes(b"\x00\x01\x02")
    (repo / "latin.txt").write_bytes("é\n".encode("latin-1"))
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "more")
    env = make_env(repo)
    assert not edit(env, path="bin.dat", start_line=1, end_line=1, old_text="a", new_text="b").ok
    assert not edit(env, path="latin.txt", start_line=1, end_line=1, old_text="é", new_text="e").ok


# ---- 멱등성
def test_same_call_twice_leaves_same_file(repo):
    env = make_env(repo)
    args = dict(path="a.py", start_line=2, end_line=2, old_text="two", new_text="TWO")
    assert edit(env, **args).ok
    first = wt_file(env, "a.py").read_bytes()
    second = edit(env, **args)
    assert second.ok and "이미 적용" in second.text
    assert wt_file(env, "a.py").read_bytes() == first


def test_insertion_twice_is_idempotent(repo):
    env = make_env(repo)
    args = dict(path="a.py", start_line=2, end_line=1, old_text="", new_text="mid")
    assert edit(env, **args).ok
    first = wt_file(env, "a.py").read_bytes()
    assert "이미 적용" in edit(env, **args).text
    assert wt_file(env, "a.py").read_bytes() == first


# ---- 작업 복사본과 산출물
def test_non_git_folder_refuses_edit(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "a.txt").write_text("a\n", encoding="utf-8")
    env = make_env(plain)
    r = edit(env, path="a.txt", start_line=1, end_line=1, old_text="a", new_text="b")
    assert not r.ok and (plain / "a.txt").read_text(encoding="utf-8") == "a\n"


def test_edit_records_artifact_and_invalidates_read_cache(repo):
    env = make_env(repo)
    read(env, path="a.py")
    assert read(env, path="a.py").text.startswith("[a.py] 변경 없음")
    edit(env, path="a.py", start_line=1, end_line=1, old_text="one", new_text="ONE")
    assert ("a.py", "수정") in env.artifacts.recent(5)
    assert "ONE" in read(env, path="a.py").text  # 캐시가 무효화돼 새 내용이 보인다


def test_edit_after_file_changed_underneath_is_rejected(repo):
    env = make_env(repo)
    edit(env, path="a.py", start_line=1, end_line=1, old_text="one", new_text="ONE")
    wt_file(env, "a.py").write_text("zzz\ntwo\nthree\n", encoding="utf-8")
    r = edit(env, path="a.py", start_line=1, end_line=1, old_text="ONE", new_text="1")
    assert not r.ok
