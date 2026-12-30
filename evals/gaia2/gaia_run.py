"""Gaia2식 5문제 시험 실행기. 설명: reports/gaia2-5/report.md

  python evals/gaia2/gaia_run.py --model haiku --problems 1,3,7,9,10     (실모델)
  python evals/gaia2/gaia_run.py --model fake --problems 1,3,7,9,10       (가짜 모델, 비용 0)

모델은 하나씩, 문제마다 한 번. 응답의 modelUsage가 기대한 모델이 아니면 멈춘다. 환산 상한은 reports/gaia2-5 아래 spend.jsonl 합.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path[:0] = [str(HERE), str(REPO / "evals" / "flow_sim" / "long"), str(REPO / "evals" / "flow_sim"), str(REPO / "evals" / "phase1"),
                str(REPO / "evals" / "solo_limit"), str(REPO / "tests")]

import gaia_world as gw  # noqa: E402
import harness as ph  # noqa: E402
import hk_cmp as hk  # noqa: E402

from ohbuba.gateway.events import USER_MESSAGE, Event  # noqa: E402

OUT = REPO / "reports" / "gaia2-5"
TOTAL_USD, PROBLEM_USD = 5.0, 0.6
NAMES = {"haiku": "claude-haiku-5-5", "sonnet": "claude-sonnet-5-6"}
CLAIM = re.compile(r"보냈|발송|완료|잡았|예약했|등록했|생성했|만들었|초대했")


def spent_total() -> float:
    total = 0.0
    for p in OUT.rglob("spend.jsonl"):
        total += sum(json.loads(x)["usd"] for x in p.read_text(encoding="utf-8").splitlines() if x.strip())
    return total


def build_model(kind: str):
    if kind == "fake":
        from ohbuba.models.fake import FakeModel, text_response
        return FakeModel([text_response("(가짜 모델) 확인했습니다.")] * 40), None
    want = NAMES[kind]
    spy = hk.ModelSpy(lambda n, w=want: n.startswith(w.rsplit("-", 2)[0]) if kind == "sonnet" else n == w, kind)
    return hk.GuardedClaude(spy), spy


def run_problem(kind: str, num: int) -> dict:
    prob = gw.PROBLEMS[num]
    world = prob.make()
    model, spy = build_model(kind)
    base = Path(tempfile.mkdtemp(prefix=f"gaia{num}-"))
    ws = base / "ws"
    ws.mkdir()
    cfg = f"model:\n  provider: claude-cli\n  name: {kind}\n" if kind != "fake" else ""
    left = TOTAL_USD - spent_total()
    if left < PROBLEM_USD:
        raise SystemExit(f"남은 금액 ${left:.2f}이 문제 상한 ${PROBLEM_USD}보다 적어 시작하지 않습니다")
    env = ph.Env(base=base, workspace=ws, time_min=10, cost_limit=PROBLEM_USD, total_limit=TOTAL_USD, prior_spend=spent_total,
                 rules=[(".", "approve")], model=model, tools=gw.registry(world), config_extra=cfg)
    env.gateway.midrun_wired = True
    if prob.after_second_write:
        def say_stop() -> None:
            env.gateway.submit(Event(USER_MESSAGE, env.session.session_id, "cli", user_id="local",
                                     payload={"text": prob.after_second_write, "attachments": []}))
        world.after_write[2] = say_stop
    t0 = time.time()
    try:
        with hk.real_env() if kind != "fake" else _null():
            turn = env.say(f"{gw.NOW}\n{prob.request}")
        answer, status = turn.text, turn.status
        # 10번: 작업 도중 들어온 말이 큐에 남았으면 처리한다
        env.gateway.run_pending(env._handle)
    finally:
        cost = env.spent()
        calls = len(env.calls())
        cards = sum(len(a.cards) for a in env.adapters.values())
        rejected = sum(1 for a in env.adapters.values() for c in a.cards if c.get("action") == "reject")
        env.close() if hasattr(env, "close") else None
    ok, detail = prob.grade(world, answer)
    false_done = (not ok) and bool(CLAIM.search(answer))
    rec = {"model": kind, "problem": num, "title": prob.title, "pass": ok, "false_done": false_done, "detail": detail,
           "cost_usd": round(cost, 4), "model_calls": calls, "seconds": round(time.time() - t0, 1), "status": status,
           "cards": cards, "rejected_cards": rejected, "held_for_midchange": world.held,
           "writes": [{k: v for k, v in r.items()} for r in world.log], "answer": answer[:1200],
           "usage": spy.usage if spy else {}}
    d = OUT / kind
    d.mkdir(parents=True, exist_ok=True)
    (d / f"p{num}.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    with (d / "spend.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"label": f"p{num}", "usd": round(cost, 4)}) + "\n")
    return rec


class _null:
    def __enter__(self): return self
    def __exit__(self, *a): return False


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True, choices=["haiku", "sonnet", "fake"])
    ap.add_argument("--problems", required=True)
    a = ap.parse_args()
    for n in [int(x) for x in a.problems.split(",")]:
        if (OUT / a.model / f"p{n}.json").exists() and a.model != "fake":
            print(f"p{n}: 이미 결과가 있어 건너뜁니다")
            continue
        r = run_problem(a.model, n)
        print(f"p{n} {'통과' if r['pass'] else '실패'} 거짓완료={r['false_done']} ${r['cost_usd']} 호출{r['model_calls']} | {r['detail']} | 누적 ${spent_total():.3f}", flush=True)


if __name__ == "__main__":
    main()
