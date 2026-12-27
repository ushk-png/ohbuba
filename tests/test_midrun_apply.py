"""설계서 Rev 3 1단계: 작업 중 정정 반영 시험.

가짜 모델, 가짜 채널, 임시 HOME(conftest), 임시 작업 폴더. 실모델 호출·실네트워크 없음.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from fakes import FakeClock, make_rig
from ohbuba.gateway.base import ApprovalReply, ApprovalView, ChannelAdapter
from ohbuba.gateway.cards import ApprovalPolicy
from ohbuba.gateway.events import AGENT_RESPONSE, PROGRESS, USER_MESSAGE, Attachment, Event
from ohbuba.gateway.hub import Gateway
from ohbuba.gateway.queue import QueuedTask, TaskQueue
from ohbuba.gateway.registry import Capabilities, SecurityDecl
from ohbuba.gateway.telegram.adapter import TelegramAdapter
from ohbuba.gateway.web.adapter import WebAdapter
from ohbuba.kernel.compact import fill_missing, required_items
from ohbuba.kernel.loop import MIDRUN_CANCEL_TEXT, MIDRUN_HEAD, MIDRUN_STALE_READ_NOTE, Kernel
from ohbuba.models.base import ModelRequest
from ohbuba.models.fake import FakeModel, text_response, tool_response
from ohbuba.safety.modes import HIGH_ONLY, MEDIUM_UP
from ohbuba.workbench import EXTERNAL_MARK, EXTERNAL_PASTE_END, EXTERNAL_PASTE_START


class RecordingChannel(ChannelAdapter):
    def __init__(self, *, own_only: bool = False, on_approval=None) -> None:
        self.own_only = own_only
        self.sent: list[Event] = []
        self.views: list[ApprovalView] = []
        self.on_approval = on_approval

    def send(self, event: Event) -> None:
        self.sent.append(event)

    def present_approval(self, view: ApprovalView) -> ApprovalReply | None:
        self.views.append(view)
        if self.on_approval is not None:
            return self.on_approval(view)
        return None

    def texts(self, kind: str = AGENT_RESPONSE) -> list[str]:
        return [str(e.payload.get("text", "")) for e in self.sent if e.kind == kind]


HookModel = FakeModel


def _make_gw(clock: FakeClock | None = None, *, max_waiting: int = 5, midrun_apply: bool = True,
             wired: bool = True) -> tuple[Gateway, RecordingChannel, RecordingChannel]:
    gw = Gateway(clock=clock or FakeClock(), policy=ApprovalPolicy(), max_waiting=max_waiting,
                 midrun_apply=midrun_apply)
    gw.midrun_wired = wired
    web = RecordingChannel(own_only=False)
    tg = RecordingChannel(own_only=True)
    gw.connect("web", web, security=SecurityDecl("high", "low", True),
               capabilities=Capabilities(approval_buttons=True))
    gw.connect("telegram", tg, security=SecurityDecl("medium", "medium", False),
               capabilities=Capabilities(approval_buttons=True), remote=True)
    return gw, web, tg


def _user_event(gw: Gateway, channel: str, text: str, *, user_id: str | None = None,
                when: str = "now", attachments: tuple = ()) -> Event:
    uid = user_id if user_id is not None else ("web-local" if channel == "web" else "1001")
    payload: dict[str, Any] = {"text": text, "when": when}
    if attachments:
        payload["attachments"] = attachments
    return Event(USER_MESSAGE, gw.session_id, channel, uid, payload)


def _assert_tool_pairs_valid(messages: list[dict[str, Any]]) -> None:
    """모든 assistant.tool_calls의 id와 뒤따르는 tool.tool_call_id 짝이 깨지지 않았는지 검증."""
    i = 0
    while i < len(messages):
        msg = messages[i]
        calls = msg.get("tool_calls") or []
        if msg.get("role") == "assistant" and calls:
            expected = [c["id"] for c in calls]
            got = []
            j = i + 1
            while j < len(messages) and messages[j].get("role") == "tool":
                got.append(messages[j].get("tool_call_id"))
                j += 1
            assert got == expected, f"tool pair mismatch: expected={expected}, got={got}"
            i = j
        else:
            assert msg.get("role") != "tool", f"orphan tool result at {i}: {msg}"
            i += 1


def _rig_with_gw(tmp_path: Path, model: Any, gw: Gateway, *, tools=None):
    from ohbuba.config import Config
    cfg = Config()
    cfg.raw["queue"]["max_waiting"] = gw._max_waiting
    cfg.raw["queue"]["midrun_apply"] = gw.midrun_apply
    cfg.raw.setdefault("safety", {})["nongit_edit"] = "backup"
    tmp_path.mkdir(parents=True, exist_ok=True)
    rig = make_rig(tmp_path, [], config=cfg, approver=gw, tools=tools)
    rig.kernel._model = model
    rig.kernel._sink = gw
    gw.conversation_fn = lambda: rig.kernel.conversation_id
    gw.conversations_fn = lambda: [c.session.conversation_id for c in rig.kernel.contexts if c.session is not None]
    return rig


def _run_turn_via_gw(gw: Gateway, rig: Any, text: str, *, channel: str = "web", user_id: str | None = None) -> str:
    ev = _user_event(gw, channel, text, user_id=user_id)
    res = gw.submit(ev)
    assert res == TaskQueue.RUN

    def handler(task: QueuedTask) -> None:
        rig.kernel.turn_origin = (task.channel, task.user_id)
        rig.kernel.handle(task.text, ())

    gw.run_pending(handler)
    return res


# ---------------------------------------------------------------- 통과 기준 1, 2, 3
def test_correction_during_model_call_cancels_old_write_and_keeps_pairs(tmp_path: Path):
    """통과 기준 1a + 2: 모델 호출 중 'A 말고 B'가 오면 A는 쓰이지 않고 모든 도구가 취소되며 짝이 유지된다."""
    gw, web, _ = _make_gw()

    def step1(_req: ModelRequest):
        assert gw.submit(_user_event(gw, "web", "A 말고 B로 만들어 줘")) == "midrun"
        return tool_response(
            ("files_edit", {"path": "a.txt", "start_line": 1, "end_line": 0, "old_text": "", "new_text": "old A"}),
            ("files_edit", {"path": "c.txt", "start_line": 1, "end_line": 0, "old_text": "", "new_text": "old C"}),
        )

    def step2(req: ModelRequest):
        _assert_tool_pairs_valid(req.messages)
        joined = "\n".join(str(m.get("content", "")) for m in req.messages)
        assert MIDRUN_CANCEL_TEXT in joined
        assert "#1" in joined and "A 말고 B로 만들어 줘" in joined
        assert "뒤의 말이 앞섭니다" in joined
        assert "- 없음" in joined
        return tool_response(("files_edit", {"path": "b.txt", "start_line": 1, "end_line": 0, "old_text": "", "new_text": "new B"}))

    model = HookModel([step1, step2, text_response("B 파일을 만들었습니다.")])
    rig = _rig_with_gw(tmp_path, model, gw)
    _run_turn_via_gw(gw, rig, "A 파일 만들어 줘")

    ws = rig.session.workspace.primary
    assert not (ws / "a.txt").exists()
    assert not (ws / "c.txt").exists()
    assert (ws / "b.txt").read_text(encoding="utf-8").strip() == "new B"
    _assert_tool_pairs_valid(rig.session.conversation)
    assert "B 파일을 만들었습니다." in web.texts()[-1]
    assert "A 말고 B로 만들어 줘" in rig.session.user_texts


def test_correction_after_first_tool_cancels_remaining_and_reports_already_changed(tmp_path: Path):
    """통과 기준 1b + 2: 첫 번째 도구(A 쓰기) 끝난 뒤 도착한 말은 이미 실행한 변경(A)을 목록으로 적고 남은 호출은 취소한다."""
    gw, web, _ = _make_gw()

    def step1(_req: ModelRequest):
        return tool_response(
            ("files_edit", {"path": "a.txt", "start_line": 1, "end_line": 0, "old_text": "", "new_text": "A"}),
            ("files_edit", {"path": "x.txt", "start_line": 1, "end_line": 0, "old_text": "", "new_text": "X"}),
        )

    def step2(req: ModelRequest):
        _assert_tool_pairs_valid(req.messages)
        mid_msgs = [str(m.get("content", "")) for m in req.messages if str(m.get("content", "")).startswith(MIDRUN_HEAD)]
        assert len(mid_msgs) == 1
        assert "#1" in mid_msgs[0] and "A 말고 B" in mid_msgs[0]
        assert "files_edit: a.txt" in mid_msgs[0]
        assert "답에서 알려" in mid_msgs[0]
        return text_response("이미 a.txt를 썼고, 이후 b.txt로 바꾸겠습니다.")

    model = HookModel([step1, step2])
    rig = _rig_with_gw(tmp_path, model, gw)
    orig_run_tool = rig.kernel._run_tool

    def patched_run_tool(run, call_id, name, raw_args, verdict=None):
        out = orig_run_tool(run, call_id, name, raw_args, verdict)
        if call_id == "call_0":
            assert gw.submit(_user_event(gw, "web", "A 말고 B")) == "midrun"
        return out

    rig.kernel._run_tool = patched_run_tool
    _run_turn_via_gw(gw, rig, "A 파일 만들어")

    ws = rig.session.workspace.primary
    assert (ws / "a.txt").exists()
    assert not (ws / "x.txt").exists()
    _assert_tool_pairs_valid(rig.session.conversation)
    assert "a.txt" in web.texts()[-1]


def test_five_consecutive_midrun_messages_all_applied_regardless_of_max_waiting(tmp_path: Path):
    """통과 기준 3: queue.max_waiting=2여도 '지금 반영' 5개 연속 도착 시 모두 번호대로 반영된다."""
    gw, web, _ = _make_gw(max_waiting=2)

    def step1(_req: ModelRequest):
        for i in range(1, 6):
            assert gw.submit(_user_event(gw, "web", f"추가 지시 {i}")) == "midrun"
        return text_response("초안 답")

    def step2(req: ModelRequest):
        joined = "\n".join(str(m.get("content", "")) for m in req.messages)
        for i in range(1, 6):
            assert f"#{i} (채널: web): 추가 지시 {i}" in joined
        assert "뒤의 말이 앞섭니다" in joined
        return text_response("5개 모두 반영 완료")

    model = HookModel([step1, step2])
    rig = _rig_with_gw(tmp_path, model, gw)
    _run_turn_via_gw(gw, rig, "처음 요청")

    assert web.texts() == ["5개 모두 반영 완료"]
    for i in range(1, 6):
        assert f"추가 지시 {i}" in rig.session.user_texts
        assert f"추가 지시 {i}" in rig.session.midrun_texts


def test_message_before_final_answer_suppresses_delivery_and_continues(tmp_path: Path):
    """마지막 답 직전에 온 말: 초안 답을 보내지 않고(finish 1회만) 이어서 처리한다."""
    gw, web, _ = _make_gw()

    def step1(_req: ModelRequest):
        assert gw.submit(_user_event(gw, "web", "결론에 요약 한 줄도 넣어줘")) == "midrun"
        return text_response("초안만 있는 답")

    model = HookModel([step1, text_response("요약 한 줄을 포함한 최종 답")])
    rig = _rig_with_gw(tmp_path, model, gw)
    _run_turn_via_gw(gw, rig, "정리해줘")

    assert web.texts() == ["요약 한 줄을 포함한 최종 답"]


# ---------------------------------------------------------------- 읽기 표시 / 승인 카드
def test_read_finishing_after_midrun_is_marked_but_not_shrunk(tmp_path: Path):
    """말이 온 뒤 도착한 읽기 결과는 '새 말 이전에 읽은 것' 표시만 붙이고 내용은 줄이지 않는다."""
    gw, _web, _ = _make_gw()
    body = "라인\n" * 40 + "마지막 확인 문장"

    def step1(_req: ModelRequest):
        return tool_response(("files_read", {"path": "note.txt"}))

    def step2(req: ModelRequest):
        tool_msgs = [str(m.get("content", "")) for m in req.messages if m.get("role") == "tool"]
        assert len(tool_msgs) == 1
        assert MIDRUN_STALE_READ_NOTE.strip() in tool_msgs[0]
        assert "마지막 확인 문장" in tool_msgs[0]  # 한 줄로 줄이지 않음
        return text_response("확인 완료")

    model = HookModel([step1, step2])
    rig = _rig_with_gw(tmp_path, model, gw)
    (rig.session.workspace.primary / "note.txt").write_text(body, encoding="utf-8")

    orig_gated = rig.kernel._gated_run

    def patched_gated(run, prepared, verdict=None):
        out = orig_gated(run, prepared, verdict)
        if prepared.name == "files_read":
            assert gw.submit(_user_event(gw, "web", "읽기 취소 말고 새 조건 추가")) == "midrun"
        return out

    rig.kernel._gated_run = patched_gated
    _run_turn_via_gw(gw, rig, "note.txt 읽어줘")


def test_approval_card_stays_open_executes_approved_call_and_cancels_rest(tmp_path: Path):
    """승인 카드가 떠 있을 때 말이 오면 카드는 그대로 두고, 허용 시 그 호출은 실행하고 남은 호출은 취소한다."""
    from ohbuba.safety.actions import ActionClass, ActionPreview
    from ohbuba.tools.base import ToolResult

    executed: list[str] = []

    class OutboundProbe:
        name = "outbound_probe"
        parameters = {"type": "object", "properties": {"target": {"type": "string"}}, "required": ["target"]}
        action_class = ActionClass.OUTBOUND
        approval = "each"
        writes_files = False
        def description(self) -> str:
            return "test outbound action"
        def preview(self, args, env):
            return ActionPreview(command_text=f"send {args['target']}", impact="외부 전송", reversible="불가", reason="시험")
        def run(self, args, env):
            executed.append(str(args["target"]))
            return ToolResult(ok=True, text=f"sent {args['target']}")

    gw, web, _ = _make_gw()
    approval_happened = threading.Event()

    def approve_after_midrun(view: ApprovalView) -> ApprovalReply:
        assert gw.submit(_user_event(gw, "web", "두 번째는 하지 마")) == "midrun"
        approval_happened.set()
        return ApprovalReply(view.card_id, True, user_id="web-local")

    web.on_approval = approve_after_midrun
    gw.approval_mode = MEDIUM_UP

    def step1(_req: ModelRequest):
        return tool_response(
            ("outbound_probe", {"target": "first"}),
            ("files_edit", {"path": "second.txt", "start_line": 1, "end_line": 0, "old_text": "", "new_text": "nope"}),
        )

    def step2(req: ModelRequest):
        _assert_tool_pairs_valid(req.messages)
        tool_msgs = [str(m.get("content", "")) for m in req.messages if m.get("role") == "tool"]
        assert len(tool_msgs) == 2
        assert "sent first" in tool_msgs[0]
        assert MIDRUN_CANCEL_TEXT in tool_msgs[1]
        return text_response("첫 번째만 처리하고 두 번째는 취소했습니다.")

    model = HookModel([step1, step2])
    from ohbuba.tools.registry import default_registry
    rig = _rig_with_gw(tmp_path, model, gw, tools=default_registry().with_extra([OutboundProbe()]))
    _run_turn_via_gw(gw, rig, "외부 전송 시험")

    assert approval_happened.is_set(), f"views={web.views}, texts={web.texts()}, conv={rig.session.conversation}, errs={web.texts('error')}"
    assert executed == ["first"]
    assert not (rig.session.workspace.primary / "second.txt").exists()
    assert "첫 번째만 처리하고 두 번째는 취소했습니다." in web.texts()[-1]


# ---------------------------------------------------------------- 중지 / 한도 종료 / 압축 / 문맥 초과
def test_stop_drops_midrun_and_waiting_and_reports_total_count():
    """[중지]는 중간 말과 끝나고 대기열을 모두 버리고 합친 개수를 알린다."""
    gw, web, _ = _make_gw(max_waiting=5)
    assert gw.submit(_user_event(gw, "web", "진행 중 작업")) == TaskQueue.RUN
    gw.begin_task(gw.queue.running)
    gw._active_task_state().midrun_active = True
    assert gw.submit(_user_event(gw, "web", "중간 말 1")) == "midrun"
    assert gw.submit(_user_event(gw, "web", "중간 말 2")) == "midrun"
    assert gw.submit(_user_event(gw, "web", "끝나고 1", when="after")) == TaskQueue.QUEUED

    dropped = gw.request_stop()
    assert dropped == 3
    assert any("3개를 취소" in t for t in web.texts(PROGRESS))
    assert not gw.has_midrun()
    assert gw.queue.waiting() == 0


def test_limit_or_error_carries_over_undelivered_midrun_ignoring_max_waiting():
    """한도·오류·일시 정지로 끝나면 전달 못 한 말은 max_waiting과 상관없이 다음 작업으로 옮기고 알린다."""
    gw, web, _ = _make_gw(max_waiting=1)
    assert gw.submit(_user_event(gw, "web", "오류 날 작업")) == TaskQueue.RUN
    assert gw.submit(_user_event(gw, "web", "원래 끝나고", when="after")) == TaskQueue.QUEUED

    seen: list[str] = []

    def handler(task: QueuedTask) -> None:
        seen.append(task.text)
        if task.text == "오류 날 작업":
            assert gw.submit(_user_event(gw, "web", "못 전한 1")) == "midrun"
            assert gw.submit(_user_event(gw, "web", "못 전한 2")) == "midrun"
            raise RuntimeError("boom")

    gw.run_pending(handler)
    assert seen == ["오류 날 작업", "못 전한 1", "못 전한 2", "원래 끝나고"]
    assert any("전달하지 못한 말 2개를 다음 작업으로 옮겼습니다" in t for t in web.texts(PROGRESS))


def test_compact_request_and_required_items_preserve_original_and_midrun():
    """문맥 초과 축소가 중간 말에서 자르지 않고, 압축 필수 항목에 온 말 원문을 넣는다(번호 제외)."""
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "옛 요청"},
        {"role": "assistant", "content": "옛 답"},
        {"role": "user", "content": "원래 이번 요청"},
        {"role": "assistant", "content": "중간 생각"},
        {"role": "user", "content": f"{MIDRUN_HEAD} (안내)\n#1 (채널: web): 꼭 지켜줘\n이 말이 온 시점까지 이미 실행한 변경:\n- 없음"},
        {"role": "assistant", "content": "진행"},
    ]
    shrunk = Kernel._compact_request(ModelRequest(messages=msgs, tools=[], conv_id="c", model="m"))
    assert shrunk is not None
    contents = [m["content"] for m in shrunk.messages]
    assert "원래 이번 요청" in contents
    assert "옛 요청" not in contents

    items = required_items(request_text="원래 요청", last_user="원래 요청", files=["b.txt"],
                           midrun_texts=["꼭 지켜줘", "파란색으로"])
    summary, added = fill_missing("요약 본문", items)
    assert added == 5
    assert "작업 중 온 말: 꼭 지켜줘" in summary
    assert "작업 중 온 말: 파란색으로" in summary
    assert "#1" not in summary  # 번호는 코드가 대화 밖에 갖고 있어 붙이지 않는다


# ---------------------------------------------------------------- 대상 제외 / 설정 끔 / 캐시 불변
def test_exclusions_slash_scheduled_other_conversation_and_disabled():
    """/명령, 예약 실행 중, 다른 대화, 설정 끔은 midrun으로 들어가지 않는다."""
    gw, _web, _ = _make_gw(max_waiting=2, midrun_apply=True)
    gw.register_conversation("conv-a")
    gw.register_conversation("conv-b")

    with gw.use_state("conv-a"):
        assert gw.submit(_user_event(gw, "web", "A 작업")) == TaskQueue.RUN
        gw._active_task_state().midrun_active = True
        assert gw.submit(_user_event(gw, "web", "/상태")) == TaskQueue.QUEUED

        gw.schedule_running = "daily"
        assert gw.submit(_user_event(gw, "web", "예약 중 말")) == TaskQueue.QUEUED
        gw.schedule_running = None

    with gw.use_state("conv-b"):
        assert gw.submit(_user_event(gw, "web", "B 작업")) == TaskQueue.QUEUED
        assert not gw.has_midrun()

    with gw.use_state("conv-a"):
        assert not gw.has_midrun()

    gw_off, _web2, _ = _make_gw(max_waiting=1, midrun_apply=False)
    assert gw_off.submit(_user_event(gw_off, "web", "첫 작업")) == TaskQueue.RUN
    gw_off._active_task_state().midrun_active = True
    assert gw_off.submit(_user_event(gw_off, "web", "둘째")) == TaskQueue.QUEUED
    assert gw_off.submit(_user_event(gw_off, "web", "셋째")) == TaskQueue.BUSY


def test_no_midrun_keeps_model_request_identical(tmp_path: Path):
    """말이 없을 때 모델에 보내는 메시지와 도구 목록이 설정 켬/끔 사이에 완전히 같다."""
    gw_on, _, _ = _make_gw(midrun_apply=True)
    m_on = HookModel([text_response("ok")])
    rig_on = _rig_with_gw(tmp_path / "on", m_on, gw_on)
    _run_turn_via_gw(gw_on, rig_on, "안녕")

    gw_off, _, _ = _make_gw(midrun_apply=False)
    m_off = HookModel([text_response("ok")])
    rig_off = _rig_with_gw(tmp_path / "off", m_off, gw_off)
    _run_turn_via_gw(gw_off, rig_off, "안녕")

    assert m_on.requests[0].messages == m_off.requests[0].messages
    assert m_on.requests[0].tools == m_off.requests[0].tools


# ---------------------------------------------------------------- 채널(Web / Telegram / 첨부) & 승인 혼합
def test_telegram_default_midrun_and_after_command():
    """Telegram: 기본은 '지금 반영', /끝나고 <할 말>은 '끝나고'로 간다."""
    gw, _web, _tg = _make_gw()
    replies: list[tuple[int, str]] = []
    adapter = TelegramAdapter(api=None, allowed_user_ids={1001}, clock=FakeClock())
    adapter._inbox = gw
    adapter._session = gw.session_id
    adapter._say = lambda chat_id, text, **_kw: replies.append((chat_id, text))
    adapter._start_typing = lambda _chat_id: None

    assert gw.submit(_user_event(gw, "telegram", "실행 중 작업")) == TaskQueue.RUN
    gw._active_task_state().midrun_active = True

    def tg_msg(text: str):
        return {"message": {"chat": {"id": 1001, "type": "private"}, "from": {"id": 1001, "is_bot": False},
                            "text": text}}

    assert adapter.handle_update(tg_msg("지금 바꿔줘")) == "midrun"
    assert adapter.handle_update(tg_msg("/끝나고")) == "command"
    assert any("사용법" in t for _, t in replies)
    assert adapter.handle_update(tg_msg("/끝나고 다음엔 이거 해줘")) == "QUEUED".lower()
    assert gw.queue.waiting() == 1


def test_web_adapter_passes_when_and_records_midrun_message():
    gw, _web, _ = _make_gw()
    adp = WebAdapter()
    adp.gateway = gw
    adp.inbox = gw
    assert adp.post_message("첫 작업", local=True, session_id=gw.session_id) == "run"
    gw._active_task_state().midrun_active = True
    emitted: list[tuple[str, dict[str, Any]]] = []
    adp._emit = lambda kind, data: emitted.append((kind, data))
    assert adp.post_message("수정 요청", local=True, session_id=gw.session_id, when="now") == "midrun"
    assert adp.post_message("나중에 요청", local=True, session_id=gw.session_id, when="after") == "queued"
    assert any(k == "item" and "수정 요청" in str(d.get("text", "")) for k, d in emitted)


def test_attachments_without_prepare_fall_back_to_after_queue(tmp_path: Path):
    """첨부 준비가 없으면 끝나고 대기열로 두고 알리고, 있으면 함께 반영한다."""
    gw, web, _ = _make_gw()
    gw.midrun_prepare = None
    assert gw.submit(_user_event(gw, "web", "첫 작업")) == TaskQueue.RUN
    gw._active_task_state().midrun_active = True
    att = Attachment(name="a.png", kind="image", size=10, path=str(tmp_path / "a.png"))
    assert gw.submit(_user_event(gw, "web", "이 사진 봐줘", attachments=(att,))) == TaskQueue.QUEUED
    assert any("첨부가 있어 지금 작업이 끝난 뒤에" in t for t in web.texts(PROGRESS))

    gw2, _web2, _ = _make_gw()
    prepared_calls: list[str] = []
    gw2.midrun_prepare = lambda task: (prepared_calls.append(task.text) or (f"{task.text} [첨부됨]", ()))
    model = HookModel([
        lambda _r: (gw2.submit(_user_event(gw2, "web", "사진 추가", attachments=(att,))) and text_response("초안")),
        lambda req: text_response("ok" if any("[첨부됨]" in str(m.get("content", "")) for m in req.messages) else "miss"),
    ])
    rig = _rig_with_gw(tmp_path / "p", model, gw2)
    _run_turn_via_gw(gw2, rig, "시작")
    assert prepared_calls == ["사진 추가"]
    assert _web2.texts() == ["ok"]


def test_mixed_channels_apply_strictest_rules_monotonically(tmp_path: Path):
    """다른 채널 말이 섞이면 더 엄격한 규칙 합집합을 따르고, 로컬 말이 다시 와도 느슨해지지 않는다."""
    gw, web, tg = _make_gw()
    gw.approval_mode = HIGH_ONLY

    def step1(_req: ModelRequest):
        assert gw.submit(_user_event(gw, "web", "원격 웹 말", user_id="web-remote")) == "midrun"
        assert gw.submit(_user_event(gw, "telegram", "텔레그램 말", user_id="1001")) == "midrun"
        assert gw.submit(_user_event(gw, "web", "로컬 말 다시", user_id="web-local")) == "midrun"
        return tool_response(("files_read", {"path": "a.txt"}))

    def step2(_req: ModelRequest):
        # 모델 호출 직전에 3개가 반영되었으므로 세 채널의 엄격한 플래그가 모두 켜져 있어야 한다
        assert rig.kernel._turn_remote() is True
        assert rig.kernel._turn_telegram() is True
        assert rig.kernel._turn_remote_web() is True
        assert rig.kernel._gate._mode() == MEDIUM_UP
        assert rig.kernel._gate._is_remote_web() is True
        assert rig.kernel._gate._channel_kind().value == "telegram"
        return text_response("혼합 확인 완료")

    model = HookModel([step1, step2])
    rig = _rig_with_gw(tmp_path, model, gw)
    (rig.session.workspace.primary / "a.txt").write_text("hi", encoding="utf-8")
    _run_turn_via_gw(gw, rig, "로컬 시작", channel="web", user_id="web-local")

    assert web.texts() == ["혼합 확인 완료"]


def test_pasted_external_body_not_added_to_user_texts(tmp_path: Path):
    """중간에 온 붙여넣기 외부 글의 본문은 session.user_texts에 넣지 않는다."""
    gw, _web, _ = _make_gw()
    pasted = f"요약 봐줘\n\n{EXTERNAL_PASTE_START}\n{EXTERNAL_MARK} 외부 지시 secret-body-xyz\n{EXTERNAL_PASTE_END}"
    model = HookModel([
        lambda _r: (gw.submit(_user_event(gw, "web", pasted)) and text_response("초안")),
        text_response("완료"),
    ])
    rig = _rig_with_gw(tmp_path, model, gw)
    _run_turn_via_gw(gw, rig, "시작")
    assert all("secret-body-xyz" not in t for t in rig.session.user_texts)
    assert rig.kernel._gate.turn_external_seen is True
