"""Claude 공급자는 모델 성능 보강(이해 기록, 반복·정체 알림, 재촉)을 붙이지 않는다. 다른 공급자는 그대로다.
승인 카드와 같은 실패 차단은 공급자와 상관없이 남는다."""

from __future__ import annotations

import pytest

from fakes import ScriptedApprover, make_rig
from ohbuba.config import Config
from ohbuba.kernel import intent_hooks
from ohbuba.kernel.loop import NUDGE_TEXT
from ohbuba.models.fake import text_response, tool_response
from ohbuba.models.provider import has_model_aids

CLAUDE = ("claude-cli", "haiku")
GROK = ("xai", "grok-4.7")


def config(provider: str, name: str) -> Config:
    raw = Config().raw
    raw["model"].update(provider=provider, name=name)
    raw["tuning"] = {"short_run_calls": 1}  # 짧은 시험에서도 알림이 붙게
    return Config(raw=raw)


def said(rig) -> str:
    return "\n".join(str(m.get("content")) for m in rig.session.conversation)


def offered(rig) -> list[str]:
    return [t["function"]["name"] for t in rig.model.requests[0].tools]


def test_only_claude_has_no_model_aids():
    assert not has_model_aids("claude-cli")
    assert has_model_aids("xai") and has_model_aids("unknown")


@pytest.mark.parametrize("provider,aids", [(CLAUDE, False), (GROK, True)])
def test_intent_record_and_nudge_follow_the_provider(tmp_path, provider, aids):
    rig = make_rig(tmp_path, [text_response("지금 만들겠습니다."), text_response("못 했습니다.")], config=config(*provider))
    rig.kernel.handle("notes.txt를 만들어줘")
    assert (intent_hooks.TOOL_NAME in offered(rig)) is aids
    assert (intent_hooks.PROMPT in rig.session.system_prompt) is aids
    assert (NUDGE_TEXT in said(rig)) is aids
    assert len(rig.model.requests) == (2 if aids else 1)


def test_claude_promise_only_answer_is_still_marked_not_done(tmp_path):
    rig = make_rig(tmp_path, [text_response("지금 만들겠습니다.")], config=config(*CLAUDE))
    rig.kernel.handle("notes.txt를 만들어줘")
    assert "실행하지 않음" in str(rig.sink.responses[-1])


@pytest.mark.parametrize("provider,aids", [(CLAUDE, False), (GROK, True)])
def test_repeat_notice_reaches_the_model_only_with_aids(tmp_path, provider, aids):
    same = ("files_search", {"pattern": "없는 글"})
    rig = make_rig(tmp_path, [tool_response(same) for _ in range(4)] + [text_response("없습니다.")], config=config(*provider))
    rig.kernel.handle("없는 글을 찾아줘")
    assert ("같은 호출 반복" in said(rig)) is aids


def test_claude_still_blocks_the_same_failing_call(tmp_path):
    missing = ("files_read", {"path": "없는파일.txt"})
    rig = make_rig(tmp_path, [tool_response(missing) for _ in range(3)] + [text_response("없습니다.")],
                   config=config(*CLAUDE), approver=ScriptedApprover(False))
    rig.kernel.handle("없는파일.txt를 읽어줘")
    assert "같은 호출을 실행하지 않음" in said(rig)


def test_new_conversation_follows_the_new_provider(tmp_path):
    rig = make_rig(tmp_path, [text_response("답")], config=config(*GROK))
    assert intent_hooks.PROMPT in rig.session.system_prompt
    rig.kernel._config = config(*CLAUDE)  # 설정에서 공급자를 바꾼 뒤의 새 대화
    rig.kernel.new_conversation()
    assert intent_hooks.PROMPT not in rig.session.system_prompt
    rig.kernel.handle("안녕")
    assert intent_hooks.TOOL_NAME not in offered(rig)


def efforts(rig) -> list[str]:
    return [r.reasoning_effort for r in rig.model.requests]


def send_push() -> tuple:
    return ("shell_run", {"command": "echo sent >> outbox.txt"})


def test_haiku_retries_at_top_effort_after_a_blocked_failure_and_does_not_resend(tmp_path):
    missing = ("files_read", {"path": "없는파일.txt"})
    steps = [tool_response(send_push())] + [tool_response(missing) for _ in range(3)] \
        + [tool_response(send_push()), text_response("끝")]
    rig = make_rig(tmp_path, steps, config=config(*CLAUDE), approver=ScriptedApprover(True))
    rig.kernel.handle("outbox.txt에 보내고 없는파일.txt를 읽어줘")
    assert efforts(rig) == ["", "", "", "", "xhigh", "xhigh"]
    assert (rig.workspace_root / "outbox.txt").read_text().split() == ["sent"]
    assert "이미 성공한 호출을 다시 실행하지 않음" in said(rig)


def test_without_a_failure_the_same_call_still_runs_twice(tmp_path):
    rig = make_rig(tmp_path, [tool_response(send_push()), tool_response(send_push()), text_response("끝")],
                   config=config(*CLAUDE), approver=ScriptedApprover(True))
    rig.kernel.handle("outbox.txt에 두 번 써줘")
    assert (rig.workspace_root / "outbox.txt").read_text().split() == ["sent", "sent"]
    assert efforts(rig) == ["", "", ""]


def test_haiku_retries_a_failed_completion_check_at_top_effort(tmp_path):
    results = iter(["결과가 틀림", None])
    rig = make_rig(tmp_path, [text_response("답1"), text_response("답2")], config=config(*CLAUDE),
                   checks=[lambda session: next(results)])
    rig.kernel.handle("계산해줘")
    assert efforts(rig) == ["", "xhigh"]


@pytest.mark.parametrize("provider,expected", [(CLAUDE, ["", "xhigh"]), (("claude-cli", "sonnet"), [""]), (GROK, [""])])
def test_only_haiku_retries_an_empty_answer(tmp_path, provider, expected):
    rig = make_rig(tmp_path, [text_response(""), text_response("답")], config=config(*provider))
    rig.kernel.handle("안녕")
    assert efforts(rig) == expected


@pytest.mark.parametrize("provider,aids", [(CLAUDE, False), (GROK, True)])
def test_requirement_list_is_seeded_from_the_request_only_with_aids(tmp_path, provider, aids):
    rig = make_rig(tmp_path, [text_response("답"), text_response("답")], config=config(*provider))
    rig.kernel.handle("보고서를 제출해줘. 비교표를 제출해줘. 요약문을 제출해줘. 그림을 제출해줘.")
    assert bool(rig.session.requirements) is aids
    assert ("요구사항 목록으로 두었습니다" in said(rig)) is aids
