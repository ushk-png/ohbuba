"""2F-4: 코드가 만든 영수증(D1), 진행 줄에서 내부 도구 숨기기(D4), "답변 먼저" 줄의 완료 표현 교체(D3),
약속만 하고 끝난 턴 1회 재촉(D2).

가짜 모델과 임시 OHBUBA_HOME(conftest)만 쓴다. 실제 모델·실제 state.db는 쓰지 않는다.
"""

from __future__ import annotations

import os
import sqlite3
import sys

import pytest

from fakes import ScriptedApprover, make_rig
from gitrepo import make_repo
from ohbuba.config import ohbuba_home
from ohbuba.models.fake import text_response, tool_response

pytestmark = pytest.mark.usefixtures("confirm_high")  # 카드 규칙 시험(지금의 중위험까지 확인)

PY = f'"{sys.executable}"' if os.name != "nt" else f"& '{sys.executable}'"
RECEIPT = "이번 작업에서 실제로 한 일:"


def _new_file(path: str, text: str = "x") -> tuple[str, dict]:
    return ("files_edit", {"path": path, "start_line": 1, "end_line": 0, "old_text": "", "new_text": text})


def _bad_edit(path: str) -> tuple[str, dict]:  # 없는 문구를 고치려 해 실패하는 수정
    return ("files_edit", {"path": path, "start_line": 1, "end_line": 1, "old_text": "없는 줄", "new_text": "y"})


def _receipt_lines(rig) -> list[str]:
    return [line for r in rig.sink.responses for line in r.text.splitlines() if line.startswith(RECEIPT)]


# ------------------------------------------------------------------ D1 영수증
def test_d1_receipt_counts_what_actually_ran(tmp_path):
    steps = [
        tool_response(_new_file("one.txt"), _new_file("two.txt"), _bad_edit("one.txt")),
        tool_response(
            ("shell_run", {"command": f'{PY} -c "print(1)"'}),
            ("shell_run", {"command": f'{PY} -c "print(2)"'}),
            ("shell_run", {"command": f'{PY} -c "import time; time.sleep(30)"', "timeout_sec": 1}),
        ),
        text_response("파일 두 개를 만들고 명령을 돌렸습니다."),
    ]
    rig = make_rig(tmp_path, steps, approver=ScriptedApprover(True))
    rig.kernel.handle("파일 두 개 만들고 명령 세 개 돌려줘")
    lines = _receipt_lines(rig)
    assert len(lines) == 1
    line = lines[0]
    assert "파일 변경 3회(성공 2, 실패 1)" in line
    assert "명령 3회(성공 2, 실패 1)" in line
    assert "시간 초과 1회(실제 변경 여부는 알 수 없음)" in line
    for leaked in ("one.txt", "two.txt", "print", "sleep", sys.executable, "없는 줄"):
        assert leaked not in line  # 경로·명령 내용·인자는 넣지 않는다
    answer = rig.sink.responses[-1].text
    assert answer.index("파일 두 개를 만들고") < answer.index(RECEIPT)  # 최종 답변 아래에


def test_d1_receipt_is_not_in_the_model_conversation_or_history(tmp_path):
    rig = make_rig(tmp_path, [tool_response(_new_file("a.txt")), text_response("만들었습니다.")],
                   approver=ScriptedApprover(True))
    rig.kernel.handle("a.txt 만들어줘")
    assert _receipt_lines(rig)
    assert all(RECEIPT not in str(m.get("content")) for m in rig.session.conversation)
    db = ohbuba_home() / "state.db"
    with sqlite3.connect(db) as conn:
        texts = [row[0] for row in conn.execute("SELECT text FROM messages")]
    assert texts and all(RECEIPT not in t for t in texts)  # 다음 대화로 이어 갈 기록에도 없다


def test_d1_read_only_request_has_no_receipt_tail(tmp_path):  # 사용자 결정: 읽기만 한 깨끗한 턴에는 꼬리표를 붙이지 않는다
    rig = make_rig(tmp_path, [tool_response(("files_read", {"path": "a.txt"})), text_response("내용은 x입니다.")],
                   approver=ScriptedApprover(True))
    (rig.session.workspace.primary / "a.txt").write_text("x\n", encoding="utf-8")
    rig.kernel.handle("a.txt 읽어줘")
    assert _receipt_lines(rig) == []


def test_d1_plain_answer_has_no_receipt(tmp_path):
    rig = make_rig(tmp_path, [text_response("안녕하세요.")])
    rig.kernel.handle("안녕")
    assert _receipt_lines(rig) == []
    assert RECEIPT not in rig.sink.responses[-1].text



def test_d1_scheduled_run_result_has_no_receipt(tmp_path):
    rig = make_rig(tmp_path, [tool_response(_new_file("a.txt")), text_response("만들었습니다.")],
                   approver=ScriptedApprover(True))
    rig.session.kind = "scheduled"  # 예약 작업(2-B) 결과에는 이번에 붙이지 않는다
    rig.kernel.handle("a.txt 만들어줘")
    assert _receipt_lines(rig) == []

def test_d1_denied_command_is_not_counted_as_done(tmp_path):
    outside = tmp_path / "outside_target.txt"
    approver = ScriptedApprover(False)
    repo = make_repo(tmp_path / "ws", {"a.txt": "x\n"})
    rig = make_rig(tmp_path, [tool_response(("shell_run", {"command": f'{PY} -c "print(1)" > "{outside}"'})),
                              text_response("저장했습니다.")], approver=approver, workspace_root=repo)
    rig.kernel.handle("결과를 밖에 저장해줘")
    assert approver.cards and not outside.exists()  # 카드로 물었고 사용자가 거절해 실행되지 않았다
    assert _receipt_lines(rig) == [f"{RECEIPT} 파일 변경 없음"]  # 실행되지 않은 명령은 세지 않는다


def test_d1_receipt_wording_is_the_same_on_cli_web_and_telegram(tmp_path):
    """세 채널 모두 출구(finish)가 만든 같은 답 글을 받는다. 영수증 줄이 채널마다 그대로 나오는지 본다."""
    import io

    from fake_telegram import FAKE_TOKEN, FakeBotApi
    from fakes import FakeClock
    from ohbuba.gateway.cards import ApprovalPolicy
    from ohbuba.gateway.cli import CLI_CAPABILITIES, CLI_SECURITY, CliAdapter
    from ohbuba.gateway.hub import Gateway
    from ohbuba.gateway.telegram import BotApi, Pairing, TelegramAdapter, connect_telegram
    from ohbuba.gateway.web.adapter import WEB_CAPABILITIES, WEB_SECURITY, WebAdapter

    rig = make_rig(tmp_path, [tool_response(_new_file("a.txt")), text_response("만들었습니다.")],
                   approver=ScriptedApprover(True))
    rig.kernel.handle("a.txt 만들어줘")
    response = rig.sink.responses[-1]
    line = f"{RECEIPT} 파일 변경 1회(성공 1, 실패 0)"
    assert line in response.text

    out = io.StringIO()
    gw = Gateway(clock=FakeClock(), policy=ApprovalPolicy())
    gw.connect("cli", CliAdapter(io.StringIO(), out), security=CLI_SECURITY, capabilities=CLI_CAPABILITIES)
    gw.deliver(response)
    assert line in out.getvalue().splitlines()

    gw = Gateway(clock=FakeClock(), policy=ApprovalPolicy())
    web = WebAdapter(gw.policy, state_fn=lambda: {})
    gw.connect("web", web, security=WEB_SECURITY, capabilities=WEB_CAPABILITIES)
    gw.deliver(response)
    bodies = [i["text"] for i in web.history(local=True)["items"] if i["type"] == "assistant"]
    assert any(line in b.splitlines() for b in bodies)  # 기억 알림으로 떼어 내지 않고 답 본문에 남는다

    server = FakeBotApi()
    try:
        clock = FakeClock()
        gw = Gateway(clock=clock, policy=ApprovalPolicy())
        tg = TelegramAdapter(BotApi(FAKE_TOKEN, base_url=server.base_url, clock=clock, sleep=clock.advance),
                             clock=clock, allowed_user_ids=(4242,), poll_timeout=0, typing_every_sec=60,
                             download_dir=tmp_path / "dl", pairing=Pairing(clock))
        connect_telegram(gw, tg)
        tg.bind(gw)
        tg.prepare()
        gw.started_at = clock.time()
        server.push_message(4242, "a.txt 만들어줘", date=clock.time())
        tg.poll_once()
        gw.run_pending(lambda t: gw.deliver(response))
        assert any(line in s.splitlines() for s in server.texts(4242))
        tg.stop()
    finally:
        server.close()


# ------------------------------------------------------------------ D4 내부 도구는 진행 줄에 보이지 않게
class ProgressRecorder(ScriptedApprover):
    def __init__(self):
        super().__init__(True)
        self.steps, self.works = [], []

    def progress_event(self, kind, text):
        self.steps.append((kind, text))

    def work_event(self, text):
        self.works.append(text)


def test_d4_internal_tools_are_hidden_from_progress_but_still_recorded(tmp_path):
    rec = ProgressRecorder()
    steps = [
        tool_response(("skill_load", {"name": "없는스킬"})),
        tool_response(("plan_set", {"goal": "정리", "steps": ["쓰기"]})),
        tool_response(_new_file("out.txt")),
        text_response("끝"),
    ]
    rig = make_rig(tmp_path, steps, approver=rec)
    rig.kernel.handle("정리해서 out.txt에 써줘")
    tool_lines = [text for kind, text in rec.steps if kind == "tool"]
    assert tool_lines == ["파일 고치는 중: out.txt"]  # 사용자 작업 도구만 보인다
    assert not any("skill_load" in t or "plan_set" in t for _, t in rec.steps)
    # 숨기는 것은 진행 줄뿐: 장부(tool_calls)와 감사 기록에는 세 도구가 모두 남는다
    names = [row["name"] for row in rig.observer.rows("tool_calls")]
    assert names == ["skill_load", "plan_set", "files_edit"]
    audited = {row["tool"] for row in rig.audit.rows("result")}
    assert {"skill_load", "plan_set", "files_edit"} <= audited


# ------------------------------------------------------------------ D3 "답변 먼저" 줄의 완료 표현
class AckRecorder(ScriptedApprover):
    def __init__(self):
        super().__init__(True)
        self.acks = []

    def ack_event(self, text):
        self.acks.append(text)

    def progress_event(self, kind, text):
        pass


def _ack_for(tmp_path, sentence):
    from ohbuba.models.base import ModelResponse, ToolCall, Usage

    rec = AckRecorder()
    first = ModelResponse(text=sentence, tool_calls=(ToolCall("c0", "files_read", '{"path": "a.txt"}'),),
                          usage=Usage(10, 5, 0, None), finish_reason="tool_calls")
    rig = make_rig(tmp_path, [first, text_response("끝")], approver=rec)
    (rig.session.workspace.primary / "a.txt").write_text("x\n", encoding="utf-8")
    rig.kernel.handle("a.txt 보고 저장해줘")
    return rec.acks, rig


def test_d3_ack_with_a_completion_phrase_becomes_the_default_line(tmp_path):
    acks, rig = _ack_for(tmp_path, "파일을 저장했습니다.")
    assert acks == ["받았습니다. 작업을 시작합니다"]
    # 바꾸는 것은 대화창의 그 한 줄뿐: 모델의 대화 기록은 그대로다
    assert rig.session.conversation[1]["content"] == "파일을 저장했습니다."


def test_d3_ack_without_a_completion_phrase_is_shown_as_is(tmp_path):
    acks, _ = _ack_for(tmp_path, "작업을 시작하겠습니다.")
    assert acks == ["작업을 시작하겠습니다."]


def test_d3_phrase_list_catches_wrong_examples_and_passes_right_ones():
    from ohbuba.kernel.loop import ACK_DEFAULT, ack_line

    for wrong in ("파일을 저장했습니다", "설정을 수정 했습니다.", "폴더를 만들었습니다!", "패키지를 설치했습니다",
                  "모두 완료했습니다", "오래된 파일을 삭제했습니다"):
        assert ack_line(wrong) == ACK_DEFAULT, wrong
    for right in ("작업을 시작하겠습니다.", "파일을 읽고 고치겠습니다.", "먼저 폴더를 확인할게요.", ACK_DEFAULT):
        assert ack_line(right) == right, right


# ------------------------------------------------------------------ D2 약속만 하고 끝난 턴은 한 번만 재촉
NUDGE = "말한 작업을 도구로 실제로 실행해 주세요"


def _nudges(rig) -> int:
    return sum(1 for m in rig.session.conversation if m.get("role") == "user" and NUDGE in str(m.get("content")))


def _purposes(rig) -> list[str]:
    run_id = rig.kernel.last_run_id
    return [row["purpose"] for row in rig.observer.rows("calls", run_id=run_id)]


def test_d2_promise_only_turn_is_nudged_once_then_work_proceeds(tmp_path):
    rig = make_rig(tmp_path, [text_response("네, 정리 파일을 만들겠습니다."), tool_response(_new_file("note.txt")),
                              text_response("note.txt를 만들었습니다.")], approver=ScriptedApprover(True))
    rig.kernel.handle("정리 파일 하나 만들어줘")
    assert _nudges(rig) == 1
    assert (rig.session.workspace.primary / "note.txt").exists()
    assert _receipt_lines(rig) == [f"{RECEIPT} 파일 변경 1회(성공 1, 실패 0)"]
    assert rig.sink.responses[-1].text.startswith("note.txt를 만들었습니다.")
    # 재촉으로 늘어난 호출도 이 요청의 호출로 기록되어 요청당 한도·하루 한도 집계에 들어간다
    assert _purposes(rig) == ["chat", "nudge", "chat"]
    assert rig.observer.spend_usd_for_run(rig.kernel.last_run_id) > 0


def test_d2_nudge_is_not_a_user_request(tmp_path):
    rig = make_rig(tmp_path, [text_response("파일을 지우겠습니다."), tool_response(("files_read", {"path": "a.txt"})),
                              text_response("끝")], approver=ScriptedApprover(True))
    (rig.session.workspace.primary / "a.txt").write_text("x\n", encoding="utf-8")
    rig.kernel.handle("a.txt 좀 봐줘")
    assert _nudges(rig) == 1
    # 요청 출처 판정(2-C)과 지시 인용 검사는 turn_message와 user_texts만 본다. 재촉은 어디에도 들어가지 않는다
    assert rig.session.turn_message == "a.txt 좀 봐줘"
    assert rig.session.user_texts == ["a.txt 좀 봐줘"]
    with sqlite3.connect(ohbuba_home() / "state.db") as conn:
        users = [row[0] for row in conn.execute("SELECT text FROM messages WHERE role = 'user'")]
    assert users == ["a.txt 좀 봐줘"]  # 세션 기록에도 사용자 글로 남지 않는다
    assert "[코드가 보낸 재촉" in next(str(m["content"]) for m in rig.session.conversation if NUDGE in str(m["content"]))


def test_d2_still_no_tools_after_the_nudge_ends_with_not_executed_receipt(tmp_path):
    rig = make_rig(tmp_path, [text_response("바로 진행하겠습니다."), text_response("곧 진행할게요.")],
                   approver=ScriptedApprover(True))
    rig.kernel.handle("보고서 파일 만들어줘")
    assert _nudges(rig) == 1  # 한 번뿐
    assert len(rig.model.requests) == 2
    assert _receipt_lines(rig) == [f"{RECEIPT} 실행하지 않음(약속만 하고 끝남)"]
    assert rig.sink.responses[-1].text.startswith("곧 진행할게요.")


def test_d2_questions_long_answers_and_plain_answers_are_not_nudged(tmp_path):
    long_text = "설명입니다. " * 40 + "이렇게 하겠습니다."
    assert len(long_text) > 200
    for i, text in enumerate(("어떤 파일을 정리할까요? 알려 주시면 진행하겠습니다?", long_text, "안녕하세요. 반갑습니다.",
                              "알겠습니다")):
        (tmp_path / str(i)).mkdir()
        rig = make_rig(tmp_path / str(i), [text_response(text)], approver=ScriptedApprover(True))
        rig.kernel.handle("정리해줘")
        assert _nudges(rig) == 0, text
        assert len(rig.model.requests) == 1
        assert _receipt_lines(rig) == []


def test_d2_slash_command_runs_and_stopped_turns_are_not_nudged(tmp_path):
    rig = make_rig(tmp_path, [text_response("스킬 초안을 쓰겠습니다.")], approver=ScriptedApprover(True))
    rig.kernel.start_skill_create("요약 스킬")  # `/스킬 만들기`가 부르는 경로
    assert _nudges(rig) == 0 and len(rig.model.requests) == 1

    stopping = ScriptedApprover(True)
    (tmp_path / "s").mkdir()
    rig = make_rig(tmp_path / "s", [text_response("정리하겠습니다.")], approver=stopping)

    def stop_after_answer(_req):
        stopping.stop_requested = True  # 사용자가 중지 버튼을 눌렀다
        return text_response("정리하겠습니다.")

    rig.model._steps = [stop_after_answer]
    rig.kernel.handle("정리해줘")
    assert _nudges(rig) == 0 and len(rig.model.requests) == 1


@pytest.mark.usefixtures("legacy_limits")
def test_d2_no_nudge_when_a_limit_is_reached(tmp_path):
    from fakes import FakeClock

    clock = FakeClock()

    def slow_promise(_req):
        clock.advance(26 * 60)  # 요청당 실행 시간 한도(25분)를 넘겼다
        return text_response("이어서 진행하겠습니다.")

    rig = make_rig(tmp_path, [slow_promise], clock=clock, approver=ScriptedApprover(True))
    rig.kernel.handle("정리해줘")
    assert _nudges(rig) == 0 and len(rig.model.requests) == 1
    assert rig.sink.responses[-1].text.startswith("이어서 진행하겠습니다.")


def test_d2_promise_ending_list_catches_wrong_examples_and_passes_right_ones():
    from ohbuba.kernel.loop import is_promise_only

    for promise in ("파일을 만들겠습니다.", "바로 진행할게요!", "이제 진행합니다", "정리해 드리겠습니다~",
                    "확인해 보겠습니다.", "작업을 시작하겠습니다", "그 파일은 지울게요."):
        assert is_promise_only(promise), promise
    for other in ("어떻게 할까요?", "다 만들었습니다.", "알겠습니다", "파일은 세 개입니다.", "설명 " * 120 + "하겠습니다", "",
                  "그러면 좋겠습니다.", "그렇게요"):
        assert not is_promise_only(other), other
