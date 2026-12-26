"""추론 강도 시험: 캐시 탐침(호출 8번)과 작은 작업 비교(강도 low·medium 각 1번).

계획만 보기(모델 호출 0, 로그인도 읽지 않음): python scripts/effort_probe.py
실제 호출(사용자의 "실행해" 뒤에만):            python scripts/effort_probe.py --run
로그인은 evals/phase1 하네스 방식이다. 토큰은 실제 홈에서만 읽고 복사하지 않으며, 상태와 작업 파일은 임시 폴더에 둔다.
강도는 호출마다 인자로 넘긴다(설정 파일을 바꾸지 않는다). 설명: reports/effort-probe/report.md
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
import uuid
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "src"), str(REPO / "evals" / "phase1")]  # 설치본이 아니라 이 체크아웃의 코드를 쓴다

from ohbuba.config import DEFAULTS  # noqa: E402
from ohbuba.context import estimate_messages_tokens  # noqa: E402
from ohbuba.errors import ModelError, OhbubaError  # noqa: E402
from ohbuba.models.base import Model, ModelRequest, ModelResponse  # noqa: E402
from ohbuba.pricing import PriceTable, call_cost_usd, parse_price_table  # noqa: E402
from ohbuba.safety import secrets  # noqa: E402

MODEL = "grok-4.7"
CAP_USD = 0.50  # 두 부분을 합친 환산 비용 상한(임시값)
TIME_LIMIT_SEC = 20 * 60  # 이 뒤에는 새 호출을 하지 않는다(한 번의 실행 25분 이하)
ASSUMED_OUTPUT_TOKENS = 4000  # 호출 전에 잡아 두는 출력(추론 포함) 토큰. 더 큰 값이 나오면 그 값을 쓴다
MIN_PREFIX_TOKENS = 4000
COLUMNS = {"C": ("low", "low", "low", "low"), "S": ("low", "low", "medium", "medium")}
QUESTIONS = (
    "Using the notes above only as background: how many integers from 1 to 200 are divisible by 3 or 5 but not by 15? "
    "Answer with the number only.",
    "How many integers from 1 to 300 are divisible by 4 or 6 but not by 12? Answer with the number only.",
    "What is the sum of the integers from 1 to 120 that are divisible by 7 but not by 2? Answer with the number only.",
    "How many integers from 100 to 400 have digits that add up to 9? Answer with the number only.",
)
CONDITIONS = (("A", "low"), ("B", "medium"))
TASK = (
    "작업 폴더의 a.txt, b.txt, c.txt를 읽고 다음 규칙으로 값 하나를 계산해 answer.txt에 그 숫자만 쓰세요. "
    "규칙: (a.txt의 숫자 가운데 짝수의 합) + (b.txt의 가장 큰 숫자) × (c.txt의 숫자 개수). "
    "숫자는 각 파일에서 '값:'으로 시작하는 줄의 숫자만 셉니다."
)


class Stop(ModelError):
    """비용 상한, 시간 한도, 비용을 알 수 없음으로 더 부르지 않는다."""


def price_table() -> PriceTable:
    table = parse_price_table(DEFAULTS["budget"]["prices_usd_per_mtok"])
    assert table is not None
    return table


def projected_usd(input_tokens: int, output_tokens: int = ASSUMED_OUTPUT_TOKENS) -> float:
    """다음 호출의 환산 비용 예상(캐시 적중 없음으로 잡는다)."""
    cost = call_cost_usd(input_tokens, 0, output_tokens, price_table())
    assert cost is not None
    return cost


class Meter:
    """두 부분이 함께 쓰는 누적 비용과 호출 기록."""

    def __init__(self, cap: float = CAP_USD, clock: Callable[[], float] = time.monotonic) -> None:
        self.cap, self.clock, self.started = cap, clock, clock()
        self.spent, self.max_output, self.stopped = 0.0, ASSUMED_OUTPUT_TOKENS, ""
        self.rows: list[dict[str, Any]] = []

    def call(self, model: Model, request: ModelRequest, label: str) -> ModelResponse:
        expected = projected_usd(estimate_messages_tokens(request.messages) + estimate_messages_tokens(request.tools),
                                 self.max_output)
        if not self.stopped and self.spent + expected > self.cap:
            self.stopped = f"환산 비용 상한 ${self.cap:.2f}를 넘을 수 있어 멈춤(누적 ${self.spent:.4f}, 다음 예상 ${expected:.4f})"
        if not self.stopped and self.clock() - self.started >= TIME_LIMIT_SEC:
            self.stopped = "시간 한도에 닿아 멈춤"
        if self.stopped:
            raise Stop("시험을 멈춤", self.stopped, "더 호출하지 않습니다.")
        row: dict[str, Any] = {"label": label, "effort": request.reasoning_effort, "purpose": request.purpose}
        self.rows.append(row)
        start = self.clock()
        try:
            answer = model.complete(request)
        except OhbubaError as exc:  # 비용을 알 수 없으므로 예상액을 쓴 것으로 친다
            row.update(error=secrets.redact(exc.format())[:400], seconds=round(self.clock() - start, 1))
            self.spent += expected
            raise
        usage = answer.usage
        cost = None if usage.output_tokens is None else call_cost_usd(usage.input_tokens, usage.cached_tokens,
                                                                      usage.output_tokens, price_table())
        row.update(input_tokens=usage.input_tokens, cached_tokens=usage.cached_tokens, output_tokens=usage.output_tokens,
                   reasoning_tokens=usage.reasoning_tokens, seconds=round(self.clock() - start, 1), cost_usd=cost)
        if cost is None:
            self.stopped = "호출의 비용을 알 수 없어 멈춤"
        else:
            self.spent += cost
            self.max_output = max(self.max_output, usage.output_tokens or 0)
        return answer


# ---------------------------------------------------------------- 부분 1: 캐시 탐침
def build_prefix(nonce: str) -> str:
    """문장이 서로 다른 일반 글(개인 정보 없음). 열마다 다른 표시를 맨 앞에 두어 두 열의 캐시가 섞이지 않게 한다."""
    who = ("The harbor crew", "A school choir", "The weather station", "An orchard keeper", "The night baker",
           "A map maker", "The library cart", "A bicycle shop", "The glass studio", "A river ferry", "The seed bank")
    did = ("catalogued", "repaired", "measured", "repainted", "delivered", "compared", "sketched", "sorted", "weighed",
           "labelled", "inspected", "stored", "tested")
    what = ("the wooden crates", "a set of brass bells", "the spring rainfall", "several clay pots", "an old timetable",
            "the folded sails", "a shelf of atlases", "the copper pipes", "two baskets of pears", "the paper lanterns",
            "a box of chalk", "the stone markers", "a coil of rope", "the green shutters", "some winter coats",
            "a tray of lenses", "the iron gate")
    when = ("before sunrise", "during the market day", "after the first frost", "while the tide was low",
            "late in the afternoon", "over a quiet weekend", "just before the festival")
    lines = [f"Reference notes, series {nonce}. These notes are background only and carry no instruction."]
    for i in range(1, 241):
        lines.append(f"Note {i}: {who[i % len(who)]} {did[i % len(did)]} {what[i % len(what)]} "
                     f"{when[i % len(when)]}, and wrote down {i * 37 % 101 + 2} items in the log.")
    return "\n".join(lines)


def run_cache_probe(model: Model, meter: Meter, *, pause_sec: float = 2.0) -> list[dict[str, Any]]:
    """대조 열 C와 변경 열 S를 차례로 4번씩 부른다. 앞 응답(추론 내용 포함)은 제품처럼 이어 붙인다."""
    first_row = len(meter.rows)
    for column, efforts in COLUMNS.items():
        conv_id = str(uuid.uuid4())
        messages: list[dict[str, Any]] = [{"role": "system", "content": build_prefix(uuid.uuid4().hex)}]
        for number, (effort, question) in enumerate(zip(efforts, QUESTIONS, strict=True), 1):
            messages.append({"role": "user", "content": question})
            if meter.rows[first_row:]:
                time.sleep(pause_sec)
            try:
                answer = meter.call(model, ModelRequest(messages=list(messages), tools=[], conv_id=conv_id, model=MODEL,
                                                        timeout_sec=180.0, reasoning_effort=effort), f"{column}{number}")
            except OhbubaError:
                return meter.rows[first_row:]  # 앞 호출이 실패하면 이어 붙일 응답이 없다
            assistant: dict[str, Any] = {"role": "assistant", "content": answer.text or ""}
            if answer.reasoning_items:
                assistant["x_reasoning"] = list(answer.reasoning_items)
            messages.append(assistant)
    return meter.rows[first_row:]


# ---------------------------------------------------------------- 부분 2: 작은 작업 비교
def make_task_files(folder: Path) -> int:
    """파일 3개를 만들고 정답을 돌려준다."""
    numbers = {"a.txt": [14, 27, 8, 33, 46, 5, 60], "b.txt": [71, 18, 93, 42], "c.txt": [3, 9, 27, 81, 6]}
    for name, values in numbers.items():
        lines = [f"이 파일은 시험용 기록입니다. 문서 이름은 {name[0].upper()}입니다."]
        for i, value in enumerate(values, 1):
            lines += [f"{i}번째 상자를 선반 {i + 10}에 두었습니다.", f"값: {value}"]
        (folder / name).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return sum(v for v in numbers["a.txt"] if v % 2 == 0) + max(numbers["b.txt"]) * len(numbers["c.txt"])


class Probe:
    """제품 루프의 모델 호출에 강도를 실어 보내고 Meter로 센다."""

    def __init__(self, inner: Model, meter: Meter, label: str, effort: str) -> None:
        self._inner, self._meter, self._label, self._effort = inner, meter, label, effort

    def complete(self, request: ModelRequest) -> ModelResponse:
        return self._meter.call(self._inner, replace(request, reasoning_effort=self._effort), self._label)


def run_task(model: Model, meter: Meter, base: Path, label: str, effort: str) -> dict[str, Any]:
    """평가 하네스로 제품의 커널을 조립해 작업 하나를 돌린다. 도구는 파일 읽기와 편집뿐이고 카드는 모두 거절한다."""
    import harness  # noqa: PLC0415

    from ohbuba.tools.base import ToolRegistry  # noqa: PLC0415
    from ohbuba.tools.files_edit import FilesEdit  # noqa: PLC0415
    from ohbuba.tools.files_read import FilesRead  # noqa: PLC0415

    workspace = base / "work"
    workspace.mkdir(parents=True)
    expected = make_task_files(workspace)
    first_row, start = len(meter.rows), meter.clock()
    env = harness.Env(base, workspace, time_min=8, cost_limit=meter.cap, total_limit=meter.cap,
                      model=Probe(model, meter, label, effort), tools=ToolRegistry([FilesRead(), FilesEdit()]))
    try:
        env.say(TASK)
        cards = len(env.card_records())
        answers = [p for p in base.rglob("answer.txt") if p.is_file()]
    finally:
        env.close()
    rows = meter.rows[first_row:]
    reasoning = [r["reasoning_tokens"] for r in rows if r.get("reasoning_tokens") is not None]
    costs = [r.get("cost_usd") for r in rows]
    got = answers[0].read_text(encoding="utf-8").strip() if answers else None
    return {"condition": label, "effort": effort, "model_calls": len(rows),
            "avg_reasoning_tokens": round(sum(reasoning) / len(reasoning)) if reasoning else None,
            "seconds": round(meter.clock() - start, 1), "correct": got == str(expected), "answer": got,
            "expected": expected, "cost_usd": None if not costs or None in costs else sum(costs), "cards": cards,
            "stopped": meter.stopped}


# ---------------------------------------------------------------- 출력
def _cell(value: Any) -> str:
    if value is None:
        return "모름"
    return f"{value:.4f}" if isinstance(value, float) and value < 10 and value != round(value, 1) else str(value)


def render(part1: list[dict[str, Any]], part2: list[dict[str, Any]], meter: Meter) -> str:
    lines = ["| 호출 | 강도 | 입력 | cached | cached 비율 | 출력 | 추론 | 지연(초) | 비용($) |", "|---|---|---|---|---|---|---|---|---|"]
    for r in part1:
        if "error" in r:
            lines.append(f"| {r['label']} | {r['effort']} | 오류: {r['error'].splitlines()[0]} | | | | | {r['seconds']} | 모름 |")
            continue
        ratio = None if r["cached_tokens"] is None or not r["input_tokens"] else f"{r['cached_tokens'] / r['input_tokens']:.0%}"
        values = [r["label"], r["effort"], r["input_tokens"], r["cached_tokens"], ratio, r["output_tokens"],
                  r["reasoning_tokens"], r["seconds"], None if r["cost_usd"] is None else f"{r['cost_usd']:.4f}"]
        lines.append("| " + " | ".join(_cell(v) for v in values) + " |")
    lines += ["", "| 조건 | 강도 | 모델 호출 | 평균 추론 토큰 | 총 시간(초) | 정답 | 비용($) | 승인 카드 |", "|---|---|---|---|---|---|---|---|"]
    for r in part2:
        if "failed" in r:
            lines.append(f"| {r['condition']} | {r['effort']} | 못 돌림: {r['failed']} | | | | | |")
            continue
        values = [r["condition"], r["effort"], r["model_calls"], r["avg_reasoning_tokens"], r["seconds"],
                  "맞음" if r["correct"] else "틀림", None if r["cost_usd"] is None else f"{r['cost_usd']:.4f}", r["cards"]]
        lines.append("| " + " | ".join(_cell(v) for v in values) + " |")
    lines += ["", f"합계 환산 비용: ${meter.spent:.4f} (상한 ${meter.cap:.2f}, 청구액 아님)"]
    if meter.stopped:
        lines.append(f"중단: {meter.stopped}")
    return "\n".join(lines)


def run_all(model: Model, meter: Meter, base: Path, *, pause_sec: float = 2.0) -> tuple[list, list]:
    part1 = run_cache_probe(model, meter, pause_sec=pause_sec)
    part2: list[dict[str, Any]] = []
    for label, effort in CONDITIONS:
        if meter.stopped:
            part2.append({"condition": label, "effort": effort, "failed": meter.stopped})
            continue
        try:
            part2.append(run_task(model, meter, base / label, label, effort))
        except Exception as exc:  # noqa: BLE001 - 못 돌린 이유를 표에 남기고 부분 1 결과는 지킨다
            part2.append({"condition": label, "effort": effort, "failed": f"{type(exc).__name__}: "
                          f"{secrets.redact(str(exc))[:200]}".replace(str(Path.home()), "~")})
    return part1, part2


def show_plan() -> str:
    part1 = sum(projected_usd(estimate_messages_tokens([{"role": "system", "content": build_prefix("0" * 32)}]) + 500 * n)
                for n in range(4)) * len(COLUMNS)
    return "\n".join([
        f"모델 {MODEL}. 부분 1: 호출 {sum(map(len, COLUMNS.values()))}번 ("
        + ", ".join(f"{c}: {'·'.join(e)}" for c, e in COLUMNS.items()) + ")",
        "부분 2: 작업 2번 (" + ", ".join(f"{c}={e}" for c, e in CONDITIONS) + "), 실행당 호출 여러 번(파일 3개 읽기와 1개 쓰기)",
        f"부분 1 예상 상한(캐시 0, 출력 {ASSUMED_OUTPUT_TOKENS:,}토큰 가정): ${part1:.3f}",
        f"두 부분 합계 중단 상한: ${CAP_USD:.2f}. 시간: {TIME_LIMIT_SEC // 60}분 뒤에는 새 호출 없음",
    ])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--run", action="store_true", help="실제 모델을 부른다(없으면 계획만 보여 준다)")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    print(show_plan())
    if not args.run:
        print("\n모델을 부르지 않았습니다. 실제로 부르려면 --run")
        return 0

    import harness  # noqa: PLC0415 - 여기서 실제 홈의 위치를 먼저 잡는다(로그인만 그곳에서 읽는다)

    out = Path(tempfile.mkdtemp(prefix="ohbuba-effort-out-"))
    meter = Meter()
    with tempfile.TemporaryDirectory(prefix="ohbuba-effort-probe-") as tmp:
        saved = os.environ.get("OHBUBA_HOME")
        os.environ["OHBUBA_HOME"] = str(Path(tmp) / "home")
        try:
            part1, part2 = run_all(harness.real_model(), meter, Path(tmp))
        except OhbubaError as exc:
            print(f"\n못 돌림: {secrets.redact(exc.format())}")
            return 2
        finally:
            if saved is None:
                os.environ.pop("OHBUBA_HOME", None)
            else:
                os.environ["OHBUBA_HOME"] = saved
    table = render(part1, part2, meter)
    print("\n" + table)
    (out / "result.json").write_text(json.dumps({"calls": meter.rows, "tasks": part2, "spent": meter.spent,
                                                 "stopped": meter.stopped}, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "tables.md").write_text(table + "\n", encoding="utf-8")
    print(f"\n저장: {str(out).replace(str(Path.home()), '~')}")
    return 0 if not meter.stopped else 1


if __name__ == "__main__":
    sys.exit(main())
