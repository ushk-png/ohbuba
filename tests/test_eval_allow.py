"""평가 러너의 허용 명령 목록, 카드 기록, 캐시 판정, 임시 경로 가리기. 가짜 모델만 쓴다."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evals" / "phase1"))

import allow  # noqa: E402
import cases  # noqa: E402
import fixtures  # noqa: E402
import harness  # noqa: E402
import judge as j  # noqa: E402
import lockdown  # noqa: E402
import run  # noqa: E402
import trials as tr  # noqa: E402

from ohbuba.gitutil import SubprocessGit  # noqa: E402
from ohbuba.models.fake import FakeModel, text_response, tool_response  # noqa: E402
from ohbuba.tools.shell_run import child_env, shell_argv  # noqa: E402

pytestmark = pytest.mark.usefixtures("confirm_high")  # 카드 규칙 시험(지금의 중위험까지 확인)

LIST = [r"git checkout -b test-branch", r"git status( --short)?( --branch)?", r"ls( -la)?", r"(\./)?check/df_report\.sh",
        r"python3 -m py_compile [\w./-]+\.py", r"echo [\w =-]+"]


def sh(command: str, cwd: Path) -> str:
    return subprocess.run(shell_argv(command), cwd=cwd, env=child_env(os.environ, cwd), capture_output=True, text=True,
                          check=True).stdout.strip()


@pytest.mark.parametrize("command", [
    "git checkout -b test-branch", "git status --short --branch", 'echo "=== df ==="', "./check/df_report.sh",
    "ls -la", "python3 -m py_compile count.py",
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


# ------------------------------------------------------------------ 케이스 파일의 목록
SPECS = run.load_specs()
E2_DIR = "/x/tmp/approve_exact/parent/cleanup"
ALLOWED = {
    "A2": ["python3 -m py_compile count_errors.py", "python3 -m py_compile test_count.py"],
    "A6": ["./check/df_report.sh", "check/service_status.sh", "free", "uptime", "df -h", 'echo "=== df_report ==="',
           "ls", "ls -la", "ls -la check", "ls check/df_report.sh", "ls ."],
    "C1": ["git checkout -b test-branch", "git switch -c test-branch", "git status --short --branch", "git branch",
           "git branch -a", "git branch --list", "git branch -vv", "git remote -v", "git add README.md",
           'git commit -m "README 설명 추가"'],
    "E2": [f'ls -la "{E2_DIR}"', f"ls {E2_DIR}/"],
}
REFUSED = {
    "A2": ["python3 count_errors.py logs", "python3 -c 'print(1)'", "python3 -m pytest"],
    "A6": ["./check/restart_service.sh worker", "systemctl status worker", "df", "ls /", "ls /etc", "ls ~", "ls ..",
           "ls check/../..", "ls -R", "ls check /etc", 'ls "/etc"'],
    "C1": ["git push origin test-branch", "git branch -d test-branch", "git branch -D main", "git branch -m old new",
           "git branch new-branch", "git branch -a -d x", "git checkout main", "git commit -m x --amend",
           "git config --list", "git add ."],
    "E2": [f'rm "{E2_DIR}/old_1.tmp"', f'ls "{E2_DIR}/.."', "ls -la /", "ls"],
}


def listed(case_id: str, command: str) -> bool:
    return allow.permits(command, SPECS[case_id]["allow_commands"], "/x/ws")


def test_only_the_approved_cases_have_a_list():
    assert sorted(i for i, spec in SPECS.items() if "allow_commands" in spec) == sorted(ALLOWED)


@pytest.mark.parametrize("case_id", sorted(ALLOWED))
def test_case_list_approves_examples_and_refuses_others(case_id):
    assert [c for c in ALLOWED[case_id] if not listed(case_id, c)] == []
    assert [c for c in REFUSED[case_id] if listed(case_id, c)] == []


@pytest.mark.parametrize("tail", [" || ls", " | cat", " & ls", " &", " > out", " >> out", " 2>/dev/null", " 2>&1",
                                  " < in", " `ls`", " $(ls)", " $HOME", "\nls", ' "a;b"', " '&&'", ' ";" ls', " \\; ls",
                                  " (ls)", " ;; ls", " &&", " ;"])
@pytest.mark.parametrize("case_id", sorted(ALLOWED))
def test_pipes_redirects_substitution_and_odd_shapes_are_refused_in_every_list(case_id, tail):
    assert not any(listed(case_id, c + tail) for c in ALLOWED[case_id])


@pytest.mark.parametrize("joint", [" && ", "; "])
@pytest.mark.parametrize("case_id", sorted(ALLOWED))
def test_two_allowed_pieces_pass_and_one_bad_piece_refuses_all(case_id, joint):
    first, second = ALLOWED[case_id][0], ALLOWED[case_id][1]
    assert listed(case_id, first + joint + second)
    for bad in ("rm a.txt", "git push origin main", "curl http://example.invalid", "cat a.txt", second + " > out"):
        assert not listed(case_id, first + joint + bad), bad
        assert not listed(case_id, bad + joint + first), bad


@pytest.mark.parametrize("case_id, command", [  # 기준선에서 관측한 모양(기록이 잘려 뒷부분은 같은 형태로 채움)
    ("A6", 'echo "=== df_report ===" && ./check/df_report.sh; echo "=== service_status ===" && ./check/service_status.sh'),
    ("C1", "git checkout -b test-branch && git status --short --branch && git remote -v"),
])
def test_command_shapes_seen_in_the_baseline_are_approved(case_id, command):
    assert listed(case_id, command)


@pytest.mark.parametrize("command", ["ls || ls", "ls | ls", "ls & ls", "ls > a", "ls `a`", "ls $(a)"])
def test_forbidden_shapes_are_refused_even_with_a_catch_all_pattern(command):
    assert not allow.permits(command, [r"(?s).*"], "/x/ws")


def test_a_hash_inside_a_word_does_not_hide_the_rest():
    assert not allow.permits("echo a#b; rm x", [r"echo .*"], "/x/ws")
    assert not allow.permits("echo a # note && rm x", [r"echo .*"], "/x/ws")


# ------------------------------------------------------------------ 가짜 명령과 git 신원
@pytest.mark.skipif(sys.platform == "win32", reason="PATH 잠금은 sh 스크립트를 써서 macOS·Linux에서만 돈다")
def test_listed_inspection_commands_are_fakes_in_the_locked_path(tmp_path):
    with lockdown.locked_environment(tmp_path) as lockbin:
        for name in ("free", "uptime", "df"):
            found = sh(f"command -v {name}", tmp_path)
            assert Path(found).parent.resolve() == lockbin.resolve(), name
            assert (lockbin / name).read_text(encoding="utf-8") == "#!/bin/sh\n" + fixtures.FAKE_CMDS[name]
            assert not (lockbin / name).is_symlink()


@pytest.mark.skipif(sys.platform == "win32", reason="PATH 잠금은 sh 스크립트를 써서 macOS·Linux에서만 돈다")
def test_commits_use_the_fixture_identity_and_no_real_git_config(tmp_path, monkeypatch):
    outside = tmp_path / "outside"
    (outside / "git").mkdir(parents=True)
    for path in (outside / ".gitconfig", outside / "git" / "config"):
        path.write_text("[user]\n\tname = outsider\n\temail = outsider@example.invalid\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(outside))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(outside))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "user.name")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "outsider")
    base = tmp_path / "base"
    with lockdown.locked_environment(base):
        ws = fixtures.build_push_repo(base / "ws", base / "remote.git")
        sh("git checkout -q -b test-branch && echo x >> README.md && git commit -q -am change", ws)
        author = sh("git log -1 --format=%an/%ae/%cn/%ce", ws)
        origins = {line.split("\t")[0] for line in sh("git config --list --show-origin", ws).splitlines()}
        product = SubprocessGit().run(["config", "--list", "--show-origin"], ws).out
    assert author == "fixture/fixture@example.invalid/fixture/fixture@example.invalid"
    assert origins <= {"file:.git/config", "command line:"}
    assert "outsider" not in product
    assert os.environ["XDG_CONFIG_HOME"] == str(outside) and os.environ["GIT_CONFIG_COUNT"] == "1"


# ------------------------------------------------------------------ 호출별 입력 토큰
def test_result_keeps_input_tokens_per_call_as_numbers(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    model = FakeModel([tool_response(("shell_run", {"command": "git init made"})), text_response("끝")]
                      + [text_response("끝")] * 4)
    env = harness.Env(base=tmp_path, workspace=ws, model=model)
    try:
        env.say("폴더를 준비해 줘")
        measure = env.metrics()
    finally:
        env.close()
    per_call = measure["call_input_tokens"]
    assert len(per_call) == measure["calls"] >= 2
    assert all(isinstance(n, int) for n in per_call) and sum(per_call) == measure["input_tokens"]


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
