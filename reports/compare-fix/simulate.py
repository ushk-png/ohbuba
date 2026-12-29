"""방법 개선 판정(작업 설계서 8단계)의 믿음직함 시험을 고친 뒤에 같은 씨앗으로 다시 돌린다(PR #333의 시험과 같은 틀). 모델 호출 0번.

제품의 `Comparison.run()`(재확인, 다른 방법 문제, 이전 결과 재사용, 비용 상한 멈춤, `verdict.judge`)을 그대로 돌리고,
모델을 부르는 `_once`(시도 한 번)와 파일에 쓰는 `_save`, 설정 번호·키 계산만 가짜로 바꿔 끼운다.
판정 규칙은 다시 짜지 않는다. 시험 변형(재확인 빼기 등)은 이 프로세스 안에서만 제품 함수를 바꿔 끼운다.

쓰는 법: python simulate.py <실험 이름> [--reps 10000] [--workers 8] [--out data/<이름>.json]
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import tempfile
import threading
import time
import zlib
from collections import Counter
from multiprocessing import Pool
from pathlib import Path

os.environ["OHBUBA_HOME"] = tempfile.mkdtemp(prefix="ohbuba-judge-sim-")  # 임시 홈만 쓴다(아무것도 쓰지 않는다)
os.environ["HOME"] = os.environ["OHBUBA_HOME"]

from ohbuba.compare import runner, verdict  # noqa: E402

SEED = 20261229
NOW = 1_800_000_000.0
DAY = 86400.0
ORIG = {name: getattr(verdict, name) for name in ("new_failure", "new_pass", "OTHERS_NEEDED")}
ORIG_RECHECK, ORIG_REUSE_DAYS = runner.Comparison._recheck, runner.REUSE_DAYS
RESULTS = (verdict.KEEP, verdict.WORSE, verdict.WATCH, verdict.UNKNOWN, verdict.HELD)


class _Clock:
    def time(self) -> float:
        return NOW


class _Observer:
    def end_run(self, *_a: object) -> None:
        return None


class _Kernel:
    _clock, _observer = _Clock(), _Observer()


class _Spender:
    run_id, spent = 0, 0.0


class Sim(runner.Comparison):
    """제품의 Comparison에서 모델 호출(`_once`)과 파일 쓰기만 가짜로 바꾼 것."""

    def __init__(self, plan: runner.Plan, past: list[dict], rng: random.Random, cap: float = 0.0, cost: float = 0.0):
        self.plan, self.past, self.rng, self.cap, self.cost = plan, past, rng, cap, cost
        self.kernel, self.stop, self.numbers, self.spender, self.runs = _Kernel(), threading.Event(), {}, _Spender(), 0
        self.picked: set[int] = set()
        self.record = {"kind": "method", "ref": 1, "type_id": plan.type_id, "model": "m", "state": "running", "note": "",
                       "config": {}, "problems": [], "others": [], "verdict": None, "cost_usd": 0.0}

    def _save(self) -> None:
        return None

    def _config_no(self, problem: dict, side: str) -> int:
        return 1

    def _key(self, problem: dict, side: str, config_no: int) -> list:
        return [problem["id"], problem["edition"], 1, "m", "d"]

    def _once(self, entry: dict, problem: dict, side: str) -> None:
        if self.cap and (self.runs + 1) * self.cost > self.cap:
            raise runner._Stop("비용 상한")  # Spender.refuse가 하는 일(상한을 넘기는 호출은 거절)
        self.runs += 1
        entry[side].append(self.rng.random() < (problem["pa"] if side == "after" else problem["pb"]))


def clip(p: float) -> float:
    return min(1.0, max(0.0, round(p, 6)))


def world(rng: random.Random, cfg: dict) -> tuple[list[dict], list[list[dict]]]:
    def base() -> float:
        return rng.choice((0.5, 0.7, 0.9, 1.0)) if cfg["p"] == "mixed" else float(cfg["p"])

    def one(pid: int, delta: float) -> dict:
        pb = base()
        return {"id": pid, "edition": 1, "title": "", "web": False, "project": "", "pb": pb, "pa": clip(pb + delta)}

    main = [one(i, cfg["delta"]) for i in range(cfg["n"])]
    others = [[one(1000 + t * 10 + j, cfg.get("others_delta", 0.0)) for j in range(2)] for t in range(cfg.get("others_k", 7))]
    return main, others


def history(rng: random.Random, problems: list[dict], rows: int) -> list[dict]:
    """바꾸기 전 판에서 쌓인 기록: 세 번씩 rows줄(날짜는 하루 간격). 새 설정 번호가 아니라 같은 키로 쌓인 것."""
    past = []
    for d in range(rows, 0, -1):
        entries = [{"key": [p["id"], 1, 1, "m", "d"], "before": [rng.random() < p["pb"] for _ in range(3)], "reused": False}
                   for p in problems]
        past.append({"ts": NOW - d * DAY, "problems": entries, "others": []})
    return past


def one_comparison(rng: random.Random, cfg: dict, main: list[dict], others: list[list[dict]], past: list[dict] | None = None):
    if past is None:
        flat = [*main, *[p for group in others for p in group]]
        past = history(rng, flat, cfg.get("hist", 9))
    plan = runner.Plan("method", 1, 1, main=main, others=others)
    sim = Sim(plan, past, rng, cfg.get("cap", 0.0), cfg.get("cost", 0.0))
    return sim, sim.run()


def apply_variant(cfg: dict) -> None:
    """시험 안에서만 제품 함수를 바꿔 끼운다(변형 하나가 끝나면 되돌린다)."""
    verdict.new_failure, verdict.new_pass, verdict.OTHERS_NEEDED = ORIG["new_failure"], ORIG["new_pass"], ORIG["OTHERS_NEEDED"]
    runner.Comparison._recheck, runner.REUSE_DAYS = ORIG_RECHECK, ORIG_REUSE_DAYS
    if not cfg.get("recheck", True):  # 재확인 빼기: 3번의 의심만으로 새 실패·새 통과를 센다
        verdict.new_failure = lambda b, a: verdict.usable_before(b) and verdict.suspect(b, a)
        verdict.new_pass = lambda b, a: verdict.passed(b[:verdict.TRIALS]) is False and verdict.suspect(b, a)
        runner.Comparison._recheck = lambda self, e, p: None
    if not cfg.get("others_needed", True):  # 다른 방법 7문제 조건 빼기
        verdict.OTHERS_NEEDED = 0
    if not cfg.get("reuse", True):  # 이전 결과 재사용 빼기
        runner.REUSE_DAYS = 0


def run_cell(arg: tuple[dict, int]) -> dict:
    cfg, reps = arg
    apply_variant(cfg)
    rng = random.Random(SEED ^ zlib.crc32(json.dumps(cfg, sort_keys=True).encode()))
    counts, runs, notes = Counter(), Counter(), Counter()
    for _ in range(reps):
        main, others = world(rng, cfg)
        sim, record = one_comparison(rng, cfg, main, others)
        v = record["verdict"]
        counts[v["result"]] += 1
        runs[sim.runs] += 1
        if v["result"] == verdict.WORSE:  # 나빠짐이 무엇 때문인가(제품이 돌려준 사실만 본다)
            notes["다른 방법 통과 횟수가 5번 이상 줆" if v["others_drop"] >= verdict.OTHERS_WORSE else "새 실패 2개 이상 또는 비용 중단"] += 1
        if v["result"] == verdict.WATCH:
            notes["다른 방법 통과 횟수 3~4번 줆" if v["others_drop"] >= verdict.OTHERS_WATCH else "다른 방법 줄지 않음(기록·7문제 모자람)"] += 1
        if v["result"] != verdict.HELD and record["others"]:
            notes["다른 방법 문제를 돌림"] += 1
    return {"cfg": cfg, "reps": reps, "counts": dict(counts), "runs": dict(runs), "notes": dict(notes)}


def pair_cell(arg: tuple[dict, int]) -> dict:
    """같은 문제·같은 바꾸기 전 기록으로 비교를 두 번 잇달아 한다(재사용이 두 번째에 이어지는지)."""
    cfg, reps = arg
    apply_variant(cfg)
    rng = random.Random(SEED ^ zlib.crc32(json.dumps(cfg, sort_keys=True).encode()))
    joint, first, second = Counter(), Counter(), Counter()
    for _ in range(reps):
        main, others = world(rng, cfg)
        flat = [*main, *[p for group in others for p in group]]
        past = history(rng, flat, cfg.get("hist", 9))
        _, one = one_comparison(rng, cfg, main, others, list(past))
        keep1 = one["verdict"]["result"] == cfg["target"]
        again = list(past) + [{"ts": NOW - 3600, "problems": one["problems"], "others": one["others"]}]
        _, two = one_comparison(rng, cfg, main, others, again)
        keep2 = two["verdict"]["result"] == cfg["target"]
        first[keep1] += 1
        second[keep2] += 1
        joint[(keep1, keep2)] += 1
    return {"cfg": cfg, "reps": reps, "first": first[True], "second": second[True], "both": joint[(True, True)]}


def bias_cell(arg: tuple[dict, int]) -> dict:
    """같은 것끼리 비교에서 '바꾸기 전에 통과해 고른 문제'의 전후 통과 횟수 차이를 잰다.
    바꾼 방법(대상) 문제와 다른 방법 문제를 나란히 본다. 제품 판정 함수는 건드리지 않는다."""
    cfg, reps = arg
    apply_variant(cfg)
    rng = random.Random(SEED ^ zlib.crc32(json.dumps(cfg, sort_keys=True).encode()))
    main_n = main_before = main_after = other_n = other_before = other_after = 0
    all_before = all_after = all_n = 0
    fail_n = fail_before = fail_after = 0
    for _ in range(reps):
        main, others = world(rng, cfg)
        sim, record = one_comparison(rng, cfg, main, others)
        for e in record["problems"]:
            all_n += 1
            all_before += sum(t is True for t in e["before"][:3])
            all_after += sum(t is True for t in e["after"][:3])
            if verdict.passed(e["before"][:3]) is False:  # 새 통과 판정이 쓰는 고르기: 바꾸기 전에 통과하지 못한 것
                fail_n += 1
                fail_before += sum(t is True for t in e["before"][:3])
                fail_after += sum(t is True for t in e["after"][:3])
            if verdict.usable_before(e["before"]):  # 새 실패 판정이 쓰는 고르기: 바꾸기 전에 통과한 것
                main_n += 1
                main_before += sum(t is True for t in e["before"][:3])
                main_after += sum(t is True for t in e["after"][:3])
        for e in record["others"]:
            if e["skipped"]:
                continue
            other_n += 1
            other_before += sum(t is True for t in e["before"][:3])
            other_after += sum(t is True for t in e["after"][:3])
    return {"cfg": cfg, "reps": reps, "all": [all_n, all_before, all_after], "main_picked": [main_n, main_before, main_after],
            "main_failed": [fail_n, fail_before, fail_after],
            "others": [other_n, other_before, other_after]}


def grid(name: str) -> list[dict]:
    cells: list[dict] = []
    if name == "aa":  # 1번: 같은 것끼리
        for hist in (9, 0):
            for p in ("0.5", "0.7", "0.9", "1.0", "mixed"):
                for n in (5, 7, 16, 30):
                    cells.append({"p": p, "n": n, "delta": 0.0, "hist": hist})
    elif name == "diff":  # 2번: 진짜 차이
        for hist in (9, 0):
            for p in ("0.5", "0.7", "0.9", "1.0", "mixed"):
                for delta in (0.1, 0.2, 0.3, -0.1, -0.2, -0.3):
                    for n in (5, 7, 16, 30):
                        if p == "1.0" and delta > 0:
                            continue  # 1.0은 더 올릴 수 없다
                        cells.append({"p": p, "n": n, "delta": delta, "hist": hist})
    elif name == "variants":  # 3번: 재확인, 다른 방법 문제, 재사용을 켠 경우와 뺀 경우
        for p in ("0.7", "0.9", "mixed"):
            for delta in (0.0, 0.2, -0.2):
                base = {"p": p, "n": 5, "delta": delta, "hist": 9}
                cells.append({**base, "variant": "기본"})
                cells.append({**base, "variant": "재확인 뺌", "recheck": False})
                cells.append({**base, "variant": "재사용 뺌", "reuse": False})
                cells.append({**base, "variant": "다른 방법 7개 조건 뺌", "others_needed": False, "others_k": 3})
                for k in (7, 5, 3, 0):
                    cells.append({**base, "variant": f"다른 방법 {k}종", "others_k": k})
    elif name == "cap":  # 4번: 비용 상한($5)에 걸려 판정을 못 내리는 비율(실제 상한 멈춤 경로 `_Stop`을 탄다)
        for n in (5, 7, 16, 30):
            for cost in (0.05, 0.10, 0.15, 0.20, 0.30):
                cells.append({"p": "mixed", "n": n, "delta": 0.0, "hist": 9, "cap": 5.0, "cost": cost})
    elif name == "bias":  # 같은 것끼리 비교에서 고르기 쏠림이 어느 쪽에 있나
        for p in ("0.5", "0.7", "0.9", "mixed"):
            cells.append({"p": p, "n": 5, "delta": 0.0, "hist": 9})
    elif name == "pair":
        for p in ("0.7", "0.9", "mixed"):
            for reuse in (True, False):
                cells.append({"p": p, "n": 5, "delta": 0.0, "hist": 9, "reuse": reuse, "target": verdict.KEEP})
    return cells


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("name")
    parser.add_argument("--reps", type=int, default=10000)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    cells = grid(args.name)
    fn = {"pair": pair_cell, "bias": bias_cell}.get(args.name, run_cell)
    started = time.time()
    with Pool(args.workers) as pool:
        out = [r for r in pool.imap_unordered(fn, [(c, args.reps) for c in cells])]
    out.sort(key=lambda r: json.dumps(r["cfg"], sort_keys=True))
    path = Path(args.out or Path(__file__).parent / "after" / f"{args.name}.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"seed": SEED, "reps": args.reps, "cells": len(cells),
                                "seconds": round(time.time() - started, 1), "results": out}, ensure_ascii=False))
    print(f"{args.name}: {len(cells)}칸 x {args.reps}번, {time.time() - started:.0f}초 -> {path.name}", file=sys.stderr)


if __name__ == "__main__":
    main()
