"""감독 도입 1단계(접점 정리): get_run_state, inject_notice, request_stop, compact_now.

가짜 모델, 임시 HOME(conftest), 임시 작업 폴더. 실제 모델 호출·네트워크 없음.
아래 기대 문구는 바꾸기 전 origin/main(1bfc57e)에서 같은 시나리오를 돌려 받은 출력이다.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from types import MappingProxyType

import pytest

from fakes import ScriptedApprover, make_rig
from ohbuba.config import DEFAULTS, Config
from ohbuba.kernel import session as session_mod
from ohbuba.kernel import supervisor_hooks as hooks
from ohbuba.kernel.loop import NUDGE_TEXT, _RunState
from ohbuba.kernel.work_contract import NOTICE_HEAD, Requirement
from ohbuba.models.fake import text_response, tool_response

REQUEST = ("경쟁 제품 15개 이상을 확인하세요. 제품 아이디어 5개를 제시하세요. 최소 7개의 완성된 사용자 기능을 구현하세요. "
           "자동 테스트 50개 이상을 수행하세요. 최종적으로 설치 파일, 전체 소스코드, 시장 분석 보고서, 가격 정책, 테스트 로그, 사용자 설명서를 제출하세요.")

SEED_NOTICE = (
    "[시스템 알림] 요청에서 제출물·개수 요구 9개를 뽑아 요구사항 목록으로 두었습니다: 제출물: 설치 파일; 제출물: 전체 소스코드; "
    "제출물: 시장 분석 보고서; 제출물: 가격 정책; 제출물: 테스트 로그; 제출물: 사용자 설명서; 경쟁 제품 15개 이상; "
    "자동 테스트 50개 이상; 완성된 사용자 최소 7개. 끝내기 전에 plan_set의 requirements로 항목마다 상태(done/partial/not_done)와 "
    "근거(파일 이름 등)를 적으세요. 끝낼 때 코드가 완료 대조표를 답에 붙입니다")
OPEN_NOTICE = "[시스템 알림] 요구사항 9개가 상태 미표시입니다. 상태를 정하거나 못 한 이유를 적으세요"
NUDGE = "[코드가 보낸 재촉, 사용자의 요청이 아님] 말한 작업을 도구로 실제로 실행해 주세요."

USER_STOP_TEXT = (
    "[정지 보고]\n- 멈춘 이유: 사용자가 중지함\n- 한 일: 도구 호출 0회, 바꾼 파일 0개\n- 남은 일: 남은 계획 항목 없음\n"
    "- 대기 중인 승인: 0건\n- 이어 가는 방법: 이어서 하려면 `/재개` 또는 `이어서 해줘`라고 입력하세요.\n\n"
    "오류: 사용자가 중지함\n이유: 중지 버튼이 눌렸습니다.\n다음: 필요하면 요청을 다시 보내세요.")
BUDGET_TEXT = (
    "[정지 보고]\n- 멈춘 이유: 하루 상한에 닿음\n- 한 일: 도구 호출 1회, 바꾼 파일 0개\n- 남은 일: 남은 계획 항목 없음\n"
    "- 대기 중인 승인: 0건\n- 이어 가는 방법: 이어서 하려면 `/재개` 또는 `이어서 해줘`라고 입력하세요.\n\n"
    "오류: 하루 상한에 닿음\n이유: 오늘 환산 비용 $0.23이 상한 $0.00 이상입니다(공개 가격표 환산값).\n"
    "다음: 내일 다시 하거나 설정의 budget.daily_usd를 조정하세요.\n\n"
    "이번 작업에서 실제로 한 일: 파일 변경 없음")
CONTEXT_TEXT = (
    "[정지 보고]\n- 멈춘 이유: 맥락이 작업 세트 상한을 넘음\n- 한 일: 도구 호출 0회, 바꾼 파일 0개\n- 남은 일: 남은 계획 항목 없음\n"
    "- 대기 중인 승인: 0건\n- 이어 가는 방법: 이어서 하려면 `/재개` 또는 `이어서 해줘`라고 입력하세요.\n\n"
    "오류: 맥락이 작업 세트 상한을 넘음\n이유: 4,885토큰이 상한 200토큰을 넘었습니다.\n"
    "다음: /정리로 대화 원문을 비우거나 새 세션을 시작하세요. 작업을 멈추고 알립니다.")
APPROVAL_TEXT = (
    "[정지 보고]\n- 멈춘 이유: 승인 대기 상한에 닿음 (승인 요청이 한 작업에 3건을 넘었습니다.)\n"
    "- 한 일: 도구 호출 0회, 바꾼 파일 0개\n- 남은 일: 남은 계획 항목 없음\n- 대기 중인 승인: 0건\n"
    "- 이어 가는 방법: 응답이 없던 승인 카드의 일은 하지 않았습니다. 다시 시작하려면 `이어서 해줘`라고 입력하고, "
    "새로 뜨는 카드를 이 컴퓨터나 연결된 채널에서 바로 승인하거나 거절하세요.\n\n"
    "오류: 승인 대기 상한에 닿음\n이유: 승인 요청이 한 작업에 3건을 넘었습니다.\n"
    "다음: 요청을 더 작게 나누거나, 컴퓨터에서 바로 승인하며 다시 요청하세요. "
    "같은 폴더의 같은 종류 요청은 한 번에 묶어 요청하면 카드 한 장으로 셉니다.")


def _contents(rig) -> list[str]:
    return [str(m.get("content")) for m in rig.session.conversation]


def _spy(monkeypatch) -> list[tuple[str, str]]:
    seen: list[tuple[str, str]] = []
    real = hooks.inject_notice

    def spy(run, kind, text):
        seen.append((kind, text))
        return real(run, kind, text)

    monkeypatch.setattr(hooks, "inject_notice", spy)
    return seen


# ---------------------------------------------------------------- 바꾸기 전과 글자까지 같음
def test_seed_and_open_notices_keep_text_count_and_order(tmp_path, monkeypatch):
    seen = _spy(monkeypatch)
    rig = make_rig(tmp_path, [tool_response(("files_read", {"path": "README.md"})), text_response("다 했습니다."),
                              text_response("여기까지입니다.")])
    rig.kernel.handle(REQUEST)
    assert _contents(rig)[:3] == [REQUEST, SEED_NOTICE, ""]
    assert _contents(rig)[4:] == ["다 했습니다.", OPEN_NOTICE, "여기까지입니다."]
    assert [m["role"] for m in rig.session.conversation] == ["user", "user", "assistant", "tool", "assistant",
                                                            "user", "assistant"]
    assert seen == [("seed", SEED_NOTICE), ("open_notice", OPEN_NOTICE)]  # 통로를 지나고, 한 번씩만
    assert _contents(rig).count(SEED_NOTICE) == 1 and _contents(rig).count(OPEN_NOTICE) == 1
    assert len(rig.model.requests) == 3


def test_nudge_keeps_text_and_goes_through_inject_notice(tmp_path, monkeypatch):
    seen = _spy(monkeypatch)
    rig = make_rig(tmp_path, [text_response("README 파일을 읽겠습니다."), text_response("읽었습니다.")])
    rig.kernel.handle("README를 읽어줘")
    assert _contents(rig) == ["README를 읽어줘", "README 파일을 읽겠습니다.", NUDGE, "읽었습니다."]
    assert NUDGE == NUDGE_TEXT and seen == [("nudge", NUDGE)]
    assert rig.sink.responses[-1].text == "읽었습니다.\n\n이번 작업에서 실제로 한 일: 실행하지 않음(약속만 하고 끝남)"
    assert len(rig.model.requests) == 2


def test_user_stop_message_is_unchanged(tmp_path):
    approver = ScriptedApprover(True)
    approver.stop_requested = True
    rig = make_rig(tmp_path, [text_response("오면 안 됨")], approver=approver)
    rig.kernel.handle("x")
    assert rig.sink.responses[-1].outcome == "error" and rig.sink.responses[-1].text == USER_STOP_TEXT


def test_budget_stop_message_is_unchanged(tmp_path):
    raw = Config().raw
    raw["budget"]["daily_usd"] = 0.0001
    raw["limits"]["interactive_cost_usd"] = 10_000
    rig = make_rig(tmp_path, [tool_response(("files_search", {"pattern": "x"}), input_tokens=100_000, output_tokens=5000),
                              text_response("오면 안 됨")], config=Config(raw=raw))
    rig.kernel.handle("x")
    assert rig.sink.responses[-1].text == BUDGET_TEXT


def test_context_stop_message_is_unchanged(tmp_path, monkeypatch):
    # 시스템 프롬프트에 OS 이름과 셸 이름(session.build_system_prompt)이 들어가 맥락 토큰 추정이 환경에 따라 달라진다.
    # Linux·zsh로 고정해 어느 OS, 어느 SHELL에서도 같은 값이 나오게 한다(기대 문구는 이 조건에서 받은 것이다).
    monkeypatch.setattr(session_mod.platform, "system", lambda: "Linux")
    monkeypatch.setenv("SHELL", "/bin/zsh")
    raw = Config().raw
    raw["context"]["working_set_max_tokens"] = 200
    rig = make_rig(tmp_path, [text_response("오면 안 됨")], config=Config(raw=raw))
    rig.kernel.handle("가" * 1000)
    assert rig.sink.responses[-1].text == CONTEXT_TEXT


def test_approval_limit_stop_message_is_unchanged(tmp_path):
    approver = ScriptedApprover(True)
    approver.limit_reached = "승인 요청이 한 작업에 3건을 넘었습니다."
    rig = make_rig(tmp_path, [text_response("오면 안 됨")], approver=approver)
    rig.kernel.handle("x")
    assert rig.sink.responses[-1].text == APPROVAL_TEXT


def test_compose_stop_message_matches_previous_join():
    assert hooks.compose_stop_message("[정지 보고]", "본문", "error") == "[정지 보고]\n\n본문"
    assert hooks.compose_stop_message("[정지 보고]", "본문", "time_limit") == "[정지 보고]\n\n본문"
    assert hooks.compose_stop_message("[정지 보고]", "본문", "answer") == "본문"
    assert hooks.compose_stop_message(None, "본문", "error") == "본문"
    assert hooks.compose_stop_message("", "본문", "error") == "본문"


# ---------------------------------------------------------------- get_run_state
def test_get_run_state_reads_requirements_plan_and_limits(tmp_path):
    rig = make_rig(tmp_path, [text_response("안녕하세요.")])
    rig.session.requirements = (Requirement(1, "첫째", "done", "a.txt"), Requirement(2, "둘째"))
    rig.session.plan_status = "partial"
    snap = hooks.get_run_state(rig.kernel)
    assert snap.requirements == (Requirement(1, "첫째", "done", "a.txt"), Requirement(2, "둘째"))
    assert snap.plan_status == "partial"
    assert set(snap.limits) == {"time", "cost", "steps"}
    assert snap.limits["time"].limit == rig.kernel._limits.base("time")
    rig.kernel.handle("안녕")
    assert hooks.get_run_state(rig.kernel).requirements[0].status == "done"


def test_get_run_state_during_run_reports_usage(tmp_path):
    got = []
    rig = make_rig(tmp_path, [lambda req: got.append(hooks.get_run_state(rig.kernel)) or text_response("끝.")])
    rig.kernel.handle("해줘")
    snap = got[0]
    assert snap.limits["time"].used is not None and snap.limits["time"].used >= 0
    assert snap.limits["steps"].used == 0.0


def test_get_run_state_snapshot_cannot_change_session(tmp_path):
    rig = make_rig(tmp_path, [])
    rig.session.requirements = (Requirement(1, "첫째"),)
    snap = hooks.get_run_state(rig.kernel)
    with pytest.raises(dataclasses.FrozenInstanceError):
        snap.plan_status = "done"
    with pytest.raises(dataclasses.FrozenInstanceError):
        snap.requirements[0].status = "done"
    with pytest.raises(TypeError):
        snap.limits["time"] = None
    assert isinstance(snap.limits, MappingProxyType) and isinstance(snap.requirements, tuple)
    rig.session.requirements = (Requirement(1, "바뀜", "done"),)
    rig.session.plan_status = "done"
    assert snap.requirements == (Requirement(1, "첫째"),) and snap.plan_status == "open"
    assert rig.session.requirements == (Requirement(1, "바뀜", "done"),)


@pytest.mark.parametrize("bad", [None, "run", 3, object()])
def test_get_run_state_rejects_invalid_run(bad):
    with pytest.raises(TypeError):
        hooks.get_run_state(bad)


# ---------------------------------------------------------------- inject_notice
def test_inject_notice_appends_one_user_role_message(tmp_path):
    rig = make_rig(tmp_path, [])
    before = list(rig.session.conversation)
    hooks.inject_notice(rig.kernel, "nudge", "알림 한 줄")
    assert rig.session.conversation == [*before, {"role": "user", "content": "알림 한 줄"}]
    assert rig.session.user_texts == []  # 사용자 글로 세지 않는다


def test_existing_notices_use_the_channel_without_duplicates(tmp_path, monkeypatch):
    seen = _spy(monkeypatch)
    rig = make_rig(tmp_path, [tool_response(("files_read", {"path": "README.md"})), text_response("다 했습니다."),
                              text_response("여기까지입니다."), text_response("더 없습니다.")])
    rig.kernel.handle(REQUEST)
    kinds = [k for k, _ in seen]
    assert kinds == ["seed", "open_notice"]
    notices = [c for c in _contents(rig) if c.startswith(NOTICE_HEAD)]
    assert notices == [SEED_NOTICE, OPEN_NOTICE]


@pytest.mark.parametrize("kind", ["", "scope_nudge", "unknown", None])
def test_inject_notice_rejects_unknown_kind(tmp_path, kind):
    rig = make_rig(tmp_path, [])
    with pytest.raises(ValueError):
        hooks.inject_notice(rig.kernel, kind, "글")
    assert rig.session.conversation == []


@pytest.mark.parametrize("text", ["", "   ", None, 5])
def test_inject_notice_rejects_empty_text(tmp_path, text):
    rig = make_rig(tmp_path, [])
    with pytest.raises(ValueError):
        hooks.inject_notice(rig.kernel, "nudge", text)
    assert rig.session.conversation == []


def test_inject_notice_rejects_invalid_run():
    with pytest.raises(TypeError):
        hooks.inject_notice(None, "nudge", "글")


# ---------------------------------------------------------------- request_stop
def _requested_text(reason: str, tool_calls: int, receipt: str) -> str:
    return (f"[정지 보고]\n- 멈춘 이유: {reason}\n- 한 일: 도구 호출 {tool_calls}회, 바꾼 파일 0개\n"
            "- 남은 일: 남은 계획 항목 없음\n- 대기 중인 승인: 0건\n"
            "- 이어 가는 방법: 이어서 하려면 `/재개` 또는 `이어서 해줘`라고 입력하세요.\n\n"
            f"오류: {reason}\n이유: {reason}\n다음: 이어서 하려면 `/재개` 또는 `이어서 해줘`라고 입력하세요.{receipt}")


def test_request_stop_stops_at_next_safe_point_after_tools(tmp_path):
    hold = {}
    results = []

    def step(req):
        results.append(hooks.request_stop(hold["k"], "방향 이탈"))
        results.append(hooks.request_stop(hold["k"], "다른 이유"))  # 되풀이 요청은 처음 이유를 둔다
        return tool_response(("files_search", {"pattern": "x"}))

    rig = make_rig(tmp_path, [step, text_response("오면 안 됨")])
    hold["k"] = rig.kernel
    rig.kernel.handle("찾아줘")
    assert results == [True, False]
    assert len(rig.model.requests) == 1  # 멈춘 뒤 모델을 다시 부르지 않는다
    roles = [m["role"] for m in rig.session.conversation]
    assert roles[-1] == "tool"  # 도구 호출이 끝난 뒤(안전한 지점)에 멈췄다
    resp = rig.sink.responses[-1]
    assert resp.outcome == "error"
    assert resp.text == _requested_text("방향 이탈", 1, "\n\n이번 작업에서 실제로 한 일: 파일 변경 없음")
    assert rig.observer.rows("runs")[0]["status"] == "supervisor_stop"
    assert getattr(rig.kernel, "_requested_stop", None) is None


def test_request_stop_before_final_answer_does_not_deliver_answer(tmp_path):
    hold = {}

    def step(req):
        hooks.request_stop(hold["k"], "멈춤 이유")
        return text_response("끝냈습니다.")

    rig = make_rig(tmp_path, [step])
    hold["k"] = rig.kernel
    rig.kernel.handle("해줘")
    resp = rig.sink.responses[-1]
    assert resp.outcome == "error" and "끝냈습니다." not in resp.text
    assert resp.text == _requested_text("멈춤 이유", 0, "")


def test_request_stop_does_not_override_existing_user_stop(tmp_path):
    approver = ScriptedApprover(True)
    approver.stop_requested = True
    hold = {}
    rig = make_rig(tmp_path, [text_response("오면 안 됨")], approver=approver)
    hold["k"] = rig.kernel
    rig.kernel.handle("x")
    assert rig.sink.responses[-1].text == USER_STOP_TEXT


def test_unused_request_does_not_carry_to_next_run(tmp_path):
    rig = make_rig(tmp_path, [text_response("하나"), text_response("둘")])
    rig.kernel.handle("안녕")
    with pytest.raises(RuntimeError):  # 실행 밖에서는 요청을 받지 않는다
        hooks.request_stop(rig.kernel, "남은 요청")
    rig.kernel.handle("다시")
    assert rig.sink.responses[-1].outcome == "answer"


@pytest.mark.parametrize("reason", ["", "  ", None, 7])
def test_request_stop_rejects_empty_reason(tmp_path, reason):
    hold = {}
    outcome = []

    def step(req):
        with pytest.raises(ValueError):
            hooks.request_stop(hold["k"], reason)
        outcome.append(getattr(hold["k"], "_requested_stop", None))
        return text_response("끝.")

    rig = make_rig(tmp_path, [step])
    hold["k"] = rig.kernel
    rig.kernel.handle("해줘")
    assert outcome == [None] and rig.sink.responses[-1].outcome == "answer"


def test_request_stop_without_running_turn_is_rejected(tmp_path):
    rig = make_rig(tmp_path, [])
    with pytest.raises(RuntimeError):
        hooks.request_stop(rig.kernel, "이유")
    with pytest.raises(TypeError):
        hooks.request_stop(None, "이유")


def test_gateway_user_stop_is_untouched():
    import inspect

    from ohbuba.gateway.hub import Gateway
    params = inspect.signature(Gateway.request_stop).parameters
    assert list(params) == ["self", "shown_to", "conversation_id"]


# ---------------------------------------------------------------- compact_now
def _tool_turn(n: int, size: int) -> list[dict]:
    calls = [{"id": f"c{i}", "type": "function", "function": {"name": "files_read", "arguments": "{}"}}
             for i in range(n)]
    conv = [{"role": "user", "content": "요청 원문 ABC"}, {"role": "assistant", "content": "", "tool_calls": calls}]
    return conv + [{"role": "tool", "tool_call_id": f"c{i}", "content": "x" * size} for i in range(n)]


def test_compact_now_compacts_below_threshold(tmp_path):
    rig = make_rig(tmp_path, [])
    rig.kernel._run = _RunState(run_id=1, started=0.0, calls=1)
    rig.session.conversation[:] = _tool_turn(20, 10_000)
    rig.session.last_input_tokens = 5_000  # 임계값(기본 100,000) 아래
    assert rig.kernel._compactor.maybe_compact(rig.kernel, rig.kernel._run) is False
    assert rig.session.conversation[2]["content"] == "x" * 10_000
    assert hooks.compact_now(rig.kernel, "단계 경계") is True
    tools = [m["content"] for m in rig.session.conversation if m["role"] == "tool"]
    assert tools[0].startswith("[이전 도구 결과 생략: files_read")
    assert rig.model.requests == []  # 1단계 축소만으로 끝나 모델 호출 없음
    assert [r["kind"] for r in rig.observer.rows("events")].count("auto_compact") == 1


def test_compact_now_with_nothing_to_compact(tmp_path):
    rig = make_rig(tmp_path, [])
    rig.kernel._run = _RunState(run_id=1, started=0.0, calls=1)
    assert rig.session.conversation == []
    assert hooks.compact_now(rig.kernel, "단계 경계") is False
    assert rig.model.requests == []


@pytest.mark.parametrize("reason", ["", " ", None])
def test_compact_now_rejects_invalid_reason(tmp_path, reason):
    rig = make_rig(tmp_path, [])
    rig.kernel._run = _RunState(run_id=1, started=0.0, calls=1)
    rig.session.conversation[:] = _tool_turn(20, 10_000)
    with pytest.raises(ValueError):
        hooks.compact_now(rig.kernel, reason)
    assert rig.session.conversation[2]["content"] == "x" * 10_000


def test_compact_now_rejects_invalid_run_and_no_running_turn(tmp_path):
    with pytest.raises(TypeError):
        hooks.compact_now(None, "이유")
    rig = make_rig(tmp_path, [])
    with pytest.raises(RuntimeError):
        hooks.compact_now(rig.kernel, "이유")


# ---------------------------------------------------------------- 늘어난 것 없음
def _keys(value, prefix=""):
    out = set()
    if isinstance(value, dict):
        for k, v in value.items():
            out.add(prefix + str(k))
            out |= _keys(v, prefix + str(k) + ".")
    return out


def test_no_new_config_keys_and_no_production_caller():
    import subprocess

    root = Path(__file__).resolve().parents[1]
    base = subprocess.run(["git", "show", "origin/main:src/ohbuba/config.py"], cwd=root, capture_output=True, encoding="utf-8")
    if base.returncode != 0:
        pytest.skip("origin/main의 config.py를 읽을 수 없음")
    ns: dict = {}
    exec(compile(base.stdout, "config_main.py", "exec"), ns)  # noqa: S102 - 기본값 비교용
    assert _keys(DEFAULTS) == _keys(ns["DEFAULTS"])
    callers = [p.relative_to(root).as_posix() for p in (root / "src").rglob("*.py")
               if p.name != "supervisor_hooks.py"
               and any(name in p.read_text(encoding="utf-8") for name in ("request_stop(", "compact_now(", "get_run_state("))
               and "kernel" in p.parts]
    assert callers == []  # 이 단계에서는 새 입구를 제품 코드가 부르지 않는다
