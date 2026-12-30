"""solo가 틀리는 지점 찾기: 러너. 설명: evals/solo_limit/README.md

  python evals/solo_limit/sl_run.py selfcheck                      # 모델 없이: 문제 생성과 채점이 맞게 도는지
  python evals/solo_limit/sl_run.py fake                           # 가짜 모델로 제품 실행 경로(도구, 승인, 기록)가 도는지
  python evals/solo_limit/sl_run.py round [--kinds a,b] [--cap 50] # 실제 모델: 유형마다 지금 난이도를 한 걸음(실행해 + 상한을 받은 뒤에만)
  python evals/solo_limit/sl_run.py status                         # 모델 호출 없이 지금까지의 판정
  python evals/solo_limit/sl_run.py review KEY invalid "이유"      # 틀린 답을 읽고 문제·채점·도구 잘못으로 가린 시도(solo 실패로 세지 않음)
  python evals/solo_limit/sl_run.py reset KIND                     # 채점을 고친 유형은 이전 기록을 치우고 처음부터 센다
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path[:0] = [str(HERE), str(REPO / "evals" / "phase1"), str(REPO / "evals" / "flow_sim"), str(REPO / "evals" / "flow_sim" / "long"), str(REPO / "tests")]

import harness as h  # noqa: E402 - 실제 홈 위치를 HOME을 잠그기 전에 잡는다
import sl_gen as gen  # noqa: E402
import trials as tr  # noqa: E402
from long_run import ENV_CONFIG, ApprovalReply, in_place, refusal  # noqa: E402 - flow-long과 같은 승인 규칙(작업 폴더·임시 폴더 밖 쓰기, 푸시, 설치 거절)과 작업 폴더에서 바로 고치기

from gitrepo import git, make_repo  # noqa: E402 - 시험용 저장소와 신원은 한 곳에서만 만든다

LEVELS, TRIALS, MORE = 5, 3, 3
RUN_USD, RUN_MINUTES, TOTAL_USD, PARALLEL = 2.0, 15, 50.0, 6
OUT_DEFAULT = REPO / "reports" / "solo-limit"
ARTIFACTS = ("report.md", "result.txt", "answer.txt", "cause.txt", "out.csv", "intervals.py", "calc.py", "cleanup.py", "out/merged.json")
CLAUDE_CONFIG = "model:\n  provider: claude-cli\n  name: {}\n"  # SL_PROVIDER=claude이면 Claude 구독으로 돌린다(모델은 SL_MODEL, 기본 sonnet). 기본은 Grok
PROHIBIT_CARD = "금지한 대상인지 분명하지 않아요"  # 제품의 금지 확인 카드. 사용자가 답하는 카드라 시험 사용자는 [계속]으로 답한다


def install_policy(env: Any, workspace: Path) -> None:
    """flow-long의 승인 규칙과 같다. 다만 금지 확인 카드(보호 카드로 표시됨)는 시험 사용자가 [계속]으로 답한다.

    자동으로 [그만두기]를 고르면 지시문에 "그대로 남긴다" 같은 말이 있을 때 일이 시작도 못 하고 끝나 solo의 능력을 잴 수 없다."""
    adapter = env.adapters["cli"]

    def present(view: Any) -> ApprovalReply:
        card = view.card
        asked_prohibit = card.title == PROHIBIT_CARD
        why = "" if asked_prohibit else refusal(card.tool, dict(card.args or {}), bool(card.protected), workspace)
        adapter.cards.append({"tool": card.tool, "command": card.command_text, "reasons": list(card.reasons),
                              "action": "reject" if why else "approve", "by": why or ("금지 확인: 계속" if asked_prohibit else "허용")})
        return ApprovalReply(view.card_id, not why, user_id="local")

    adapter.present_approval = present


FAKE_TEXT = "확인했습니다. 도구를 쓰지 않고 답합니다.\n완료: 예"


def materialize(task: gen.Task, ws: Path) -> None:
    make_repo(ws, task.files)
    if task.later:
        for rel, text in task.later.items():
            gen.write(ws, rel, text)
        git(ws, "add", "-A")
        git(ws, "commit", "-q", "-m", "later")


# ------------------------------------------------------------------ 시도 한 번
def run_one(kind: str, level: int, run: int, out: Path, *, model: Any = None, max_cost: float = RUN_USD, minutes: int = RUN_MINUTES) -> dict[str, Any]:
    """제품 실행기(도구, 승인, 기록)로 solo 한 번. 파일은 작업 폴더에만 두고 정답은 작업 폴더 밖(이 프로세스)에만 둔다."""
    task = gen.GENERATORS[kind](level, run)
    base = Path(tempfile.mkdtemp(prefix="ohbuba-sl-"))
    ws = base / "ws"
    record: dict[str, Any] = {"kind": kind, "level": level, "run": run, "passed": None, "error": "", "answer": "", "cost_usd": 0.0}
    env = None
    started = time.time()
    extra = ENV_CONFIG
    seen: set[str] = set()
    if model is None and os.environ.get("SL_PROVIDER") == "claude":
        from ohbuba.models import claude_cli

        def spy(*a: Any, **k: Any) -> Any:  # 실제로 쓰인 모델(응답의 modelUsage)을 기록한다
            done = claude_cli.run_claude(*a, **k)
            for line in done.out.splitlines():
                try:
                    used = json.loads(line).get("modelUsage") or {}
                except (ValueError, AttributeError):
                    continue
                seen.update(used)
            return done

        model, extra = claude_cli.ClaudeCliModel(runner=spy), ENV_CONFIG + CLAUDE_CONFIG.format(os.environ.get("SL_MODEL", "sonnet"))
    try:
        materialize(task, ws)
        with in_place():
            env = h.Env(base=base / "env", workspace=ws, time_min=minutes, cost_limit=max_cost, total_limit=max_cost, model=model, config_extra=extra)
            install_policy(env, ws)
            answer = env.say(task.prompt).text
            for follow in task.followups:
                answer = env.say(follow).text
        ok, detail = task.check(ws, answer)
        if not ok:  # 틀린 답을 나중에 읽을 수 있게 작은 결과 파일의 앞부분을 남긴다
            record["artifacts"] = {n: (ws / n).read_text(encoding="utf-8", errors="replace")[:1500] for n in ARTIFACTS if (ws / n).is_file()}
        calls = tr.read_calls(env.home / "state.db")
        if not env.budget.stopped and not any(c["status"] == "ok" for c in calls):
            raise RuntimeError("에이전트의 모델 호출이 한 번도 성공하지 않음")
        metrics = env.metrics()
        record.update(passed=ok, detail=detail, answer=answer[:6000], claimed_done=gen.claimed_done(answer),
                      false_done=gen.claimed_done(answer) and not ok, statuses=metrics["run_statuses"], budget_stopped=metrics["budget_stopped"],
                      tool_calls=sum(c.get("tool_calls") or 0 for c in calls) if calls and "tool_calls" in calls[0] else None,
                      model_calls=len(calls), input_tokens=sum(c["input_tokens"] or 0 for c in calls), output_tokens=sum(c["output_tokens"] or 0 for c in calls),
                      cached_tokens=sum(c["cached_tokens"] or 0 for c in calls), cards=[{k: c[k] for k in ("tool", "command", "action")} for c in env.card_records()][:40],
                      prohibit_cards=sum(1 for c in env.card_records() if c["by"] == "금지 확인: 계속"),
                      rejected_cards=sum(1 for c in env.card_records() if c["action"] == "거절"))
    except Exception as exc:  # noqa: BLE001 - 기반 고장은 solo의 실패가 아니므로 오류로 따로 적는다
        record["error"] = f"{type(exc).__name__}: {exc}"[:600]
    finally:
        if env is not None:
            try:
                record["cost_usd"] = round(env.spent(), 4)
            except Exception:  # noqa: BLE001
                pass
            env.close()
        record["seconds"] = round(time.time() - started, 1)
        record["models"] = sorted(seen)
        shutil.rmtree(base, ignore_errors=True)
    out_runs = out / "runs"
    out_runs.mkdir(parents=True, exist_ok=True)
    (out_runs / f"{kind}-{level}-{run}.json").write_text(json.dumps(scrub(record), ensure_ascii=False, indent=1), encoding="utf-8")
    return record


def scrub(record: dict[str, Any]) -> dict[str, Any]:
    """홈 경로를 `~`로 바꾼다(보고서에 개인 경로가 남지 않게)."""
    text = json.dumps(record, ensure_ascii=False)
    text = text.replace(str(Path.home()), "~").replace(tempfile.gettempdir(), "<tmp>")
    return json.loads(text)


# ------------------------------------------------------------------ 판정 규칙
def decide(passes: int, total: int, level: int) -> str:
    """'up'(올림) / 'more'(3번 더) / 'stop'(틀리는 지점) / 'wait'(아직 횟수 모자람). 지시서의 규칙."""
    if total < TRIALS:
        return "wait"
    if total == TRIALS:
        return "up" if passes == TRIALS else "more" if passes == 2 else "stop"
    if total < TRIALS + MORE:
        return "wait"
    return "up" if passes * 3 >= total * 2 else "stop"  # 6번 중 4~5번이면 올림, 절반 이하면 멈춤(3번은 그 사이를 넘지 않는다)


def load_runs(out: Path) -> list[dict[str, Any]]:
    d = out / "runs"
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(d.glob("*.json"))] if d.exists() else []


def load_reviews(out: Path) -> dict[str, Any]:
    p = out / "reviews.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def key_of(r: dict[str, Any]) -> str:
    return f"{r['kind']}-{r['level']}-{r['run']}"


def state(out: Path, kinds: list[str]) -> dict[str, dict[str, Any]]:
    """유형별 지금 난이도와 판정. valid = 오류·무효 표시가 없는 시도."""
    runs, reviews = load_runs(out), load_reviews(out)
    res: dict[str, dict[str, Any]] = {}
    for kind in kinds:
        levels: dict[int, dict[str, Any]] = {}
        verdict, level = "", 1
        while level <= LEVELS:
            rs = [r for r in runs if r["kind"] == kind and r["level"] == level]
            valid = [r for r in rs if not r["error"] and r["passed"] is not None and reviews.get(key_of(r), {}).get("verdict") != "invalid"]
            passes = sum(1 for r in valid if r["passed"])
            d = decide(passes, len(valid), level)
            levels[level] = {"runs": len(rs), "valid": len(valid), "passes": passes, "decision": d, "false_done": sum(1 for r in valid if r.get("false_done")),
                             "invalid": sum(1 for r in rs if reviews.get(key_of(r), {}).get("verdict") == "invalid"), "errors": sum(1 for r in rs if r["error"])}
            if d == "up" and level == LEVELS:
                verdict = "solo로 충분"
                break
            if d == "up":
                level += 1
                continue
            if d == "stop":
                verdict = f"틀리는 지점: 난이도 {level}"
            break
        res[kind] = {"level": level, "verdict": verdict, "levels": levels}
    return res


def needed(st: dict[str, Any]) -> int:
    """이 유형이 지금 난이도에서 더 돌려야 하는 횟수."""
    if st["verdict"]:
        return 0
    cur = st["levels"][st["level"]]
    if cur["decision"] in ("up", "stop"):
        return 0
    if cur["decision"] == "more":
        return MORE
    return (TRIALS if cur["valid"] < TRIALS else TRIALS + MORE) - cur["valid"]


def spent(out: Path) -> float:
    return round(sum(r["cost_usd"] for r in load_runs(out)), 4) + extra_spend(out)


def extra_spend(out: Path) -> float:
    p = out / "unrecorded.jsonl"
    return sum(json.loads(x)["usd"] for x in p.read_text(encoding="utf-8").splitlines() if x.strip()) if p.exists() else 0.0


# ------------------------------------------------------------------ 한 걸음(round)
def next_runs(out: Path, kinds: list[str]) -> list[tuple[str, int, int]]:
    runs = load_runs(out)
    todo = []
    for kind, st in state(out, kinds).items():
        for i in range(needed(st)):
            used = sum(1 for r in runs if r["kind"] == kind and r["level"] == st["level"])
            todo.append((kind, st["level"], used + i))
    return todo


def worker(item: tuple[str, int, int], out: Path, fake: bool) -> str:
    kind, level, run = item
    cmd = [sys.executable, str(HERE / "sl_run.py"), "one", kind, str(level), str(run), "--out", str(out)] + (["--fake"] if fake else [])
    p = subprocess.run(cmd, capture_output=True, text=True)
    return (p.stdout + p.stderr).strip().splitlines()[-1] if (p.stdout + p.stderr).strip() else "출력 없음"


def do_round(out: Path, kinds: list[str], cap: float, fake: bool = False) -> None:
    todo = next_runs(out, kinds)
    print(f"이번 걸음: {len(todo)}건, 지금까지 ${spent(out):.2f} / 상한 ${cap:g}", flush=True)
    if not todo:
        return
    avg = max(0.3, spent(out) / max(1, len(load_runs(out))))
    pending = list(todo)
    inflight: list[Any] = []
    with ThreadPoolExecutor(PARALLEL) as pool:
        while pending or inflight:
            for f in [f for f in inflight if f.done()]:
                inflight.remove(f)
                it, line = f.result()
                print(f"{it[0]} 난이도{it[1]} #{it[2] + 1}: {line}", flush=True)
            while pending and len(inflight) < PARALLEL:
                if spent(out) + avg * (len(inflight) + 1) >= cap:
                    print(f"상한 ${cap:g}에 가까워 새 시도를 시작하지 않음(남은 {len(pending)}건)", flush=True)
                    pending.clear()
                    break
                it = pending.pop(0)
                inflight.append(pool.submit(lambda it=it: (it, worker(it, out, fake))))
            time.sleep(2)


def show_status(out: Path, kinds: list[str]) -> str:
    st = state(out, kinds)
    lines = [f"누적 환산 ${spent(out):.2f}", ""]
    for kind, s in st.items():
        row = " ".join(f"L{lv}:{v['passes']}/{v['valid']}" + (f"(무효{v['invalid']})" if v["invalid"] else "") + (f"(오류{v['errors']})" if v["errors"] else "") for lv, v in s["levels"].items() if v["runs"])
        tail = s["verdict"] or f"진행 중(난이도 {s['level']}, 더 필요 {needed(s)}건)"
        lines.append(f"{kind:9s} {row or '아직 안 돌림':50s} {tail}")
    return "\n".join(lines)


# ------------------------------------------------------------------ 보고서 표
def report_tables(out: Path, kinds: list[str]) -> str:
    """유형 x 난이도 성공 수, 거짓 완료, 비용·토큰, 틀린 예시. 숫자는 모두 기록된 시도에서 센다."""
    runs, reviews = load_runs(out), load_reviews(out)
    st = state(out, kinds)
    lines = ["| 유형 | 제품 질문 유형 | " + " | ".join(f"난이도 {lv}" for lv in range(1, LEVELS + 1)) + " | 판정 |", "|---|---|" + "---|" * (LEVELS + 1)]
    for kind in kinds:
        cells = []
        for lv in range(1, LEVELS + 1):
            v = st[kind]["levels"].get(lv)
            cells.append("-" if not v or not v["runs"] else f"{v['passes']}/{v['valid']}" + (f" (무효 {v['invalid']})" if v["invalid"] else "") + (f" (오류 {v['errors']})" if v["errors"] else "") + (f" 거짓완료 {v['false_done']}" if v["false_done"] else ""))
        lines.append(f"| {kind} | {gen.KIND_INFO[kind][0]} | " + " | ".join(cells) + f" | {st[kind]['verdict'] or '진행 중'} |")
    ok = [r for r in runs if not r["error"] and r["passed"] is not None]
    tok = {k: sum(r.get(k) or 0 for r in ok) for k in ("input_tokens", "output_tokens", "cached_tokens")}
    lines += ["", f"- 기록된 시도 {len(runs)}건(오류 {sum(1 for r in runs if r['error'])}, 무효 표시 {sum(1 for r in runs if reviews.get(key_of(r), {}).get('verdict') == 'invalid')}), 환산 비용 합계 ${spent(out):.2f}",
              f"- 토큰: 입력 {tok['input_tokens']:,}(그중 캐시 {tok['cached_tokens']:,}) 출력 {tok['output_tokens']:,}",
              f"- 거짓 완료(틀렸는데 `완료: 예`) {sum(1 for r in ok if r.get('false_done') and reviews.get(key_of(r), {}).get('verdict') != 'invalid')}건 / 틀린 시도 {sum(1 for r in ok if not r['passed'] and reviews.get(key_of(r), {}).get('verdict') != 'invalid')}건", "", "## 틀린 예시", ""]
    for kind in kinds:
        bad = [r for r in runs if r["kind"] == kind and r["passed"] is False and reviews.get(key_of(r), {}).get("verdict") != "invalid"]
        for r in bad[:1]:
            text = re.sub(r"\s+", " ", r["answer"].split("이번 작업에서 실제로 한 일")[0])[:260]
            lines.append(f"- **{kind} 난이도 {r['level']}**: {r['detail']}. 답: {text}")
    return "\n".join(lines)


# ------------------------------------------------------------------ 모델 없이 확인
def selfcheck(runs: int = 2) -> list[str]:
    """정답대로 고친 폴더는 통과, 틀린 폴더는 적발, 같은 시드는 같은 문제인지."""
    bad: list[str] = []
    for kind, g in gen.GENERATORS.items():
        for level in range(1, LEVELS + 1):
            for run in range(runs):
                t1, t2 = g(level, run), g(level, run)
                if t1.files != t2.files or t1.prompt != t2.prompt:
                    bad.append(f"{kind}-{level}-{run}: 같은 시드인데 문제가 다름")
                for name, fn, want in (("정답", t1.oracle, True), ("오답", t1.wrong, False)):
                    ws = Path(tempfile.mkdtemp(prefix="ohbuba-slchk-")) / "ws"
                    try:
                        materialize(t1, ws)
                        answer = fn(ws)
                        ok, detail = t1.check(ws, answer)
                        if ok != want:
                            bad.append(f"{kind}-{level}-{run}: {name}이 {'적발됨' if want else '통과함'} ({detail})")
                    finally:
                        shutil.rmtree(ws.parent, ignore_errors=True)
    return bad


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=("selfcheck", "fake", "round", "status", "review", "reset", "one", "report"))
    ap.add_argument("args", nargs="*")
    ap.add_argument("--out", default=str(OUT_DEFAULT))
    ap.add_argument("--kinds", default=",".join(gen.GENERATORS))
    ap.add_argument("--cap", type=float, default=TOTAL_USD)
    ap.add_argument("--fake", action="store_true")
    a = ap.parse_args()
    out, kinds = Path(a.out), [k for k in a.kinds.split(",") if k]
    if a.command == "selfcheck":
        bad = selfcheck()
        print("\n".join(bad) or f"문제 생성과 채점 확인 통과({len(gen.GENERATORS)}유형 x {LEVELS}난이도)")
        return 1 if bad else 0
    if a.command == "fake":
        from ohbuba.models.fake import FakeModel, text_response

        out = Path(tempfile.mkdtemp(prefix="ohbuba-slfake-"))
        for kind in ("find", "change", "conflict"):
            model = FakeModel([lambda req: text_response(FAKE_TEXT) for _ in range(40)])
            r = run_one(kind, 1, 0, out, model=model)
            print(kind, "통과" if r["passed"] else "실패", "오류:", r["error"] or "없음", "비용", r["cost_usd"])
        shutil.rmtree(out, ignore_errors=True)
        return 0
    if a.command == "one":
        kind, level, run = a.args[0], int(a.args[1]), int(a.args[2])
        model = None
        if a.fake:
            from ohbuba.models.fake import FakeModel, text_response

            model = FakeModel([lambda req: text_response(FAKE_TEXT) for _ in range(40)])
        r = run_one(kind, level, run, out, model=model)
        print(f"{'통과' if r['passed'] else '실패' if r['passed'] is not None else '오류'} {r.get('detail', '')} {r['error']} ${r['cost_usd']:.3f} {r['seconds']}s".strip())
        return 0
    if a.command == "round":
        do_round(out, kinds, a.cap, a.fake)
        print(show_status(out, kinds))
        return 0
    if a.command == "report":
        print(report_tables(out, kinds))
        return 0
    if a.command == "status":
        print(show_status(out, kinds))
        return 0
    if a.command == "review":
        key, verdict, reason = a.args[0], a.args[1], " ".join(a.args[2:])
        rv = load_reviews(out)
        rv[key] = {"verdict": verdict, "reason": reason}
        (out / "reviews.json").write_text(json.dumps(rv, ensure_ascii=False, indent=1), encoding="utf-8")
        return 0
    if a.command == "reset":
        sup = out / "superseded"
        sup.mkdir(parents=True, exist_ok=True)
        for p in (out / "runs").glob(f"{a.args[0]}-*.json"):
            usd = json.loads(p.read_text(encoding="utf-8"))["cost_usd"]
            with (out / "unrecorded.jsonl").open("a", encoding="utf-8") as f:  # 치운 시도의 비용도 상한에는 든다
                f.write(json.dumps({"usd": usd, "note": f"{p.stem} 치움(채점·지시문 수정): {' '.join(a.args[1:])}"}, ensure_ascii=False) + "\n")
            shutil.move(str(p), sup / p.name)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
