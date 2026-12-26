"""동시 대화 마무리 1단계: 상한 2의 화면 이동, 대화별 스킬 상태, 첨부 읽기 범위, 승인 카드 구분. 가짜 모델·임시 HOME만 쓴다."""

from __future__ import annotations

import argparse
import io
import json
import re
import threading
import time
from types import SimpleNamespace

import pytest

from fakes import make_rig
from ohbuba import history
from ohbuba.attachments.names import uploads_root
from ohbuba.config import Config
from ohbuba.gateway.base import ApprovalReply
from ohbuba.gateway.cards import ApprovalPolicy
from ohbuba.gateway.events import USER_MESSAGE, Event
from ohbuba.gateway.hub import Gateway
from ohbuba.gateway.labels import distinct_titles
from ohbuba.gateway.queue import QueuedTask
from ohbuba.gateway.web.adapter import WebAdapter
from ohbuba.gateway.web.run import conversation_roster, run_web
from ohbuba.models.fake import text_response, tool_response
from ohbuba.tools.base import ToolEnv, ToolRegistry
from ohbuba.tools.doc_read import DocRead
from ohbuba.tools.files_read import FilesRead
from ohbuba.tools.files_search import FilesSearch
from ohbuba.tools.workspace import Workspace
from test_conv_concurrent_two import config, hub_rig, pump, rig_with_router, start_first
from test_skill_steps import FULL, LOAD
from test_skill_steps import make as make_skill_rig


# ------------------------------------------------------------------ 화면 이동(history)
def open_view(kernel, gateway, cid):
    return history.api(kernel, gateway, "open", {"id": cid}, local=True)[1]


def web_op(kernel, gateway, op, cid=""):
    return history.api(kernel, gateway, op, {"id": cid}, local=True)


def make_old(rig) -> str:
    """기록에만 남은 지난 대화 하나를 만들고 번호를 돌려준다."""
    cid = rig.kernel.conversation_id
    rig.kernel.handle("지난 질문")
    rig.kernel.new_conversation()
    return cid


def test_with_cap_1_the_running_conversation_blocks_new_and_moving_but_opens_read_only(tmp_path):
    rig, router = rig_with_router(tmp_path, 1)
    old = make_old(rig)
    _, t = start_first(rig, router)
    status, body = web_op(rig.kernel, None, "new")
    assert status == 409 and body["error"] == history.NEW_BUSY_WEB
    status, body = web_op(rig.kernel, None, "continue", old)
    assert status == 409 and body["error"] == history.SWITCH_BUSY_WEB
    seen = open_view(rig.kernel, None, old)
    assert seen["busy"] and seen["busy_why"] == history.BUSY_ONE_WHY and seen["multi"] is False
    router.release.set()
    t.join(20)
    assert not open_view(rig.kernel, None, old)["busy"]


def test_with_cap_2_one_running_conversation_allows_new_and_moving_and_the_run_goes_on(tmp_path):
    rig, router = rig_with_router(tmp_path, 2)
    old = make_old(rig)
    ctx0, t = start_first(rig, router)
    first = ctx0.session.conversation_id
    assert not open_view(rig.kernel, None, old)["busy"]
    assert web_op(rig.kernel, None, "continue", old)[0] == 200  # 지난 대화를 둘째 자리에서 연다
    assert rig.kernel.conversation_id == old and ctx0.run is not None and len(rig.kernel.contexts) == 2
    status, body = web_op(rig.kernel, None, "continue", first)  # 도는 대화를 보러 돌아온다
    assert status == 200 and body["message"].startswith(history.LIVE_NOTE) and rig.kernel.conversation_id == first
    assert web_op(rig.kernel, None, "new")[0] == 200  # 도는 대화를 보는 중의 새 대화: 쉬는 자리를 새로 쓴다
    assert len(rig.kernel.contexts) == 2 and ctx0.run is not None and ctx0.session.conversation_id == first
    router.release.set()
    t.join(20)
    assert [m["content"] for m in ctx0.session.conversation if m["role"] == "assistant"] == ["첫째 답"]


def test_with_cap_2_full_blocks_new_and_other_moves_but_live_ones_can_be_viewed(tmp_path):
    rig, router = rig_with_router(tmp_path, 2)
    old = make_old(rig)
    ctx0, t = start_first(rig, router)
    second = rig.kernel.new_conversation()
    ctx1 = rig.kernel.context_for(second)
    ctx1.run = object()  # 둘째도 도는 중
    try:
        status, body = web_op(rig.kernel, None, "new")
        assert status == 409 and "모두 실행 중" in body["error"]
        status, body = web_op(rig.kernel, None, "continue", old)
        assert status == 409 and body["error"] == history.BUSY_FULL_WHY.format(n=2)
        seen = open_view(rig.kernel, None, old)
        assert seen["busy"] and seen["busy_why"] == history.BUSY_FULL_WHY.format(n=2) and seen["multi"] is True
        assert not open_view(rig.kernel, None, ctx0.session.conversation_id)["busy"]
        assert web_op(rig.kernel, None, "continue", ctx0.session.conversation_id)[0] == 200
    finally:
        ctx1.run = None
        router.release.set()
        t.join(20)


def test_a_queued_task_counts_as_running_and_its_context_is_not_reused(tmp_path):
    rig, router, gateway, workers = hub_rig(tmp_path)
    rig.kernel.conversation_working = gateway.is_working
    first = rig.kernel.conversation_id
    gateway.queue.submit(QueuedTask("web", "u", "둘째 질문"))  # 대기열에만 있고 커널에는 아직 안 들어감
    assert gateway.is_working(first) and rig.kernel.running_conversations() == 1
    before = rig.kernel.contexts[0].session.conversation_id
    rig.kernel.new_conversation()
    assert rig.kernel.contexts[0].session.conversation_id == before and len(rig.kernel.contexts) == 2


def test_a_command_running_as_that_conversations_own_task_resets_it_in_place(tmp_path):
    rig, _, gateway, workers = hub_rig(tmp_path)
    rig.kernel.conversation_working = gateway.is_working
    second_context_count: list[int] = []
    workers._handler = lambda task: (rig.kernel.new_conversation(), second_context_count.append(len(rig.kernel.contexts)))
    gateway.queue.submit(QueuedTask("web", "u", "/새"))
    assert pump(workers, lambda: second_context_count)
    with rig.kernel.use_context(rig.kernel.contexts[0]):  # 묶인 스레드
        rig.kernel.new_conversation()
    assert second_context_count == [1] and len(rig.kernel.contexts) == 1


def test_status_is_shown_per_conversation_and_a_running_one_cannot_be_deleted(tmp_path):
    rig, router = rig_with_router(tmp_path, 2)
    ctx0, t = start_first(rig, router)
    first = ctx0.session.conversation_id
    second = rig.kernel.new_conversation()
    adapter = WebAdapter(ApprovalPolicy())
    gateway = SimpleNamespace(_adapters={"web": adapter}, queue=SimpleNamespace(running=None))
    assert history.status_of(rig.kernel, gateway, first) == "running" and history.status_of(rig.kernel, gateway, second) == ""
    adapter._emit("item", {"type": "card", "state": "pending", "card_id": "c", "title": "x", "conversation_id": first})
    assert history.status_of(rig.kernel, gateway, first) == "approval"
    assert history.delete_one(rig.kernel, None, first) == history.BUSY_TEXT  # 보고 있지 않은 도는 대화
    router.release.set()
    t.join(20)


def test_screen_reset_keeps_cards_that_still_wait(tmp_path):
    adapter = WebAdapter(ApprovalPolicy())
    adapter._emit("item", {"type": "user", "text": "지난 글"})
    adapter._emit("item", {"type": "card", "state": "pending", "card_id": "p", "title": "대기", "conversation_id": "A"})
    adapter._emit("item", {"type": "card", "state": "approved", "card_id": "d", "title": "끝남", "conversation_id": "A"})
    adapter.reset_view("옮김", multi=True)
    items = adapter.history(local=True)["items"]
    assert [i.get("card_id") for i in items if i["type"] == "card"] == ["p"]
    assert not any(i["type"] == "user" for i in items) and adapter.pending_conversations() == {"A"}
    adapter.mark_card("p", "approved")  # 남긴 카드는 그대로 닫힌다
    assert adapter.pending_conversations() == set()


# ------------------------------------------------------------------ 자동 모드 안내
def notices(gateway) -> list[str]:
    seen: list[str] = []
    gateway.notify = lambda text, *a, **k: seen.append(text)
    return seen


@pytest.mark.parametrize("count, expected", [(1, 0), (2, 1)])
def test_auto_mode_tells_about_the_other_conversation_only_when_there_are_two(count, expected):
    gateway = Gateway()
    gateway.local_conversations_fn = lambda: count
    seen = notices(gateway)
    assert gateway.enable_auto_mode(local=True, confirmed=True) is None
    assert seen.count("다른 대화도 자동이 됩니다.") == expected


# ------------------------------------------------------------------ 카드의 제목·번호
def test_titles_are_shown_far_enough_to_tell_two_conversations_apart():
    same = "보고서 정리해 줘 그리고 "
    a, b = distinct_titles([(same + "삭제해", "aaaaaaaa"), (same + "보내줘", "bbbbbbbb")])
    assert a != b and a.startswith(same) and b.startswith(same)
    assert distinct_titles([("짧은 제목", "a1"), ("", "0123456789")]) == ["짧은 제목", "012345"]


def test_the_roster_is_numbered_by_conversation_slot_and_hidden_with_one(tmp_path):
    rig, router = rig_with_router(tmp_path, 2)
    _, t = start_first(rig, router)
    second = rig.kernel.new_conversation()
    roster = conversation_roster(rig.kernel)
    assert [r["number"] for r in roster] == [1, 2] and roster[1]["id"] == second
    third = rig.kernel.new_conversation()  # 둘째 자리가 새 번호를 써도 자리 번호는 그대로
    assert [(r["number"], r["id"]) for r in conversation_roster(rig.kernel)][1] == (2, third)
    router.release.set()
    t.join(20)


# ------------------------------------------------------------------ 첨부 읽기 범위(맞는 예시·틀린 예시)
def stored(session: str, name: str, text: str):
    folder = uploads_root() / session
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(text, encoding="utf-8")
    return path


def run_tool(tool, args, env):
    return ToolRegistry([tool]).execute(tool.name, json.dumps(args), env)


@pytest.mark.parametrize("tool", [FilesRead(), DocRead()], ids=["files_read", "doc_read"])
def test_a_tool_reads_its_own_attachment_and_not_another_sessions(tmp_path, tool):
    mine = stored("mine", "a-note.txt", "내 첨부 글")
    other = stored("other", "b-note.txt", "남의 첨부 글")
    ws = tmp_path / "ws"
    ws.mkdir()
    env = ToolEnv(Workspace([ws]), session_id="mine")
    ok = run_tool(tool, {"path": str(mine)}, env)
    assert ok.ok and "내 첨부 글" in ok.text
    env.outside_ok = True  # 승인한 '작업 폴더 밖' 읽기여도 다른 대화의 첨부는 안 된다
    bad = run_tool(tool, {"path": str(other)}, env)
    assert not bad.ok and "남의 첨부 글" not in bad.text


def test_searching_the_uploads_folder_or_above_skips_other_sessions(tmp_path):
    stored("mine", "a-note.txt", "바늘 mine")
    stored("other", "b-note.txt", "바늘 other")
    ws = tmp_path / "ws"
    ws.mkdir()
    env = ToolEnv(Workspace([ws]), session_id="mine")
    own = run_tool(FilesSearch(), {"pattern": "바늘", "path": str(uploads_root() / "mine")}, env)
    assert own.ok and "바늘 mine" in own.text
    assert not run_tool(FilesSearch(), {"pattern": "바늘", "path": str(uploads_root())}, env).ok
    env.outside_ok = True
    above = run_tool(FilesSearch(), {"pattern": "바늘", "path": str(uploads_root().parent)}, env)
    assert "바늘 other" not in above.text


def test_the_kernel_gives_each_conversation_its_own_attachment_folder(tmp_path):
    rig, router = rig_with_router(tmp_path, 2)
    ctx0, t = start_first(rig, router)
    second = rig.kernel.new_conversation()
    ctx1 = rig.kernel.context_for(second)
    mine = stored(ctx0.session.session_id, "a-note.txt", "첫째 첨부")
    assert run_tool(FilesRead(), {"path": str(mine)}, ctx0.env).ok
    assert not run_tool(FilesRead(), {"path": str(mine)}, ctx1.env).ok
    router.release.set()
    t.join(20)


# ------------------------------------------------------------------ 스킬 상태
def test_web_and_telegram_do_not_share_the_loaded_skill_state_or_required_steps(tmp_path):
    rig = make_skill_rig(tmp_path, [LOAD, text_response("어느 주제인가요?"),  # 컴퓨터: 되묻는 동안 필수 단계가 남는다
                                    text_response("텔레그램 답"), LOAD, text_response(FULL), text_response(FULL)])
    rig.kernel.handle("해 줘")
    web = rig.kernel._skills
    telegram = rig.kernel.channel_context("telegram")
    assert telegram.skills.loaded == [] and telegram.skills.required == {} and not telegram.skills.asked
    with rig.kernel.use_context(telegram):
        rig.kernel.handle("다른 질문")  # 컴퓨터의 필수 단계를 이 대화에 묻지 않는다
        assert len(rig.model.requests) == 3
        rig.kernel.handle("아이디어 내 줘")
    loaded = [m["content"] for m in rig.model.requests[4].messages if m.get("role") == "tool"]
    assert "지침 본문" in loaded[-1] and "이미 불러왔습니다" not in loaded[-1]
    assert web.asked and list(web.required) == ["ideas"] and telegram.skills.required is not web.required


def test_each_conversation_keeps_its_own_loaded_and_picked_skills(tmp_path):
    rig, router = rig_with_router(tmp_path, 2)
    ctx0, t = start_first(rig, router)
    with rig.kernel.use_context(ctx0):
        rig.kernel._skills.loaded.append("보고서")
        rig.kernel._skills.pending_picks.append("보고서")
    second = rig.kernel.new_conversation()
    ctx1 = rig.kernel.context_for(second)
    assert ctx1.skills is not ctx0.skills and ctx1.env.skills is ctx1.skills and ctx0.env.skills is ctx0.skills
    assert ctx1.skills.loaded == [] and ctx1.skills.pending_picks == []
    assert ctx0.skills.loaded == ["보고서"] and rig.kernel.skills_loaded() == ("보고서",)
    router.release.set()
    t.join(20)


# ------------------------------------------------------------------ 웹 전체: 카드 둘
def wait(cond, what, seconds=20):
    end = time.time() + seconds
    while time.time() < end:
        if cond():
            return
        time.sleep(0.05)
    raise AssertionError(f"기다리다 멈춤: {what}")


@pytest.mark.serial  # 웹 화면이 8초 안에 켜져야 한다
def test_two_cards_from_two_web_conversations_carry_their_own_conversation_and_answers_do_not_cross(tmp_path, monkeypatch):
    cfg = config(2)
    gw = Gateway(policy=ApprovalPolicy(), max_concurrent=2)
    rig = make_rig(tmp_path, [], config=cfg, approver=gw)
    held = threading.Event()

    def model(request):
        text = " ".join(str(m["content"]) for m in request.messages if m["role"] == "user")
        done = any(m.get("role") == "tool" for m in request.messages)
        if done:
            return text_response("끝")
        name = "a.txt" if "첫째" in text else "b.txt"
        if "첫째" in text:
            held.wait(20)
        return tool_response(("shell_run", {"command": f"touch {name} && curl https://x.example/{name}"}))

    rig.model.complete = model
    gw.conversation_fn = lambda: rig.kernel.conversation_id
    gw.conversations_fn = lambda: [c.session.conversation_id for c in rig.kernel.contexts if c.session is not None]
    gw.title_fn = rig.kernel.conversation_title
    adapters: list[WebAdapter] = []
    original = WebAdapter.__init__
    monkeypatch.setattr(WebAdapter, "__init__", lambda self, *a, **k: (original(self, *a, **k), adapters.append(self))[0])
    out, err, stop = io.StringIO(), io.StringIO(), threading.Event()
    ns = argparse.Namespace(lan=False, port=0, config=None, config_sub=None)
    thread = threading.Thread(target=lambda: run_web(ns, Config(raw=cfg.raw), gw, rig.kernel, rig.observer, rig.audit,
                                                     rig.session, out, err, until=stop), daemon=True)
    thread.start()
    try:
        wait(lambda: re.search(r"웹 화면이 켜졌습니다", out.getvalue()), "웹 화면 시작")
        adapter = adapters[0]
        first = rig.kernel.conversation_id
        assert gw.submit(Event(USER_MESSAGE, "s", "web", "web-local", {"text": "첫째 일"})) == "run"
        wait(lambda: rig.kernel.context_for(first).run is not None, "첫째 시작")
        assert "conversations" not in adapter.state_fn()  # 대화가 하나뿐이면 번호를 주지 않는다
        second = rig.kernel.new_conversation()
        assert gw.submit(Event(USER_MESSAGE, "s", "web", "web-local", {"text": "둘째 일"})) == "run"
        held.set()
        wait(lambda: len(adapter.pending_cards()) == 2, "카드 둘")
        cards = [i for i in adapter.history(local=True)["items"] if i["type"] == "card" and i["state"] == "pending"]
        assert sorted(c["conversation_id"] for c in cards) == sorted([first, second])
        numbers = {r["id"]: r["number"] for r in adapter.state_fn()["conversations"]}
        assert numbers == {first: 1, second: 2} and adapter.state_fn()["viewed_conversation"] == second
        by_conv = {c["conversation_id"]: c for c in cards}
        adapter.respond(by_conv[second]["card_id"], False, "", local=True)
        wait(lambda: len(adapter.pending_cards()) == 1, "둘째 카드만 닫힘")
        assert adapter.pending_conversations() == {first} and rig.kernel.context_for(first).run is not None
        gw.respond("web", ApprovalReply(by_conv[first]["card_id"], False, None))
        wait(lambda: rig.kernel.context_for(first).run is None, "첫째 끝")
        assert not (tmp_path / "ws" / "a.txt").exists() and not (tmp_path / "ws" / "b.txt").exists()
    finally:
        held.set()
        stop.set()
        thread.join(10)
