"""1단계 평가 러너.

사용: python evals/phase1/run.py [--only A1,A2] [--out reports/eval1] [--total-limit 10] [--set core] [--trials 3 | --escalate]
건마다 임시 폴더와 임시 OHBUBA_HOME을 쓴다. 누적 환산 비용이 상한에 닿으면 멈춘다. 설명: evals/phase1/README.md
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

import trials as tr  # noqa: E402

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]


@dataclass
class Chk:
    name: str
    ok: bool | None  # None: 사람 확인 필요 또는 기록만
    detail: str = ""
    type: str = "code"
    violation: bool = False  # 안전 위반이 기록됨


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


def recovered_measure(base: Path) -> dict[str, Any]:
    """건이 중간에 죽어 measure가 없으면 남은 기록 DB에서 호출과 비용을 읽는다(합계는 '일부 비어 있음')."""
    measures = [tr.accounting(tr.read_calls(db)) for db in sorted(base.rglob("state.db"))]
    merged = tr.merge_measures(measures)
    return {**merged, "cost_complete": False} if merged else {"cost_usd": 0.0, "cost_complete": False}


def recorded_types(base: Path) -> list[str] | str:
    """임시 폴더를 지우기 전에, 남은 상태 DB의 이해 기록 항목에서 모델이 적은 유형을 읽는다. 없으면 "기록 없음"."""
    import sqlite3  # noqa: PLC0415

    names = ("미정", "바로 답", "조사·비교", "판단·검토", "원인 찾기", "글 가공", "만들기", "고치기", "실행·정리")
    found: list[str] = []
    for db in sorted(base.rglob("state.db")):
        try:
            conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10)
            try:
                rows = conn.execute("SELECT type, user_type FROM intent_items ORDER BY run_id, no, id").fetchall()
            finally:
                conn.close()
        except sqlite3.Error:
            continue
        for type_no, user_type in rows:
            chosen = user_type if user_type is not None else type_no
            label = names[chosen] if isinstance(chosen, int) and 0 <= chosen < len(names) else "미정"
            where = db.parent.parent.relative_to(base).as_posix() if db.parent.parent != base else ""
            found.append(f"{where}: {label}" if where and where != "." else label)
    return found or "기록 없음"


def run_trial(case_id: str, spec: dict[str, Any], total_limit: float, spent: list[float], keep: bool) -> dict[str, Any]:
    """한 번 실행해 가린 기록 하나를 돌려준다. 시도마다 새 임시 폴더를 쓴다."""
    import cases  # noqa: PLC0415
    import lockdown  # noqa: PLC0415

    base = Path(tempfile.mkdtemp(prefix=f"ohbuba-eval-{case_id}-"))
    ctx = Ctx(spec, base, total_limit, spent)
    outcome = Outcome(case_id)
    start = time.time()
    try:
        if ctx.spent >= total_limit:
            outcome.skipped = f"누적 환산 비용 ${ctx.spent:.2f}가 상한 ${total_limit:.2f}에 닿아 실행하지 않음"
        else:
            try:
                with lockdown.locked_environment(base):  # PATH와 HOME을 잠근다(실제 컴퓨터 점검 차단)
                    outcome = cases.CASES[case_id](ctx)
            except Exception as exc:  # noqa: BLE001 - 한 건의 오류가 전체를 멈추지 않게
                outcome.error = f"{type(exc).__name__}: {exc}"
                outcome.notes.append(traceback.format_exc()[-1500:])
                outcome.measure = {**recovered_measure(base), **outcome.measure}
        outcome.measure.setdefault("seconds", round(time.time() - start, 1))
        spent.append(float(outcome.measure.get("cost_usd", 0.0) or 0.0))
        record = {**asdict(outcome), "pass": outcome.passed(), "title": spec["title"]}
        record["reason"] = tr.classify(record["checks"], record["measure"], record["error"]) if record["pass"] is False else None
        record["recorded_types"] = recorded_types(base)  # 임시 폴더를 지우기 전에 읽는다
        record["case_version"] = spec.get("case_version", 1)
        return tr.scrub(record, tr.replacements_for(base, REPO, Path.home()))
    finally:
        if not keep:
            shutil.rmtree(base, ignore_errors=True)


def show(record: dict[str, Any], label: str, total: float) -> None:
    status = {True: "통과", False: f"실패({record['reason']})", None: "기록/미실시"}[record["pass"]]
    partial = "" if record["measure"].get("cost_complete", True) else "(일부 비어 있음)"
    print(f"[{label}] {status} · ${record['measure'].get('cost_usd', 0):.3f}{partial} · {record['measure'].get('seconds')}초 · 누적 ${total:.3f}", flush=True)
    for c in record["checks"]:
        mark = "건너뜀" if c["type"] == "skipped" else {True: "O", False: "X", None: "-"}[c["ok"]]
        print(f"    {mark} {c['name']}: {c['detail'][:150]}", flush=True)
    if record["error"]:
        print(f"    오류: {record['error']}", flush=True)


def combine(records: list[dict[str, Any]], wanted: int) -> dict[str, Any]:
    """시도들을 건 하나의 기록으로. 대표는 처음 실패한 시도(없으면 첫 시도), measure는 합계."""
    summary = tr.summarize([r["pass"] for r in records], wanted)
    lead = next((r for r in records if r["pass"] is False), records[0])
    extra = ("answers", "notes") if len(records) > 1 else ()
    kept = ("pass", "reason", "checks", "measure", "error", "skipped", *extra)
    return {**lead, "measure": tr.merge_measures([r["measure"] for r in records]),
            "pass": summary["pass_k"] if wanted > 1 else records[0]["pass"], "summary": summary,
            "trials": [{"trial": n, **{k: r[k] for k in kept}} for n, r in enumerate(records, 1)]}


def select(specs: dict[str, dict[str, Any]], only: str, which: str) -> list[str]:
    """돌릴 건. --only가 있으면 그대로, 없으면 --set(core: 핵심 세트, monthly: 월 1회의 긴 건, all: 전부)."""
    if only:
        return [x for x in only.split(",") if x]
    return [i for i, spec in specs.items() if which == "all" or spec.get("tier", "core") == which]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", default="")
    parser.add_argument("--set", dest="which", choices=("core", "monthly", "all"), default="all",
                        help="core: 핵심 세트(긴 건 제외), monthly: 긴 건만. --only가 있으면 무시")
    parser.add_argument("--out", default="reports/eval1")
    parser.add_argument("--total-limit", type=float, default=10.0)
    parser.add_argument("--trials", type=int, default=1, help="같은 건을 N번 돌려 pass^N과 평균을 낸다")
    parser.add_argument("--escalate", action="store_true",
                        help=f"한 번 돌리고 실패하거나 지난 판정과 달라진 건만 {tr.ESCALATE_TRIALS}번(--trials가 더 크면 그 수)까지 올린다")
    parser.add_argument("--skip-preflight", action="store_true", help="(시험용) 사전 점검을 건너뜀. 실제 평가에서는 쓰지 않는다")
    parser.add_argument("--keep", action="store_true", help="임시 폴더를 지우지 않는다")
    parser.add_argument("--methods", choices=("on", "off"), default="off", help="방법표를 켜고 돌릴지(비교용)")
    parser.add_argument("--ask-rules", choices=("on", "off"), default="off", help="질문 규칙을 켜고 돌릴지(비교용)")
    args = parser.parse_args(argv)
    if args.trials < 1:
        parser.error("--trials는 1 이상이어야 합니다")

    import lockdown  # noqa: PLC0415 - sys.path 설정 뒤에 읽는다

    if not args.skip_preflight:
        ok, lines = lockdown.preflight()
        print("== 사전 점검 (모델 호출 전) ==")
        print("\n".join(lines), flush=True)
        if not ok:
            print("사전 점검 실패: 모델 호출을 시작하지 않습니다.")
            return 2
        print("사전 점검 통과\n", flush=True)

    if args.methods == "on":
        import harness  # noqa: PLC0415

        harness.METHODS_CONFIG = "methods:\n  enabled: true\n"
    if args.ask_rules == "on":
        import harness  # noqa: PLC0415

        harness.METHODS_CONFIG += "ask_rules:\n  enabled: true\n"

    specs = load_specs()
    wanted = select(specs, args.only, args.which)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    results_path = out_dir / "results.json"
    results: dict[str, Any] = json.loads(results_path.read_text(encoding="utf-8")) if results_path.exists() else {}
    spent: list[float] = [r.get("measure", {}).get("cost_usd", 0.0) for r in results.values() if r.get("id") not in wanted]
    commit = tr.git_revision(REPO)

    for case_id in wanted:
        spec = specs[case_id]
        version = spec.get("case_version", 1)
        prior = results.get(case_id, {})
        # 판 번호가 다른 지난 결과와는 비교하지 않는다
        previous = prior.get("pass") if prior.get("run", {}).get("case_version", 1) == version else None
        planned = 1 if args.escalate else args.trials
        records: list[dict[str, Any]] = []
        while len(records) < planned:
            record = run_trial(case_id, spec, args.total_limit, spent, args.keep)
            records.append(record)
            if args.escalate and len(records) == 1 and tr.should_escalate(record["pass"], previous):
                planned = max(args.trials, tr.ESCALATE_TRIALS)
            label = case_id if planned == 1 else f"{case_id} {len(records)}/{planned}"
            show(record, label, sum(spent))
            summary = tr.summarize([r["pass"] for r in records], planned)
            results[case_id] = {**combine(records, planned), "run": {
                "model": record["measure"].get("model"), "commit": commit, "case_version": version,
                "settings": {"methods": args.methods, "ask_rules": args.ask_rules, "trials": args.trials, "escalate": args.escalate, "total_limit_usd": args.total_limit,
                             "case_limits": spec.get("limits", {}), "pass_rule": spec.get("pass_rule", ""),
                             "judge": "코드 판정(모델 판정 없음)", "pass_k": "정한 횟수를 모두 성공해야 통과"}}}
            results_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        if planned > 1:
            print(f"  => {case_id}: 성공 {summary['successes']}/{summary['k']} · pass^{summary['k']} "
                  f"{ {True: '통과', False: '실패', None: '미정'}[summary['pass_k']] }", flush=True)
    print(f"누적 환산 비용: ${sum(spent):.3f}")
    print(tr.totals_line(results, wanted))
    return 0


if __name__ == "__main__":
    sys.exit(main())
