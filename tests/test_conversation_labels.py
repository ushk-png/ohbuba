"""2F-54 PR 4: 카드·진행·알림의 대화 표시(대화가 둘 이상일 때만), 진행 이벤트의 conversation_id,
대화별 중지. 컨텍스트가 둘 있는 상태는 `register_conversation`으로 직접 만든다(상한 1에서는 대화가 하나뿐이다)."""

from __future__ import annotations

import threading
import time

from fakes import make_rig
from ohbuba.gateway.cards import TaskWait
from ohbuba.gateway.events import AGENT_RESPONSE, PROGRESS
from ohbuba.gateway.labels import conversation_label
from ohbuba.gateway.queue import QueuedTask
from ohbuba.gateway.web.adapter import WebAdapter
from ohbuba.models.fake import text_response
from test_gateway import LOW, FakeChannel, card_for, make

A, B = "conv-a", "conv-b"
TITLES = {A: "첫 번째 대화의 아주 긴 제목입니다", B: ""}


def two_conversation_gateway():
    """대화 A·B가 있고 스레드마다 자기 대화로 일하는 게이트웨이(스레드 로컬로 활성 대화를 흉내 낸다)."""
    gw, clock = make(max_waiting=3)
    here = threading.local()
    here.cid = A
    gw.conversation_fn = lambda: getattr(here, "cid", A)
    gw.conversations_fn = lambda: [A, B]
    gw.title_fn = lambda cid: TITLES.get(cid, "")
    gw.slots.cap = 2  # 상한 2(PR 8)에서 생길 상황을 시험용으로 직접 만든다
    gw.register_conversation(A)
    gw.register_conversation(B)

    def bind(cid):
        here.cid = cid
        gw.__dict__.setdefault("_bound", threading.local()).st = gw._state_for(cid)

    return gw, clock, bind


def test_label_is_the_first_12_chars_of_the_title_or_a_short_id():
    assert conversation_label("첫 번째 대화의 아주 긴 제목입니다", "abcdef123456") == "첫 번째 대화의 아주 긴"[:12]
    assert conversation_label("", "abcdef123456") == "abcdef"
    assert conversation_label("  여러   공백  ", "x") == "여러 공백"


def test_label_is_hidden_with_one_conversation_and_shown_with_two():
    gw, _ = make()
    gw.conversation_fn = lambda: A
    gw.title_fn = lambda cid: TITLES.get(cid, "")
    gw.conversations_fn = lambda: [A]
    assert gw.conversation_label() == ""  # 한 대화만 있으면 카드는 지금과 같다
    gw.conversations_fn = lambda: [A, B]
    assert gw.conversation_label() == conversation_label(TITLES[A], A) and gw.conversation_label(B) == B[:6]


def test_card_view_has_no_label_with_one_conversation_and_web_card_omits_the_key():
    gw, _ = make()
    web = WebAdapter()
    gw.connect("web", web)
    web.gateway = gw
    gw.conversation_fn = lambda: A
    t = threading.Thread(target=lambda: gw.present(card_for(), TaskWait(), deadline_sec=0.2), daemon=True)
    t.start()
    t.join(3)
    item = next(i for i in web._items.values() if i.get("type") == "card")
    assert "conversation_label" not in item  # 한 대화만 있으면 카드에 표시가 없다


def test_two_cards_from_two_conversations_cross_without_mixing():
    gw, _, bind = two_conversation_gateway()
    ch = FakeChannel()
    gw.connect("a", ch)
    waits = {}

    def run(cid):
        bind(cid)
        waits[cid] = gw.present(card_for(args={"command": f"echo {cid}"}), TaskWait())

    threads = [threading.Thread(target=run, args=(cid,), daemon=True) for cid in (A, B)]
    for t in threads:
        t.start()
        time.sleep(0.05)
    deadline = time.time() + 3
    while len(ch.views) < 2 and time.time() < deadline:
        time.sleep(0.02)
    by_conv = {v.conversation_id: v for v in ch.views}
    assert set(by_conv) == {A, B}
    assert by_conv[A].conversation_label == conversation_label(TITLES[A], A) and by_conv[B].conversation_label == B[:6]
    gw.respond("a", __import__("ohbuba.gateway.base", fromlist=["ApprovalReply"]).ApprovalReply(by_conv[B].card_id, True, "u"))
    threads[1].join(3)
    assert waits[B] == "approved" and A not in waits  # B의 카드 답이 A의 카드에 적용되지 않았다
    gw.respond("a", __import__("ohbuba.gateway.base", fromlist=["ApprovalReply"]).ApprovalReply(by_conv[A].card_id, False, "u"))
    threads[0].join(3)
    assert waits[A] == "denied"


def test_stop_in_one_conversation_leaves_the_other_running_and_its_card_pending():
    gw, _, bind = two_conversation_gateway()
    ch = FakeChannel()
    gw.connect("a", ch)
    for cid in (A, B):
        st = gw._state_for(cid)
        st.queue.submit(QueuedTask("a", "u", f"{cid}-1"))
        st.queue.submit(QueuedTask("a", "u", f"{cid}-2"))  # 각 대화에 기다리는 메시지 하나
    results = {}

    def run(cid):
        bind(cid)
        results[cid] = gw.present(card_for(args={"command": f"echo {cid}"}), TaskWait())

    threads = [threading.Thread(target=run, args=(cid,), daemon=True) for cid in (A, B)]
    for t in threads:
        t.start()
    deadline = time.time() + 3
    while len(ch.views) < 2 and time.time() < deadline:
        time.sleep(0.02)
    dropped = gw.request_stop(conversation_id=A)
    threads[0].join(3)
    assert dropped == 1 and results[A] == "denied"  # A의 카드는 거절되고 A의 대기 메시지만 취소됐다
    assert gw._state_for(A).stop_requested and not gw._state_for(B).stop_requested
    assert gw._state_for(B).queue.waiting() == 1 and B not in results and threads[1].is_alive()
    gw.request_stop(conversation_id=B)
    threads[1].join(3)
    assert results[B] == "denied"


def test_progress_carries_conversation_id_and_web_shows_only_the_viewed_conversation():
    gw, _, _ = two_conversation_gateway()
    web = WebAdapter()
    gw.connect("web", web)
    web.gateway = gw
    web.viewed_fn = lambda: A  # 화면은 대화 A를 보고 있다
    seen = []
    gw.progress_listeners.append(lambda step, steps: seen.append(step))
    gw.progress_event("tool", "읽는 중")
    assert seen[-1]["conversation_id"] == A
    before = len(web._log)
    gw._send("web", PROGRESS, {"text": "A의 진행", "conversation_id": A})
    gw._send("web", PROGRESS, {"text": "B의 진행", "conversation_id": B})
    texts = [d.get("text") for _, name, d in web._log[before:] if name == "progress"]
    assert texts == ["A의 진행"]  # B의 진행은 보고 있는 대화의 본문에 섞이지 않는다


def test_web_close_pending_cards_closes_only_that_conversations_cards():
    web = WebAdapter()
    web._emit("item", {"type": "card", "card_id": "c1", "state": "pending", "conversation_id": A})
    web._emit("item", {"type": "card", "card_id": "c2", "state": "pending", "conversation_id": B})
    web.close_pending_cards(conversation_id=A)
    states = {i["card_id"]: i["state"] for i in web._items.values()}
    assert states == {"c1": "stopped", "c2": "pending"}
    web.close_pending_cards()  # 대화를 가리지 않으면 이전처럼 모두 닫는다
    assert all(i["state"] == "stopped" for i in web._items.values())


def test_remote_messages_get_a_prefix_only_when_two_or_more_conversations_are_running():
    gw, _, _ = two_conversation_gateway()
    out = FakeChannel()
    remote = "tg"
    gw.connect(remote, out, security=LOW, remote=True)  # 원격 채널(텔레그램 같은)
    gw._send(remote, PROGRESS, {"text": "한 대화"})
    gw._state_for(A).queue.submit(QueuedTask(remote, "u", "t"))
    assert gw.running_prefix() == ""  # 하나만 실행 중이면 붙이지 않는다
    gw._send(remote, AGENT_RESPONSE, {"text": "답 하나"})
    assert out.texts(PROGRESS)[-1] == "한 대화" and out.texts()[-1] == "답 하나"
    gw._state_for(B).queue.submit(QueuedTask(remote, "u", "t2"))  # 상한 1에서는 같이 일하지 않지만 자리 없이 만든 큐로 확인
    assert gw.running_prefix().startswith("[")
    gw._send(remote, PROGRESS, {"text": "두 대화"})
    gw._send(remote, AGENT_RESPONSE, {"text": "답 둘"})
    assert out.texts(PROGRESS)[-1].startswith("[") and out.texts(PROGRESS)[-1].endswith("두 대화")
    assert out.texts()[-1].startswith("[") and out.texts()[-1].endswith("답 둘")


def test_kernel_gives_conversation_title_or_empty(tmp_path):
    k = make_rig(tmp_path, [text_response("ok")]).kernel
    assert k.conversation_title("없는 대화") == ""
