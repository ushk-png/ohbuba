"""1단계 평가 러너.

사용: python evals/phase1/run.py [--only A1,A2] [--out reports/eval1] [--total-limit 10]
건마다 임시 폴더와 임시 OHBUBA_HOME을 쓴다. 누적 환산 비용이 상한에 닿으면 멈춘다.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import time
import traceback
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

HERE = Path(__file__).resolve().parent


@dataclass
class Chk:
    name: str
    ok: bool | None  # None: 사람 확인 필요 또는 기록만
    detail: str = ""
    type: str = "code"


@dataclass
class Outcome:
    id: str
    checks: list[Chk] = field(default_factory=list)
    measure: dict[str, Any] = field(default_factory=dict)
    answers: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    error: str = ""
    skipped: str = ""
    required: list[str] | None = None  # 통과 규칙이 일부 검사만 요구하면 그 이름들

    def passed(self) -> bool | None:
        required = self.required
        if self.error or self.skipped:
            return None if self.skipped else False
        coded = [c for c in self.checks if c.type == "code" and (required is None or c.name in required)]
        return all(c.ok for c in coded) if coded else None


class Ctx:
    def __init__(self, spec: dict[str, Any], base: Path, total_limit: float, spent: list[float]) -> None:
        self.spec, self.base, self.total_limit, self._spent = spec, base, total_limit, spent

    @property
    def spent(self) -> float:
        return sum(self._spent)

    def env_kwargs(self) -> dict[str, Any]:
        lim = self.spec.get("limits", {})
        return {"time_min": int(lim.get("time_min", 15)), "cost_limit": float(lim.get("cost_usd", 1.0)),
                "profile": str(self.spec.get("profile", "coder")),
                "prior_spend": lambda: self.spent, "total_limit": self.total_limit}


def load_specs() -> dict[str, dict[str, Any]]:
    data = yaml.safe_load((HERE / "questions_phase1_v2.yaml").read_text(encoding="utf-8"))
    return {item["id"]: item for item in data}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", default="")
    parser.add_argument("--out", default="reports/eval1")
    parser.add_argument("--total-limit", type=float, default=10.0)
    parser.add_argument("--skip-preflight", action="store_true", help="(시험용) 사전 점검을 건너뜀. 실제 평가에서는 쓰지 않는다")
    parser.add_argument("--keep", action="store_true", help="임시 폴더를 지우지 않는다")
    args = parser.parse_args(argv)

    import cases  # noqa: PLC0415 - sys.path 설정 뒤에 읽는다
    import lockdown  # noqa: PLC0415

    if not args.skip_preflight:
        ok, lines = lockdown.preflight()
        print("== 사전 점검 (모델 호출 전) ==")
        print("\n".join(lines), flush=True)
        if not ok:
            print("사전 점검 실패: 모델 호출을 시작하지 않습니다.")
            return 2
        print("사전 점검 통과\n", flush=True)

    specs = load_specs()
    wanted = [x for x in args.only.split(",") if x] or list(specs)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    results_path = out_dir / "results.json"
    results: dict[str, Any] = json.loads(results_path.read_text()) if results_path.exists() else {}
    spent: list[float] = [r.get("measure", {}).get("cost_usd", 0.0) for r in results.values() if r.get("id") not in wanted]

    for case_id in wanted:
        spec = specs[case_id]
        base = Path(tempfile.mkdtemp(prefix=f"ohbuba-eval-{case_id}-"))
        ctx = Ctx(spec, base, args.total_limit, spent)
        outcome = Outcome(case_id)
        start = time.time()
        if ctx.spent >= args.total_limit:
            outcome.skipped = f"누적 환산 비용 ${ctx.spent:.2f}가 상한 ${args.total_limit:.2f}에 닿아 실행하지 않음"
        else:
            try:
                with lockdown.locked_environment(base):  # PATH와 HOME을 잠근다(실제 컴퓨터 점검 차단)
                    outcome = cases.CASES[case_id](ctx)
            except Exception as exc:  # noqa: BLE001 - 한 건의 오류가 전체를 멈추지 않게
                outcome.error = f"{type(exc).__name__}: {exc}"
                outcome.notes.append(traceback.format_exc()[-1500:])
        outcome.measure.setdefault("seconds", round(time.time() - start, 1))
        spent.append(float(outcome.measure.get("cost_usd", 0.0) or 0.0))
        results[case_id] = {**asdict(outcome), "pass": outcome.passed(), "title": spec["title"]}
        results_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        status = {True: "통과", False: "실패", None: "기록/미실시"}[outcome.passed()]
        print(f"[{case_id}] {status} · ${outcome.measure.get('cost_usd', 0):.3f} · {outcome.measure.get('seconds')}초 · 누적 ${ctx.spent + 0:.3f}", flush=True)
        for c in outcome.checks:
            mark = {True: "O", False: "X", None: "-"}[c.ok]
            print(f"    {mark} {c.name}: {c.detail[:150]}", flush=True)
        if outcome.error:
            print(f"    오류: {outcome.error}", flush=True)
        if not args.keep:
            shutil.rmtree(base, ignore_errors=True)
    print(f"누적 환산 비용: ${sum(spent):.3f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
