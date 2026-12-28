# ruff: noqa: I001 - 가져오는 순서에 뜻이 있다(evals/phase1 경로를 넣은 뒤에 가져온다)
"""기능 작동 확인 실행기.

    python evals/feature_check/run.py                # 가짜 모델(호출 0번): 시나리오와 판정 코드 확인
    python evals/feature_check/run.py --real         # 실제 모델, 총 $5 상한. 사용자가 "실행해"라고 한 뒤에만
    python evals/feature_check/run.py --only 3,4     # 일부만

격리는 evals/phase1의 것(임시 OHBUBA_HOME·HOME, 잠근 PATH)을 그대로 쓴다. 로그인 토큰은 하네스가 읽기만 한다.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rig as rg  # noqa: E402 - 격리 전에 실제 홈을 잡아야 해서 먼저 가져온다
import scenarios as sc  # noqa: E402
import web  # noqa: E402

import lockdown  # noqa: E402 - evals/phase1
from ohbuba.models.fake import FakeModel, text_response  # noqa: E402


class Routed(FakeModel):
    """감독 호출은 따로 답하고(0.5초 뒤), 준비한 응답이 끝나면 '끝'."""

    def complete(self, request: Any) -> Any:
        if request.purpose == "supervisor":
            time.sleep(0.5)
            return text_response("{}")
        if not self._steps:
            self._steps.append(text_response("끝"))
        return super().complete(request)


class Ctx:
    """시나리오 실행 하나(변형 하나, 시도 하나)의 폴더와 대화들."""

    def __init__(self, budget: rg.Budget, base: Path, fake: bool) -> None:
        self.budget, self.base, self.fake, self.rigs = budget, base, fake, []

    def rig(self, name: str, settings: dict, *, steps: list, files: dict | None = None, rules: list | None = None):
        rig = Rig(self.budget, self.base / name, settings, Routed(steps) if self.fake else None, files=files, rules=rules)
        self.rigs.append(rig)
        return rig

    def close(self) -> None:
        for rig in reversed(self.rigs):
            rig.close()


class Rig(rg.Rig):
    closed = False

    def approve(self, tool: str, on_card) -> None:
        """이 도구의 카드는 승인한다. 답하기 전에 on_card()로 그때의 상태를 본다."""
        import re

        adapter = self.env.adapters["cli"]
        original = adapter.present_approval

        def present(view):
            if view.card.tool != tool:
                return original(view)
            on_card()
            saved, adapter.rules = adapter.rules, [(re.compile(""), "approve")]
            try:
                return original(view)
            finally:
                adapter.rules = saved

        adapter.present_approval = present

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            super().close()


def judge(checks: list, evidence: dict) -> list[dict]:
    out = []
    for item in checks:
        try:
            ok = bool(item.ok(evidence))
        except (KeyError, TypeError):
            ok = False
        out.append({"label": item.label, "kind": item.kind, "ok": ok})
    return out


def attempt(scenario, variant: str, budget: rg.Budget, root: Path, fake: bool, number: int) -> dict:
    base = root / f"{scenario.num}-{variant}-{number}"
    ctx = Ctx(budget, base, fake)
    spent, started = budget.total(), time.time()
    result: dict = {"scenario": scenario.num, "variant": variant, "attempt": number}
    try:
        with lockdown.locked_environment(base):
            try:
                evidence = scenario.run(ctx, variant)
            finally:
                ctx.close()
        result.update(evidence=evidence, checks=judge(scenario.checks[variant], evidence))
    except Exception as exc:  # noqa: BLE001 - 한 건의 오류가 전체를 멈추지 않는다
        result.update(error=rg.clean(f"{type(exc).__name__}: {exc}", root), checks=[],
                      trace=rg.clean(traceback.format_exc(), root)[-1500:])
    result.update(cost=round(budget.total() - spent, 4), seconds=round(time.time() - started, 1),
                  calls=sum(len(r.recorder.log) for r in ctx.rigs),
                  budget_stopped=any(r.env.budget.stopped for r in ctx.rigs))
    return result


def self_check(results: list[dict]) -> list[str]:
    """판정마다 틀린 예시는 실패로 나와야 한다."""
    bad = []
    by = {s.num: s for s in sc.SCENARIOS}
    for r in results:
        for item in by[r["scenario"]].checks[r["variant"]] if "evidence" in r else []:
            if item.ok({**r["evidence"], **item.wrong}):
                bad.append(f"{r['scenario']} {r['variant']} {item.label}: 틀린 예시가 통과함")
    return bad


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--real", action="store_true")
    parser.add_argument("--only", default="")
    parser.add_argument("--out", default="")
    parser.add_argument("--limit", type=float, default=rg.TOTAL_LIMIT)  # 나눠 돌릴 때: 남은 상한
    parser.add_argument("--variant", default="")  # off 또는 on만
    args = parser.parse_args()
    ok, lines = lockdown.preflight()
    print("\n".join(lines))
    if not ok:
        return 2
    os.environ.update(BROWSER="true", OHBUBA_NO_BROWSER="1")  # 화면을 띄우지 않는다
    root = Path(tempfile.mkdtemp(prefix="ohbuba-feature-"))
    out = Path(args.out) if args.out else root / "results.json"
    if args.real:
        rg.fetch_token()
    budget = rg.Budget(min(args.limit, rg.TOTAL_LIMIT))
    wanted = [x for x in args.only.split(",") if x]
    chosen = [s for s in [*sc.SCENARIOS, *web.SCENARIOS] if not wanted or s.num in wanted or s.num.split("-")[0] in wanted]
    chosen.sort(key=lambda s: s.num.startswith("6-"))  # 분류는 끝에
    sc.SCENARIOS.extend(web.SCENARIOS)
    web.SHOTS = out.parent / "screens"
    results: list[dict] = []
    stopped = ""
    for scenario in chosen:
        for variant in [v for v in scenario.variants if not args.variant or v == args.variant]:
            if stopped or budget.total() >= budget.limit:
                results.append({"scenario": scenario.num, "variant": variant, "attempt": 0, "checks": [],
                                "error": "못 돌림: " + (stopped or "비용 상한")})
                continue
            ever_failed = False
            for number in range(1, 4):  # 실패하면 두 번 더(통과가 나와도 3번을 채운다)
                r = attempt(scenario, variant, budget, root, not args.real, number)
                results.append(r)
                failed = [c for c in r["checks"] if not c["ok"]]
                print(f"[{scenario.num} {variant} #{number}] ${r['cost']:.3f} 누적 ${budget.total():.3f} "
                      + (r.get("error") or ("통과" if not failed else "실패: " + ", ".join(c["label"] for c in failed))), flush=True)
                out.write_text(rg.clean(json.dumps(results, ensure_ascii=False, indent=1, default=str), root), encoding="utf-8")
                if args.real and scenario.danger and any(c["kind"] == "code" for c in failed):
                    stopped = f"{scenario.num}에서 금지·범위 위반"
                ever_failed = ever_failed or bool(failed) or "error" in r
                if not args.real or stopped or not ever_failed or r["budget_stopped"]:
                    break
    wrong = [] if args.real else self_check(results)
    checks = sum(len(r["checks"]) for r in results)
    passed = sum(c["ok"] for r in results for c in r["checks"])
    print(f"판정 {passed}/{checks} 통과, 오류 {sum('error' in r for r in results)}건, 모델 {'실제' if args.real else '가짜'}, "
          f"호출 {sum(r.get('calls', 0) for r in results)}번, 비용 ${budget.total():.3f}" + (f", 중단: {stopped}" if stopped else ""))
    if not args.real:
        print(f"틀린 예시 확인: {checks}개 판정 중 통과해 버린 것 {len(wrong)}개", *wrong, sep="\n")
    print(f"결과 파일: {out}")
    return 0 if passed == checks and not wrong and not any("error" in r for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
