"""추론 강도 실모델 확인(하네스 묶음 2): 같은 입력을 high·high·low·low 로 4번 부른다.

계획만 보기(모델 호출 0, 로그인도 읽지 않음): python scripts/reasoning_effort_check.py
실제 호출(사용자의 "실행해" 뒤에만):            python scripts/reasoning_effort_check.py --run
로그인은 evals/phase1과 같은 방식이다. 실제 홈의 로그인만 쓰고 복사하지 않으며, 상태는 임시 OHBUBA_HOME에 둔다.
환산 비용 상한은 $0.30이고, 넘을 수 있거나 비용을 알 수 없으면 다음 호출을 하지 않는다. 설명: reports/harness-reasoning-check/plan.md
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "src"), str(REPO / "evals" / "phase1")]  # 설치본이 아니라 이 체크아웃의 코드를 쓴다

from ohbuba.config import DEFAULTS  # noqa: E402
from ohbuba.context import estimate_tokens  # noqa: E402
from ohbuba.errors import OhbubaError  # noqa: E402
from ohbuba.kernel.session import build_system_prompt  # noqa: E402
from ohbuba.models.base import Model, ModelRequest  # noqa: E402
from ohbuba.pricing import PriceTable, call_cost_usd, parse_price_table  # noqa: E402
from ohbuba.safety import secrets  # noqa: E402

MODEL = "grok-4.7"
CAP_USD = 0.30
MIN_PREFIX_TOKENS = 4000
ASSUMED_OUTPUT_TOKENS = 4000  # 첫 호출 전에 잡아 두는 출력(추론 포함) 토큰
CALLS = (("a", "high"), ("b", "high"), ("c", "low"), ("d", "low"))
QUESTION = "1부터 200까지의 정수 가운데 3이나 5로 나누어지지만 15로는 나누어지지 않는 수는 몇 개인가? 숫자만 답해."
FILLER = "".join(f"Reference line {i:03d}: this fixed text only lengthens the shared prefix and carries no instruction.\n"
                 for i in range(1, 161))  # 시스템 프롬프트만으로는 4,000토큰에 못 미칠 수 있어 붙이는 고정 글


def build_prefix() -> str:
    return build_system_prompt() + "\n\n" + FILLER


def price_table() -> PriceTable:
    table = parse_price_table(DEFAULTS["budget"]["prices_usd_per_mtok"])
    assert table is not None
    return table


def projected_usd(input_tokens: int, output_tokens: int, table: PriceTable) -> float:
    """다음 호출의 환산 비용 예상(캐시 적중 없음으로 잡는다)."""
    cost = call_cost_usd(input_tokens, 0, output_tokens, table)
    assert cost is not None
    return cost


def run_calls(model: Model, prefix: str, *, cap: float = CAP_USD, pause_sec: float = 2.0) -> list[dict[str, Any]]:
    """계획한 4번을 차례로 부른다. 오류, 비용 알 수 없음, 상한이면 남은 호출은 '안 부름'과 이유를 적는다."""
    table, conv_id = price_table(), str(uuid.uuid4())
    messages = [{"role": "system", "content": prefix}, {"role": "user", "content": QUESTION}]
    records: list[dict[str, Any]] = []
    spent, max_output, stop = 0.0, ASSUMED_OUTPUT_TOKENS, ""
    for label, effort in CALLS:
        record: dict[str, Any] = {"call": label, "effort": effort}
        records.append(record)
        if not stop and spent + projected_usd(estimate_tokens(prefix + QUESTION), max_output, table) > cap:
            stop = f"환산 비용 상한 ${cap:.2f}를 넘을 수 있어 멈춤(누적 ${spent:.4f})"
        if stop:
            record["skipped"] = stop
            continue
        if len(records) > 1:
            time.sleep(pause_sec)
        start = time.monotonic()
        try:
            answer = model.complete(ModelRequest(messages=list(messages), tools=[], conv_id=conv_id, model=MODEL,
                                                 timeout_sec=180.0, reasoning_effort=effort))
        except OhbubaError as exc:
            record["error"] = secrets.redact(exc.format())[:400]
            stop = f"{label} 호출이 오류라 멈춤"
            continue
        usage = answer.usage
        cost = call_cost_usd(usage.input_tokens, usage.cached_tokens, usage.output_tokens, table)
        if usage.output_tokens is None:
            cost = None
        record.update(input_tokens=usage.input_tokens, cached_tokens=usage.cached_tokens,
                      output_tokens=usage.output_tokens, reasoning_tokens=usage.reasoning_tokens,
                      cost_usd=cost, seconds=round(time.monotonic() - start, 1), finish=answer.finish_reason,
                      answer=secrets.redact((answer.text or "").strip())[:60])
        if cost is None:
            stop = f"{label} 호출의 비용을 알 수 없어 멈춤"
            continue
        spent += cost
        max_output = max(max_output, usage.output_tokens)
        if spent > cap:
            stop = f"환산 비용 상한 ${cap:.2f}를 넘어 멈춤(누적 ${spent:.4f})"
    return records


def judge(records: list[dict[str, Any]]) -> dict[str, str]:
    """기록에서 판정만 뽑는다. 값이 없으면 지어내지 않고 '알 수 없음' 또는 '판정 불가'로 적는다."""
    by_call = {r["call"]: r for r in records}
    done = {k for k, r in by_call.items() if "finish" in r}
    if any("error" in r for r in records):
        errors = "실패"
    else:
        errors = "통과" if len(done) == len(CALLS) else "못 돌림"

    high, low = by_call.get("a", {}).get("reasoning_tokens"), by_call.get("c", {}).get("reasoning_tokens")
    if high is None or low is None:
        effort = "알 수 없음"
    else:
        effort = "c가 a보다 적음" if low < high else "c가 a보다 적지 않음"

    base, after = by_call.get("b", {}).get("cached_tokens"), by_call.get("c", {}).get("cached_tokens")
    if not base:
        cache = "캐시 판정 불가"
    elif after is None:
        cache = "알 수 없음"
    else:
        cache = "강도를 바꿔도 적중 유지" if after > 0 else "강도를 바꾸자 적중 0"

    if errors == "실패" or effort == "c가 a보다 적지 않음":
        verdict = "닫은 채로 둠"
    elif errors == "통과" and effort == "c가 a보다 적음":
        verdict = "열 수 있음"
    else:
        verdict = "판정 못 함"
    return {"네 호출 모두 오류 없음": errors, "low의 추론 토큰": effort, "캐시": cache, "강도 선택": verdict}


def render(records: list[dict[str, Any]], verdicts: dict[str, str]) -> str:
    def cell(value: Any) -> str:
        return "알 수 없음" if value is None else str(value).replace("\n", " ")

    keys = ("input_tokens", "cached_tokens", "output_tokens", "reasoning_tokens", "cost_usd", "seconds", "answer")
    lines = ["| 호출 | 강도 | 입력 | 캐시 적중 | 출력 | 추론 | 환산 USD | 초 | 답 |", "|---|---|---|---|---|---|---|---|---|"]
    for r in records:
        note = r.get("error") or r.get("skipped")
        values = ["-"] * (len(keys) - 1) + [("오류: " if "error" in r else "안 부름: ") + note] if note else [
            f"{r[k]:.4f}" if k == "cost_usd" and r[k] is not None else r[k] for k in keys]
        lines.append("| " + " | ".join(cell(v) for v in [r["call"], r["effort"], *values]) + " |")
    total = sum(r.get("cost_usd") or 0.0 for r in records)
    lines += ["", f"합계 환산 비용: ${total:.4f} (상한 ${CAP_USD:.2f}, 청구액 아님)", ""]
    lines += [f"- {name}: {value}" for name, value in verdicts.items()]
    return "\n".join(lines)


def show_plan(prefix: str) -> str:
    table, estimate = price_table(), estimate_tokens(prefix + QUESTION)
    per_call = projected_usd(estimate, ASSUMED_OUTPUT_TOKENS, table)
    return "\n".join([
        f"모델 {MODEL}, 호출 {len(CALLS)}번: " + ", ".join(f"{label}) {effort}" for label, effort in CALLS),
        f"고정 앞부분: {len(prefix):,}자, 추정 {estimate:,}토큰(보수적 추정. 실제 값은 a의 입력 토큰)",
        f"질문: {QUESTION}",
        f"예상 상한 비용: 호출당 ${per_call:.3f}(출력 {ASSUMED_OUTPUT_TOKENS:,}토큰, 캐시 0 가정), "
        f"합계 ${per_call * len(CALLS):.3f}. 중단 상한 ${CAP_USD:.2f}",
    ])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--run", action="store_true", help="실제 모델을 부른다(없으면 계획만 보여 준다)")
    parser.add_argument("--out", type=Path, default=None, help="결과 JSON 폴더(기본: 새 임시 폴더)")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]

    import harness  # noqa: PLC0415 - 여기서 실제 홈의 위치를 먼저 잡는다

    with tempfile.TemporaryDirectory(prefix="ohbuba-effort-home-") as home:
        saved = os.environ.get("OHBUBA_HOME")
        os.environ["OHBUBA_HOME"] = home
        try:
            prefix = build_prefix()
            print(show_plan(prefix))
            if not args.run:
                print("\n모델을 부르지 않았습니다. 실제로 부르려면 --run")
                return 0
            try:
                records = run_calls(harness.real_model(), prefix)
            except OhbubaError as exc:
                print(f"\n못 돌림: {secrets.redact(exc.format())}")
                return 2
        finally:
            if saved is None:
                os.environ.pop("OHBUBA_HOME", None)
            else:
                os.environ["OHBUBA_HOME"] = saved

    verdicts = judge(records)
    print("\n" + render(records, verdicts))
    out = args.out or Path(tempfile.mkdtemp(prefix="ohbuba-effort-out-"))
    out.mkdir(parents=True, exist_ok=True)
    (out / "result.json").write_text(json.dumps({"calls": records, "verdicts": verdicts}, ensure_ascii=False, indent=2),
                                     encoding="utf-8")
    home_dir = str(Path.home())
    print(f"\n저장: {str(out / 'result.json').replace(home_dir, '~')}")
    return 0 if verdicts["네 호출 모두 오류 없음"] == "통과" else 1


if __name__ == "__main__":
    sys.exit(main())
