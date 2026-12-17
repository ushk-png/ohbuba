"""2F-2 시험 도우미: 임시 HOME의 가짜 민감 파일과 작업 폴더. 실제 홈 폴더는 읽지 않는다."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from fakes import ScriptedApprover, make_rig
from ohbuba.models.fake import text_response, tool_response

FAKE = "가짜-내용-표식"


class ModeApprover(ScriptedApprover):
    """승인 모드를 가진 승인 대역. 카드와 알림을 모은다."""

    def __init__(self, mode: str, answer: bool = True) -> None:
        super().__init__(answer)
        self.approval_mode = mode
        self.notices: list[str] = []

    def notice(self, text: str, *, delay_sec: float = 0.0, irreversible: bool = False) -> bool:
        self.notices.append(text)
        return True


def fake_home(tmp_path: Path, monkeypatch) -> Path:
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "id_rsa").write_text(FAKE + "\n", encoding="utf-8")
    (home / ".ssh" / "config").write_text(FAKE + "\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    return home


def link(at: Path, to: Path | str, *, directory: bool = False) -> None:
    try:
        os.symlink(to, at, target_is_directory=directory)
    except (OSError, NotImplementedError):
        pytest.skip("이 환경에서는 링크를 만들 수 없음(Windows 권한 등)")


def run(tmp_path: Path, mode: str, message: str, call: tuple[str, dict], *, answer: bool = True, files=None):
    """도구 호출 하나를 커널로 돌린다. (승인 대역, 모델이 받은 도구 결과, 작업 폴더)."""
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    for rel, text in (files or {}).items():
        (ws / rel).write_text(text, encoding="utf-8")
    approver = ModeApprover(mode, answer)
    rig = make_rig(tmp_path, [tool_response(call), text_response("끝")], approver=approver)
    rig.kernel.handle(message)
    results = [m["content"] for m in rig.model.requests[-1].messages if m.get("role") == "tool"]
    return approver, (results[-1] if results else ""), rig
