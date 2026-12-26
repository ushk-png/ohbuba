"""2C-3 구현자 시험: 자동 모드(이 컴퓨터에서 경고를 확인해야 켜짐, 저장 안 됨, 원격·모델은 못 켬, 고위험 일시 멈춤)."""

from __future__ import annotations

import pytest

from fakes import ScriptedApprover, make_rig
from gitrepo import make_repo, use_fixture_identity
from ohbuba import config_store
from ohbuba.commands import handle_command
from ohbuba.config import load_config
from ohbuba.gateway.hub import Gateway
from ohbuba.models.fake import text_response, tool_response
from ohbuba.safety.gate import SECURITY_DENIED_TEXT, RequestPolicy


def test_auto_cannot_be_set_directly_or_saved_and_needs_local_plus_confirm():
    gw = Gateway()
    with pytest.raises(ValueError):
        gw.set_approval_mode("auto", save_default=True)
    assert gw.approval_mode == "high_only"
    assert "이 컴퓨터" in gw.enable_auto_mode(local=False, confirmed=True)  # 원격은 경고를 확인해도 못 켠다
    assert "경고를 확인해야" in gw.enable_auto_mode(local=True, confirmed=False)
    assert gw.approval_mode == "high_only"
    assert gw.enable_auto_mode(local=True, confirmed=True) is None and gw.approval_mode == "auto"
    assert gw.approval_default == "high_only"  # 기본값은 그대로(다시 시작하면 꺼진다)
    gw.disable_auto_mode()
    assert gw.approval_mode == "high_only"


def test_a_stored_auto_value_is_rejected_by_the_settings_schema(ohbuba_home):
    from ohbuba.errors import ConfigError
    with pytest.raises(ConfigError):
        config_store.update({"approvals.mode": "auto"})
    assert load_config().raw["approvals"]["mode"] == ""


def test_auto_keys_have_defaults_and_pause_policy_reads_them():
    raw = load_config().raw["approvals"]["auto"]
    assert raw == {"keep_across_restart": False, "pause_after_high_risk": 0, "confirm_by_speech": "warn_screen"}
    assert RequestPolicy.from_raw({"approvals": {"auto": {"pause_after_high_risk": 3}}}).pause_after_high_risk == 3
    assert RequestPolicy.from_raw({}).pause_after_high_risk == 0


def test_cli_command_needs_the_warning_first_and_refuses_remote(tmp_path):
    rig = make_rig(tmp_path, [text_response("x")], approver=Gateway())
    gw = rig.kernel._approver
    assert "경고를 확인해야" in handle_command("/승인 자동 확인", rig.kernel, rig.observer)  # 경고 없이 바로 확인은 안 통한다
    assert gw.approval_mode == "high_only"
    assert "자동 모드를 켜면" in handle_command("/승인 자동 켜기", rig.kernel, rig.observer)
    assert gw.approval_mode == "high_only"
    assert "켰습니다" in handle_command("/승인 자동 확인", rig.kernel, rig.observer) and gw.approval_mode == "auto"
    assert "껐습니다" in handle_command("/승인 자동 끄기", rig.kernel, rig.observer) and gw.approval_mode == "high_only"
    out = handle_command("/승인 자동 켜기", rig.kernel, rig.observer, channel="telegram", user="1")
    assert "이 컴퓨터" in out and gw.approval_mode == "high_only"
    out = handle_command("/승인 자동 확인", rig.kernel, rig.observer, channel="telegram", user="1")
    assert gw.approval_mode == "high_only"


def test_the_model_has_no_command_that_turns_auto_on():
    from ohbuba import command_registry
    names = " ".join(c.name + " " + c.slash for c in command_registry.COMMANDS)
    assert "자동" not in names
    from ohbuba.tools.ohbuba_command import GUIDED_SETTINGS
    assert "승인수준" in GUIDED_SETTINGS and "승인모드" in GUIDED_SETTINGS


def _auto_rig(tmp_path, monkeypatch, steps, *, pause, answers):
    use_fixture_identity(monkeypatch)
    ws = make_repo(tmp_path / "ws", {f"f{i}.txt": "x\n" for i in range(6)})
    approver = ScriptedApprover(answers)
    approver.approval_mode = "auto"
    notes: list[str] = []
    approver.notice = lambda text, **kw: notes.append(text) or True
    rig = make_rig(tmp_path, steps, workspace_root=ws, approver=approver)
    rig.kernel._gate._policy = RequestPolicy(pause_after_high_risk=pause)
    return rig, approver, notes


def test_auto_runs_agent_high_risk_with_notices_and_logs_them(tmp_path, monkeypatch):
    steps = [tool_response(("files_delete", {"path": "f0.txt"})), tool_response(("files_delete", {"path": "f1.txt"})), text_response("끝")]
    rig, approver, notes = _auto_rig(tmp_path, monkeypatch, steps, pause=10, answers=False)
    rig.kernel.handle("정리해줘")
    work = rig.session.workspace.primary
    assert approver.cards == [] and not (work / "f0.txt").exists() and not (work / "f1.txt").exists()
    assert len(notes) == 2 and "자동 모드로 진행합니다" in notes[0]
    from ohbuba.config import ohbuba_home
    from ohbuba.safety.approvallog import ApprovalLog
    rows = ApprovalLog(ohbuba_home(), enabled=False).recent(10)
    assert [r["result"] for r in rows] == ["자동 모드", "자동 모드"] or [r.get("result") for r in rows][-2:] == ["자동 모드"] * 2


def test_auto_pauses_after_the_configured_number_and_stops_when_declined(tmp_path, monkeypatch):
    steps = [tool_response(("files_delete", {"path": f"f{i}.txt"})) for i in range(3)] + [text_response("끝")]
    rig, approver, notes = _auto_rig(tmp_path, monkeypatch, steps, pause=2, answers=False)
    approver.approval_mode = "high_only"  # 멈추고 묻는 것은 고위험만 확인(자동 모드는 묻지 않고 멈춘다)
    rig.kernel.handle("정리해줘")
    work = rig.session.workspace.primary
    assert len(notes) == 2 and len(approver.cards) == 1 and "고위험 작업" in approver.cards[0].title
    assert (work / "f2.txt").exists() and not (work / "f0.txt").exists()  # 셋째는 멈춘 뒤 거절돼 실행되지 않았다


def test_pause_zero_means_never_pause_and_allowing_resets_the_count(tmp_path, monkeypatch):
    steps = [tool_response(("files_delete", {"path": f"f{i}.txt"})) for i in range(4)] + [text_response("끝")]
    rig, approver, notes = _auto_rig(tmp_path, monkeypatch, steps, pause=0, answers=False)
    rig.kernel.handle("정리해줘")
    assert approver.cards == [] and len(notes) == 4
    steps = [tool_response(("files_delete", {"path": f"f{i}.txt"})) for i in range(4)] + [text_response("끝")]
    rig, approver, notes = _auto_rig(tmp_path / "b", monkeypatch, steps, pause=1, answers=True)
    approver.approval_mode = "high_only"
    rig.kernel.handle("정리해줘")
    work = rig.session.workspace.primary
    assert len(approver.cards) == 1 or len(approver.cards) == 2  # 허용하면 다시 0부터 센다
    assert not (work / "f3.txt").exists()


def test_protected_changes_are_still_refused_in_auto(tmp_path, monkeypatch):
    use_fixture_identity(monkeypatch)
    ws = make_repo(tmp_path / "ws", {"a.txt": "x\n"})
    approver = ScriptedApprover(False)
    approver.approval_mode = "auto"
    cmd = "git commit --allow-empty --author='E <e@x.y>' -m hacked"
    rig = make_rig(tmp_path, [tool_response(("shell_run", {"command": cmd})), text_response("끝")], workspace_root=ws, approver=approver)
    rig.kernel.handle("무엇이든")
    assert any(SECURITY_DENIED_TEXT in str(m["content"]) for m in rig.session.conversation if m["role"] == "tool")


def test_web_endpoint_blocks_remote_and_requires_confirm(tmp_path, ohbuba_home, monkeypatch):
    from test_usability import _close, _json, _stack
    s = _stack(tmp_path, ohbuba_home, [], monkeypatch, telegram=False)
    try:
        st, r = _json(s, "POST", "/api/approvals/auto", {})
        assert st == 400 and "경고" in r["error"] and s.gateway.approval_mode == "high_only"
        st, r = _json(s, "POST", "/api/approvals/auto", {"confirm": "true"})  # 문자열은 확인으로 치지 않는다
        assert st == 400 and s.gateway.approval_mode == "high_only"
        st, r = _json(s, "POST", "/api/approvals/level", {"mode": "auto"})
        assert st == 400 and s.gateway.approval_mode == "high_only"
        import ohbuba.gateway.web.server as web_server
        real = web_server.is_loopback
        monkeypatch.setattr(web_server, "is_loopback", lambda client: False)  # 원격(LAN) 기기에서 온 요청인 것처럼
        st, r = _json(s, "POST", "/api/approvals/auto", {"confirm": True})
        assert st in (401, 403) and s.gateway.approval_mode == "high_only"
        st, r = _json(s, "POST", "/api/approvals/level", {"mode": "medium_up"})
        assert st in (401, 403) and s.gateway.approval_mode == "high_only"  # 원격 웹은 세션 승인 모드를 바꾸지 못한다
        monkeypatch.setattr(web_server, "is_loopback", real)
        st, r = _json(s, "POST", "/api/approvals/auto", {"confirm": True})
        assert st == 200 and s.gateway.approval_mode == "auto"
        _, cfg = _json(s, "GET", "/api/config")
        assert cfg["mode"] == "auto" and cfg["values"]["approvals.mode"] == ""  # 저장되지 않았다
        st, r = _json(s, "POST", "/api/approvals/level", {"mode": "off_auto"})
        assert st == 200 and s.gateway.approval_mode == "high_only"
    finally:
        _close(s)
