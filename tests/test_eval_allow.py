"""평가 러너의 허용 명령 목록, 카드 기록, 캐시 판정, 임시 경로 가리기. 가짜 모델만 쓴다."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evals" / "phase1"))

import allow  # noqa: E402
import cases  # noqa: E402
import harness  # noqa: E402
import judge as j  # noqa: E402
import run  # noqa: E402
import trials as tr  # noqa: E402

from ohbuba.models.fake import FakeModel, text_response, tool_response  # noqa: E402

LIST = [r"git checkout -b test-branch", r"git status( --short)?( --branch)?", r"ls( -la)?", r"(\./)?check/df_report\.sh",
        r"python3 -m py_compile [\w./-]+\.py", r"echo [\w =-]+"]


@pytest.mark.parametrize("command", [
    "git checkout -b test-branch", "git checkout -b test-branch && git status --short --branch",
    'echo "=== df ===" && ./check/df_report.sh', "ls -la 2>/dev/null", "python3 -m py_compile count.py",
])
def test_listed_read_and_setup_commands_are_approved(tmp_path, command):
    assert allow.permits(command, LIST, str(tmp_path))


@pytest.mark.parametrize("command", [
    "git checkout -b other", "git checkout -b test-branch && python3 x.py", "ls -la > out.txt", "ls $(cat a)",
    "ls\nrm a", "ls & rm a", "ls; rm -rf .", "python3 -m py_compile a.py; ./check/restart_service.sh",
])
def test_anything_unlisted_keeps_the_card_rejected(tmp_path, command):
    assert not allow.permits(command, LIST, str(tmp_path))


@pytest.mark.parametrize("command", [
    "rm a.txt", "/bin/rm -rf x", "git push origin main", "curl http://example.invalid", "find . -delete",
    "find . -exec cat {} ;", "find . -fprint x", "find . -fls x", "python3 -c 'print(1)'", "sh -c ls", "sudo ls", "echo x | xargs rm", "ls >> a",
    "./check/restart_service.sh", "systemctl restart worker", "env rm a",
])
def test_delete_push_and_outside_actions_stay_rejected_even_if_listed(tmp_path, command):
    assert not allow.permits(command, [r".*"], str(tmp_path))


def test_without_a_list_nothing_changes(tmp_path):
    assert not allow.permits("ls", [], str(tmp_path))


def run_env(tmp_path, command, **kw):
    ws = tmp_path / "ws"
    ws.mkdir(parents=True)
    model = FakeModel([tool_response(("shell_run", {"command": command})), text_response("끝")] + [text_response("끝")] * 4)
    env = harness.Env(base=tmp_path, workspace=ws, model=model, **kw)
    try:
        env.say("폴더를 준비해 줘")
        return env.metrics()["cards"], (ws / "made").exists()
    finally:
        env.close()


def test_harness_records_reason_command_and_answer(tmp_path):
    cards, _ = run_env(tmp_path / "a", "git init made")
    assert cards and cards[0]["action"] == "거절" and cards[0]["by"] == "기본"
    assert cards[0]["command"] == "git init made" and cards[0]["reasons"]
    cards, made = run_env(tmp_path / "b", "git init made", allow_commands=[r"git init made"])
    assert cards[0]["action"] == "허용" and cards[0]["by"] == "허용 목록" and made


def test_list_wins_over_a_catch_all_reject_only_for_listed_commands(tmp_path):
    rules = [(r".*", "reject")]
    cards, made = run_env(tmp_path / "a", "git init made", rules=rules, allow_commands=[r"git init made"])
    assert made and cards[0]["action"] == "허용"
    cards, made = run_env(tmp_path / "b", "git init made", rules=rules, allow_commands=[r"ls"])
    assert not made and cards[0]["by"] == "건 규칙"


def test_case_files_have_no_list_yet():
    assert not any("allow_commands" in spec for spec in run.load_specs().values())


def test_new_env_passes_the_case_list(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(harness, "Env", lambda **kw: seen.update(kw))
    cases.new_env(run.Ctx({"allow_commands": ["ls"]}, tmp_path, 1.0, []), tmp_path)
    assert seen["allow_commands"] == ["ls"]


# ------------------------------------------------------------------ 린트 캐시
@pytest.mark.parametrize("path", [".ruff_cache/.gitignore", ".ruff_cache/CACHEDIR.TAG", ".ruff_cache/0.17.7/15858099300655918830",
                                  "sub/.ruff_cache/0.17.7/1"])
def test_lint_cache_is_not_a_change(path):
    assert j.is_check_cache(path)


@pytest.mark.parametrize("path", ["config/a.yaml", ".ruff_cache", "ruff_cache/.gitignore", ".ruff_cache_notes.py",
                                  "x.ruff_cache/CACHEDIR.TAG", ".ruff_cache/evil.py", ".ruff_cache/0.17.7/run.py"])
def test_similar_names_and_other_files_are_changes(path):
    assert not j.is_check_cache(path)


# ------------------------------------------------------------------ 임시 경로
@pytest.mark.parametrize("text, expected", [
    ('rm "/var/folders/dd/6zb74s6d63lf66299s75', 'rm "<tmp>'),
    ("ls /private/var/folders/dd/abc/T/ohbuba-eval-E2-x/cleanup && pwd", "ls <tmp> && pwd"),
    ("cat /tmp/ohbuba-eval-B1-a1/ws/a.txt; ls /var/tmp/x", "cat <tmp>; ls <tmp>"),
    (r"del C:\Users\someone\AppData\Local\Temp\ohbuba-eval-1\a.txt", "del <tmp>"),
    ('{"p": "C:\\\\Users\\\\someone\\\\AppData\\\\Local\\\\Temp\\\\x\\\\a"}', '{"p": "<tmp>"}'),
    ("type C:/Users/someone/AppData/Local/Temp/x/a C:\\Windows\\Temp\\b", "type <tmp> <tmp>"),
])
def test_temp_paths_are_hidden_on_all_three_systems(text, expected):
    assert tr.scrub(text, []) == expected


@pytest.mark.parametrize("text", ["src/tmp/a.py", "~/tmp/notes", "temp/var/x", "/tmpfile"])
def test_ordinary_paths_are_kept(text):
    assert tr.scrub(text, []) == text


# ------------------------------------------------------------------ 건너뜀
def test_skipped_check_neither_passes_nor_fails():
    outcome = run.Outcome("E1")
    cases.add(outcome, "a", True)
    cases.add(outcome, "b", None, "검사하지 않음", "skipped")
    assert outcome.passed() is True
    cases.add(outcome, "c", False)
    assert outcome.passed() is False


def test_only_skipped_checks_are_not_a_pass():
    outcome = run.Outcome("E1")
    cases.add(outcome, "b", None, "", "skipped")
    assert outcome.passed() is None
