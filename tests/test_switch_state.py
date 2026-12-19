"""대화를 바꿀 때 이전 대화의 상태가 따라오지 않고, 이 대화의 모델은 되돌아오는지."""

from __future__ import annotations

import pytest

from fakes import make_rig
from ohbuba import history
from ohbuba.errors import ConversationBusy
from ohbuba.gateway.web.adapter import WebAdapter
from ohbuba.kernel.loop import _Paused
from ohbuba.models.fake import text_response


def _kernel(tmp_path, steps=None):
    rig = make_rig(tmp_path, steps or [text_response("답")])
    return rig, rig.kernel


def test_new_conversation_drops_the_paused_task_but_keeps_the_plan(tmp_path):
    _, k = _kernel(tmp_path)
    from ohbuba.context import Plan

    k._session.plan = Plan("목표", ("1단계",), 0)
    k._paused = _Paused(elapsed=30.0, kind="limit")
    note = history.new_one(k, None)
    assert k.paused_kind is None and k._session.plan is not None  # /정리와 같은 동작: 계획은 남긴다
    assert history.PAUSED_NOTE.strip() in note


def test_continue_also_drops_the_paused_task(tmp_path):
    _, k = _kernel(tmp_path)
    k.handle("옛 질문")
    old = k.conversation_id
    k.new_conversation()
    from ohbuba.context import Plan

    k._session.plan = Plan("다른 대화의 목표", ("남음",), 0)
    k._paused = _Paused(elapsed=5.0, kind="limit")
    note = history.continue_one(k, None, old)
    assert k.paused_kind is None and history.PAUSED_NOTE.strip() in note
    assert k._session.plan is None  # 지난 대화로 옮겨 가면 다른 대화의 계획은 따라오지 않는다


def test_switch_is_refused_while_a_run_is_in_progress(tmp_path):
    _, k = _kernel(tmp_path)
    before = k.conversation_id
    k._run = object()
    with pytest.raises(ConversationBusy):
        k.new_conversation()
    with pytest.raises(ConversationBusy):
        k.continue_conversation("아무 대화")
    assert k.conversation_id == before
    assert history.new_one(k, None) == history.BUSY_TEXT
    assert "중지하세요" in k.tidy()
    k._run = None


def test_reset_view_clears_the_result_files_of_the_old_conversation():
    adapter = WebAdapter()
    adapter.result_files = [{"path": "a.txt", "kind": "file"}]
    adapter.reset_view()
    assert adapter.result_files == []


def test_each_conversation_gets_its_own_model_back(tmp_path, monkeypatch):
    from ohbuba.models import provider

    real = provider.check_model_choice  # 가짜 공급자의 모델은 하나뿐이라 둘째 이름만 허용한다
    monkeypatch.setattr(provider, "check_model_choice",
                        lambda p, m, e: None if m == "고른-모델" else real(p, m, e))
    _, k = _kernel(tmp_path, [text_response("가"), text_response("나"), text_response("다")])
    default = k._config.model_name
    k.choose_model("고른-모델", "")
    k.handle("A 대화")
    first = k.conversation_id
    k.new_conversation()
    assert k.model_name == default  # 새 대화는 기본 모델
    k.handle("B 대화")
    history.continue_one(k, None, first)
    assert k.model_name == "고른-모델"  # 돌아오면 그 대화의 모델
    assert k._session_log.conversation(first)["model"] == "고른-모델"


def test_a_model_that_left_the_catalog_falls_back_to_the_default(tmp_path):
    _, k = _kernel(tmp_path)
    k.handle("질문")
    cid = k.conversation_id
    k._session_log.set_model(cid, "없어진-모델", "")
    k.new_conversation()
    history.continue_one(k, None, cid)
    assert k.model_name == k._config.model_name


def test_continue_counts_the_old_user_texts_as_requests_only_for_the_first_task(tmp_path):
    from types import SimpleNamespace

    from ohbuba.safety import modes

    rig, k = _kernel(tmp_path, [text_response("old.txt 는 보호 파일이 아닙니다"), text_response("끝"), text_response("끝")])
    k.handle("old.txt 를 지워줘")
    old = k.conversation_id
    k.new_conversation()
    history.continue_one(k, None, old)
    gate, env = k._gate, k._env
    delete = SimpleNamespace(name="files_delete")
    k._accept("그거 지워줘", None, ())
    assert "old.txt" in k._session.past_requests  # 인용에 든 사용자 글
    assert "보호 파일" not in k._session.past_requests  # 답변 글은 넣지 않는다
    assert gate._origin_of(delete, {"path": "old.txt"}, env, modes.Tier.HIGH).user
    assert not gate._origin_of(delete, {"path": "보호.txt"}, env, modes.Tier.HIGH).user  # 사용자가 쓰지 않은 대상
    assert not gate._origin_of(delete, {"path": "old.txt"}, env, modes.Tier.PROTECTED).user  # 설정·보안 변경은 이번 메시지만
    k._accept("다음 요청", None, ())
    assert k._session.past_requests == ""  # 다음 메시지로는 넘어가지 않는다
    assert not gate._origin_of(delete, {"path": "old.txt"}, env, modes.Tier.HIGH).user


def test_switching_again_drops_the_pending_old_requests(tmp_path):
    _, k = _kernel(tmp_path)
    k.handle("old.txt 를 지워줘")
    old = k.conversation_id
    k.new_conversation()
    history.continue_one(k, None, old)
    assert "old.txt" in k._session.history_requests_pending
    k.new_conversation()
    assert k._session.history_requests_pending == "" and k._session.past_requests == ""


def test_telegram_gets_its_own_conversation_and_keeps_it(tmp_path):
    from ohbuba.history import ChannelConversation

    _, k = _kernel(tmp_path, [text_response("웹 답"), text_response("폰 답"), text_response("폰 답2"), text_response("웹 답2")])
    seen: list[str] = []
    k.conversation_listeners.append(lambda cid, why: seen.append(why))
    tg = ChannelConversation()
    k.handle("웹에서 시작")
    web_cid = k.conversation_id
    tg.enter(k)  # 서버를 시작한 뒤 첫 텔레그램 메시지: 새 대화
    assert k.conversation_id != web_cid and seen[-1] == "telegram"
    k.handle("폰에서 보냄")
    tg.leave(k)
    tele_cid = k.conversation_id
    assert tg.cid == tele_cid
    history.continue_one(k, None, web_cid)  # 웹에서 다른 대화로 옮겨 감
    assert k.conversation_id == web_cid
    tg.enter(k)  # 다음 텔레그램 메시지는 텔레그램 대화로 돌아온다
    assert k.conversation_id == tele_cid
    k.handle("폰에서 또")
    tg.leave(k)
    assert [m["text"] for m in k._session_log.messages_of(tele_cid) if m["role"] == "user"] == ["폰에서 보냄", "폰에서 또"]
    assert [m["text"] for m in k._session_log.messages_of(web_cid) if m["role"] == "user"] == ["웹에서 시작"]


def test_a_new_server_start_makes_a_new_telegram_conversation(tmp_path):
    from ohbuba.history import ChannelConversation

    _, k = _kernel(tmp_path)
    first, second = ChannelConversation(), ChannelConversation()  # 서버를 다시 시작하면 새 객체
    first.enter(k)
    first.leave(k)
    second.enter(k)
    second.leave(k)
    assert first.cid != second.cid


def test_telegram_tidy_command_makes_the_new_conversation_the_telegram_one(tmp_path):
    from ohbuba.history import ChannelConversation

    _, k = _kernel(tmp_path)
    tg = ChannelConversation()
    tg.enter(k)
    k.tidy()  # 텔레그램에서 /정리
    tg.leave(k)
    assert tg.cid == k.conversation_id


def test_telegram_message_is_not_lost_when_the_conversation_cannot_be_switched(tmp_path):
    from ohbuba.history import ChannelConversation

    _, k = _kernel(tmp_path)
    tg = ChannelConversation()
    before = k.conversation_id
    k._run = object()
    tg.enter(k)  # 작업 중이라 바꾸지 못해도 오류 없이 지금 대화로 처리한다
    assert k.conversation_id == before
    k._run = None
