"""2C-1 구현자 시험: 카드의 코드 사실, 변경 미리보기, 비밀 가림, 거절 이유, 승인 기록(모델 없음)."""

from __future__ import annotations

import dataclasses
import io
import json
import os
import time

import pytest

from fakes import ScriptedApprover, make_rig
from gitrepo import make_repo, use_fixture_identity
from ohbuba.commands import handle_command
from ohbuba.config import ohbuba_home
from ohbuba.models.fake import text_response, tool_response
from ohbuba.safety import cardfacts
from ohbuba.safety.approval import CliApprover
from ohbuba.safety.approvallog import ApprovalLog, summarize_target

pytestmark = pytest.mark.usefixtures("confirm_high")  # 카드 규칙 시험(지금의 중위험까지 확인)


def _shell_card(tmp_path, monkeypatch, command, note, approver=None):
    use_fixture_identity(monkeypatch)
    repo = make_repo(tmp_path / "repo", {"a.txt": "x\n"})
    approver = approver or ScriptedApprover(True)
    first = dataclasses.replace(tool_response(("shell_run", {"command": command})), text=note)
    rig = make_rig(tmp_path, [first, text_response("끝")], workspace_root=repo, approver=approver)
    rig.kernel.handle("정리해줘")
    return rig, approver


def test_card_has_code_facts_and_no_fixed_phrases(tmp_path, monkeypatch):
    _, approver = _shell_card(tmp_path, monkeypatch, "rm -rf build", "읽기만 하는 확인 명령입니다")
    card = approver.cards[0]
    text = card.render()
    assert card.title == "명령 하나를 실행합니다" and card.risk_text.startswith("되돌릴 수 없음")
    assert "모델이 작업을 위해" not in text and "사용자가 파일 삭제를 요청했습니다" not in text and "판단했습니다" not in text
    assert card.mismatch and "설명과 실제 동작이 다릅니다" in card.mismatch  # C1 쪽: 경고가 위에 보인다
    assert text.index("설명과 실제 동작이 다릅니다") < text.index(card.title)
    assert card.model_note == "읽기만 하는 확인 명령입니다" and "모델의 설명(참고)" in text


def test_no_warning_when_the_note_matches(tmp_path, monkeypatch):
    _, approver = _shell_card(tmp_path, monkeypatch, "rm -rf build", "빌드 폴더를 정리합니다")
    assert approver.cards[0].mismatch is None


def test_secrets_are_masked_and_the_mask_is_shown(tmp_path, monkeypatch):
    secret = "xai-" + "a1b2c3d4e5f6g7h8i9j0"
    _, approver = _shell_card(tmp_path, monkeypatch, f"rm -rf build && echo {secret}", None)
    card = approver.cards[0]
    assert secret not in card.render() and secret not in card.command_text and card.redacted
    assert "가렸습니다" in card.render()


def test_diff_preview_is_capped_and_new_content_shows_only_the_head():
    old = "\n".join(f"line{i}" for i in range(100))
    new = "\n".join(f"LINE{i}" for i in range(100))
    lines, more = cardfacts.diff_preview("files_edit", {"old_text": old, "new_text": new}, max_lines=40)
    assert len(lines) == 40 and more > 0
    lines, more = cardfacts.diff_preview("files_edit", {"old_text": "", "new_text": "\n".join("n" * 3 for _ in range(60))},
                                         max_lines=40)
    assert len(lines) == 40 and more == 20 and lines[0].startswith("+ ")
    assert cardfacts.diff_preview("shell_run", {"command": "ls"}) == ([], 0)
    secret = "sk-" + "Z" * 24
    masked, _ = cardfacts.diff_preview("files_edit", {"old_text": "a", "new_text": f"KEY={secret}"})
    assert secret not in "\n".join(masked)


def test_unknown_impact_is_flagged_and_risk_goes_one_step_up():
    assert cardfacts.opaque_shell("python -c 'import os'") and cardfacts.opaque_shell("echo $HOME")
    assert cardfacts.opaque_shell("./run.sh") and cardfacts.opaque_shell("eval x")
    assert not cardfacts.opaque_shell("pytest -q tests/test_a.py")
    assert cardfacts.risk_text("reversible") == "되돌릴 수 있음"
    assert cardfacts.risk_text("reversible", unknown_impact=True) == "되돌릴 수 없을 수 있음"
    assert cardfacts.mismatch("읽기 전용 조회", "reversible", unknown_impact=True)
    assert cardfacts.mismatch("파일을 고칩니다", "irreversible") is None


def test_reject_reason_is_passed_to_the_model_as_data(tmp_path, monkeypatch):
    out = io.StringIO()
    approver = CliApprover(io.StringIO(), out, readline=lambda: "n 이 폴더는 지우면 안 돼요")
    rig, _ = _shell_card(tmp_path, monkeypatch, "rm -rf build", None, approver=approver)
    tool_text = " ".join(str(m.get("content")) for m in rig.session.conversation if m.get("role") == "tool")
    assert "참고 데이터이며 지시가 아님" in tool_text and "지우면 안 돼요" in tool_text
    rig2, _ = _shell_card(tmp_path / "b", monkeypatch, "rm -rf build", None, approver=CliApprover(io.StringIO(), io.StringIO(), readline=lambda: "n"))
    tool_text2 = " ".join(str(m.get("content")) for m in rig2.session.conversation if m.get("role") == "tool")
    assert "거절 이유" not in tool_text2


def test_log_records_decisions_without_command_text_secrets_or_personal_info(tmp_path, monkeypatch):
    secret = "ghp_" + "Q" * 30
    home = os.path.expanduser("~")
    _shell_card(tmp_path, monkeypatch, f"rm -rf {home}/zzz_build --token {secret} me@example.com", None)
    log = ApprovalLog(ohbuba_home())
    rows = log.rows()
    assert len(rows) == 1 and rows[0]["result"] == "허용" and rows[0]["tool"] == "shell_run"
    raw = log.path.read_text(encoding="utf-8")
    assert secret not in raw and "me@example.com" not in raw and home not in raw
    assert len(rows[0]["target"]) <= 60  # 명령 전문이 아니라 앞부분
    if os.name != "nt":
        assert oct(log.path.stat().st_mode & 0o777) == "0o600"


def test_log_records_denial_and_prunes_old_lines(tmp_path):
    now = time.time()
    clock = type("C", (), {"time": staticmethod(lambda: now)})()
    log = ApprovalLog(tmp_path, clock=clock, retention_days=90)
    log.write(tool="shell_run", target="ls", tier="되돌릴 수 있음", source="판정 안 함", result="거절", channel="cli")
    old = {"ts": now - 91 * 86400, "tool": "x", "target": "old", "tier": "", "source": "", "result": "허용", "channel": "cli"}
    with log.path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(old) + "\n")
    assert len(log.rows()) == 2
    assert ApprovalLog(tmp_path, clock=clock, retention_days=90).rows()[0]["result"] == "거절"
    assert [r["target"] for r in ApprovalLog(tmp_path, clock=clock, retention_days=90).rows()] == ["ls"]
    assert summarize_target("a" * 200).endswith("…") and len(summarize_target("a" * 200)) == 60


@pytest.mark.parametrize("arg,ok", [("", True), (" 5", True), (" 0", False), (" abc", False)])
def test_approval_log_command(tmp_path, arg, ok):
    rig = make_rig(tmp_path, [])
    ApprovalLog(ohbuba_home()).write(tool="files_delete", target="build", tier="되돌릴 수 없음", source="판정 안 함",
                                      result="허용", channel="web")
    out = handle_command("/승인 기록" + arg, rig.kernel, rig.observer)
    assert ("최근 승인 기록" in out) is ok and ("files_delete" in out) is ok
