"""Claude Haiku로 solo(A)와 다이나믹 흐름(D)을 비교하는 실행기. 설명: reports/flow-long-haiku/report.md

  FLOW_PROVIDER=claude FLOW_MODEL=haiku python evals/flow_sim/long/hk_cmp.py <명령>

  check-env      실모델 확인 1: 잠근 시험 환경에서 Haiku가 파일을 만들고 명령을 실행하는가
  check-flow     실모델 확인 2: Haiku가 쓴 흐름 코드가 잘리지 않고 실행되는가(에이전트는 가짜, 결과에 넣지 않음)
  a-toolfail     후보 가: toolfail 5단계 A를 같은 문제(번호 0, 1, 2)로 한 번씩(r1~r3)
  a-log [--more] 후보 나: log 1단계부터 A 한 번(r1). 9점 미만이면 멈춘다. --more는 그 단계 A를 r2, r3에 더한다
  d --kind toolfail|log   실패한 문제의 D를 r1~r3에 한 번씩
  h-log, d-log [--rep N]  로그 1단계를 H(solo + plan.enforce_steps만 켬) 또는 D로 한 번씩(폴더 h1~h3, d1~d3)
  status         모델 호출 없이 지금까지의 시도와 누적 비용

에이전트, 흐름 코드 작성, 하위 에이전트는 모두 claude-haiku-5-5이고 채점 판정 호출만 Sonnet이다. 설정이 안 읽히거나
응답의 modelUsage가 기대한 모델이 아니면 다른 모델로 넘어가지 않고 멈춘다. 시도는 한 번에 하나씩 돈다.
실제 모델을 부르므로 사용자가 "실행해"라고 한 뒤에만 돌린다.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path[:0] = [str(HERE), str(HERE.parent), str(REPO / "evals" / "phase1"), str(REPO / "evals" / "solo_limit"), str(REPO / "tests")]

import grade as gr  # noqa: E402
import lflow  # noqa: E402
import long_run as lrun  # noqa: E402
import sl_gen as gen  # noqa: E402
from long_run import Stop  # noqa: E402

from gitrepo import make_repo  # noqa: E402
from ohbuba.models import claude_cli  # noqa: E402
from ohbuba.models.base import ModelResponse  # noqa: E402

HAIKU = "claude-haiku-5-5"  # 에이전트와 코드 작성의 modelUsage 이름. 이것 말고는 멈춘다
HAIKU_ALIAS, JUDGE_ALIAS, JUDGE_PREFIX = "haiku", "sonnet", "claude-sonnet"
CLAUDE_CONFIG = "model:\n  provider: claude-cli\n  name: {}\n"
ATTEMPT_USD, TOTAL_USD = 1.5, 5.0
ROOT = REPO / "reports" / "flow-long-haiku"
REAL_ENV = dict(os.environ)  # 시험 환경을 잠그기 전의 환경. claude 호출만 이것으로 돈다(로그인과 실행 파일 위치)
TOOLFAIL_LEVEL = 5


def mode_from_env() -> None:
    """FLOW_PROVIDER=claude, FLOW_MODEL=haiku가 아니면 멈춘다(Grok이나 Sonnet으로 넘어가지 않는다)."""
    if os.environ.get("FLOW_PROVIDER") != "claude" or os.environ.get("FLOW_MODEL") != HAIKU_ALIAS:
        raise Stop("환경변수 FLOW_PROVIDER=claude, FLOW_MODEL=haiku가 없거나 읽히지 않아 시작하지 않습니다.")


@contextmanager
def real_env() -> Iterator[None]:
    saved = dict(os.environ)
    keep = {"OHBUBA_HOME": saved.get("OHBUBA_HOME")} if saved.get("OHBUBA_HOME") else {}
    os.environ.clear()
    os.environ.update({**REAL_ENV, **keep})
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(saved)


class ModelSpy:
    """claude 호출마다 응답의 modelUsage를 읽어 모델별로 쌓고, 기대한 모델이 아니면 그 자리에서 멈춘다."""

    def __init__(self, ok: Callable[[str], bool], label: str, runner: Callable[..., Any] | None = None) -> None:
        self.ok, self.label, self.runner = ok, label, runner or claude_cli.run_claude
        self.usage: dict[str, dict[str, int]] = {}
        self.violation = ""

    def __call__(self, args: list[str], **kw: Any) -> Any:
        with real_env():
            done = self.runner(args, **kw)
        seen: dict[str, Any] = {}
        for line in done.out.splitlines():
            try:
                seen.update(json.loads(line).get("modelUsage") or {})
            except (ValueError, AttributeError):
                continue
        for name, used in seen.items():
            slot = self.usage.setdefault(name, {"calls": 0, "input": 0, "output": 0, "cache_read": 0, "cache_write": 0})
            slot["calls"] += 1
            for key, field in (("input", "inputTokens"), ("output", "outputTokens"), ("cache_read", "cacheReadInputTokens"),
                               ("cache_write", "cacheCreationInputTokens")):
                slot[key] += int(used.get(field) or 0) if isinstance(used, dict) else 0
        bad = [n for n in seen if not self.ok(n)]
        if bad:
            self.violation = f"{self.label}: 기대한 모델이 아님 {bad}"
            raise Stop(self.violation)
        return done


class GuardedClaude(claude_cli.ClaudeCliModel):
    """modelUsage가 어긋난 뒤에는 한 번도 더 부르지 않는다."""

    def __init__(self, spy: ModelSpy) -> None:
        super().__init__(runner=spy)
        self.spy = spy

    def complete(self, request: Any) -> ModelResponse:
        if self.spy.violation:
            raise Stop(self.spy.violation)
        return super().complete(request)


def build_models() -> tuple[GuardedClaude, ModelSpy, GuardedClaude, ModelSpy]:
    mode_from_env()
    agent_spy = ModelSpy(lambda n: n == HAIKU, HAIKU_ALIAS)
    judge_spy = ModelSpy(lambda n: n.startswith(JUDGE_PREFIX), JUDGE_ALIAS)
    return GuardedClaude(agent_spy), agent_spy, GuardedClaude(judge_spy), judge_spy


def diff_usage(now: dict[str, dict[str, int]], before: dict[str, dict[str, int]]) -> dict[str, dict[str, int]]:
    out = {}
    for name, slot in now.items():
        delta = {k: v - before.get(name, {}).get(k, 0) for k, v in slot.items()}
        if delta["calls"]:
            out[name] = delta
    return out


def agent_stats(db: Path, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """에이전트 하나의 기록(state.db): 압축 횟수, 압축 뒤 이어서 일했는지, 계획 도구, 재촉 이벤트."""
    conn = sqlite3.connect(db, timeout=10)
    try:
        events = [k for (k,) in conn.execute("SELECT kind FROM events ORDER BY id")]
        tools = [n for (n,) in conn.execute("SELECT name FROM tool_calls ORDER BY id")]
    finally:
        conn.close()
    purposes, used = [r["purpose"] for r in rows], [r["tool_calls"] or 0 for r in rows]
    compacts = [i for i, p in enumerate(purposes) if p == "compact"]
    first_after = []  # 압축마다: 바로 다음 일반 호출이 도구를 불렀는가(다음 호출이 없으면 None)
    for i in compacts:
        nxt = next((used[j] for j in range(i + 1, len(rows)) if purposes[j] != "compact"), None)
        first_after.append(None if nxt is None else nxt > 0)
    return {"calls": len(rows), "compactions": len(compacts), "first_call_after_compact_used_tools": first_after,
            "tool_calls_after_last_compact": sum(used[compacts[-1] + 1:]) if compacts else None,
            "tools": dict(Counter(tools)), "events": dict(Counter(events))}


class HkRunner(lrun.Runner):
    """flow-long의 Runner를 Claude Haiku로 돌린다. 시도 상한 $1.5, 전체 상한은 모든 폴더(r1~r3, 확인)의 합이다."""

    def __init__(self, out: Path, *, agent: Any, agent_spy: ModelSpy | None, judge: Any, judge_spy: ModelSpy | None,
                 run_index: int = 0, root: Path | None = None, total_limit: float = TOTAL_USD, attempt_usd: float = ATTEMPT_USD,
                 variant: str = "", **kw: Any) -> None:
        if agent is None or judge is None:
            raise Stop("에이전트 모델이나 판정 모델이 없어 시작하지 않습니다(기본 모델로 넘어가지 않습니다).")
        super().__init__(out, model=agent, total_limit=total_limit, attempt_usd=attempt_usd, **kw)
        self.spy, self.judge_spy, self.judge_model = agent_spy, judge_spy, judge
        self.run_index, self.root = run_index, root or out.parent
        self.env_config = lrun.ENV_CONFIG + CLAUDE_CONFIG.format(HAIKU_ALIAS)
        self.variant = variant  # "H"는 solo에 plan.enforce_steps만 켠다. 다른 설정은 그대로
        if variant == "H":
            self.env_config += "plan:\n  enforce_steps: true\n"
        self.stats: dict[str, dict[str, Any]] = {}  # state.db 경로별 마지막으로 읽은 기록(같은 에이전트를 여러 번 읽어도 한 번만 센다)
        self.ask_config, self.judge_config = CLAUDE_CONFIG.format(HAIKU_ALIAS), CLAUDE_CONFIG.format(JUDGE_ALIAS)
        old = f"환산 ${lflow.MAX_COST_USD:g}"
        assert old in lflow.WRITER_SYSTEM
        self.writer_system = lflow.WRITER_SYSTEM.replace(old, f"환산 ${attempt_usd:g}")  # 실제 시도 상한을 알려 준다
        self._task: gen.Task | None = None
        self._mark: tuple[dict[str, Any], dict[str, Any], int] = ({}, {}, 0)

    # ------------------------------------------------------------ 비용: 모든 폴더의 합
    def spent(self) -> float:
        total = 0.0
        for path in self.root.rglob("spend.jsonl"):
            total += sum(json.loads(line)["usd"] for line in path.read_text(encoding="utf-8").splitlines() if line.strip())
        return total

    def check_start(self) -> None:
        super().check_start()
        left = self.total_limit - self.spent()
        if left < self.attempt_usd:
            raise Stop(f"남은 금액 ${left:.2f}이 시도 상한 ${self.attempt_usd:g}보다 적어 시작하지 않습니다")

    def judge_lines(self) -> list[dict[str, Any]]:
        if not self.spend_path.exists():
            return []
        rows = [json.loads(line) for line in self.spend_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        return [r for r in rows if str(r["label"]).startswith("judge:")]

    # ------------------------------------------------------------ 설정이 읽혔는지
    def check_config(self, config: Any, config_text: str) -> None:
        want = re.search(r"name:\s*(\S+)", config_text or "")
        if not want or config.provider != "claude-cli" or config.model_name != want[1]:
            raise Stop(f"설정이 의도한 모델로 읽히지 않음: {config.provider}/{config.model_name} (원함 claude-cli/{want[1] if want else '?'})")

    # ------------------------------------------------------------ 문제와 채점
    def toolfail(self) -> gen.Task:
        if self._task is None:
            self._task = gen.GENERATORS["toolfail"](TOOLFAIL_LEVEL, self.run_index)
        return self._task

    def prompt_for(self, kind: str, stage: int) -> str:
        return self.toolfail().prompt if kind == "toolfail" else super().prompt_for(kind, stage)

    def setup_ws(self, kind: str, ws: Path) -> None:
        if kind == "toolfail":
            import sl_run  # noqa: PLC0415 - solo-limit의 문제 풀기와 같은 작업 폴더를 만든다

            sl_run.materialize(self.toolfail(), ws)
        else:
            super().setup_ws(kind, ws)

    def guard(self) -> None:
        for spy in (self.spy, self.judge_spy):
            if spy is not None and spy.violation:
                raise Stop(spy.violation)

    def grade_ws(self, kind: str, stage: int, ws: Path, answer: str) -> list[gr.Item]:
        self.guard()
        if kind == "toolfail":
            ok, detail = self.toolfail().check(ws, answer)
            return [gr.Item(1, "toolfail_answer", ok, detail)]
        return super().grade_ws(kind, stage, ws, answer)

    def success_min(self, kind: str) -> int:
        return 1 if kind == "toolfail" else lrun.SUCCESS_MIN

    # ------------------------------------------------------------ 기록: 모델별 사용, 판정 호출 분리
    def attempt(self, kind: str, stage: int, method: str) -> dict[str, Any]:
        self._mark = (copy.deepcopy(self.spy.usage) if self.spy else {}, copy.deepcopy(self.judge_spy.usage) if self.judge_spy else {},
                      len(self.judge_lines()))
        self.stats = {}
        original = lrun.tr.read_calls

        def read_and_note(db: Path) -> list[dict[str, Any]]:
            rows = original(db)
            self.note_calls(db, rows)
            return rows

        lrun.tr.read_calls = read_and_note
        try:
            return super().attempt(kind, stage, method)
        finally:
            lrun.tr.read_calls = original

    def note_calls(self, db: Path, rows: list[dict[str, Any]]) -> None:
        self.stats[str(db)] = agent_stats(db, rows)

    def extra_record(self) -> dict[str, Any]:
        self.guard()
        models = diff_usage(self.spy.usage, self._mark[0]) if self.spy else {}
        if self.spy is not None and not models:
            raise Stop("에이전트 모델을 확인하지 못함(응답에 modelUsage가 없음)")
        judged = self.judge_lines()[self._mark[2]:]
        judge = {"calls": len(judged), "cost_usd": round(sum(r["usd"] for r in judged), 6),
                 "models": diff_usage(self.judge_spy.usage, self._mark[1]) if self.judge_spy else {}}
        events = Counter()
        tools = Counter()
        agents = list(self.stats.values())
        for st in agents:
            events.update(st["events"])
            tools.update(st["tools"])
        return {"problem_run": self.run_index, "models": models, "judge": judge, "variant": self.variant or "A",
                "stats": {"agents": agents, "compactions": sum(st["compactions"] for st in agents),
                          "plan_set_calls": tools.get("plan_set", 0), "plan_steps_nudge": events.get("plan_steps_nudge", 0),
                          "promise_nudge": events.get("promise_nudge", 0), "events": dict(events)}}


# ------------------------------------------------------------------ 잠근 시험 환경
@contextmanager
def locked(base: Path) -> Iterator[None]:
    """flow-long의 `run`과 같은 잠금(PATH·HOME, 설치 금지). claude 호출만 REAL_ENV로 돈다."""
    import lockdown  # noqa: PLC0415

    ok, lines = lockdown.preflight()
    print("\n".join(lines), flush=True)
    if not ok:
        raise Stop("사전 점검 실패: 모델 호출을 시작하지 않습니다.")
    found = {n: shutil.which(n) for n in lrun.EXTRA_TOOLS}
    with lockdown.locked_environment(base) as lockbin:
        os.environ["PIP_NO_INDEX"] = "1"
        os.environ.pop("PYTHONPATH", None)
        for name, real in found.items():
            if real and not (lockbin / name).exists():
                (lockbin / name).symlink_to(real)
        yield


def folder(rep: int) -> Path:
    return ROOT / f"r{rep}"


def new_runner(rep: int, models: tuple[Any, ...], *, root: Path | None = None, out: Path | None = None, variant: str = "") -> HkRunner:
    agent, agent_spy, judge, judge_spy = models
    return HkRunner(out or folder(rep), agent=agent, agent_spy=agent_spy, judge=judge, judge_spy=judge_spy, run_index=max(rep - 1, 0),
                    root=root or ROOT, variant=variant)


def line(rec: dict[str, Any], rep: int) -> str:
    models = ",".join(f"{n}×{u['calls']}" for n, u in rec.get("models", {}).items())
    return (f"r{rep} {rec['kind']}-{rec['stage']}-{rec['method']} 점수 {rec['score']}/{len(rec['items'])} 성공 {rec['success']} 거짓완료 {rec['false_done']} "
            f"${rec['cost_usd']:.3f} {rec['seconds']:.0f}초 모델 {models} 판정호출 {rec.get('judge', {}).get('calls')} 오류 {rec['error'][:80]!r}")


def run_attempt(rep: int, kind: str, stage: int, method: str, models: tuple[Any, ...], *, variant: str = "",
                out: Path | None = None) -> dict[str, Any]:
    runner = new_runner(rep, models, out=out, variant=variant)
    key = f"{kind}-{stage}-{method}"
    had = key in runner.data["attempts"]
    now = lrun.fingerprint()
    if runner.data["fingerprint"] and runner.data["fingerprint"] != now:
        raise Stop("시험을 시작한 뒤 과제·채점·실행기가 바뀌었습니다. 이어서 돌리지 않습니다.")
    runner.data["fingerprint"] = now
    rec = runner.attempt(kind, stage, method)
    print(("(이미 끝난 시도) " if had else "") + line(rec, rep), f"| 누적 ${runner.spent():.3f}", flush=True)
    return rec


def first_failing_stage(rep: int = 1) -> int | None:
    path = folder(rep) / "results.json"
    if not path.exists():
        return None
    rows = json.loads(path.read_text(encoding="utf-8"))["attempts"]
    bad = [v["stage"] for k, v in rows.items() if v["kind"] == "log" and v["method"] == "A" and v["score"] < lrun.SUCCESS_MIN]
    return min(bad) if bad else None


# ------------------------------------------------------------------ 명령
def cmd_a_toolfail(models: tuple[Any, ...]) -> None:
    for rep in (1, 2, 3):
        run_attempt(rep, "toolfail", TOOLFAIL_LEVEL, "A", models)


def cmd_a_log(models: tuple[Any, ...], more: bool) -> None:
    if more:
        stage = first_failing_stage()
        if stage is None:
            raise Stop("r1에 9점 미만인 로그 A가 없습니다")
        for rep in (2, 3):
            run_attempt(rep, "log", stage, "A", models)
        return
    for stage in (1, 2, 3):
        rec = run_attempt(1, "log", stage, "A", models)
        if rec["score"] < lrun.SUCCESS_MIN:
            print(f"로그 {stage}단계 A가 9점 미만입니다. 답과 작업 폴더를 읽어 확인한 뒤 a-log --more로 이어 갑니다.", flush=True)
            return
    print("로그 1~3단계 A가 모두 9점 이상입니다. 이 후보는 끝입니다.", flush=True)


def cmd_a_log_fixed(models: tuple[Any, ...]) -> None:
    """압축 요약 지시문을 고친 코드(SUMMARY_ASK가 코드 안내로 표시됨)로 로그 1단계 A를 r4~r6에서 다시 돈다."""
    from ohbuba.kernel.compact import SUMMARY_ASK
    if not SUMMARY_ASK.startswith("[코드 안내"):
        raise Stop("고친 압축 코드가 아닙니다(PYTHONPATH가 고친 브랜치의 src를 가리켜야 합니다)")
    for rep in (4, 5, 6):
        run_attempt(rep, "log", 1, "A", models)


def cmd_hd_log(models: tuple[Any, ...], arm: str, reps: tuple[int, ...]) -> None:
    """로그 1단계를 H(solo + plan.enforce_steps) 또는 D(다이나믹 흐름)로 한 번씩. 폴더는 h1~h3, d1~d3."""
    for rep in reps:
        run_attempt(rep, "log", 1, "A" if arm == "H" else "D", models, variant=arm, out=ROOT / f"{arm.lower()}{rep}")


def cmd_d(models: tuple[Any, ...], kind: str) -> None:
    stage = TOOLFAIL_LEVEL if kind == "toolfail" else first_failing_stage()
    if stage is None:
        raise Stop("로그 A가 실패한 단계가 없습니다")
    for rep in (1, 2, 3):
        run_attempt(rep, kind, stage, "D", models)


def cmd_status() -> None:
    total = 0.0
    for path in sorted(ROOT.glob("*/results.json")):
        rep = path.parent.name
        for key, rec in json.loads(path.read_text(encoding="utf-8"))["attempts"].items():
            print(rep, key, f"점수 {rec['score']}/{len(rec['items'])}", "성공" if rec["success"] else "실패", f"${rec['cost_usd']:.3f}", f"{rec['seconds']:.0f}초",
                  "거짓완료" if rec["false_done"] else "", "무효:" + rec["invalid"] if rec.get("invalid") else "")
    for path in ROOT.rglob("spend.jsonl"):
        total += sum(json.loads(x)["usd"] for x in path.read_text(encoding="utf-8").splitlines() if x.strip())
    print(f"누적 환산 ${total:.4f} / ${TOTAL_USD:g}")


def cmd_check_env(models: tuple[Any, ...]) -> None:
    """실모델 확인 1: 잠근 환경에서 Haiku가 파일을 만들고 명령을 실행한다."""
    out = ROOT / "checks" / "env"
    runner = new_runner(0, models, root=ROOT, out=out)
    base = Path(tempfile.mkdtemp(prefix="ohbuba-hk-check-"))
    try:
        ws = base / "ws"
        make_repo(ws, {".gitkeep": ""})
        trace: list[dict[str, Any]] = []
        flow = runner.make_flow(base, ws, "check-env", lrun.Meter(0.3, 600), trace, [])
        answer = flow.agent("작업 폴더에 hello.txt를 만들어 한 줄 hello를 쓰고, `python3 -c \"print(open('hello.txt').read().strip().upper())\"`를 실행해 "
                            "나온 글자를 답에 적으세요.\n" + "답의 마지막 줄에 `완료: 예` 또는 `완료: 아니오`를 적습니다.")
        made = (ws / "hello.txt").is_file()
        commands = [c["command"] for a in trace for c in a["cards"] if c["tool"] == "shell_run"]
        used = diff_usage(runner.spy.usage, {}) if runner.spy else {}
        ok = made and "HELLO" in answer and bool(used) and set(used) == {HAIKU}
        print(json.dumps({"ok": ok, "hello_txt_만듦": made, "답에_HELLO": "HELLO" in answer, "셸_명령_카드": len(commands), "모델": used,
                          "비용": round(runner.spent(), 4)}, ensure_ascii=False, indent=1), flush=True)
        if not ok:
            raise Stop(f"확인 1 실패. 답: {answer[:300]}")
    finally:
        shutil.rmtree(base, ignore_errors=True)


def cmd_check_flow(models: tuple[Any, ...]) -> None:
    """실모델 확인 2: Haiku가 toolfail 문제로 쓴 흐름 코드가 잘리지 않고 실행된다. 에이전트는 가짜이며 결과에 넣지 않는다."""
    out = ROOT / "checks" / "flow"
    runner = new_runner(1, models, root=ROOT, out=out)
    base = Path(tempfile.mkdtemp(prefix="ohbuba-hk-check-"))
    try:
        fake = lflow.Flow(lambda prompt, c, s: lflow.AgentRun("확인했습니다.\n완료: 아니오", 0.0), max_cost=1.0, max_seconds=600)
        done = runner.written_flow(base, "check-flow", runner.prompt_for("toolfail", TOOLFAIL_LEVEL), fake, lrun.Meter(1.0, 600))
        code = done["codes"][-1] if done["codes"] else ""
        ok = done["result"] is not None and not done["errors"][-1:] and fake.calls >= 1
        print(json.dumps({"ok": ok, "코드_줄수": code.count("\n"), "쓴_횟수": len(done["codes"]), "오류": done["errors"], "에이전트_호출": fake.calls,
                          "결과_앞부분": (done["result"] or "")[:60], "비용": round(runner.spent(), 4)}, ensure_ascii=False, indent=1), flush=True)
        if not ok:
            raise Stop("확인 2 실패: 흐름 코드가 실행되지 않음")
    finally:
        shutil.rmtree(base, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("check-env", "check-flow", "a-toolfail", "a-log", "a-log-fixed", "h-log", "d-log", "d", "status"))
    parser.add_argument("--more", action="store_true")
    parser.add_argument("--rep", type=int, choices=(1, 2, 3), help="h-log, d-log: 이 번호 하나만 돈다(없으면 1~3)")
    parser.add_argument("--kind", choices=("toolfail", "log"))
    args = parser.parse_args(argv)
    if args.command == "status":
        cmd_status()
        return 0
    try:
        models = build_models()
        with locked(Path(tempfile.mkdtemp(prefix="ohbuba-hk-lock-"))):
            if args.command == "check-env":
                cmd_check_env(models)
            elif args.command == "check-flow":
                cmd_check_flow(models)
            elif args.command == "a-toolfail":
                cmd_a_toolfail(models)
            elif args.command == "a-log":
                cmd_a_log(models, args.more)
            elif args.command == "a-log-fixed":
                cmd_a_log_fixed(models)
            elif args.command in ("h-log", "d-log"):
                cmd_hd_log(models, "H" if args.command == "h-log" else "D", (args.rep,) if args.rep else (1, 2, 3))
            else:
                if not args.kind:
                    raise Stop("--kind toolfail|log가 필요합니다")
                cmd_d(models, args.kind)
    except Stop as exc:
        print(f"멈춤: {exc}")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
