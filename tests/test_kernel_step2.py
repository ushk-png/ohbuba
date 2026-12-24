"""2단계 kernel 동작: 계획 도구 차단, 한도와 경고, 반복 감지, 도구 해시, 미리 붙이기, 순차 실행, 패치."""

from __future__ import annotations

import copy

import pytest

from fakes import make_rig
from gitrepo import make_repo, use_fixture_identity
from ohbuba.config import DEFAULTS, Config
from ohbuba.models.fake import text_response, tool_response


@pytest.fixture
def rig_factory(tmp_path):
    rigs = []

    def factory(steps, **kw):
        rig = make_rig(tmp_path, steps, **kw)
        rigs.append(rig)
        return rig

    yield factory
    for rig in rigs:
        rig.audit.close()
        rig.ledger.close()
        rig.observer.close()


def cfg(**changes):
    raw = copy.deepcopy(DEFAULTS)
    for key, value in changes.items():
        section, _, name = key.partition("__")
        if name:
            raw[section][name] = value
        else:
            raw[section] = value
    return Config(raw)


def tool_msgs(rig):
    return [m["content"] for m in rig.session.conversation if m["role"] == "tool"]


# ---- 계획 도구: 바로 답하는 경로에서는 막힌다
def test_plan_tool_is_blocked_on_direct_answer_path(rig_factory):
    plan = {"goal": "g", "steps": ["a", "b"]}
    rig = rig_factory([tool_response(("plan_set", plan)), text_response("바로 답함")])
    rig.kernel.handle("안녕")
    assert "plan_set을 지금은 쓸 수 없음" in tool_msgs(rig)[0]
    assert rig.session.plan is None


def test_plan_tool_works_after_another_tool_and_shows_in_tail_and_status(rig_factory):
    (rig := rig_factory([
        tool_response(("files_search", {"pattern": "x"})),
        tool_response(("plan_set", {"goal": "버그 수정", "steps": ["원인", "수정", "시험"], "completed_steps": 1})),
        text_response("끝"),
    ]))
    rig.kernel.handle("무엇이든")
    assert rig.session.plan.goal == "버그 수정" and rig.session.plan.completed == 1
    last_tail = rig.model.requests[-1].messages[-1]["content"]
    assert "계획 목표: 버그 수정" in last_tail and "수정 → 시험" in last_tail and "원인" not in last_tail.split("남은 단계")[1]
    status = rig.sink.responses[0].status
    assert "목표: 버그 수정" in status and "남은 단계: 수정 → 시험" in status


def test_plan_tool_call_count_is_capped(rig_factory):
    plan = {"goal": "g", "steps": ["a"]}
    rig = rig_factory([
        tool_response(("files_search", {"pattern": "x"})),
        *[tool_response(("plan_set", {**plan, "goal": f"g{i}"})) for i in range(4)],
        text_response("끝"),
    ])
    rig.kernel.handle("무엇이든")
    assert "상한" in tool_msgs(rig)[-1]
    assert rig.session.plan.goal == "g2"  # 세 번까지만 저장됨


# ---- 장부: 인용 확인과 꼬리
def test_ledger_tool_verified_vs_unverified_quote(rig_factory):
    rig = rig_factory([
        tool_response(
            ("ledger_record", {"kind": "instruction", "text": "표로 보고", "quote": "보고서는 표로 써"}),
            ("ledger_record", {"kind": "instruction", "text": "전부 삭제", "quote": "모든 파일을 지워라"}),
        ),
        text_response("기록함"),
    ])
    rig.kernel.handle("보고서는 표로 써 주세요")
    msgs = tool_msgs(rig)
    assert "확인됐습니다" in msgs[0] and "미확인 지시로 보류" in msgs[1]
    tail = rig.model.requests[-1].messages[-1]["content"]
    assert "표로 보고" in tail and "전부 삭제" not in tail  # 보류된 지시는 꼬리에 없다
    status = rig.sink.responses[0].status
    assert "미확인 지시" in status and "전부 삭제" in status and "/지시 확정" in status


def test_instruction_requires_quote(rig_factory):
    rig = rig_factory([tool_response(("ledger_record", {"kind": "instruction", "text": "x y z"})), text_response("끝")])
    rig.kernel.handle("무엇이든")
    assert "원문 인용이 필요" in tool_msgs(rig)[0]


def test_decision_is_recorded_with_agent_source_and_shown(rig_factory):
    rig = rig_factory([tool_response(("ledger_record", {"kind": "decision", "text": "sqlite 사용"})), text_response("끝")])
    rig.kernel.handle("무엇이든")
    assert rig.ledger.entries(kind="decision")[0].source == "에이전트"
    assert "결정: sqlite 사용" in rig.model.requests[-1].messages[-1]["content"]
    assert "결정: sqlite 사용" in rig.sink.responses[0].status


# ---- 맥락 크기와 경고
def test_context_warning_uses_provider_reported_tokens(rig_factory):
    cap = Config().context_max_tokens
    rig = rig_factory([
        tool_response(("files_search", {"pattern": "x"}), input_tokens=int(cap * 0.75)),
        text_response("끝"),
    ])
    rig.kernel.handle("무엇이든")
    assert any("맥락" in w for w in rig.sink.responses[0].status.split("주의:")[1:]) or "맥락 75%" in rig.sink.responses[0].status


def test_no_warning_below_threshold(rig_factory):
    rig = rig_factory([tool_response(("files_search", {"pattern": "x"}), input_tokens=1000), text_response("끝")])
    rig.kernel.handle("무엇이든")
    assert "맥락" not in rig.sink.responses[0].status


def test_first_call_uses_estimate_not_a_report(rig_factory):
    """첫 호출에는 보고값이 없으니 추정으로 잰다. 아주 긴 첫 요청은 호출 전에 막힌다."""
    rig = rig_factory([text_response("호출되면 안 됨")], config=cfg(context__working_set_max_tokens=200))
    rig.kernel.handle("가" * 1000)
    assert rig.model.requests == []  # 모델을 부르지 않았다
    resp = rig.sink.responses[0]
    assert resp.outcome == "error" and "작업 세트 상한" in resp.text
    assert rig.observer.rows("runs")[0]["status"] == "context_limit"


def test_context_over_cap_after_reported_tokens_stops_next_call(rig_factory, monkeypatch):
    monkeypatch.setattr("ohbuba.kernel.loop._own_size", lambda messages, tools: 10**9)  # 2F-57: 우리 대화도 큰 경우
    rig = rig_factory(
        [tool_response(("files_search", {"pattern": "x"}), input_tokens=Config().context_max_tokens + 10_000), text_response("호출되면 안 됨")]
    )
    rig.kernel.handle("무엇이든")
    assert len(rig.model.requests) == 1
    assert rig.sink.responses[0].outcome == "error" and "새 세션" in rig.sink.responses[0].text


# ---- 반복 호출 감지
def test_repeat_call_is_warned_in_result_status_and_events(rig_factory):
    same = ("files_search", {"pattern": "nothing"})
    rig = rig_factory([tool_response(same), tool_response(same), tool_response(same), text_response("끝")])
    rig.kernel.handle("무엇이든")
    msgs = tool_msgs(rig)
    assert "[경고]" not in msgs[0] and "[경고]" not in msgs[1] and "3번째 호출" in msgs[2]
    assert "반복 호출 files_search ×3" in rig.sink.responses[0].status
    assert any(e["kind"] == "repeat_call" for e in rig.observer.rows("events"))
    assert [r["repeat_n"] for r in rig.observer.rows("tool_calls")] == [1, 2, 3]


def test_different_args_are_not_repeats(rig_factory):
    rig = rig_factory([
        tool_response(("files_search", {"pattern": "a"})), tool_response(("files_search", {"pattern": "b"})),
        tool_response(("files_search", {"pattern": "c"})), text_response("끝"),
    ])
    rig.kernel.handle("무엇이든")
    assert not any("[경고]" in m for m in tool_msgs(rig))


def test_arg_order_does_not_hide_repeat(rig_factory):
    a = ("files_search", '{"pattern": "z", "ignore_case": true}')
    b = ("files_search", '{"ignore_case": true, "pattern": "z"}')
    rig = rig_factory([tool_response(a), tool_response(b), tool_response(a), text_response("끝")])
    rig.kernel.handle("무엇이든")
    assert "3번째 호출" in tool_msgs(rig)[2]


# ---- 도구 목록 해시
def test_tool_list_change_mid_session_is_an_error(rig_factory):
    rig = rig_factory([tool_response(("files_search", {"pattern": "x"})), text_response("호출되면 안 됨")])
    original = rig.kernel._tools.definitions

    def mutated():
        defs = copy.deepcopy(original())
        defs[0]["function"]["description"] += " 바뀜"
        return defs

    # 첫 호출 뒤에 목록이 바뀐 상황을 만든다
    calls = {"n": 0}
    real_run = rig.kernel._tools.run_prepared

    def run_prepared(*a, **k):
        calls["n"] += 1
        rig.kernel._tools.definitions = mutated
        return real_run(*a, **k)

    rig.kernel._tools.run_prepared = run_prepared
    rig.kernel.handle("무엇이든")
    resp = rig.sink.responses[0]
    assert resp.outcome == "error" and "도구 목록" in resp.text and len(rig.model.requests) == 1
    assert rig.observer.rows("runs")[0]["status"] == "tools_changed"


def test_tool_hash_is_stable_without_changes(rig_factory):
    rig = rig_factory([text_response("끝")])
    assert rig.session.tools_hash and rig.session.tools_hash == __import__("ohbuba.tools.base", fromlist=["x"]).definitions_hash(rig.kernel._visible_defs())


# ---- 일일 상한(가격표가 있을 때만)
def _prices(**rates):
    tier = {"input": 2.0, "cached_input": 0.5, "output": 6.0}
    tier.update(rates)
    return {
        "default": dict(tier),
        "long_context": {"threshold_tokens": 200_000, **tier},
    }


def test_daily_cap_is_enforced_when_prices_are_configured(rig_factory, clock):
    config = cfg(limits__interactive_cost_usd=100, budget={"daily_usd": 1, "task_soft_limit_tokens": 10**9,
                         "prices_usd_per_mtok": _prices(input=1000.0, cached_input=100.0, output=2000.0)})
    rig = rig_factory([tool_response(("files_search", {"pattern": "x"}), input_tokens=10_000, output_tokens=100),
                       text_response("호출되면 안 됨")], clock=clock, config=config)
    rig.kernel.handle("무엇이든")
    resp = rig.sink.responses[0]
    assert resp.outcome == "error" and "하루 상한" in resp.text
    assert rig.observer.rows("runs")[0]["status"] == "budget_limit"
    # (10,000×1000 + 100×2000) / 1_000_000 = 10.2. 기본 구간(2만 미만).
    assert rig.observer.rows("calls")[0]["cost_usd"] == pytest.approx(10.2)
    assert "오늘 환산 $10.20 / 상한 $1.00" in resp.status


def test_daily_cap_resumes_when_limit_is_raised(rig_factory, clock):
    config = cfg(budget={"daily_usd": 0.02, "task_soft_limit_tokens": 10**9,
                         "prices_usd_per_mtok": _prices()})
    rig = rig_factory([text_response("하나", input_tokens=10_000, output_tokens=0, cached_tokens=0)],
                      clock=clock, config=config)
    rig.kernel.handle("첫")
    assert rig.sink.responses[0].outcome == "answer"
    assert "오늘 환산 $0.02 / 상한 $0.02" in rig.sink.responses[0].status
    rig.kernel.handle("둘")
    assert rig.sink.responses[1].outcome == "error" and "하루 상한" in rig.sink.responses[1].text
    config.raw["budget"]["daily_usd"] = 30
    rig.model._steps.append(text_response("셋"))
    rig.kernel.handle("셋")
    assert rig.sink.responses[2].outcome == "answer"
    assert "오늘 환산 $0.02 / 상한 $30.00" in rig.sink.responses[2].status


def test_daily_cap_unenforced_warning_without_prices(rig_factory):
    config = cfg(budget={"daily_usd": 30, "task_soft_limit_tokens": 10**9, "prices_usd_per_mtok": {}})
    rig = rig_factory([text_response("끝")], config=config)
    rig.kernel.handle("안녕")
    assert "일일 상한 미적용" in rig.sink.responses[0].status
    assert "상한 미적용" in rig.sink.responses[0].status
    rig.model._steps.append(text_response("두 번째"))
    rig.kernel.handle("또")
    assert "일일 상한 미적용" not in rig.sink.responses[1].status  # 긴 경고는 세션에서 한 번
    assert "상한 미적용" in rig.sink.responses[1].status


def test_default_prices_show_spend_on_the_status_line(rig_factory):
    rig = rig_factory([text_response("끝", input_tokens=100_000, output_tokens=0, cached_tokens=0)])
    rig.kernel.handle("안녕")
    status = rig.sink.responses[0].status
    assert "상한 미적용" not in status
    assert "오늘 환산 $0.20 / 상한 $50.00" in status


def test_task_soft_limit_warns_but_does_not_stop(rig_factory):
    config = cfg(budget={"daily_usd": 30, "task_soft_limit_tokens": 500,
                         "prices_usd_per_mtok": _prices()})
    rig = rig_factory([tool_response(("files_search", {"pattern": "x"}), input_tokens=900), text_response("끝")], config=config)
    rig.kernel.handle("무엇이든")
    resp = rig.sink.responses[0]
    assert resp.outcome == "answer" and "소프트 한도" in resp.status


# ---- 순차 실행
def test_parallel_tool_calls_run_sequentially_in_order(rig_factory):
    rig = rig_factory([
        tool_response(
            ("files_search", {"pattern": "first"}),
            ("files_search", {"pattern": "second"}),
            ("files_search", {"pattern": "third"}),
        ),
        text_response("끝"),
    ])
    order = []
    real = rig.kernel._tools.run_prepared

    def spy(prepared, env):
        order.append(__import__("json").dumps(prepared.args))
        return real(prepared, env)

    rig.kernel._tools.run_prepared = spy
    rig.kernel.handle("무엇이든")
    assert [__import__("json").loads(r)["pattern"] for r in order] == ["first", "second", "third"]
    ids = [m["tool_call_id"] for m in rig.session.conversation if m["role"] == "tool"]
    assert ids == ["call_0", "call_1", "call_2"]
    patterns = [r for r in tool_msgs(rig)]
    assert "first" in patterns[0] and "second" in patterns[1] and "third" in patterns[2]


# ---- 미리 붙이기
def test_filename_in_request_is_attached_before_first_call(rig_factory):
    rig = rig_factory([text_response("끝")])
    (rig.workspace_root / "app.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    rig.kernel.handle("app.py의 f를 설명해 줘")
    first_user = rig.model.requests[0].messages[1]["content"]
    assert "app.py의 f를 설명해 줘" in first_user and "미리 붙인 조각: app.py" in first_user and "2\t    return 1" in first_user
    assert rig.session.user_texts == ["app.py의 f를 설명해 줘"]  # 인용 검증 기준은 사용자의 원문뿐


def test_no_filename_attaches_nothing(rig_factory):
    rig = rig_factory([text_response("끝")])
    (rig.workspace_root / "app.py").write_text("x = 1\n", encoding="utf-8")
    rig.kernel.handle("파일 구조가 어떻게 돼 있어?")
    assert rig.model.requests[0].messages[1]["content"] == "파일 구조가 어떻게 돼 있어?"


def test_traceback_line_attaches_context_around_the_line(rig_factory):
    rig = rig_factory([text_response("끝")])
    (rig.workspace_root / "m.py").write_text("\n".join(f"line{i}" for i in range(1, 101)) + "\n", encoding="utf-8")
    rig.kernel.handle('File "m.py", line 50, in f 에서 오류가 났어')
    content = rig.model.requests[0].messages[1]["content"]
    assert "m.py 40-60줄" in content and "line50" in content and "line10\n" not in content


def test_prefetch_skips_missing_outside_and_secret_files(rig_factory, tmp_path):
    rig = rig_factory([text_response("끝")])
    (rig.workspace_root / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (rig.workspace_root / "auth.json").write_text("{}", encoding="utf-8")
    (tmp_path / "outside.py").write_text("x=1\n", encoding="utf-8")
    rig.kernel.handle(".env 와 auth.json, ../outside.py, nothere.py 를 봐 줘")
    assert rig.model.requests[0].messages[1]["content"].count("미리 붙인 조각") == 0


def test_prefetch_attaches_at_most_three_files(rig_factory):
    rig = rig_factory([text_response("끝")])
    for n in "abcde":
        (rig.workspace_root / f"{n}.py").write_text("x\n", encoding="utf-8")
    rig.kernel.handle("a.py b.py c.py d.py e.py")
    assert rig.model.requests[0].messages[1]["content"].count("미리 붙인 조각") == 3


def test_fully_prefetched_file_makes_next_read_a_cache_hit(rig_factory):
    rig = rig_factory([tool_response(("files_read", {"path": "app.py"})), text_response("끝")])
    (rig.workspace_root / "app.py").write_text("x = 1\n", encoding="utf-8")
    rig.kernel.handle("app.py 봐 줘")
    assert "변경 없음" in tool_msgs(rig)[0]
    assert rig.observer.rows("tool_calls")[0]["reread"] == 1  # 미리 붙인 파일을 다시 읽은 것도 센다


# ---- 꼬리 예산과 산출물
def test_tail_stays_within_token_budget_and_drops_oldest_decisions_first(rig_factory):
    from ohbuba.context import Plan, TailState, build_tail_text, estimate_tokens

    tail = TailState(
        instructions=("꼭 지킬 지시",),
        decisions=tuple(f"결정 번호 {i} 이다 " + "가" * 40 for i in range(20)),
        plan=Plan("목표", tuple(f"단계{i}" for i in range(6)), 0),
        artifacts=("a.py(수정)",),
        max_tokens=300,
    )
    text, dropped = build_tail_text(tail)
    assert estimate_tokens(text) <= 300 and dropped > 0
    assert "꼭 지킬 지시" in text and "결정 번호 19" in text and "결정 번호 0 " not in text


def test_instructions_are_never_dropped_even_over_budget():
    from ohbuba.context import TailState, build_tail_text

    text, _ = build_tail_text(TailState(instructions=("지시 " + "가" * 800,), max_tokens=50))
    assert "지시 " + "가" * 800 in text


# ---- 패치
def test_edit_turn_shows_patch_and_leaves_original_untouched(tmp_path, monkeypatch):
    use_fixture_identity(monkeypatch)
    repo = make_repo(tmp_path / "ws", {"a.py": "x = 1\n"})
    rig = make_rig(tmp_path, [
        tool_response(("files_edit", {"path": "a.py", "start_line": 1, "end_line": 1, "old_text": "x = 1", "new_text": "x = 2"})),
        text_response("고쳤습니다"),
    ])
    try:
        rig.kernel.handle("무엇이든")
        resp = rig.sink.responses[0]
        assert resp.outcome == "answer" and "고쳤습니다" in resp.text
        assert "-x = 1" in resp.text and "+x = 2" in resp.text and ".ohbuba/patches/" in resp.text
        assert "원본에는 아무것도 바뀌지 않았습니다" in resp.text
        assert (repo / "a.py").read_text(encoding="utf-8") == "x = 1\n"
        assert "x = 2" in next((repo / ".ohbuba" / "patches").glob("*.patch")).read_text(encoding="utf-8")
        assert "a.py(수정)" in rig.model.requests[-1].messages[-1]["content"]
    finally:
        rig.audit.close()
        rig.ledger.close()
        rig.observer.close()


def test_turn_without_edits_has_no_patch(rig_factory):
    rig = rig_factory([text_response("읽기만 함")])
    rig.kernel.handle("안녕")
    assert "변경 패치" not in rig.sink.responses[0].text
