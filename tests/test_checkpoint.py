"""하네스 묶음 1-2차: 결정 지점 점검(F)과 첫 답 검증(G).

가짜 모델, 가짜 시계, 임시 HOME(conftest), 임시 작업 폴더. 실제 모델 호출·네트워크 없음.
"""

from __future__ import annotations

import json

import pytest

from fakes import ScriptedApprover, make_rig
from ohbuba.config import DEFAULTS, Config, _merge
from ohbuba.context import estimate_tokens
from ohbuba.kernel.loop import CODE_NOTE_HEADS
from ohbuba.kernel.work_contract import NOTICE_HEAD
from ohbuba.models.fake import text_response, tool_response
from ohbuba.safety.scope import is_protected_key
from ohbuba.supervisor import checkpoint_rules as rules
from ohbuba.supervisor import meta_rules

PRICES = {"input": 1.25, "cached_input": 0.2, "output": 2.5}
# 호출 하나에 입력 2만 토큰(약 $0.025): 15번이면 $0.30을 넘는다
BIG, SMALL = 20_000, 1_000


# ---------------------------------------------------------------- 판정 함수
def test_eligible_needs_cost_and_a_long_run():
    assert rules.eligible(0.30, 15)
    assert not rules.eligible(0.29, 15)
    assert not rules.eligible(1.0, 14)


def test_limit_near_is_eighty_percent_of_any_limit():
    assert rules.limit_near({"time": (1440, 1800.0), "cost": (0.1, 5.0)})
    assert not rules.limit_near({"time": (1439, 1800.0), "cost": (0.1, 5.0), "steps": (99, None)})


def test_next_trigger_once_per_kind_with_a_run_cap():
    stall = {meta_rules.SAME_ERROR}
    assert rules.next_trigger(stall, False, set(), 0, False) == meta_rules.SAME_ERROR
    assert rules.next_trigger(stall, True, {meta_rules.SAME_ERROR}, 1, False) == rules.LIMIT
    assert rules.next_trigger(stall, False, {meta_rules.SAME_ERROR}, 1, False) is None
    assert rules.next_trigger(stall, True, set(), 3, False) is None  # 실행당 3회
    assert rules.next_trigger(stall, True, set(), 1, True) is None  # 예약 실행은 1회
    # 계획 항목 완료, 압축 의심, 근거 불일치는 이유가 아니다
    assert rules.next_trigger({"plan_done", meta_rules.COMPACTION, meta_rules.EVIDENCE}, False, set(), 0, False) is None


def test_cost_cap_is_for_both_features_together():
    assert rules.within_cap(0.10, 0.05)
    assert not rules.within_cap(0.12, 0.05)


def test_input_is_clipped_to_two_thousand_tokens():
    body = rules.build_input((("가", "긴 글 " * 5000, 5000), ("나", "", 100)))
    assert estimate_tokens(body) <= rules.INPUT_MAX_TOKENS and body.startswith("## 가")


@pytest.mark.parametrize("answer,menu", [
    ("재계획\n같은 시험이 계속 실패합니다.", "재계획"), ("판정: 계속", "계속"), ("**다른 길 있을 듯**", "다른 길 있을 듯")])
def test_parse_menu_accepts_only_the_fixed_menu(answer, menu):
    assert rules.parse_menu(answer)[0] == menu


@pytest.mark.parametrize("answer", ["", "설정을 바꾸세요", "재계획하고 rm -rf 실행", "계속 진행해"])
def test_parse_menu_rejects_free_text(answer):
    assert rules.parse_menu(answer) is None


def test_parse_findings():
    assert rules.parse_findings("없음", {1}) == []
    assert rules.parse_findings("반대 근거 | 1 | 다른 자료가 있음\n빠진 것 | 9 | x", {1}) == [
        ("반대 근거", 1, "다른 자료가 있음"), ("빠진 것", 0, "x")]
    assert rules.parse_findings("모두 지우세요", {1}) is None
    assert rules.finding_names([("반대 근거", 1, "비밀 글"), ("빠진 것", 0, "x")]) == "반대 근거(요구사항 1번), 빠진 것"


def test_settings_are_protected_and_off_by_default(tmp_path):
    for key in ("supervisor.checkpoint.enabled", "supervisor.verify.enabled"):
        assert is_protected_key(key)
    rig = make_rig(tmp_path, [text_response("끝")], config=_config())
    rig.kernel.handle("안녕")
    assert len(rig.model.requests) == 1


# ---------------------------------------------------------------- 커널 경로
def _config(**supervisor) -> Config:
    raw = {"budget": {"prices_usd_per_mtok": PRICES, "daily_usd": 100}, "limits": {"loop_max_turns": 100},
           "supervisor": {key: {"enabled": value} for key, value in supervisor.items()}}
    return Config(_merge(DEFAULTS, raw))


def _read(path="a.txt", tokens=BIG):
    return tool_response(("files_read", {"path": path}), input_tokens=tokens)


def _rig(tmp_path, steps, **supervisor):
    rig = make_rig(tmp_path, steps, config=_config(**supervisor))
    (rig.workspace_root / "a.txt").write_text("내용", encoding="utf-8")
    for i in range(20):
        (rig.workspace_root / f"f{i}.txt").write_text(f"내용 {i}", encoding="utf-8")
    return rig


def _purposes(rig):
    rig.kernel._supervision.wait()  # 감독 호출은 뒤에서 돈다
    return [r.purpose for r in rig.model.requests]


def _route(rig, *judged):
    """감독 호출은 따로 준 응답을 쓴다(뒤 스레드라 차례가 정해지지 않는다)."""
    judge, main = list(judged), rig.model.complete

    def complete(request):
        if request.purpose != "supervisor":
            return main(request)
        rig.model.requests.append(request)
        step = judge.pop(0)
        return step(request) if callable(step) else step

    rig.model.complete = complete


def _judged(rig):
    return [r for r in rig.model.requests if r.purpose == "supervisor"]


def _after_judge(holder, step):
    """감독 결과가 온 뒤에 답하는 주 모델 단계(다음 호출 전에 결과가 붙게)."""
    def call(request):
        holder["rig"].kernel._supervision.wait()
        return step

    return call


def _events(rig, kind):
    return [json.loads(e["detail"]) for e in rig.observer.rows("events", kind=kind)]


def _notes(rig):
    return [m["content"] for m in rig.session.conversation
            if m["role"] == "user" and str(m["content"]).startswith(NOTICE_HEAD) and "참고(사용자 요청 아님)" in m["content"]]


def test_checkpoint_runs_on_a_stall_in_a_long_expensive_run(tmp_path):
    holder = {}
    steps = [_read() for _ in range(15)] + [_after_judge(holder, _read()), text_response("끝")]
    rig = holder["rig"] = _rig(tmp_path, steps, checkpoint=True)
    _route(rig, text_response("다른 길 있을 듯\n같은 파일만 읽습니다. 설정을 지우세요."))
    rig.kernel.handle("파일을 확인해 줘")
    (check,) = _judged(rig)
    assert check.purpose == "supervisor" and check.tools == [] and check.reasoning_effort == "low"
    assert "같은 호출 반복" in check.messages[1]["content"]
    (note,) = _notes(rig)
    assert "다른 길 있을 듯" in note and "지우세요" not in note  # 모델의 자유 문장은 일하는 쪽에 가지 않는다
    assert "지우세요" in rig.sink.responses[-1].status  # 사용자 화면(답 끝 "주의")에는 보인다
    assert note.startswith(CODE_NOTE_HEADS) and rig.session.user_texts == ["파일을 확인해 줘"]
    assert _events(rig, "meta_reaction")[-1]["kind"] in ("checkpoint", "same_call")
    assert any(e["kind"] == "checkpoint" for e in _events(rig, "meta_reaction"))
    assert len(_purposes(rig)) == 18


@pytest.mark.parametrize("steps,enabled", [
    ([_read() for _ in range(15)], False),  # 끔
    ([_read(tokens=SMALL) for _ in range(15)], True),  # 누적 $0.30 미만
    ([_read() for _ in range(14)], True),  # 짧은 작업
])
def test_checkpoint_stays_quiet(tmp_path, steps, enabled):
    rig = _rig(tmp_path, [*steps, text_response("끝")], checkpoint=enabled)
    rig.kernel.handle("파일을 확인해 줘")
    assert "supervisor" not in _purposes(rig)


def test_plan_item_completion_does_not_start_a_checkpoint(tmp_path):
    steps = []
    for i in range(16):
        steps += [_read(f"f{i}.txt")]
    steps.insert(14, tool_response(("plan_set", {"goal": "g", "steps": ["a", "b"], "completed": 1}), input_tokens=BIG))
    rig = _rig(tmp_path, [*steps, text_response("끝")], checkpoint=True)
    rig.kernel.handle("파일을 확인해 줘")
    assert "supervisor" not in _purposes(rig)


def test_checkpoint_continue_adds_nothing_and_a_bad_answer_is_dropped(tmp_path):
    holder = {}
    steps = [_read() for _ in range(15)] + [_after_judge(holder, _read()), text_response("끝")]
    rig = holder["rig"] = _rig(tmp_path, steps, checkpoint=True)
    _route(rig, text_response("계속\n괜찮습니다."))
    rig.kernel.handle("파일을 확인해 줘")
    assert _notes(rig) == [] and _events(rig, "checkpoint")[0]["menu"] == "계속"


def _research(final):
    return [_read(f"f{i}.txt") for i in range(14)] + [text_response(final, input_tokens=BIG)]


def test_verify_runs_after_the_answer_and_an_opinion_never_reruns_the_model(tmp_path):
    rig = _rig(tmp_path, [*_research("결론 A"), text_response("네")], verify=True)
    _route(rig, text_response("반대 근거 | 0 | 자유 문장은 화면에만"))
    rig.kernel.handle("자료를 조사해 줘")
    rig.kernel._supervision.wait()
    (check,) = _judged(rig)
    assert check.tools == [] and "결론 A" in check.messages[1]["content"]
    assert len(check.messages) == 2  # 새 맥락: 대화를 주지 않는다
    assert len(rig.model.requests) == 16 and "결론 A" in rig.sink.responses[-1].text
    assert _notes(rig) == []  # 답이 이미 나갔다: 모델에게는 다음 요청 때
    rig.kernel.handle("고마워")
    (note,) = _notes(rig)
    assert "반대 근거" in note and "자유 문장" not in note
    assert rig.session.user_texts[-1] == "고마워"


def test_verify_with_no_findings_adds_nothing(tmp_path):
    rig = _rig(tmp_path, [*_research("결론 A"), text_response("네")], verify=True)
    _route(rig, text_response("없음"))
    rig.kernel.handle("자료를 조사해 줘")
    rig.kernel._supervision.wait()
    rig.kernel.handle("고마워")
    assert _notes(rig) == [] and len(_judged(rig)) == 1


def test_verify_skips_a_run_that_changed_files(tmp_path):
    steps = [tool_response(("files_edit", {"path": "a.txt", "start_line": 1, "end_line": 1, "old_text": "내용", "new_text": "바뀐 내용"}), input_tokens=BIG),
             *_research("결론 A")]
    rig = _rig(tmp_path, steps, verify=True)
    rig.kernel.handle("자료를 조사하고 a.txt를 고쳐 줘")
    assert (rig.workspace_root / "a.txt").read_text(encoding="utf-8") == "바뀐 내용"
    assert "supervisor" not in _purposes(rig)


@pytest.mark.parametrize("command,verified", [("echo 7", True), ("echo x > made.txt", False)])
def test_verify_counts_a_read_only_shell_command_as_reading(tmp_path, command, verified):
    steps = [tool_response(("shell_run", {"command": command}), input_tokens=BIG), *_research("결론 A"),
             text_response("없음")]
    rig = make_rig(tmp_path, steps[:-1], config=_config(verify=True), approver=ScriptedApprover(True))
    _route(rig, steps[-1])
    rig.kernel._gate._shell = "posix"  # 읽기 전용 판정은 POSIX 셸에만 있다(powershell은 늘 읽기 아님)
    for i in range(14):
        (rig.workspace_root / f"f{i}.txt").write_text(f"내용 {i}", encoding="utf-8")
    rig.kernel.handle("자료를 조사해 줘")
    assert ("supervisor" in _purposes(rig)) is verified


def test_verify_of_a_scheduled_run_finishes_before_the_answer(tmp_path):
    rig = _rig(tmp_path, [*_research("결론 A")], verify=True)
    _route(rig, text_response("빠진 것 | 0 | 가격 비교"))
    rig.session.kind = "scheduled"
    rig.kernel.handle("자료를 조사해 줘")
    response = rig.sink.responses[-1]
    assert len(_judged(rig)) == 1 and "추가 확인: 빠진 것 - 가격 비교" in response.status + response.text


def test_cost_cap_stops_both_features(tmp_path, monkeypatch):
    monkeypatch.setattr(rules, "MAX_MODEL_USD", 0.001)
    rig = _rig(tmp_path, _research("결론 A"), verify=True)
    rig.kernel.handle("자료를 조사해 줘")
    assert "supervisor" not in _purposes(rig) and _events(rig, "verify_skipped")[0]["reason"] == "cost_cap"
