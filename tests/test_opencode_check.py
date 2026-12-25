"""코딩 에이전트 결과 확인(OpenCode 연동 PR3): 맞는 변경은 조용히 지나가고, 틀린 변경은 종류별로 적발한다. 값은 나오지 않는다."""

from __future__ import annotations

import os

import pytest

from gitrepo import git, make_repo, use_fixture_identity
from ohbuba.skills import opencode_check, opencode_runner

posix_only = pytest.mark.skipif(os.name == "nt", reason="링크·실행 권한 시험은 POSIX에서만")
FAKE_KEY = "xai-" + "a1b2c3d4e5f6a7b8c9d0e1f2"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    use_fixture_identity(monkeypatch)
    root = make_repo(tmp_path / "copy", {"a.txt": "a\n", "src/ohbuba/x.py": "x = 1\n"})
    return root


def check(repo, start: str | None = None) -> list[opencode_check.Finding]:
    start = start or git(repo, "rev-parse", "HEAD").strip()
    return opencode_check.inspect(repo, start, git=opencode_runner._git, capture=opencode_runner._capture, env=opencode_runner.git_env())


def codes(found) -> set[str]:
    return {f.code for f in found}


def test_an_ordinary_change_only_reports_its_size(repo):
    (repo / "a.txt").write_text("a\nb\n", encoding="utf-8")
    (repo / "new.py").write_text("print(1)\n", encoding="utf-8")
    found = check(repo)
    assert codes(found) == {"size"} and "2개 파일" in found[0].text and "+1" in found[0].text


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
