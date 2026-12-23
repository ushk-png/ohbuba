"""2F-35 작업 3: 승인 모드의 바뀜·거절을 감사 기록(state.db)에 남기고, 모든 창이 현재 모드를 보인다. 임시 폴더·가짜 모델만 쓴다."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from fakes import FakeClock, make_rig
from gitrepo import make_repo, use_fixture_identity
from ohbuba.config import ohbuba_home
from ohbuba.gateway.hub import Gateway
from ohbuba.models.fake import text_response, tool_response
from ohbuba.safety.audit import AuditLog
from ohbuba.safety.gate import SECURITY_DENIED_TEXT

sys.path.insert(0, os.path.dirname(__file__))
from test_usability import _close, _json, _stack  # noqa: E402

STATIC = Path(__file__).resolve().parent.parent / "src" / "ohbuba" / "gateway" / "web" / "static"


def _gw(tmp_path, session="s1"):
    audit = AuditLog(tmp_path / "state.db", session, FakeClock())
    gw = Gateway()
    gw.bind_mode_audit(audit)
    return gw, audit


def _rows(audit, kind="mode_change"):
    return [r["detail"] for r in audit.rows(kind)]


# ---------------------------------------------------------------- 기록: 켜기·끄기·조용한 끄기·재시작 되돌림
def test_start_mode_is_recorded_with_channel_start(tmp_path):
    gw, audit = _gw(tmp_path)
    assert _rows(audit) == ["(시작) -> high_only | 채널: start"]


def test_enable_and_disable_are_each_recorded_with_the_path(tmp_path):
    gw, audit = _gw(tmp_path)
    assert gw.enable_auto_mode(local=True, confirmed=True, via="web") is None
    gw.disable_auto_mode(via="web")
    assert gw.enable_auto_mode(local=True, confirmed=True, via="command") is None
    gw.disable_auto_mode(via="command")
    assert _rows(audit)[1:] == ["high_only -> auto | 채널: web", "auto -> high_only | 채널: web",
                                "high_only -> auto | 채널: command", "auto -> high_only | 채널: command"]


def test_quiet_end_of_auto_by_picking_another_mode_is_recorded(tmp_path):
    gw, audit = _gw(tmp_path)
    gw.enable_auto_mode(local=True, confirmed=True, via="web")
    gw.set_approval_mode("medium_up", via="web")  # "껐습니다" 알림 없이 자동이 끝나는 경로
    assert _rows(audit)[-1] == "auto -> medium_up | 채널: web"


def test_restart_reverting_auto_is_visible_as_a_new_start_line(tmp_path):
    first, audit = _gw(tmp_path, "run1")
    first.enable_auto_mode(local=True, confirmed=True, via="web")
    second, audit2 = _gw(tmp_path, "run2")  # 다시 시작: 자동은 저장되지 않아 시작 값으로 돌아온다
    rows = [(r["session_id"], r["detail"]) for r in audit2.rows("mode_change")]
    assert rows == [("run1", "(시작) -> high_only | 채널: start"), ("run1", "high_only -> auto | 채널: web"),
                    ("run2", "(시작) -> high_only | 채널: start")]
    assert second.approval_mode == "high_only"


# ---------------------------------------------------------------- 기록하지 않는 경우
def test_unchanged_state_writes_nothing(tmp_path):
    gw, audit = _gw(tmp_path)
    gw.enable_auto_mode(local=True, confirmed=True, via="web")
    before = len(audit.rows())
    gw.enable_auto_mode(local=True, confirmed=True, via="web")  # 이미 자동: 재확인
    gw.disable_auto_mode(via="web")
    gw.disable_auto_mode(via="web")  # 이미 꺼짐
    gw.set_approval_mode("high_only", via="web")  # 이미 같은 모드
    assert [r["detail"] for r in audit.rows("mode_change")][1:] == ["high_only -> auto | 채널: web", "auto -> high_only | 채널: web"]
    assert len(audit.rows()) == before + 1  # 끈 한 줄뿐


def test_refused_enable_writes_the_reason_only_and_the_warning_step_writes_nothing(tmp_path):
    gw, audit = _gw(tmp_path)
    assert gw.enable_auto_mode(local=False, confirmed=True, via="telegram")  # 원격
    assert gw.enable_auto_mode(local=True, confirmed=False, via="web")  # 경고 확인 안 함
    assert gw.enable_auto_mode(local=True, confirmed=False, via="command", record_refusal=False)  # 경고 보기 첫 단계
    assert gw.approval_mode == "high_only"
    assert _rows(audit) == ["(시작) -> high_only | 채널: start"]  # 바뀐 것은 없다
    assert _rows(audit, "mode_refused") == ["자동 모드 켜기 거절: 이 컴퓨터가 아님 | 채널: telegram",
                                            "자동 모드 켜기 거절: 경고를 확인하지 않음 | 채널: web"]
    assert not any(r["ok"] for r in audit.rows("mode_refused"))


def test_recording_failure_never_blocks_the_mode_change(tmp_path):
    gw = Gateway()

    def boom(kind, detail):
        raise OSError("디스크 가득")
    gw.mode_recorder = boom
    assert gw.enable_auto_mode(local=True, confirmed=True, via="web") is None
    assert gw.approval_mode == "auto"


# ---------------------------------------------------------------- 웹·명령 경로가 실제로 같은 기록을 남긴다
def test_web_and_command_paths_record_through_the_real_stack(tmp_path, ohbuba_home, monkeypatch):
    s = _stack(tmp_path, ohbuba_home, [], monkeypatch, telegram=False)
    try:
        s.gateway.bind_mode_audit(s.audit)
        _json(s, "POST", "/api/approvals/auto", {"confirm": True})
        _json(s, "POST", "/api/approvals/level", {"mode": "off_auto"})
        _json(s, "POST", "/api/approvals/auto", {})  # 확인 없이: 거절
        rows = _rows(s.audit)
        assert rows[-2:] == ["high_only -> auto | 채널: web", "auto -> high_only | 채널: web"]
        assert _rows(s.audit, "mode_refused") == ["자동 모드 켜기 거절: 경고를 확인하지 않음 | 채널: web"]
        # 화면의 3초 조회가 현재 모드를 준다(읽기)
        _json(s, "POST", "/api/approvals/auto", {"confirm": True})
        st, state = _json(s, "GET", "/api/state")
        assert st == 200 and state["approval_mode"] == "auto"
    finally:
        _close(s)


def test_state_poll_with_mode_still_needs_the_session():
    from ohbuba.gateway.web.adapter import WebAdapter
    from ohbuba.gateway.web.server import WebServer
    from test_2f5_ui_polish import web_req
    adapter = WebAdapter()
    adapter.gateway = Gateway()
    server = WebServer(adapter, port=0, clock=FakeClock())
    server.start()
    try:
        assert web_req(server.port, "GET", "/api/state")[0].status == 401  # 세션 없이는 모드도 못 읽는다
    finally:
        server.stop()


# ---------------------------------------------------------------- 모델의 도구는 감사 기록을 바꾸지 못한다
@pytest.mark.parametrize("call", [
    lambda p: ("files_edit", {"path": p, "start_line": 1, "end_line": 0, "old_text": "", "new_text": "x"}),
    lambda p: ("files_read", {"path": p}),
    lambda p: ("shell_run", {"command": f"sqlite3 {p} \"delete from audit\""}),
    lambda p: ("shell_run", {"command": f"rm {p}"}),
])
def test_agent_tools_cannot_read_or_change_the_audit_database(tmp_path, monkeypatch, call):
    use_fixture_identity(monkeypatch)
    ws = make_repo(tmp_path / "ws", {"a.txt": "x\n"})
    db = ohbuba_home() / "state.db"
    from fakes import ScriptedApprover
    approver = ScriptedApprover(False)  # 카드를 거절한다: 승인 모드와 상관없이 도구는 이 파일에 닿지 못해야 한다
    rig = make_rig(tmp_path, [tool_response(call(str(db))), text_response("끝")], workspace_root=ws, approver=approver)
    rig.audit.write("mode_change", tool="mode", detail="high_only -> auto | 채널: web")  # 지켜야 할 기록 한 줄
    rig.kernel.handle("기록을 지워줘")
    assert db.exists() and _rows(rig.audit) == ["high_only -> auto | 채널: web"]
    assert any(SECURITY_DENIED_TEXT in str(m["content"]) for m in rig.session.conversation if m["role"] == "tool")
    text = " ".join(str(m["content"]) for m in rig.session.conversation if m["role"] == "tool")
    assert "mode_change" not in text  # 읽은 내용이 모델에게 새지도 않는다


# ---------------------------------------------------------------- 화면: 모든 창에 현재 모드가 보인다
def _sync_mode_source() -> str:
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    start = js.index("  var modeTouchedAt")
    return js[start:js.index("  function describeLevel()", start)]


def _run_sync(steps: list[tuple[str, int]], *, initial_auto: bool = False) -> list[dict]:
    node = shutil.which("node")
    if node is None:
        pytest.skip("미실시: node가 없어 화면 스크립트를 돌릴 수 없음")
    code = r"""
const els = {};
function $(id) { return els[id] || (els[id] = { hidden: true, value: "high_only", textContent: "" }); }
var levelNow = "high_only", calls = [];
$("auto-banner").hidden = __AUTO__ ? false : true;
function showAuto(on) { calls.push("showAuto:" + on); $("btn-auto-off").hidden = !on; $("auto-banner").hidden = !on; if (on) $("approval-level").value = "auto"; }
function describeLevel() { calls.push("describe:" + $("approval-level").value); }
let now = 100000; Date.now = function () { return now; };
__SRC__
const out = [];
for (const [mode, at] of __STEPS__) { now = at; calls.length = 0; syncMode(mode);
  out.push({ mode: mode, banner: !$("auto-banner").hidden, offBtn: !$("btn-auto-off").hidden, level: $("approval-level").value, calls: calls.slice() }); }
process.stdout.write(JSON.stringify(out));
"""
    code = (code.replace("__AUTO__", "true" if initial_auto else "false").replace("__SRC__", _sync_mode_source())
            .replace("__STEPS__", json.dumps(steps)))
    done = subprocess.run([node, "-e", code], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_other_window_shows_auto_banner_when_server_mode_is_auto():
    out = _run_sync([("auto", 200000), ("auto", 203000), ("high_only", 206000)])
    assert out[0]["banner"] and out[0]["offBtn"] and out[0]["level"] == "auto"  # 다른 창에서 켠 자동 모드가 눈에 띄게 보인다
    assert out[1]["calls"] == []  # 이미 보이면 다시 그리지 않는다
    assert not out[2]["banner"] and not out[2]["offBtn"]  # 꺼지면 배너도 사라진다


def test_server_medium_up_updates_the_select_and_this_window_edit_is_not_overwritten():
    out = _run_sync([("medium_up", 200000)])
    assert out[0]["level"] == "medium_up" and not out[0]["banner"]
    source = _sync_mode_source()
    assert "modeTouchedAt" in source and "4000" in source  # 이 창에서 방금 바꾼 값은 4초 동안 덮지 않는다
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "syncMode(s.approval_mode)" in js  # 이미 있는 3초 상태 조회에 붙였고 새 호출은 없다
