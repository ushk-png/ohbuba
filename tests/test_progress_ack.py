"""Rev 2.13: 대화창에는 호출 수·시간·금액 대신 주요 진행만 보이고, 도구를 쓰기 전에 이해한 내용을 한 문장으로 먼저 말한다."""

from __future__ import annotations

from pathlib import Path

from fakes import ScriptedApprover, make_rig
from ohbuba.gateway.cards import ApprovalPolicy
from ohbuba.gateway.events import PROGRESS, Event
from ohbuba.gateway.web import server as web_server
from ohbuba.gateway.web.adapter import WebAdapter
from ohbuba.models.base import ModelResponse, ToolCall, Usage
from ohbuba.models.fake import text_response, tool_response

STATIC = Path(web_server.__file__).parent / "static"
APP_JS = (STATIC / "app.js").read_text(encoding="utf-8")
HTML = (STATIC / "index.html").read_text(encoding="utf-8")


class Recorder(ScriptedApprover):
    def __init__(self):
        super().__init__(True)
        self.acks, self.works = [], []

    def ack_event(self, text):
        self.acks.append(text)

    def work_event(self, text):
        self.works.append(text)

    def progress_event(self, kind, text):
        pass


def _say_then_call(text, *calls):
    return ModelResponse(text=text, tool_calls=tuple(ToolCall(f"c{i}", n, __import__("json").dumps(a)) for i, (n, a) in enumerate(calls)),
                         usage=Usage(10, 5, 0, None), finish_reason="tool_calls")


def test_model_sentence_before_the_first_tool_is_shown_once_and_major_steps_are_listed(tmp_path):
    rec = Recorder()
    steps = [
        _say_then_call("네, 폴더를 만들고 텍스트 파일을 옮기겠습니다.", ("files_read", {"path": "a.txt"})),
        tool_response(("files_edit", {"path": "new/b.txt", "start_line": 1, "end_line": 0, "old_text": "", "new_text": "x"})),
        text_response("끝"),
    ]
    rig = make_rig(tmp_path, steps, approver=rec)
    (rig.session.workspace.primary / "a.txt").write_text("안녕\n", encoding="utf-8")
    rig.kernel.handle("폴더를 만들고 텍스트 파일을 옮겨줘")
    assert rec.acks == ["네, 폴더를 만들고 텍스트 파일을 옮기겠습니다."]  # 한 번만, 첫 호출에서
    assert rec.works == ["파일 고치는 중: b.txt"]  # 읽기는 주요 진행이 아니다


def test_no_ack_when_the_model_just_answers_or_says_nothing_before_tools(tmp_path):
    rec = Recorder()
    rig = make_rig(tmp_path, [text_response("바로 답")], approver=rec)
    rig.kernel.handle("안녕")
    assert rec.acks == []
    rec2 = Recorder()
    (tmp_path / "b").mkdir()
    rig2 = make_rig(tmp_path / "b", [tool_response(("files_read", {"path": "a.txt"})), text_response("끝")], approver=rec2)
    (rig2.session.workspace.primary / "a.txt").write_text("x", encoding="utf-8")
    rig2.kernel.handle("읽어줘")
    assert rec2.acks == []


def test_system_prompt_asks_for_the_intent_sentence_without_changing_the_action():
    prompt = (Path(web_server.__file__).parents[2] / "prompts" / "system.md").read_text(encoding="utf-8")
    assert "첫 도구를 부르기 전에 한 문장으로" in prompt and "자신이 이해한 것" in prompt and "그대로 따라 읽지 말고" in prompt


def test_web_adapter_turns_ack_and_work_events_into_chat_items():
    adapter = WebAdapter(ApprovalPolicy(), state_fn=lambda: {})
    adapter.send(Event(PROGRESS, "s", "web", payload={"text": "네, 정리하겠습니다.", "persist": True, "ack": True}))
    adapter.send(Event(PROGRESS, "s", "web", payload={"text": "파일 고치는 중: b.txt", "persist": True, "work": True}))
    kinds = [(i["type"], i.get("outcome"), i["text"]) for i in adapter.history(local=True)["items"]]
    assert ("assistant", "ack", "네, 정리하겠습니다.") in kinds and ("work", None, "파일 고치는 중: b.txt") in kinds


def test_screen_drops_the_details_block_step_counts_and_elapsed_time():
    assert 'el("summary", "", "자세히")' not in APP_JS and "번째 단계" not in APP_JS and "fmtElapsed(step" not in APP_JS
    assert "item.status" not in APP_JS  # 호출 수·시간·금액 줄을 화면에 그리지 않는다
    assert 'item.type === "work"' in APP_JS and 'id="progress-toggle"' in HTML
    assert "단계 완료" not in APP_JS


def test_gateway_does_not_repeat_the_same_work_line(tmp_path):
    from fakes import FakeClock
    from ohbuba.gateway.hub import Gateway

    gw = Gateway(clock=FakeClock(), policy=ApprovalPolicy())
    adapter = WebAdapter(gw.policy, state_fn=lambda: {})
    from ohbuba.gateway.web.adapter import WEB_CAPABILITIES, WEB_SECURITY
    gw.connect("web", adapter, security=WEB_SECURITY, capabilities=WEB_CAPABILITIES)
    gw.work_event("파일 고치는 중: a.txt")
    gw.work_event("파일 고치는 중: a.txt")
    gw.work_event("명령 실행 중: git")
    works = [i for i in adapter.history(local=True)["items"] if i["type"] == "work"]
    assert [w["text"] for w in works] == ["파일 고치는 중: a.txt", "명령 실행 중: git"]
