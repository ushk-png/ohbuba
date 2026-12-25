"""점검 A 낮음(웹 화면 묶음). 서버 쪽은 가짜 서버로, 화면 스크립트는 원문을 읽어 확인한다(브라우저 없음)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from test_web import Rig

STATIC = Path(__file__).resolve().parent.parent / "src" / "ohbuba" / "gateway" / "web" / "static"
FORWARDED = {"X-Forwarded-For": "203.0.113.5"}  # 다른 기기에서 온 요청으로 보이게 한다


def js() -> str:
    return (STATIC / "app.js").read_text(encoding="utf-8")


@pytest.fixture
def rig():
    r = Rig()
    yield r
    r.close()


# ------------------------------------------------------------------ 5-7 그림·iframe으로 부른 자동 로그인
@pytest.mark.parametrize("dest", ["image", "iframe", "empty", "script"])
def test_auto_login_does_not_make_a_session_for_embedded_requests(rig, dest):
    before = len(rig.server._sessions)
    resp, _ = rig.req("GET", "/", cookie=None, headers={"Sec-Fetch-Dest": dest})
    assert resp.status == 401 and resp.getheader("Set-Cookie") is None
    assert len(rig.server._sessions) == before  # 다른 사이트가 그림 태그로 불러도 세션이 늘지 않는다


@pytest.mark.parametrize("headers", [{}, {"Sec-Fetch-Dest": "document"}])
def test_auto_login_still_opens_the_screen_on_this_computer(rig, headers):
    resp, _ = rig.req("GET", "/", cookie=None, headers=headers)  # 주소창으로 연 화면(또는 머리글이 없는 브라우저)
    assert resp.status == 302 and resp.getheader("Set-Cookie")


# ------------------------------------------------------------------ 5-26 원격 검사가 값 검사보다 먼저
def test_remote_approval_level_change_is_refused_before_the_value_is_checked(rig):
    rig.login()
    csrf = json.loads(rig.req("GET", "/api/connections")[1])["csrf"]
    resp, raw = rig.req("POST", "/api/approvals/level", {"mode": "nonsense", "csrf": csrf})  # 이 컴퓨터에서 틀린 값은 400
    assert resp.status == 400 and "승인 방식" in json.loads(raw)["error"]
    for mode in ("nonsense", "medium_up"):  # 다른 기기에서는 값과 상관없이 403
        resp, raw = rig.req("POST", "/api/approvals/level", {"mode": mode}, headers=FORWARDED)
        assert resp.status == 403 and "이 컴퓨터에서" in json.loads(raw)["error"], mode


# ------------------------------------------------------------------ 4-18 `/` 제안 목록
def test_slash_menu_comes_from_the_command_registry():
    from ohbuba.command_registry import COMMANDS
    from ohbuba.commands import slash_menu

    menu = slash_menu()
    heads = [h for h, _ in menu]
    expected = {c.slash.split(" ")[0] for c in COMMANDS if c.available}
    assert set(heads) == expected | {"/도움말"} and len(heads) == len(set(heads))
    for missing_before in ("/기억", "/백업", "/승인", "/재개", "/고침"):  # 예전 목록에 없던 명령
        assert missing_before in heads
    assert "/종료" not in heads and "/개선" not in heads  # 웹에서 못 쓰는 명령, 아직 없는 명령
    assert all(desc for _, desc in menu)  # 설명이 빈 줄은 없다


def test_screen_reads_the_slash_menu_from_the_server(rig):
    rig.login()
    resp, raw = rig.req("GET", "/api/commands")
    assert resp.status == 200 and ["/도움말", "명령 목록 전체 보기"] in json.loads(raw)["commands"]
    code = js()
    assert "var COMMANDS = [];" in code and 'api("/api/commands")' in code
    assert "/정리\", \"대화 원문을 비웁니다" not in code  # 따로 적던 목록은 없다


# ------------------------------------------------------------------ 5-9 중지 문구가 두 번 보임
def _event(text, channel):
    from ohbuba.gateway.events import USER_MESSAGE, Event

    return Event(USER_MESSAGE, "s", channel, "u1", {"text": text})


def _stop(shown_to):
    from test_2f5_ui_polish import _web_gateway

    gw, _adapter = _web_gateway()
    notes: list[tuple[str | None, str]] = []
    gw.notify = lambda text, channel=None, **kw: notes.append((channel, text))
    assert gw.submit(_event("지금 작업", "web")) == "run"
    assert gw.submit(_event("둘", "web")) == "queued" and gw.submit(_event("셋", "telegram")) == "queued"
    return gw.request_stop(shown_to=shown_to), notes


def test_stop_from_the_web_does_not_repeat_the_cancelled_line_in_the_web_chat():
    count, notes = _stop("web")
    assert count == 2 and notes == [("telegram", "대기 중이던 2개를 취소했습니다.")]  # 웹은 중지 응답으로만 보인다


def test_stop_from_elsewhere_still_tells_every_channel():
    count, notes = _stop(None)
    assert count == 2 and sorted(c for c, _ in notes) == ["telegram", "web"]


# ------------------------------------------------------------------ 4-16 승인 카드
def test_approval_card_counts_down_and_locks_its_buttons_while_sending():
    code = js()
    assert "setInterval(function () { Array.prototype.forEach.call(document.querySelectorAll(\".card-left\"), showLeft); }, 30000)" in code
    decide = code[code.index("function decide("):code.index("function applyUpdate")]
    assert "b.disabled = true" in decide and "처리 중" in decide
    assert "}, unlock);" in decide  # 요청이 실패해도 단추가 잠긴 채 남지 않는다
    assert "만료됨. 같은 요청을 다시 보내면 새 카드가 뜹니다" in code


# ------------------------------------------------------------------ 4-17 이름과 메뉴 경로
def test_approval_setting_is_called_approval_method_and_skill_path_is_real():
    code = js()
    assert '"approvals.mode": ["승인 방식 기본값"' in code and "승인 모드 기본값" not in code
    assert "설정 → 스킬 → 검토" not in code
    path = re.search(r"설정 → ([^→]+) → ([^의]+)의 \[검토\]", code)
    assert path and path.group(1).strip() == "도구와 예약" and path.group(2).strip() == "스킬과 도구"
    assert '["도구와 예약", "스킬 · 도구 · 예약 작업", ["스킬과 도구", "예약"]]' in code  # 그 경로가 실제 분류다


def test_mode_change_notice_uses_the_same_name():
    from test_2f5_ui_polish import _web_gateway

    gw, _adapter = _web_gateway()
    seen: list[str] = []
    gw.notify = lambda text, channel=None, **kw: seen.append(text)
    gw.set_approval_mode("medium_up")
    assert seen and seen[-1].startswith("승인 방식을 ")


# ------------------------------------------------------------------ 4-19 기억 패널
def test_memory_rows_show_text_first_and_edit_inline():
    code = js()
    body = code[code.index("function memEditor"):code.index("// ---", code.index("function loadMemory"))]
    assert "window.prompt" not in body  # 한 줄 입력창 대신 줄 안의 여러 줄 칸
    assert 'el("textarea")' in body  # 고치는 칸은 memEditor 하나(줄과 자세히 보기가 같이 씀)
    assert 'memCall({ op: "delete", id: it.id })' in body  # 지운 뒤 서버 답이 되돌리는 방법을 알린다(아래 시험)
    view = (STATIC / "panelview.js").read_text(encoding="utf-8")
    assert "title: it.text" in view  # 줄의 첫 줄이 기억 내용(굵게)


def test_memory_delete_reply_tells_how_to_undo(tmp_path):
    from fakes import make_rig
    from ohbuba.gateway.web.run import memory_api
    from ohbuba.memory.store import Entry
    from ohbuba.models.fake import text_response

    rig = make_rig(tmp_path, [text_response("x")])
    store = rig.kernel._memory.store
    entry = Entry(id=store.new_id(), kind="확인됨", ts="2026-12-19T09:00", session="s", text="회의는 화요일", scope="user")
    store.add(entry)
    reply = memory_api(rig.kernel, {"op": "delete", "id": entry.id}, remote=False)["message"]
    assert reply.startswith("삭제했습니다") and "되돌리" in reply


# ------------------------------------------------------------------ 4-20 키보드와 이름표
def test_keyboard_closes_panels_and_controls_have_names():
    code = js()
    esc = code[code.index('document.addEventListener("keydown"'):code.index("function trapFocus")]
    assert "closeGuide()" in esc and "closePanel(panel)" in esc
    assert "$(OPENERS[id]).focus()" in code  # 닫으면 연 단추로 돌아간다
    assert 'ctl.setAttribute("aria-labelledby", name.id)' in code
    page = (STATIC / "index.html").read_text(encoding="utf-8")
    assert 'id="mem-q" placeholder="검색" aria-label="기억 검색"' in page and 'id="mem-kind"' not in page  # 종류 고르기 상자는 칩으로 바뀜


# ------------------------------------------------------------------ 5-19 도구 횟수의 뜻
def test_tool_rows_say_runs_not_uses():
    code = js()
    assert '"실행 " + t.use_count + "회(그중 실패 "' in code and '"사용 " + t.use_count' not in code
    src = (STATIC.parents[2] / "skills" / "toolcommands.py").read_text(encoding="utf-8")
    assert "실행 {item.get('use_count') or 0}회(그중 실패" in src
