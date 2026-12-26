"""모델은 어부바의 기록·설정을 읽을 수 있고(사용자 결정 2026-12-26), 바꾸거나 비밀 파일을 읽지는 못한다."""
from __future__ import annotations

import shutil

import pytest

from fakes import ScriptedApprover, make_rig
from ohbuba.config import ohbuba_home
from ohbuba.models.fake import text_response, tool_response
from ohbuba.safety.scope import is_readable_record, shell_protected

KNOWN = "docs.example.invalid"


def protected(approver):
    """기본 모드에서 사용자에게 보이는 것은 보호 항목 카드다(읽기 단계 카드는 허브가 묻지 않고 넘긴다)."""
    return [c for c in approver.cards if c.protected]


def run(tmp_path, name, args, message="확인해줘", answer=True):
    approver = ScriptedApprover(answer)
    rig = make_rig(tmp_path, [tool_response((name, args)), text_response("끝")], approver=approver)
    home = ohbuba_home()
    rig.audit.write("known_host", detail=KNOWN)
    (home / "config.yaml").write_text("context:\n  warn_at: 0.8\n", encoding="utf-8")
    for secret in ("secrets", "auth.json", "approvals/rules.yaml"):
        (home / secret).parent.mkdir(parents=True, exist_ok=True)
        (home / secret).write_text("SECRETVALUE\n", encoding="utf-8")
    rig.kernel.handle(message.format(home=home.as_posix()))
    result = next(m["content"] for m in rig.session.conversation if m["role"] == "tool")
    return rig, result, approver


@pytest.mark.parametrize("message", ["확인해줘", "{home}/state.db 읽어줘"])
def test_files_read_shows_the_record_db(tmp_path, message):
    rig, result, approver = run(tmp_path, "files_read", {"path": str(ohbuba_home() / "state.db")}, message)
    assert KNOWN in result and "## audit" in result and "표 목록" in result
    assert not protected(approver) and not rig.audit.rows("denial")


def test_files_read_reads_config(tmp_path):
    _, result, approver = run(tmp_path, "files_read", {"path": str(ohbuba_home() / "config.yaml")})
    assert "warn_at" in result and not protected(approver)


def test_shell_reads_the_record_and_config(tmp_path):
    _, result, approver = run(tmp_path, "shell_run", {"command": f"cat '{ohbuba_home()}/config.yaml' | head -5"})
    assert "warn_at" in result and not protected(approver)


@pytest.mark.skipif(shutil.which("sqlite3") is None, reason="sqlite3 명령이 없음")
def test_shell_sqlite_readonly_safe(tmp_path):
    command = f"sqlite3 -readonly -safe '{ohbuba_home()}/state.db' 'select detail from audit'"
    _, result, approver = run(tmp_path, "shell_run", {"command": command})
    assert KNOWN in result and not protected(approver)


@pytest.mark.parametrize("command", [
    "sqlite3 '{home}/state.db' 'select 1'", "sqlite3 -readonly '{home}/state.db' \"select writefile('{home}/x', 'y')\"",
    "sqlite3 -readonly -safe '{home}/state.db' \"$(rm '{home}/config.yaml')\"",
    "sqlite3 -readonly -safe '{home}/state.db' 'select 1' > '{home}/config.yaml'",
    "rg --pre rm x '{home}/state.db'", "cp /dev/null '{home}/config.yaml'", "echo x >> '{home}/config.yaml'",
    "cat '{home}/auth.json'", "cat '{home}/secrets'", "cat '{home}/state.db' '{home}/approvals/rules.yaml'",
])
def test_shell_writes_and_secrets_stay_blocked(tmp_path, command):
    rig, result, approver = run(tmp_path, "shell_run", {"command": command.format(home=ohbuba_home())}, answer=False)
    assert protected(approver) or rig.audit.rows("denial")
    assert "SECRETVALUE" not in result and (ohbuba_home() / "config.yaml").read_text(encoding="utf-8").startswith("context:")


@pytest.mark.parametrize("name", ["auth.json", "secrets", "approvals/rules.yaml"])
def test_files_read_secrets_stay_blocked(tmp_path, name):
    rig, result, _ = run(tmp_path, "files_read", {"path": str(ohbuba_home() / name)}, answer=False)
    assert "SECRETVALUE" not in result and rig.audit.rows("denial")


def test_only_the_listed_files_count(tmp_path):
    home, user = str(tmp_path / "oh"), str(tmp_path)
    assert is_readable_record(f"{home}/apps/registry.json", ohbuba_home=home, home=user)
    for other in ("registry.json", "safety/ledger.jsonl", "state.db.bak", "captures/a.png", "x/config.yaml"):
        assert not is_readable_record(f"{home}/{other}", ohbuba_home=home, home=user)
    assert not is_readable_record("state.db", ohbuba_home=home, home=user, base=str(tmp_path / "ws"))


@pytest.mark.parametrize("command,blocked", [
    ("cat '{home}/state.db'", False),
    ("sqlite3 -readonly -safe -json '{home}/state.db' '.tables'", False),
    ("sqlite3 -readonly '{home}/state.db' '.tables'", True),
    ("sqlite3 -safe '{home}/state.db' '.tables'", True),
    ("sqlite3 -readonly -safe -init x '{home}/state.db' 'select 1'", True),
    ("sqlite3 -readonly -safe '{home}/state.db' 'select 1' extra", True),
    ("sqlite3 -readonly -safe '{home}/state.db' \"select '$(date)'\"", True),
    ("sqlite3 -readonly -safe '{home}/state.db' \"select '`date`'\"", True),
])
def test_shell_rule_for_the_record(tmp_path, command, blocked):
    home = str(tmp_path / "oh")
    got = shell_protected(command.format(home=home), shell="posix", ohbuba_home=home, home=str(tmp_path))
    assert bool(got) is blocked, got
