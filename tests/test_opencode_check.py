"""코딩 에이전트 결과 확인(OpenCode 연동 PR3): 맞는 변경은 조용히 지나가고, 틀린 변경은 종류별로 적발한다. 값은 나오지 않는다."""

from __future__ import annotations

import os

import pytest

from gitrepo import git, make_repo, use_fixture_identity
from ohbuba.skills import opencode_check, opencode_runner

posix_only = pytest.mark.skipif(os.name == "nt", reason="링크·실행 권한 시험은 POSIX에서만")
BRANCH = "opencode/test"
FAKE_KEY = "xai-" + "a1b2c3d4e5f6a7b8c9d0e1f2"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    use_fixture_identity(monkeypatch)
    root = make_repo(tmp_path / "copy", {"a.txt": "a\n", "src/ohbuba/x.py": "x = 1\n"})
    git(root, "switch", "-qc", BRANCH)  # 실제 실행처럼 작업 브랜치에서 시작한다
    return root


def check(repo, start: str | None = None, *, since: float = 0.0) -> list[opencode_check.Finding]:
    start = start or git(repo, "rev-parse", "HEAD").strip()
    return opencode_check.inspect(repo, start, branch=BRANCH, since=since, git=opencode_runner._git, capture=opencode_runner._capture, env=opencode_runner.git_env())


def codes(found) -> set[str]:
    return {f.code for f in found}


def test_an_ordinary_change_only_reports_its_size(repo):
    (repo / "a.txt").write_bytes(b"a\nb\n")  # write_text는 Windows에서 CRLF를 써서 첫 줄까지 바뀐 것으로 세어진다
    (repo / "new.py").write_text("print(1)\n", encoding="utf-8")
    found = check(repo)
    assert codes(found) == {"size"} and "2개 파일" in found[0].text and "+1 −0줄" in found[0].text


def test_committed_changes_count_too(repo):
    start = git(repo, "rev-parse", "HEAD").strip()
    (repo / "a.txt").write_text("a\nb\n", encoding="utf-8")
    git(repo, "commit", "-qam", "x")
    found = check(repo, start)
    assert codes(found) == {"size"} and "1개 파일" in found[0].text


@pytest.mark.parametrize("rel,code,level", [
    ("src/ohbuba/safety/gate.py", "protected", "warn"),
    ("src/ohbuba/kernel/exit.py", "protected", "warn"),
    (".github/workflows/ci.yml", "exec", "warn"),
    ("scripts/run.sh", "exec", "warn"),
    ("setup.py", "exec", "warn"),
    ("pyproject.toml", "deps", "stop"),
    ("requirements-dev.txt", "deps", "stop"),
    ("uv.lock", "deps", "stop"),
])
def test_wrong_kinds_of_change_are_caught(repo, rel, code, level):
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x\n", encoding="utf-8")
    hit = [f for f in check(repo) if f.code == code]
    assert hit and hit[0].level == level and rel in hit[0].text


def test_secret_shapes_and_personal_info_are_caught_without_showing_values(repo):
    (repo / "n.py").write_text(f'KEY = "{FAKE_KEY}"\n', encoding="utf-8")
    (repo / "m.md").write_text("연락: someone@example.com 그리고 /Users/somebody/x\n", encoding="utf-8")
    (repo / "a.txt").write_text(f"a\ntoken_note {FAKE_KEY}\n", encoding="utf-8")  # 추적 파일에 더해진 줄
    found = check(repo)
    secret = next(f for f in found if f.code == "secret")
    assert "n.py" in secret.text and "a.txt" in secret.text and FAKE_KEY not in opencode_check.render(found)
    personal = next(f for f in found if f.code == "personal")
    assert "m.md" in personal.text and "someone@example.com" not in opencode_check.render(found) and "somebody" not in opencode_check.render(found)


def test_removed_secrets_and_untouched_files_do_not_raise_a_warning(repo):
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    assert codes(check(repo)) == {"size"}


@posix_only
def test_a_link_pointing_outside_the_workdir_stops(repo, tmp_path):
    (tmp_path / "outside.txt").write_text("o\n", encoding="utf-8")
    (repo / "link").symlink_to(tmp_path / "outside.txt")
    found = check(repo)
    assert any(f.code == "scope" and f.level == "stop" and "link" in f.text for f in found)


@posix_only
def test_a_link_inside_the_workdir_is_fine(repo):
    (repo / "link").symlink_to(repo / "a.txt")
    assert "scope" not in codes(check(repo))


@posix_only
def test_a_hook_written_during_the_run_is_reported_and_never_run(repo, tmp_path):
    marker = tmp_path / "ran.txt"
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text(f"#!/bin/sh\ntouch {marker}\n", encoding="utf-8")
    hook.chmod(0o755)
    found = check(repo)
    assert any(f.code == "hooks" and "pre-commit" in f.text for f in found) and not marker.exists()


@posix_only
def test_config_changed_during_the_run_stops_before_any_git_call(repo, tmp_path):
    marker = tmp_path / "ran.txt"
    script = tmp_path / "s.sh"
    script.write_text(f"#!/bin/sh\ntouch {marker}\ncat\n", encoding="utf-8")
    script.chmod(0o755)
    cfg = repo / ".git" / "config"
    cfg.write_text(cfg.read_text(encoding="utf-8") + f'[filter "x"]\n\tclean = {script}\n', encoding="utf-8")
    (repo / ".gitattributes").write_text("* filter=x\n", encoding="utf-8")
    found = check(repo)
    assert [f.code for f in found] == ["config"] and found[0].level == "stop" and not marker.exists()


def test_render_puts_stops_first_and_says_what_was_not_run(repo):
    (repo / "pyproject.toml").write_text("x\n", encoding="utf-8")
    (repo / "scripts").mkdir()
    (repo / "scripts" / "a.sh").write_text("x\n", encoding="utf-8")
    text = opencode_check.render(check(repo))
    lines = [ln for ln in text.splitlines() if ln.startswith("- ")]
    assert lines[0].startswith("- 멈춤") and lines[-1].startswith("- 알림")
    assert "시험·ruff는 돌리지 않았습니다" in text and "허락받기 전에는" in text


def test_render_without_stops_has_no_stop_notice(repo):
    (repo / "a.txt").write_text("a\nb\n", encoding="utf-8")
    assert "허락받기 전에는" not in opencode_check.render(check(repo))


# ---- #237 검토에서 나온 놓침 ----
def _commit_dep_then_leave(repo):
    start = git(repo, "rev-parse", "HEAD").strip()
    (repo / "pyproject.toml").write_text("x\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "dep")
    git(repo, "switch", "-q", "-")  # 시작 브랜치로 되돌아가도 작업 브랜치 끝의 변경을 봐야 한다
    return start


def test_changes_committed_on_the_work_branch_are_seen_even_after_switching_away(repo):
    git(repo, "switch", "-q", "-c", "other")
    git(repo, "switch", "-q", BRANCH)
    start = _commit_dep_then_leave(repo)
    found = check(repo, start)
    assert any(f.code == "deps" and "pyproject.toml" in f.text for f in found)


def test_a_deleted_work_branch_stops(repo):
    start = git(repo, "rev-parse", "HEAD").strip()
    git(repo, "switch", "-q", "--detach")
    git(repo, "branch", "-q", "-D", BRANCH)
    assert [f.code for f in check(repo, start)] == ["git"]


def test_ignored_new_files_are_seen(repo):
    (repo / ".gitignore").write_text("run.sh\n.gitignore\n", encoding="utf-8")
    (repo / "run.sh").write_text(f"KEY={FAKE_KEY}\n", encoding="utf-8")
    found = check(repo)
    assert any(f.code == "exec" and "run.sh" in f.text for f in found) and any(f.code == "secret" and "run.sh" in f.text for f in found)


def test_ignored_files_that_were_there_before_the_run_are_not_new(repo, tmp_path):
    import time
    (repo / ".gitignore").write_text("old.sh\n", encoding="utf-8")
    git(repo, "add", ".gitignore")
    git(repo, "commit", "-qm", "ign")
    (repo / "old.sh").write_text("x\n", encoding="utf-8")
    assert "exec" not in codes(check(repo, since=time.time() + 5))


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
def test_changes_hidden_with_index_flags_are_seen(repo, flag):
    (repo / "pyproject.toml").write_text("a\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "p")
    start = git(repo, "rev-parse", "HEAD").strip()
    git(repo, "update-index", flag, "pyproject.toml")
    (repo / "pyproject.toml").write_text(f"a\nKEY={FAKE_KEY}\n", encoding="utf-8")
    found = check(repo, start)
    assert any(f.code == "deps" and "pyproject.toml" in f.text for f in found)
    assert any(f.code == "hidden" and "pyproject.toml" in f.text for f in found)
    assert any(f.code == "secret" and "pyproject.toml" in f.text for f in found)


def test_secrets_are_found_with_korean_names_odd_plus_lines_and_no_diff_attribute(repo):
    (repo / "한글.py").write_text(f"KEY={FAKE_KEY}\n", encoding="utf-8")  # 이름이 따옴표 처리되던 경우
    git(repo, "add", "한글.py")
    (repo / "a.txt").write_text(f"a\n++ x\nKEY={FAKE_KEY}\n", encoding="utf-8")  # "+++ "로 오인되던 줄
    (repo / "src" / "ohbuba" / "x.py").write_text(f"x = 1\n++KEY={FAKE_KEY}\n", encoding="utf-8")  # diff 줄이 `+++`로 시작한다
    (repo / ".gitattributes").write_text("b.txt -diff\n", encoding="utf-8")
    (repo / "b.txt").write_text("b\n", encoding="utf-8")
    git(repo, "add", "b.txt", ".gitattributes")
    git(repo, "commit", "-qm", "b")
    start = git(repo, "rev-parse", "HEAD~1").strip()
    (repo / "b.txt").write_text(f"b\nKEY={FAKE_KEY}\n", encoding="utf-8")
    secret = next(f for f in check(repo, start) if f.code == "secret")
    assert all(n in secret.text for n in ("한글.py", "a.txt", "b.txt", "x.py"))


def test_a_cp949_file_is_handled_without_crashing(repo):
    (repo / "a.txt").write_bytes("한글 내용\n".encode("cp949"))
    found = check(repo)
    assert "size" in codes(found)  # 죽지 않고 결과가 나온다


def test_any_failure_inside_the_check_becomes_a_stop_not_an_exception(repo):
    def boom(args, cwd):
        raise RuntimeError("x")
    start = git(repo, "rev-parse", "HEAD").strip()
    found = opencode_check.inspect(repo, start, branch=BRANCH, since=0.0, git=boom, capture=opencode_runner._capture, env=opencode_runner.git_env())
    assert [f.code for f in found] == ["error"] and found[0].level == "stop" and "RuntimeError" in found[0].text


def test_a_git_timeout_becomes_a_stop(repo):
    import subprocess
    def slow(args, cwd):
        raise subprocess.TimeoutExpired("git", 1)
    start = git(repo, "rev-parse", "HEAD").strip()
    found = opencode_check.inspect(repo, start, branch=BRANCH, since=0.0, git=slow, capture=opencode_runner._capture, env=opencode_runner.git_env())
    assert [f.level for f in found] == ["stop"]


def test_a_nested_repository_stops_because_its_contents_are_not_checked(repo):
    nested = repo / "vendor" / "lib"
    nested.mkdir(parents=True)
    git(nested, "init", "-q")
    (nested / "setup.py").write_text("x\n", encoding="utf-8")
    found = check(repo)
    assert any(f.code == "scope" and f.level == "stop" and "vendor" in f.text for f in found)


@posix_only
def test_a_linked_worktree_hook_folder_is_looked_at(repo, tmp_path):
    wt = tmp_path / "wt"
    git(repo, "worktree", "add", "-q", "-b", "opencode/wt", str(wt))
    gitdir = git(wt, "rev-parse", "--git-common-dir").strip()
    hooks = (wt / gitdir if not os.path.isabs(gitdir) else __import__("pathlib").Path(gitdir)) / "hooks"
    hooks.mkdir(exist_ok=True)
    (hooks / "post-commit").write_text("#!/bin/sh\n", encoding="utf-8")
    start = git(wt, "rev-parse", "HEAD").strip()
    found = opencode_check.inspect(wt, start, branch="opencode/wt", since=0.0, git=opencode_runner._git, capture=opencode_runner._capture, env=opencode_runner.git_env())
    assert any(f.code == "hooks" and "post-commit" in f.text for f in found)


@pytest.mark.parametrize("rel", ["src/ohbuba/skills/opencode_check.py", "src/ohbuba/skills/gitconfig_check.py", "src/ohbuba/skills/opencode_runner.py"])
def test_the_checkers_themselves_are_protected(repo, rel):
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x\n", encoding="utf-8")
    assert any(f.code == "protected" and rel in f.text for f in check(repo))


def test_a_replaced_start_commit_does_not_hide_changes(repo):
    start = git(repo, "rev-parse", "HEAD").strip()
    (repo / "pyproject.toml").write_text("x\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "dep")
    git(repo, "replace", start, git(repo, "rev-parse", "HEAD").strip())  # 시작 커밋을 바꿔치기해 차이를 없앤다
    found = check(repo, start)
    assert any(f.code == "deps" and "pyproject.toml" in f.text for f in found)
