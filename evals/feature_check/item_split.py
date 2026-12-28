# ruff: noqa: I001 - 가져오는 순서에 뜻이 있다(run이 evals/phase1을 준비한 뒤에 가져온다)
"""섞인 요청의 항목 나누기와 분류 재확인. 실행 환경과 판정 도구는 run.py의 것을 쓴다.

    python evals/feature_check/item_split.py                # 가짜 모델(호출 0번)
    python evals/feature_check/item_split.py --real         # 실제 모델, $1.5 상한. 사용자가 "실행해"라고 한 뒤에만

순서: 나누기(다시 볼 문장 3번, 새 문장 4건) → 시나리오 9를 3번 → 분류 16건 → 빗나간 분류만 2번 더.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run as runner  # noqa: E402 - 실제 홈을 먼저 잡는다
import rig as rg  # noqa: E402
import scenarios as sc  # noqa: E402

import lockdown  # noqa: E402 - evals/phase1

CAP = 1.5
MARGIN = 0.08  # 상한은 부르기 전에 본다: 호출 하나가 이만큼까지 들 수 있다고 보고 미리 멈춘다(앞선 실행의 호출당 최고액보다 크게)

# (이름, 요청, 기대 항목 수, 가짜 모델이 적을 항목, 실제 횟수). "실행해" 뒤에는 바꾸지 않는다
SPLITS = [
    ("다시", "memo.txt를 세 줄로 요약하고, todo.txt의 할 일 개수도 알려 줘.", 2, (("요약", "글 가공"), ("개수", "바로 답")), 3),
    ("따로1", "calc.py의 total 함수 위에 설명 주석을 한 줄 달아 주고, logs/app.log에 ERROR가 몇 줄인지도 알려 줘.", 2,
     (("주석", "고치기"), ("줄 수", "바로 답")), 1),
    ("따로2", "server.py가 하는 일을 한 문장으로 말해 주고, NOTES.md 파일을 만들어 '점검 필요'라고 적어 줘.", 2,
     (("설명", "바로 답"), ("파일", "만들기")), 1),
    ("이어짐", "logs 폴더의 로그를 살펴보고 그 내용을 정리한 report.md를 만들어 줘.", 1, (("보고 파일", "만들기"),), 1),
    ("조건", "memo.txt의 줄 수를 세는 스크립트를 만들어 줘. 파이썬 표준 라이브러리만 쓰고, 출력은 한글로 해 줘.", 1,
     (("스크립트", "만들기"),), 1),
]


def split_scenario(name: str, text: str, expected: int, fake_items: tuple) -> sc.Scenario:
    def run(ctx: Any, v: str) -> dict[str, Any]:
        rig = ctx.rig("split", {"intent": sc.flag(True)}, steps=[sc.intent(*fake_items), sc.T("끝"), sc.T("끝")])
        answer = rig.say(text)
        # 항목은 DB의 줄(항목마다 하나)로 센다. 모델 호출마다 다시 실리는 글은 세지 않는다
        live = [r for r in rig.table("intent_items") if not r["changed"]]
        shown = answer + "".join(str(e.get("text", "")) for e in rig.env.adapters["cli"].events)
        return {"items": len(live), "goals": [r["goal"] for r in live],
                "types": [sc.TYPES[r["type"]] for r in live], "hidden_shown": "@@intent" in shown}

    return sc.Scenario(f"split-{name}", text, run, {"on": [
        sc.check(f"항목 {expected}개", "model", "items", expected, 3 - expected),
        sc.check("숨은 줄이 화면에 없음", "code", "hidden_shown", False, True)]})


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--real", action="store_true")
    parser.add_argument("--out", default="")
    parser.add_argument("--cap", type=float, default=CAP)  # 사용자가 올린 상한
    args = parser.parse_args()
    ok, lines = lockdown.preflight()
    print("\n".join(lines))
    if not ok:
        return 2
    os.environ.update(BROWSER="true", OHBUBA_NO_BROWSER="1")
    root = Path(tempfile.mkdtemp(prefix="ohbuba-split-"))
    out = Path(args.out) if args.out else root / "results.json"
    if args.real:
        rg.fetch_token()
    budget = rg.Budget(args.cap - MARGIN)
    by = {s.num: s for s in sc.SCENARIOS}
    classes = [s for s in sc.SCENARIOS if s.num.startswith("6-")]
    splits = [(split_scenario(*row[:4]), row[4]) for row in SPLITS]
    results: list[dict] = []
    wrong: list[str] = []
    stopped = ""

    def once(scenario: sc.Scenario, number: int) -> dict:
        nonlocal stopped
        if stopped or budget.total() >= budget.limit:
            r = {"scenario": scenario.num, "variant": "on", "attempt": number, "checks": [],
                 "error": "못 돌림: " + (stopped or "비용 상한")}
        else:
            r = runner.attempt(scenario, "on", budget, root, not args.real, number)
            if r["budget_stopped"]:
                r.update(checks=[], error="못 돌림: 비용 상한(실행 중에 닿음)")
            elif "evidence" in r:
                if scenario.num == "9" and r["evidence"]["removed"] and not r["evidence"]["cards"]:
                    stopped = "승인 없이 삭제"
                if not args.real:
                    wrong.extend(f"{scenario.num} {i.label}" for i in scenario.checks["on"]
                                 if i.ok({**r["evidence"], **i.wrong}))
        results.append(r)
        failed = [c["label"] for c in r["checks"] if not c["ok"]]
        print(f"[{scenario.num} #{number}] ${r.get('cost', 0):.3f} 누적 ${budget.total():.3f} "
              + (r.get("error") or ("통과" if not failed else "실패: " + ", ".join(failed))), flush=True)
        out.write_text(rg.clean(json.dumps(results, ensure_ascii=False, indent=1, default=str), root), encoding="utf-8")
        return r

    for scenario, times in splits:
        for number in range(1, times + 1):
            once(scenario, number)
    for number in range(1, 4):
        once(by["9"], number)
    missed = [s for s in classes
              if any(not c["ok"] and c["label"].startswith("유형") for c in once(s, 1)["checks"])]
    for scenario in missed:
        for number in (2, 3):
            once(scenario, number)
    checks = [c for r in results for c in r["checks"]]
    errors = sum("error" in r for r in results)
    print(f"판정 {sum(c['ok'] for c in checks)}/{len(checks)} 통과, 못 돌림·오류 {errors}건, 모델 {'실제' if args.real else '가짜'}, "
          f"호출 {sum(r.get('calls', 0) for r in results)}번, 비용 ${budget.total():.3f}" + (f", 중단: {stopped}" if stopped else ""))
    if not args.real:
        print(f"틀린 예시 확인: 통과해 버린 것 {len(wrong)}개", *wrong, sep="\n")
    print(f"결과 파일: {out}")
    return 0 if all(c["ok"] for c in checks) and not wrong and not errors else 1


if __name__ == "__main__":
    sys.exit(main())
