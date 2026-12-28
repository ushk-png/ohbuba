"""점검 A 중간(5) 화면·기타. 브라우저가 없어 화면 스크립트는 원문을 읽어 확인하고, 서버 쪽은 가짜 서버로 확인한다."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent.parent / "src" / "ohbuba" / "gateway" / "web" / "static"
SCRIPTS = ["app.js", "guide.js", "history.js", "home.js", "ui.js"]


def js() -> str:
    return "".join((STATIC / name).read_text(encoding="utf-8") for name in SCRIPTS)


def html() -> str:
    return (STATIC / "index.html").read_text(encoding="utf-8")


@pytest.mark.skipif(shutil.which("node") is None, reason="node 없음")
@pytest.mark.parametrize("name", SCRIPTS)
def test_scripts_parse(name):
    subprocess.run(["node", "--check", str(STATIC / name)], check=True, capture_output=True)


# ------------------------------------------------------------------ #11 고급 > 상태
def test_every_element_the_scripts_look_up_exists():
    """`$("…")`로 찾는 요소가 화면에 없으면 그 뒤 코드가 TypeError로 멈춘다(고급 > 상태가 비던 원인)."""
    ids = set(re.findall(r'id="([^"]+)"', html())) | set(re.findall(r'\.id\s*=\s*"([^"]+)"', js()))
    used = set(re.findall(r'\$\("([^"]+)"\)', js())) | set(re.findall(r'getElementById\("([^"]+)"\)', js()))
    assert sorted(used - ids) == []


# ------------------------------------------------------------------ #9 예약 양식 오류 위치
def test_schedule_form_errors_show_right_under_the_form():
    page = html()
    form_end = page.index("</form>", page.index('id="sch-form"'))
    note = page.index('id="sch-form-note"')
    assert form_end < note < page.index('id="sch-preview"')
    code = js()
    assert 'if (r.error) { formNote(r.error); return; }' in code  # 미리보기 오류
    assert "formNote(r.error || r.message)" in code  # 저장 오류


# ------------------------------------------------------------------ #7 세션이 끝나면(401) 알리기
def test_unauthorized_reply_shows_a_session_ended_banner_and_stops_reconnecting():
    page, code = html(), js()
    assert 'id="session-ended"' in page and 'id="session-reload"' in page
    assert "if (r.status === 401) sessionEnded(j.error)" in code  # 어떤 요청이든 401이면
    assert 'api("/api/state")' in code[code.index("es.onerror"):code.index("es.onerror") + 400]  # 실시간 연결이 끊기면 401인지 확인
    assert "if (sessionOver) return;" in code[code.index("function connect()"):code.index("function connect()") + 120]


def test_server_answers_401_with_a_reason_the_banner_can_show():
    """쿠키 없는 API 요청은 401과 한국어 이유를 JSON으로 받는다(띠가 그 이유를 보인다)."""
    import json

    from test_web import Rig

    rig = Rig()
    try:
        resp, raw = rig.req("GET", "/api/state", cookie=None)
        assert resp.status == 401 and "새로 고쳐" in json.loads(raw)["error"]
    finally:
        rig.close()


# ------------------------------------------------------------------ #8 설정 안에서 한 일의 결과
def test_settings_actions_report_inside_settings_not_behind_them():
    """설정은 화면 전체를 덮는다. 스킬·도구·승인 방식의 결과와 오류는 설정 아래 고정 알림 줄(#connect-note)에 쓴다."""
    code = js()
    for start in ("function appendSkillTools", "function appendUserTools", "function setLevel", "function sendPreset"):
        body = code[code.index(start):code.index("\n  }\n", code.index(start))]
        assert "setProgress(" not in body, start
    act = code[code.index("function settingsAct"):code.index("function appendSkillTools")]
    assert "b.disabled = true" in act and "처리 중" in act and 'settingsNote(x.error ? "실패: "' in act
    assert "#connect-note{position:sticky" in (STATIC / "app.css").read_text(encoding="utf-8")


# ------------------------------------------------------------------ #12 상태 알약
def _run_js_function(name: str, calls: list[str]) -> list[str]:
    import json as _json

    code = js()
    start = code.index(f"  function {name}(")
    body = code[start:code.index("\n  }\n", start) + 4]
    script = body + "\nconsole.log(JSON.stringify([" + ",".join(calls) + "]));"
    out = subprocess.run(["node", "-e", "var TG_TEXT = {On: '연결됨', Ready: '준비됨', Off: '꺼짐'};\n" + script],
                         check=True, capture_output=True, text=True, encoding="utf-8")
    return _json.loads(out.stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="node 없음")
def test_state_pill_says_in_korean_what_the_agent_is_doing():
    """서버 값 On은 "작업 중"이지 "연결됨"이 아니다. 알약은 한국어로 지금 상태를 보인다."""
    got = _run_js_function("agentText", [
        'agentText({label: "Ready", reason: "대기 중, 바로 쓸 수 있음"})',
        'agentText({label: "On", reason: "작업 중"})',
        'agentText({label: "On", reason: "승인을 기다리는 중"})',
        'agentText({label: "On", reason: "예약 실행 중: 아침 점검"})',
        'agentText({label: "Off", reason: "일시 정지, /재개 · 로그인이 만료됐습니다"})',
        'agentText({label: "Off", reason: "모델을 만들지 못했습니다"})',
        'agentText({label: "연결 끊김", cls: "offline"})',
    ])
    assert got == ["대기 중", "작업 중", "승인 기다림", "예약 실행 중", "일시 정지", "사용 불가", "연결 끊김"]
    assert _run_js_function("tgText", ['tgText("On")', 'tgText("Ready")', 'tgText("Off")']) == ["연결됨", "준비됨", "꺼짐"]
    assert ">Ready<" not in html()


# ------------------------------------------------------------------ #15 이어 가기 단추
def test_resume_command_is_chosen_by_why_the_work_stopped(tmp_path):
    from fakes import make_rig
    from ohbuba.kernel.loop import _Paused
    from ohbuba.models.fake import text_response

    rig = make_rig(tmp_path, [text_response("답")])
    kernel = rig.kernel
    assert kernel.resume_command() is None
    kernel._paused = _Paused(elapsed=1.0, kind="quota")
    assert kernel.resume_command() == "/재개"
    kernel._paused = _Paused(elapsed=1.0, kind="limit", limit_kind="time")
    assert kernel.resume_command() == "/계속"


def test_paused_answer_gets_one_resume_button_that_asks_the_server_which_command():
    code = js()
    render = code[code.index("  function render(item)"):code.index("  function render(item)") + 1500]
    assert 'if (item.outcome === "paused") node.appendChild(resumeButton());' in render
    button = code[code.index("function resumeButton"):code.index("function send()")]
    assert 'api("/api/state")' in button and 'api("/command", { text: s.resume' in button
    assert "/재개" not in button and "/계속" not in button  # 화면이 명령을 고르지 않는다


def test_web_state_reports_the_resume_command(tmp_path):
    """설정 패널이 읽는 /api/state에 이어 갈 명령이 들어 있다(화면 단추가 이것을 보낸다)."""
    from fakes import FakeClock, make_rig
    from ohbuba.config import load_config
    from ohbuba.gateway.hub import Gateway
    from ohbuba.kernel.loop import _Paused
    from ohbuba.models.fake import text_response
    from test_2f3_usage_accuracy import web_state

    config = load_config()
    gw = Gateway(policy=config.approval_policy())
    rig = make_rig(tmp_path, [text_response("답")], config=config, approver=gw, clock=FakeClock())
    assert web_state(config, gw, rig)["resume"] is None
    rig.kernel._paused = _Paused(elapsed=1.0, kind="limit", limit_kind="steps")
    assert gw._adapters["web"].state_fn()["resume"] == "/계속"  # 같은 상태 함수를 다시 읽는다


# ------------------------------------------------------------------ #14 Telegram 페어링 QR
def test_pairing_poll_carries_a_qr_of_the_link_and_drops_it_once_discarded(tmp_path, monkeypatch):
    import json

    from ohbuba.gateway.web import server as web_server
    from test_web_connect import GOOD, ConnectRig

    seen = []
    monkeypatch.setattr(web_server, "_qr_svg", lambda text: seen.append(text) or "<svg>qr</svg>")
    rig = ConnectRig(tmp_path)
    rig.login()
    try:
        rig.post("/api/connect/telegram/token", {"token": GOOD})
        rig.post("/api/connect/telegram/pairing", {})
        body = json.loads(rig.req("GET", "/api/connect/pairing")[1])
        assert body["active"] is True and body["qr_svg"] == "<svg>qr</svg>" and seen == [body["link"]]
        for _ in range(3):  # 틀린 코드 세 번이면 폐기된다
            rig.bot.push_message(42, "/start 000000", date=rig.clock.time())
        body = json.loads(rig.req("GET", "/api/connect/pairing")[1])
        assert body["discarded"] is True and "qr_svg" not in body
    finally:
        rig.close()


def test_pairing_box_shows_the_qr_and_a_new_code_button_when_discarded():
    page, code = html(), js()
    box = page[page.index('id="pair-box"'):page.index("</div>", page.index('id="pair-qr"') + 30) + 200]
    assert 'id="pair-qr"' in box and 'id="pair-again"' in box
    assert "qr.innerHTML = r.qr_svg" in code
    poll = code[code.index("function pollPair"):code.index("function saveLan")]
    assert '$("pair-again").hidden = false' in poll
    assert '$("pair-again").onclick = function () { startPairing(); };' in code


# ------------------------------------------------------------------ #13 설정 정리
def _block(code: str, start: str, end: str) -> str:
    i = code.index(start)
    return code[i:code.index(end, i) + len(end)]


@pytest.mark.skipif(shutil.which("node") is None, reason="node 없음")
def test_settings_are_grouped_so_general_stays_short_and_names_do_not_collide():
    import json as _json

    from ohbuba.config_schema import SETTINGS

    code = js()
    script = "\n".join([
        _block(code, "  var WORKSTYLE_KEYS = [", "];"),
        _block(code, "  var GROUPS = [", "];"), _block(code, "  var CATEGORIES = [", "];"),
        _block(code, "  function categoryOf(group) {", "\n  }"), _block(code, "  function groupOf(key) {", "\n  }"),
        _block(code, "  var HIDDEN_KEYS = {", "};"),
        "var keys = " + _json.dumps([s.path for s in SETTINGS]) + ";",
        "var out = {}; keys.forEach(function (k) { if (k === 'config_version' || HIDDEN_KEYS[k]) return;"
        " var c = categoryOf(groupOf(k))[0]; (out[c] = out[c] || []).push(k); });",
        "console.log(JSON.stringify({cats: out, groups: GROUPS.map(function (g) { return g[0]; })}));",
    ])
    got = _json.loads(subprocess.run(["node", "-e", script], check=True, capture_output=True, text=True,
                                     encoding="utf-8").stdout)
    freq = 3  # "자주 쓰는 설정"은 위 키를 한 번 더 보인다
    workstyle = {"methods.enabled", "gear.enabled", "signals.enabled", "multi_item.enabled", "knowhow_link.enabled", "gear3.max_minutes",
                 "compare.enabled", "compare.run_limit_usd", "compare.month_limit_usd",
                 "gear3.max_usd", "supervisor.plan_check.enabled", "supervisor.checkpoint.enabled",
                 "supervisor.verify.enabled"}  # "작업 방식" 묶음(사용자 결정, 설계서 6단계)
    rest = [k for k in got["cats"]["일반"] if k not in workstyle]
    assert set(got["cats"]["일반"]) - set(rest) == workstyle
    assert len(rest) + freq <= 10, rest
    assert all(k.startswith(("ui.", "queue.")) for k in rest)
    assert "예산과 모델" not in got["groups"] and "예산과 한도" in got["groups"]
    assert all(k in got["cats"]["연결과 모델"] for k in ("pairing.code_digits", "attachments.keep_days"))
    assert "memory.session_retention_days" not in sum(got["cats"].values(), [])  # 옛 키는 숨긴다
    assert '"skills.enabled": ["스킬 사용"' in code  # 제목이 "사용" 한 낱말이 아니다


# ------------------------------------------------------------------ 7절 #8 문구로 분기하지 않기
class _FakeSchedStore:
    def __init__(self, *, error=None, bad=None, enabled=False, others=0, cap=20):
        self.error, self.bad, self.enabled, self.others = error, bad, enabled, others
        self.cfg = {"schedule": {"max_schedules": cap}}
        self.turned_on = False

    def load(self, sid):
        from types import SimpleNamespace

        return SimpleNamespace(error=self.error, enabled=self.enabled)

    def verify(self, sid):
        return self.bad

    def load_all(self):
        from types import SimpleNamespace

        return [SimpleNamespace(runnable=True, id=f"s{i}") for i in range(self.others)]

    def set_enabled(self, sid, on):
        self.turned_on = on


def test_schedule_resume_reports_success_as_a_value_not_a_sentence():
    from ohbuba.schedule.commands import _resume, resume_result

    store = _FakeSchedStore()
    ok, text = resume_result(store, "a1")
    assert ok and store.turned_on and _resume(_FakeSchedStore(), "a1") == text
    ok, text = resume_result(_FakeSchedStore(bad="파일이 바뀜"), "a1", check_with="'파일 확인'으로")
    assert not ok and "'파일 확인'으로" in text and "/예약 수정" not in text
    assert "/예약 수정 a1로" in _resume(_FakeSchedStore(bad="파일이 바뀜"), "a1")  # 명령 쪽 문장은 그대로
    assert resume_result(_FakeSchedStore(others=2, cap=2), "a1")[0] is False
    assert resume_result(_FakeSchedStore(error="읽을 수 없음"), "a1") == (False, "읽을 수 없음")


def test_schedule_web_api_does_not_branch_on_message_text():
    from ohbuba.schedule import web_api

    source = Path(web_api.__file__).read_text(encoding="utf-8")
    assert "text.startswith(" not in source and "text.replace(" not in source


# ------------------------------------------------------------------ 7절 #15 조용히 꺼지는 기능 알리기
def test_history_that_cannot_open_says_so_in_status_and_the_log(tmp_path, monkeypatch, caplog):
    import logging

    from fakes import make_rig
    from ohbuba.kernel import loop
    from ohbuba.models.fake import text_response

    def broken(path):
        raise OSError("디스크 오류")

    monkeypatch.setattr(loop, "SessionLog", broken)
    with caplog.at_level(logging.WARNING, logger="ohbuba"):
        rig = make_rig(tmp_path, [text_response("답")])
    assert any("대화 기록(state.db)을 열지 못해" in r.getMessage() for r in caplog.records)
    assert any("대화 기록을 열지 못해 꺼져 있습니다" in w for w in rig.kernel.status_info().warnings)
    rig.kernel.handle("안녕")  # 실행 뒤에도 남는다(한 번만)
    warnings = rig.kernel.status_info().warnings
    assert sum("대화 기록을 열지 못해" in w for w in warnings) == 1


def test_config_guard_that_cannot_start_warns_instead_of_going_quiet(tmp_path, monkeypatch):
    from fakes import make_rig
    from ohbuba.models.fake import text_response, tool_response
    from ohbuba.safety import config_guard

    def broken(self):
        raise OSError("읽을 수 없음")

    monkeypatch.setattr(config_guard.ConfigGuard, "snapshot", broken)
    (tmp_path / "ws").mkdir()
    (tmp_path / "ws" / "a.txt").write_text("x", encoding="utf-8")
    rig = make_rig(tmp_path, [tool_response(("files_read", {"path": "a.txt"})), text_response("읽었습니다")])
    rig.kernel.handle("a.txt 읽어 줘")
    assert any("설정 감시를 켜지 못했습니다" in w for w in rig.kernel.status_info().warnings)


def test_a_broken_progress_screen_is_logged_not_swallowed():
    import io

    from ohbuba.gateway.hub import Gateway

    gw = Gateway()
    gw.log = io.StringIO()

    def broken(step, steps):
        raise RuntimeError("화면 오류")

    gw.progress_listeners.append(broken)
    gw.progress_event("tool", "파일 읽는 중")
    assert "진행 표시 전달 실패: RuntimeError" in gw.log.getvalue()


# ------------------------------------------------------------------ #10 효과 없는 "자세히를 항상 펼침"(사용자 결정: 화면에서 뺀다)
def test_details_always_open_is_off_the_settings_screen_but_kept_in_config():
    from ohbuba.config_schema import BY_PATH

    code = js()
    freq = code[code.index("  var FREQ = ["):code.index("];", code.index("  var FREQ = ["))]
    assert "ui.details_always_open" not in freq
    hidden = code[code.index("  var HIDDEN_KEYS = {"):code.index("};", code.index("  var HIDDEN_KEYS = {"))]
    assert '"ui.details_always_open": true' in hidden
    assert "ui.details_always_open" in BY_PATH  # 저장된 값과 키는 그대로 둔다
