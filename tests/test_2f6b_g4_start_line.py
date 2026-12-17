"""2F-6b G4: 기본 줄은 한 곳에서 정의하고, "답변 먼저" 줄이 같은 문구면 두 번 보이지 않는다."""

from __future__ import annotations

from fakes import make_rig
from ohbuba.gateway import hub
from ohbuba.kernel import exit as kernel_exit
from ohbuba.kernel import loop
from ohbuba.models.base import ModelResponse, ToolCall, Usage
from ohbuba.models.fake import text_response
from test_telegram import USER, rig, server, wait_for  # noqa: F401  (가짜 Telegram 서버 픽스처)


def test_one_definition_with_the_same_words():
    assert kernel_exit.START_LINE == "받았습니다. 작업을 시작합니다"
    assert loop.ACK_DEFAULT is kernel_exit.START_LINE and hub.START_LINE is kernel_exit.START_LINE


def _say_then_read(text):
    return ModelResponse(text=text, tool_calls=(ToolCall("c0", "files_read", '{"path": "a.txt"}'),),
                         usage=Usage(10, 5, 0, None), finish_reason="tool_calls")


def _telegram_texts(rig, server, tmp_path, first_line):  # noqa: F811
    gw, tg, clock = rig()
    gw.progress_listeners.append(lambda step, steps: tg.on_progress(step))  # `ohbuba web`의 연결과 같다
    k = make_rig(tmp_path, [_say_then_read(first_line), text_response("끝")], approver=gw, clock=clock)
    (k.session.workspace.primary / "a.txt").write_text("x\n", encoding="utf-8")
    k.kernel._sink = gw
    server.push_message(USER, "a.txt 저장해줘", date=clock.time())
    tg.poll_once()
    gw.run_pending(lambda task: k.kernel.handle(task.text))
    assert wait_for(lambda: any("끝" in t for t in server.texts(USER)))
    return server.texts(USER)


def test_done_phrase_first_line_does_not_repeat_the_start_line(rig, server, tmp_path):  # noqa: F811
    texts = _telegram_texts(rig, server, tmp_path, "저장했습니다.")
    assert sum(kernel_exit.START_LINE in t for t in texts) == 1, texts
    assert not any("저장했습니다" in t for t in texts)


def test_a_normal_first_line_is_still_shown(rig, server, tmp_path):  # noqa: F811
    texts = _telegram_texts(rig, server, tmp_path, "a.txt를 읽어 보겠습니다.")
    assert "a.txt를 읽어 보겠습니다." in texts
