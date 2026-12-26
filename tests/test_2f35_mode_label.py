"""2F-35 작업 1: 승인 기록 결과 "자동 모드" 표기가 나오는 경로. 임시 폴더·가짜 모델만 쓴다.

"자동 모드"는 승인 모드를 적은 값이 아니라, 알림 후 진행 경로에서 요청 출처가 에이전트일 때 붙는 결과 라벨이다
(`gate._proceed_with_notice`의 `auto = not origin.user`). 에이전트가 만든 고위험 작업이 이 경로로 들어오는 것은 모드가 자동일 때뿐이다."""
from __future__ import annotations

import os
import sys

from fakes import make_rig
from gitrepo import make_repo, use_fixture_identity
from ohbuba.gateway.base import ApprovalReply
from ohbuba.gateway.hub import Gateway
from ohbuba.gateway.registry import Capabilities
from ohbuba.models.fake import text_response, tool_response

sys.path.insert(0, os.path.dirname(__file__))
import pytest

from approval_2c.common import log_rows  # noqa: E402
from test_gateway import HIGH, FakeChannel  # noqa: E402

pytestmark = pytest.mark.usefixtures("confirm_high")  # 카드 규칙 시험(지금의 중위험까지 확인)


def _rig(tmp_path, monkeypatch, command):
    use_fixture_identity(monkeypatch)
    ws = make_repo(tmp_path / "ws", {"a.txt": "x\n"})
    gw = Gateway()
    ch = FakeChannel(replies=[lambda v: ApprovalReply(v.card_id, True, "u1")] * 3)
    gw.connect("web", ch, security=HIGH, capabilities=Capabilities(approval_buttons=True), remote=False)
    gw._origin = "web"
    rig = make_rig(tmp_path, [tool_response(("shell_run", {"command": command})), text_response("끝")],
                   workspace_root=ws, approver=gw)
    return rig, gw, ch


def _results():
    return [r["result"] for r in log_rows()]


def test_default_mode_agent_outside_write_shows_card_and_is_not_logged_as_auto(tmp_path, monkeypatch):
    out = (tmp_path / "outside" / "p").as_posix()
    rig, gw, ch = _rig(tmp_path, monkeypatch, f"mkdir -p {out}")
    gw.set_approval_mode("high_only")
    rig.kernel.handle("앱을 만들어줘")
    assert len(ch.views) == 1  # 카드가 떴다
    assert _results() == ["허용"] and "자동 모드" not in _results()


def test_auto_mode_agent_outside_write_is_logged_as_auto_mode(tmp_path, monkeypatch):
    out = (tmp_path / "outside" / "p").as_posix()
    rig, gw, ch = _rig(tmp_path, monkeypatch, f"mkdir -p {out}")
    assert gw.enable_auto_mode(local=True, confirmed=True) is None
    rig.kernel.handle("앱을 만들어줘")
    assert ch.views == []  # 카드 없이 알림만
    assert _results() == ["자동 모드"]


def test_turning_auto_off_brings_the_card_back(tmp_path, monkeypatch):
    out = (tmp_path / "outside" / "p").as_posix()
    rig, gw, ch = _rig(tmp_path, monkeypatch, f"mkdir -p {out}")
    assert gw.enable_auto_mode(local=True, confirmed=True) is None
    gw.disable_auto_mode()
    assert gw.approval_mode == "high_only"
    rig.kernel.handle("앱을 만들어줘")
    assert len(ch.views) == 1 and _results() == ["허용"]
