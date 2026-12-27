"""통합 점검(C2~C5): 웹과 Telegram을 한 프로세스에 함께 올려 연결 흐름 전체를 한 번 돌린다.

가짜 모델, 가짜 Telegram 서버, 진짜 웹 서버(127.0.0.1 임의 포트)를 쓴다. 실제 모델·실제 Telegram은 쓰지 않는다.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import io
import json
import re
import threading
import time
from functools import partial

import pytest

from fake_telegram import FakeBotApi
from ohbuba import config_store
from ohbuba.channel_commands import attach_telegram
from ohbuba.checks.runtime import BoundChecks
from ohbuba.config import load_config
from ohbuba.gateway.hub import Gateway
from ohbuba.gateway.telegram import BotApi
from ohbuba.gateway.web.run import run_web
from ohbuba.kernel.loop import Kernel
from ohbuba.kernel.session import new_session
from ohbuba.ledger import Ledger
from ohbuba.models.fake import FakeModel, text_response, tool_response
from ohbuba.observe import Observer
from ohbuba.safety.audit import AuditLog
from ohbuba.secret_store import TELEGRAM_TOKEN, SecretStore
from ohbuba.tools.registry import default_registry
from ohbuba.tools.workspace import Workspace

TOKEN = "123456789:" + "FakeTokenForTestsOnly" + "x" * 14  # 가짜 값(실제 토큰 아님)
USER = 4242
READ_HINT = re.compile(r"files_read로 읽으세요: (\S+)")
OUTSIDE = "find /usr/local/ohbuba-test-nonexistent -name x"  # 작업 공간 밖 재귀 탐색 → 경고 카드
PHONE_CARD = "ssh ohbuba-test.invalid ls"  # 폰(고위험만 확인)에서도 카드가 뜨는 행동


def wait_for(check, what, timeout=15.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = check()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError(f"시간 안에 일어나지 않음: {what}")


def read_attachment_step(request):
    """마지막 사용자 메시지의 안내문에서 추출 글자 파일 경로를 찾아 files_read를 부른다."""
    hints = [h for m in request.messages if m["role"] == "user" and (h := READ_HINT.search(str(m["content"])))]
    return tool_response(("files_read", {"path": hints[-1].group(1)}))


class Stack:
    def __init__(self, tmp_path, ohbuba_home, steps):
        self.fake = FakeBotApi(token=TOKEN)
        store = SecretStore(None, ohbuba_home / "secrets")
        store.save(TELEGRAM_TOKEN, TOKEN)
        config_store.update({"channels.telegram.enabled": True, "channels.telegram.allowed_user_ids": [str(USER)]})
        self.config = load_config()
        self.out, self.err = io.StringIO(), io.StringIO()
        self.gateway = Gateway(policy=self.config.approval_policy(), max_concurrent=self.config.max_concurrent_conversations)
        root = tmp_path / "ws"
        root.mkdir(exist_ok=True)
        self.model = FakeModel(steps)
        self.observer = Observer(ohbuba_home / "state.db")
        self.session = new_session(Workspace([root]))
        self.ledger = Ledger(ohbuba_home / "state.db", self.session.session_id)
        self.audit = AuditLog(ohbuba_home / "state.db", self.session.session_id)
        self.kernel = Kernel(config=self.config, model=self.model, tools=default_registry(), observer=self.observer,
                             ledger=self.ledger, audit=self.audit, approver=self.gateway, sink=self.gateway,
                             session=self.session)
        self.gateway.conversation_fn = lambda: self.kernel.conversation_id  # 실제 실행(cli.py)과 같은 연결
        self.gateway.conversations_fn = lambda: [c.session.conversation_id for c in self.kernel.contexts]
        self.gateway.title_fn = self.kernel.conversation_title
        self.kernel.completion_checks = BoundChecks(self.ledger, 30).as_list()
        self.stop = threading.Event()
        factory = lambda value: BotApi(value, base_url=self.fake.base_url)  # noqa: E731
        self.patch = partial(attach_telegram, store=store, api_factory=factory, poll_timeout=1)
        self.thread = None
        self.cookie = None
        self.port = None

    def start(self, monkeypatch):
        monkeypatch.setattr("ohbuba.gateway.web.run.attach_telegram", self.patch)
        ns = argparse.Namespace(lan=False, port=0, config=None, config_sub=None)
        self.thread = threading.Thread(
            target=lambda: run_web(ns, self.config, self.gateway, self.kernel, self.observer, self.audit,
                                   self.session, self.out, self.err, until=self.stop, model=self.model), daemon=True)
        self.thread.start()
        url = wait_for(lambda: re.search(r"웹 화면이 켜졌습니다: http://127\.0\.0\.1:(\d+)/", self.out.getvalue()), "웹 주소 표시")
        self.port = int(url.group(1))
        resp, _ = self.req("GET", "/")
        self.cookie = resp.getheader("Set-Cookie").split(";")[0]
        wait_for(lambda: self.gateway.status.get("telegram") == "connected", "Telegram 연결")

    def req(self, method, path, body=None, *, headers=None, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": f"127.0.0.1:{self.port}", **(headers or {})}
        if method == "POST":
            h["Origin"] = f"http://127.0.0.1:{self.port}"
        if self.cookie:
            h["Cookie"] = self.cookie
        data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
        conn.request(method, path, body=data, headers=h)
        resp = conn.getresponse()
        payload = resp.read()
        conn.close()
        return resp, payload

    def history(self):
        return json.loads(self.req("GET", "/api/history")[1])["items"]

    def state(self):
        return json.loads(self.req("GET", "/api/state")[1])

    def web_say(self, text, attachments=()):
        resp, payload = self.req("POST", "/message", {"text": text, "attachments": list(attachments)})
        assert json.loads(payload)["result"] in ("run", "queued")

    def web_upload(self, name, data):
        resp, payload = self.req("POST", "/upload", headers={"X-File-Name": name}, raw=data)
        assert resp.status == 200, payload
        return json.loads(payload)["id"]

    def tg_say(self, text="", **extra):
        self.fake.push_message(USER, text, date=time.time() + 5, **extra)

    def tg_texts(self):
        return self.fake.texts(USER)

    def close(self):
        self.stop.set()
        self.thread.join(10)
        self.fake.close()


@pytest.fixture
def stack_factory(tmp_path, ohbuba_home, monkeypatch):
    made = []

    def make(steps):
        s = Stack(tmp_path, ohbuba_home, steps)
        s.start(monkeypatch)
        made.append(s)
        return s

    yield make
    for s in made:
        s.close()


def answered(s, text):
    return any(i.get("type") == "assistant" and text in i.get("text", "") for i in s.history())


def test_questions_on_both_channels_are_answered_on_their_own_channel(stack_factory):
    s = stack_factory([text_response("웹 답변입니다"), text_response("텔레그램 답변입니다")])
    s.web_say("웹에서 질문")
    wait_for(lambda: answered(s, "웹 답변입니다"), "웹 응답")
    assert not any("웹 답변입니다" in t for t in s.tg_texts())  # 요청이 온 채널로만 간다
    s.tg_say("텔레그램에서 질문")
    wait_for(lambda: any("텔레그램 답변입니다" in t for t in s.tg_texts()), "Telegram 응답")
    assert not answered(s, "텔레그램 답변입니다")


def card_buttons(s):
    sent = [
        p for p in s.fake.of("sendMessage")
        if p.get("reply_markup", {}).get("inline_keyboard")
        and not all(
            str(b.get("callback_data", "")).startswith(("rg:", "rb:"))
            for b in p["reply_markup"]["inline_keyboard"][0]
        )
    ]
    return sent[-1]["reply_markup"]["inline_keyboard"][0] if sent else None


def test_approval_card_appears_on_both_and_closes_on_the_other_when_answered(stack_factory):
    """폰에서 시킨 작업의 카드는 폰과 컴퓨터에 함께 뜬다(컴퓨터에서 시킨 작업의 카드는 컴퓨터에만: test_telegram_own_conversation.py)."""
    s = stack_factory([
        tool_response(("shell_run", {"command": PHONE_CARD})), text_response("첫째 끝",),
        tool_response(("shell_run", {"command": PHONE_CARD})), text_response("둘째 끝"),
    ])
    # 1) Telegram에서 승인 → 웹 카드가 닫힌다
    s.tg_say("카드 시험 1")
    wait_for(lambda: s.state()["pending_cards"], "웹에 카드")
    buttons = wait_for(lambda: card_buttons(s), "Telegram에 카드(버튼)")
    approve = next(b for b in buttons if b["text"] == "거절")
    s.fake.push_callback(USER, approve["callback_data"])
    wait_for(lambda: not s.state()["pending_cards"], "웹 카드가 닫힘")
    wait_for(lambda: any("첫째 끝" in t for t in s.tg_texts()), "답한 뒤 작업 이어짐")
    # 2) 웹에서 승인 → Telegram 카드가 닫힌다(버튼 제거 호출)
    edits_before = len(s.fake.of("editMessageText"))
    s.tg_say("카드 시험 2")
    cards = wait_for(lambda: s.state()["pending_cards"], "웹에 두 번째 카드")
    wait_for(lambda: len([p for p in s.fake.of("sendMessage") if p.get("reply_markup", {}).get("inline_keyboard")]) >= 2,
             "Telegram에 두 번째 카드")
    resp, payload = s.req("POST", "/approve", {"card_id": cards[0]["card_id"], "approved": False})
    assert json.loads(payload)["result"] == "denied"
    wait_for(lambda: len(s.fake.of("editMessageText")) > edits_before, "Telegram 카드가 닫힘")
    wait_for(lambda: any("둘째 끝" in t for t in s.tg_texts()), "답한 뒤 작업 이어짐")


def test_phone_card_is_closed_even_when_the_web_answers_while_it_is_still_being_sent(stack_factory, monkeypatch):
    s = stack_factory([tool_response(("shell_run", {"command": PHONE_CARD})), text_response("끝")])
    release = threading.Event()
    api = s.gateway._adapters["telegram"].api
    original = api.send

    def slow_send(method, params):
        result = original(method, params)  # 폰에는 카드가 이미 닿았고, 보낸 쪽은 아직 메시지 번호를 모른다
        if method == "sendMessage" and params.get("reply_markup", {}).get("inline_keyboard"):
            release.wait(10)
        return result

    monkeypatch.setattr(api, "send", slow_send)
    s.tg_say("카드 시험")
    cards = wait_for(lambda: s.state()["pending_cards"], "웹에 카드")
    wait_for(lambda: card_buttons(s), "Telegram에 카드(버튼)")
    resp, payload = s.req("POST", "/approve", {"card_id": cards[0]["card_id"], "approved": False})
    assert json.loads(payload)["result"] == "denied"
    release.set()
    wait_for(lambda: s.fake.of("editMessageText"), "Telegram 카드가 닫힘")
    assert s.fake.of("editMessageText")[-1]["reply_markup"] == {"inline_keyboard": []}


def test_each_channel_attachment_is_read_by_the_agent(stack_factory):
    s = stack_factory([read_attachment_step, text_response("웹 첨부 확인"),
                       read_attachment_step, text_response("텔레그램 첨부 확인")])
    web_bytes, tg_bytes = "웹으로 올린 파일 내용".encode(), "텔레그램으로 보낸 파일 내용".encode()
    s.web_say("이 파일 읽어줘", [s.web_upload("web-note.txt", web_bytes)])
    wait_for(lambda: answered(s, "웹 첨부 확인"), "웹 첨부 처리")
    s.fake.files["file-1"] = tg_bytes
    s.tg_say("이 파일도 읽어줘", document={"file_id": "file-1", "file_name": "tg-note.txt", "file_size": len(tg_bytes),
                                          "mime_type": "text/plain"})
    wait_for(lambda: any("텔레그램 첨부 확인" in t for t in s.tg_texts()), "Telegram 첨부 처리")
    phone = s.kernel.channel_contexts["telegram"].session.conversation  # 폰에서 보낸 것은 텔레그램 전용 대화에 있다
    tool_texts = [m["content"] for m in [*s.session.conversation, *phone] if m["role"] == "tool"]
    assert any("웹으로 올린 파일 내용" in t for t in tool_texts)
    assert any("텔레그램으로 보낸 파일 내용" in t for t in tool_texts)
    first_prompt = "".join(str(m["content"]) for m in s.model.requests[0].messages)
    assert hashlib.sha256(web_bytes).hexdigest()[:8] in first_prompt  # 모델에는 저장 이름(해시 앞 8자)과 경로가 간다
    assert "웹으로 올린 파일 내용" not in first_prompt  # 내용은 모델이 읽기 도구로 읽는다


def test_daily_budget_includes_runs_from_both_channels(stack_factory):
    s = stack_factory([text_response("웹", input_tokens=10_000, output_tokens=1_000),
                       text_response("폰", input_tokens=10_000, output_tokens=1_000)])
    s.web_say("웹 질문")
    wait_for(lambda: answered(s, "웹"), "웹 응답")
    after_web = s.state()["spend_usd"]
    assert after_web and after_web > 0
    s.tg_say("폰 질문")
    wait_for(lambda: any("폰" in t for t in s.tg_texts()), "Telegram 응답")
    after_both = wait_for(lambda: (v := s.state()["spend_usd"]) and v > after_web * 1.5 and v, "합산")
    assert after_both == pytest.approx(2 * after_web, rel=0.05)  # 두 채널의 같은 크기 호출이 모두 합산됨
