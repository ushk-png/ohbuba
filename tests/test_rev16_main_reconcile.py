"""Rev 1.6을 main으로 들일 때의 맞춤(2-B, Rev 2.2와의 관계).

- 예약(무인) 실행에도 세션 백업이 붙는다: 비git 폴더의 mv/cp 덮어쓰기는 승인 범위 안이면 원본을 백업하고 진행한다.
- 비git 폴더의 files_edit는 고위험 카드라 저장 때 확인(#33)을 했어도 무인 실행이 미리 허용하지 않는다.
- safety.* 설정은 보호 항목이다(모델이 비git 경고·백업을 끌 수 없다).
- #33 경고 문구가 백업과 복원 범위를 알린다.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import test_2b_followup as followup
from ohbuba.commands import HELP
from ohbuba.config import ohbuba_home
from ohbuba.models.fake import text_response, tool_response
from ohbuba.safety.scope import is_protected_key
from ohbuba.schedule.nongit import ACK_NOTE, NONGIT_WARNING
from ohbuba.schedule.web_api import SCOPE_RISK
from test_2b_followup import _run, make, store

clock = followup.clock  # 픽스처를 그대로 쓴다
isolated = followup.isolated


# 공용 문구의 "파일은 고치지 마"는 금지 확인이 승인 단계보다 먼저 막는다. 여기서는 승인·백업 동작을 본다.
@pytest.fixture(autouse=True)
def no_ban_in_prompt(monkeypatch):
    monkeypatch.setattr(followup, "PROMPT", "상태를 읽고 정리해줘.")


def _confirmed(tmp_path: Path):
    st = store()
    s = make(st, tmp_path, approval_scope=["read", "reversible"], nongit_edit_confirmed=True)
    ws = Path(s.workdir)
    (ws / "a.txt").write_text("alpha\n", encoding="utf-8")
    (ws / "b.txt").write_text("beta\n", encoding="utf-8")
    return st, ws


def _backups() -> list[Path]:
    return [p for p in (ohbuba_home() / "backups").glob("*/*/*") if p.is_file()]


def test_scheduled_nongit_files_edit_is_not_preapproved_even_when_confirmed(tmp_path, clock):
    st, ws = _confirmed(tmp_path)
    edit = ("files_edit", {"path": "a.txt", "start_line": 1, "end_line": 1, "old_text": "alpha", "new_text": "X"})
    status, rec = _run(st, clock, [tool_response(edit), text_response("끝")], [])
    assert status == "approval_stopped"
    assert (ws / "a.txt").read_text(encoding="utf-8") == "alpha\n"
    assert rec["approvals"][0]["tool"] == "files_edit" and rec["approvals"][0]["result"] == "denied"
    assert not (ohbuba_home() / "backups").exists() or not _backups()


def test_scheduled_nongit_overwrite_inside_scope_backs_up_the_original(tmp_path, clock):
    st, ws = _confirmed(tmp_path)
    status, _rec = _run(st, clock, [tool_response(("shell_run", {"command": "cp b.txt a.txt"})),
                                    text_response("끝")], [])
    assert status == "completed"
    saved = [p for p in _backups() if p.name == "a.txt"]
    assert len(saved) == 1 and saved[0].read_text(encoding="utf-8") == "alpha\n"


def test_safety_keys_are_protected_config():
    for key in ("safety.non_git_edit", "safety.non_git_backup", "safety.backup_retention_days", "safety"):
        assert is_protected_key(key)


def test_nongit_texts_mention_backup_scope_and_restore():
    for text in (NONGIT_WARNING, ACK_NOTE):
        assert "백업" in text and "/백업 복원" in text and "그 밖의 셸 명령" in text
    assert "git이 아닌 폴더" in SCOPE_RISK and "/백업 복원" in SCOPE_RISK
    assert "/예약" in HELP and "/백업 목록|복원" in HELP
