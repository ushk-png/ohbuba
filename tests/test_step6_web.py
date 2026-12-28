"""설계서 6단계: 웹 설정 저장이 재시작 없이 커널에 적용되고, 답 뒤의 검토가 화면의 그 답에 붙는다. 가짜 모델."""

from __future__ import annotations

import threading

from ohbuba.kernel import methods_hooks
from ohbuba.models.fake import text_response, tool_response
from test_settings_basic_screen import post
from test_workstyle_live_apply import script, stack  # noqa: F401 - fixture


def save_secure(s, key, value):
    status, got = post(s, "/api/config", {"changes": {key: value}})
    assert status == 200, got
    status, got = post(s, "/api/config/confirm", {"id": got["confirm"]["id"]})
    assert status == 200 and got["applied_keys"] == [key] and not got["restart"], got


def test_gear3_caps_apply_without_restart(stack):  # noqa: F811
    assert methods_hooks.gear3_caps(stack.kernel.config) == (1800.0, 1.0)
    save_secure(stack, "gear3.max_minutes", 5)
    save_secure(stack, "gear3.max_usd", 0.5)
    assert methods_hooks.gear3_caps(stack.kernel.config) == (300.0, 0.5)
    for key, value in (("gear3.max_usd", 0), ("gear3.max_minutes", -3), ("gear3.max_usd", "열")):
        status, got = post(stack, "/api/config", {"changes": {key: value}})
        assert status != 200 or "confirm" not in got, (key, value, got)
    assert methods_hooks.gear3_caps(stack.kernel.config) == (300.0, 0.5)


def _run_research(s, judged):
    """긴 조사 작업 한 번. 감독 호출은 judged가 답한다."""
    workspace = s.kernel._env.workspace.primary
    for i in range(14):
        (workspace / f"f{i}.txt").write_text(f"내용 {i}", encoding="utf-8")
    steps = [tool_response(("files_read", {"path": f"f{i}.txt"}), input_tokens=20_000) for i in range(14)]
    model = script(s, *steps, text_response("결론 A", input_tokens=20_000))
    main, seen = model.complete, []

    def complete(request):
        if request.purpose != "supervisor":
            return main(request)
        seen.append(request)
        return judged(request)

    model.complete = complete
    s.kernel.turn_origin = ("web", None)  # 웹에서 보낸 요청
    s.kernel.handle("자료를 조사해 줘")
    return seen


def test_supervisor_on_and_off_apply_without_restart(stack):  # noqa: F811
    stack.kernel.config.raw["budget"]["daily_usd"] = 100  # 가격표는 기본값
    judged = lambda request: text_response("빠진 것 | 0 | 가격")  # noqa: E731
    assert _run_research(stack, judged) == []  # 기본 꺼짐
    save_secure(stack, "supervisor.verify.enabled", True)
    stack.kernel.new_conversation()
    gate = threading.Event()

    def slow(request):
        assert gate.wait(10)
        return judged(request)

    seen = _run_research(stack, slow)
    web = stack.gateway._adapters["web"]
    answer = [i for i in web._items.values() if i.get("type") == "assistant"][-1]
    assert "결론 A" in answer["text"] and answer["footer"]["verifying"] is True and "verify" not in answer
    gate.set()
    stack.kernel._supervision.wait()
    assert len(seen) == 1 and answer["verify"] == {"lines": ["추가 확인: 빠진 것 - 가격"], "reinforce": True}
    save_secure(stack, "supervisor.verify.enabled", False)
    stack.kernel.new_conversation()
    assert _run_research(stack, judged) == []


def test_a_review_that_beats_the_answer_is_still_attached(stack):  # noqa: F811
    web = stack.gateway._adapters["web"]
    stack.gateway.verify_state(7, "추가 확인: 빠진 것", True, "web")
    assert web._take_verify({"run_id": 7}) == {"verify": {"lines": ["추가 확인: 빠진 것"], "reinforce": True}}
    assert web._take_verify({"run_id": 7}) == {}
