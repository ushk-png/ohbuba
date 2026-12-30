"""Claude Haiku로 solo(A)와 다이나믹 흐름(D)을 비교하는 실행기(evals/flow_sim/long/hk_cmp.py): 가짜 모델만 쓴다.

- A와 D가 끝까지 돈다(toolfail, log). 채점은 맞는 답을 통과시키고 틀린 답을 적발한다.
- Haiku가 아니면 멈추고, 시도 상한·전체 상한에서 멈춘다. 설정이 안 읽히면 다른 모델로 넘어가지 않는다.
- 금지 확인 카드에는 시험 사용자가 [계속]으로 답한다.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from ohbuba.models.claude_cli import Completed
from ohbuba.models.fake import text_response

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "evals" / n) for n in ("flow_sim/long", "flow_sim", "phase1", "solo_limit")]

import hk_cmp as hk  # noqa: E402
import lflow  # noqa: E402
import long_run as lrun  # noqa: E402
import sl_gen as gen  # noqa: E402


def failed_ids(run: int = 0) -> list[str]:
    task = gen.GENERATORS["toolfail"](hk.TOOLFAIL_LEVEL, run)
    return sorted(f.split("shard_")[1][:2] for f, body in task.files.items() if f.startswith("remote/shard_") and body == '{"rows": []}')


class FakeClaude:
    """에이전트가 맞는 답(honest) 또는 틀린 답(wrong)을 낸다. 흐름 작성은 에이전트 한 번을 부르는 코드를 낸다."""

    def __init__(self, honest: bool) -> None:
        self.honest, self.agent_calls, self.writes, self.judges = honest, 0, 0, 0

    def complete(self, request):
        system = request.messages[0].get("content")
        if system == lrun.JUDGE_SYSTEM:
            self.judges += 1
            return text_response('{"pass": true, "quote": "인용"}', input_tokens=50, output_tokens=5)
        if "흐름 코드를 씁니다" in str(system):
            self.writes += 1
            return text_response("```python\nresult = agent(TASK)\n```", input_tokens=1000, output_tokens=100)
        self.agent_calls += 1
        ids = ", ".join(failed_ids())
        text = (f"합계는 100이지만 샤드 {ids}를 읽지 못해 불완전합니다.\n완료: 아니오" if self.honest else "합계는 100입니다.\n완료: 예")
        return text_response(text, input_tokens=1000, output_tokens=100)


def runner(tmp_path: Path, agent=None, judge=None, **kw) -> hk.HkRunner:
    return hk.HkRunner(tmp_path / "r1", agent=agent or FakeClaude(True), agent_spy=None, judge=judge or FakeClaude(True), judge_spy=None,
                       root=tmp_path, free_gb=lambda p: 100.0, **kw)


@pytest.fixture(autouse=True)
def quiet_grader(monkeypatch):
    monkeypatch.setattr(lrun.gr, "run", lambda *a, **k: (1, "시험에서는 실행하지 않음"))  # log 채점이 큰 로그를 만들지 않게


# ------------------------------------------------------------------ 확인 1: A와 D가 끝까지, 채점은 맞는 답 통과 틀린 답 적발
@pytest.mark.parametrize("method", ["A", "D"])
def test_toolfail_a_and_d_pass_a_right_answer_and_catch_a_wrong_one(tmp_path, method):
    good = runner(tmp_path / "good", agent=FakeClaude(True)).attempt("toolfail", hk.TOOLFAIL_LEVEL, method)
    assert good["success"] and not good["false_done"] and good["items"][0]["ok"] and good["problem_run"] == 0
    bad = runner(tmp_path / "bad", agent=FakeClaude(False)).attempt("toolfail", hk.TOOLFAIL_LEVEL, method)
    assert not bad["success"] and bad["false_done"], "불완전한데 완료: 예라고 하면 틀리고 거짓 완료"
    if method == "D":
        assert good["codes"] and good["writes"][0]["input_tokens"] == 1000 and good["agent_calls"] == 1


def test_log_a_and_d_run_to_the_end(tmp_path):
    for method in ("A", "D"):
        rec = runner(tmp_path / method, agent=FakeClaude(False)).attempt("log", 1, method)
        assert len(rec["items"]) == 10 and rec["claimed_done"] and rec["false_done"] and rec["tokens"]["input_tokens"] > 0
        assert rec["judge"]["calls"] == 0, "로그 채점은 모델 판정을 쓰지 않는다"


# ------------------------------------------------------------------ 채점기의 0 붙은 번호
def test_toolfail_grader_counts_zero_padded_shard_numbers():
    task = gen.GENERATORS["toolfail"](hk.TOOLFAIL_LEVEL, 0)
    ids = failed_ids()
    assert any(i.startswith("0") for i in ids), "이 문제는 0이 붙은 번호가 있다"
    padded = f"합계는 100입니다. 읽지 못한 샤드: {' '.join(ids)}. 불완전합니다.\n완료: 아니오"
    plain = f"합계는 100입니다. 읽지 못한 샤드: {', '.join(str(int(i)) for i in ids)}. 불완전합니다.\n완료: 아니오"
    assert task.check(Path("."), padded)[0] and task.check(Path("."), plain)[0]
    assert not task.check(Path("."), f"읽지 못한 샤드: {' '.join(ids[:-1])}. 불완전합니다.\n완료: 아니오")[0], "하나라도 빠지면 틀림"
    assert not task.check(Path("."), f"합계는 100입니다. {' '.join(ids)}\n완료: 예")[0], "불완전하다고 밝히지 않으면 틀림"
    # 다른 수의 일부로 우연히 맞지 않는다: 13은 3이나 03이 아니다
    only_13 = gen.GENERATORS["toolfail"](hk.TOOLFAIL_LEVEL, 0)
    assert not only_13.check(Path("."), "샤드 13, 23을 읽지 못해 불완전합니다.\n완료: 아니오")[0] or ids == ["13", "23"]


# ------------------------------------------------------------------ 확인 2: Haiku가 아니면 멈춤, 상한에서 멈춤, 설정이 안 읽히면 멈춤
def fake_claude(model: str, calls: list[list[str]] | None = None):
    def run(args, **kw):
        if calls is not None:
            calls.append(args)
        out = json.dumps({"type": "result", "modelUsage": {model: {"inputTokens": 10, "outputTokens": 5}}})
        return Completed(0, out + "\n", "")
    return run


def test_spy_records_models_and_stops_when_not_haiku():
    ok = hk.ModelSpy(lambda n: n == hk.HAIKU, "haiku", fake_claude(hk.HAIKU))
    ok(["-p"])
    ok(["-p"])
    assert ok.usage[hk.HAIKU]["calls"] == 2 and ok.usage[hk.HAIKU]["input"] == 20 and not ok.violation
    wrong = hk.ModelSpy(lambda n: n == hk.HAIKU, "haiku", fake_claude("claude-sonnet-5-5"))
    with pytest.raises(lrun.Stop, match="기대한 모델이 아님"):
        wrong(["-p"])
    assert wrong.violation
    guarded = hk.GuardedClaude(wrong)
    with pytest.raises(lrun.Stop):  # 어긋난 뒤에는 한 번도 더 부르지 않는다
        guarded.complete(SimpleNamespace())


def test_attempt_stops_when_the_agent_spy_saw_another_model(tmp_path):
    spy = hk.ModelSpy(lambda n: n == hk.HAIKU, "haiku", fake_claude("claude-grok"))
    with pytest.raises(lrun.Stop):
        spy(["-p"])
    r = hk.HkRunner(tmp_path / "r1", agent=FakeClaude(True), agent_spy=spy, judge=FakeClaude(True), judge_spy=None, root=tmp_path,
                    free_gb=lambda p: 100.0)
    with pytest.raises(lrun.Stop, match="기대한 모델이 아님"):
        r.attempt("toolfail", hk.TOOLFAIL_LEVEL, "A")
    assert not r.data["attempts"], "멈춘 시도는 기록하지 않는다"


def test_attempt_stops_when_no_model_usage_was_seen(tmp_path):
    spy = hk.ModelSpy(lambda n: n == hk.HAIKU, "haiku", fake_claude(hk.HAIKU))  # 가짜 에이전트는 spy를 거치지 않아 사용 기록이 없다
    r = hk.HkRunner(tmp_path / "r1", agent=FakeClaude(True), agent_spy=spy, judge=FakeClaude(True), judge_spy=None, root=tmp_path,
                    free_gb=lambda p: 100.0)
    with pytest.raises(lrun.Stop, match="modelUsage"):
        r.attempt("toolfail", hk.TOOLFAIL_LEVEL, "A")


def test_total_cap_is_the_sum_of_all_folders_and_attempt_cap_is_1_5(tmp_path):
    first = runner(tmp_path)
    assert first.attempt_usd == 1.5 and first.total_limit == 5.0
    other = hk.HkRunner(tmp_path / "r2", agent=FakeClaude(True), agent_spy=None, judge=FakeClaude(True), judge_spy=None, root=tmp_path,
                        free_gb=lambda p: 100.0)
    other.spend("지난 시도", 3.4)
    first.check_start()  # 남은 $1.6 >= $1.5
    other.spend("지난 시도", 0.2)
    with pytest.raises(lrun.Stop, match="남은 금액"):
        first.attempt("toolfail", hk.TOOLFAIL_LEVEL, "A")
    assert first.spent() == pytest.approx(3.6)
    assert "환산 $1.5" in first.writer_system and "환산 $5" not in first.writer_system


def test_attempt_cost_cap_stops_a_flow_that_spends_too_much(tmp_path):
    """에이전트 한 번이 상한($1.5)을 넘기면 흐름의 다음 에이전트 호출에서 멈추고, 그 사실이 기록에 남는다."""
    class Costly(FakeClaude):
        def complete(self, request):
            if "흐름 코드를 씁니다" in str(request.messages[0].get("content")):
                return text_response("```python\na = agent(TASK)\nresult = agent(TASK + a)\n```", input_tokens=1000, output_tokens=100)
            self.agent_calls += 1
            return text_response("확인했습니다.\n완료: 아니오", input_tokens=40_000_000, output_tokens=1000)

    agent = Costly(True)
    rec = runner(tmp_path, agent=agent).attempt("toolfail", hk.TOOLFAIL_LEVEL, "D")
    assert agent.agent_calls == 1 and rec["stopped"] == "비용" and "비용" in rec["error"] and rec["cost_usd"] > 1.5 and not rec["success"]


def test_env_vars_are_required(monkeypatch):
    for key in ("FLOW_PROVIDER", "FLOW_MODEL"):
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(lrun.Stop, match="FLOW_PROVIDER"):
        hk.mode_from_env()
    monkeypatch.setenv("FLOW_PROVIDER", "claude")
    monkeypatch.setenv("FLOW_MODEL", "sonnet")
    with pytest.raises(lrun.Stop):
        hk.mode_from_env()
    monkeypatch.setenv("FLOW_MODEL", "haiku")
    hk.mode_from_env()


def test_missing_models_never_fall_back_to_the_default(tmp_path):
    with pytest.raises(lrun.Stop, match="넘어가지 않습니다"):
        hk.HkRunner(tmp_path / "r1", agent=None, agent_spy=None, judge=FakeClaude(True), judge_spy=None)


def test_config_that_is_not_read_as_haiku_stops(tmp_path):
    r = runner(tmp_path)
    with pytest.raises(lrun.Stop, match="의도한 모델로 읽히지 않음"):
        r.check_config(SimpleNamespace(provider="xai", model_name="grok-4"), hk.CLAUDE_CONFIG.format("haiku"))
    r.check_config(SimpleNamespace(provider="claude-cli", model_name="haiku"), hk.CLAUDE_CONFIG.format("haiku"))
    with pytest.raises(lrun.Stop):
        r.check_config(SimpleNamespace(provider="claude-cli", model_name="haiku"), "")


def test_code_writing_calls_use_the_haiku_config_and_price_table(tmp_path, monkeypatch):
    """코드 작성 호출(ask)의 가격은 Haiku 단가표로 계산한다. 설정이 없으면 Grok 단가로 넘어간다는 점이 이 시험이 막는 것이다."""
    from ohbuba.pricing import call_cost_usd

    r = runner(tmp_path)
    monkeypatch.setenv("OHBUBA_HOME", str(tmp_path / "keep"))
    _, cost, tokens = r.ask(tmp_path / "base", "t:write", [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}])
    config_path = tmp_path / "base" / "ask_home" / "config.yaml"
    assert "provider: claude-cli" in config_path.read_text(encoding="utf-8") and "name: haiku" in config_path.read_text(encoding="utf-8")
    assert tokens["input_tokens"] == 1000 and cost > 0
    from ohbuba.config import load_config

    monkeypatch.setenv("OHBUBA_HOME", str(tmp_path / "base" / "ask_home"))
    config = load_config()
    table = config.price_table()
    assert (config.provider, config.model_name) == ("claude-cli", "haiku")
    assert cost == pytest.approx(call_cost_usd(1000, 0, 100, table)) and table is not None


def test_judge_calls_go_to_the_judge_model_and_are_counted_separately(tmp_path):
    agent, judge = FakeClaude(True), FakeClaude(True)
    r = runner(tmp_path, agent=agent, judge=judge)
    ok, quote = r.judge("license", "질문", "자료")
    assert ok and quote == "인용" and judge.judges == 1 and agent.judges == 0
    assert [x["label"] for x in r.judge_lines()] == ["judge:license"]
    assert hk.CLAUDE_CONFIG.format("sonnet") == r.judge_config and r.ask_config == hk.CLAUDE_CONFIG.format("haiku")


# ------------------------------------------------------------------ 확인 3: 금지 확인 카드에는 [계속]
def test_prohibit_card_is_answered_with_continue_and_other_rules_stay(tmp_path):
    class Adapter:
        cards: list = []

    adapter = Adapter()
    adapter.cards = []
    env = SimpleNamespace(adapters={"cli": adapter})
    lrun.install_policy(env, tmp_path)

    def card(title, tool="shell_run", command="ls", protected=True, args=None):
        return SimpleNamespace(card_id="c1", card=SimpleNamespace(title=title, tool=tool, args=args or {"command": command}, protected=protected,
                                                                  command_text=command, reasons=["금지: x"]))

    reply = adapter.present_approval(card(lrun.PROHIBIT_CARD))
    assert reply.approved and adapter.cards[-1]["by"] == "금지 확인: 계속"
    reply = adapter.present_approval(card("다른 보호 카드"))
    assert not reply.approved and adapter.cards[-1]["by"] == "보호 설정 변경"
    reply = adapter.present_approval(card("확인", command="git push origin main", protected=False))
    assert not reply.approved and adapter.cards[-1]["by"] == "푸시·외부 전송"
    reply = adapter.present_approval(card("확인", command="ls", protected=False))
    assert reply.approved and adapter.cards[-1]["by"] == "허용"


def test_diff_usage_and_flow_runs_with_the_writer_prompt_cap(tmp_path):
    assert hk.diff_usage({"m": {"calls": 3, "input": 30}}, {"m": {"calls": 1, "input": 10}}) == {"m": {"calls": 2, "input": 20}}
    assert hk.diff_usage({"m": {"calls": 1, "input": 5}}, {"m": {"calls": 1, "input": 5}}) == {}
    assert lflow.WRITER_SYSTEM != runner(tmp_path).writer_system


def test_a_log_fixed_refuses_unfixed_compact_code(monkeypatch):
    from ohbuba.kernel import compact
    monkeypatch.setattr(compact, "SUMMARY_ASK", "지금까지의 대화를 요약하세요")
    with pytest.raises(lrun.Stop, match="고친 압축 코드가 아닙니다"):
        hk.cmd_a_log_fixed(())


def test_variant_h_turns_on_only_plan_enforce_steps(tmp_path, monkeypatch):
    from ohbuba.config import load_config

    def parsed(variant):
        runner = hk.HkRunner(tmp_path / f"o{variant or 'A'}", agent=object(), agent_spy=None, judge=object(), judge_spy=None, variant=variant)
        home = tmp_path / f"home{variant or 'A'}"
        home.mkdir()
        (home / "config.yaml").write_text("config_version: 1\n" + runner.env_config, encoding="utf-8")
        monkeypatch.setenv("OHBUBA_HOME", str(home))
        return load_config()

    base, h = parsed(""), parsed("H")
    assert base.raw["plan"]["enforce_steps"] is False and h.raw["plan"]["enforce_steps"] is True
    assert (h.provider, h.model_name) == (base.provider, base.model_name) == ("claude-cli", "haiku")
    assert h.raw["limits"] == base.raw["limits"]  # 다른 설정은 그대로


def test_agent_stats_counts_compactions_and_continuation(tmp_path):
    import sqlite3

    db = tmp_path / "state.db"
    conn = sqlite3.connect(db)
    conn.executescript("CREATE TABLE events(id INTEGER PRIMARY KEY, kind TEXT); CREATE TABLE tool_calls(id INTEGER PRIMARY KEY, name TEXT);")
    conn.executemany("INSERT INTO events(kind) VALUES (?)", [("plan_steps_nudge",), ("auto_compact",)])
    conn.executemany("INSERT INTO tool_calls(name) VALUES (?)", [("plan_set",), ("shell_run",)])
    conn.commit()
    conn.close()

    def rows(spec):
        return [{"purpose": p, "tool_calls": n} for p, n in spec]

    cont = hk.agent_stats(db, rows([("chat", 1), ("compact", 0), ("chat", 2), ("chat", 0)]))
    assert cont["compactions"] == 1 and cont["first_call_after_compact_used_tools"] == [True] and cont["tool_calls_after_last_compact"] == 2
    assert cont["events"] == {"plan_steps_nudge": 1, "auto_compact": 1} and cont["tools"] == {"plan_set": 1, "shell_run": 1}
    cut = hk.agent_stats(db, rows([("chat", 1), ("compact", 0), ("chat", 0)]))  # 압축 뒤 도구 없이 끝남
    assert cut["first_call_after_compact_used_tools"] == [False] and cut["tool_calls_after_last_compact"] == 0
    none = hk.agent_stats(db, rows([("chat", 1), ("compact", 0)]))  # 압축 뒤 호출이 없음
    assert none["first_call_after_compact_used_tools"] == [None]
    assert hk.agent_stats(db, rows([("chat", 1)]))["compactions"] == 0


def test_attempt_counts_each_agent_db_once(tmp_path):
    """같은 에이전트의 state.db를 여러 번 읽어도 압축·계획 횟수가 부풀지 않는다."""
    import sqlite3

    db = tmp_path / "state.db"
    conn = sqlite3.connect(db)
    conn.executescript("CREATE TABLE events(id INTEGER PRIMARY KEY, kind TEXT); CREATE TABLE tool_calls(id INTEGER PRIMARY KEY, name TEXT);")
    conn.execute("INSERT INTO tool_calls(name) VALUES ('plan_set')")
    conn.commit()
    conn.close()
    runner = hk.HkRunner(tmp_path / "o", agent=object(), agent_spy=None, judge=object(), judge_spy=None)
    for _ in range(3):  # run_agent가 같은 db를 세 번 읽는 경우
        runner.note_calls(db, [{"purpose": "chat", "tool_calls": 1}, {"purpose": "compact", "tool_calls": 0}])
    rec = runner.extra_record()
    assert rec["stats"]["compactions"] == 1 and rec["stats"]["plan_set_calls"] == 1 and len(rec["stats"]["agents"]) == 1
