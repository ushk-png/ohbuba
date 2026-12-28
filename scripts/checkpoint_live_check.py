"""F(결정 지점 점검)·G(첫 답 검증) 실모델 확인(하네스 묶음 3 L): 실제 호출은 많아야 2번.

계획만 보기(모델 호출 0, 로그인도 읽지 않음): python scripts/checkpoint_live_check.py
실제 호출(사용자의 "실행해" 뒤에만):            python scripts/checkpoint_live_check.py --run
일하는 쪽은 정해진 가짜 모델이고(같은 파일을 15번 읽고 답한다), 감독 호출 두 번만 실제 모델로 간다.
로그인은 evals/phase1과 같은 방식이다. 상태는 임시 OHBUBA_HOME에 두고 HOME은 바꾸지 않는다.
설명: reports/harness-c3/call-plan.md
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "src"), str(REPO / "evals" / "phase1"), str(REPO / "tests")]  # 이 체크아웃의 코드를 쓴다

from fakes import make_rig  # noqa: E402
from ohbuba.config import DEFAULTS, Config  # noqa: E402
from ohbuba.errors import OhbubaError  # noqa: E402
from ohbuba.kernel.work_contract import NOTICE_HEAD  # noqa: E402
from ohbuba.models.base import Model, ModelRequest, ModelResponse  # noqa: E402
from ohbuba.models.fake import text_response, tool_response  # noqa: E402
from ohbuba.safety import secrets  # noqa: E402
from ohbuba.supervisor import checkpoint_rules as rules  # noqa: E402

MAX_CALLS = 2
FAKE_INPUT_TOKENS = 30_000  # 가짜 일하는 모델이 보고하는 값(발동 문턱 $0.30을 넘기려는 것, 청구 없음)
REQUEST = "a.txt 내용을 확인해서 알려 줘"


class Split:
    """감독 호출만 실제 모델로 보낸다. 나머지는 가짜 모델."""

    def __init__(self, worker: Any, real: Model) -> None:
        self.worker, self.real, self.sent = worker, real, []

    def complete(self, request: ModelRequest) -> ModelResponse:
        if request.purpose != "supervisor":
            return self.worker.complete(request)
        if len(self.sent) >= MAX_CALLS:
            raise OhbubaError("호출 수 상한", "감독 호출은 2번까지입니다", "없음")
        self.sent.append(request)
        return self.real.complete(request)


def check(real: Model, work: Path) -> dict[str, Any]:
    """OHBUBA_HOME(임시)과 작업 폴더에서 실행 하나를 돌리고 확인 항목을 돌려준다."""
    read = lambda: tool_response(("files_read", {"path": "a.txt"}), input_tokens=FAKE_INPUT_TOKENS)  # noqa: E731
    holder: dict[str, Any] = {}

    def waited(request: ModelRequest) -> ModelResponse:  # F의 결과가 다음 호출 전에 붙도록 뒤의 감독 호출을 기다린다
        holder["kernel"]._supervision.wait(rules.TIMEOUT_SEC + 5)
        return read()

    steps = [read() for _ in range(15)] + [waited,
                                           text_response("a.txt에는 확인용 한 줄이 있습니다.", input_tokens=FAKE_INPUT_TOKENS)]
    raw = json.loads(json.dumps(DEFAULTS))
    raw["budget"]["daily_usd"] = 100  # 가짜 호출의 환산 비용이 하루 예산에 걸리지 않게(임시 홈)
    raw["limits"]["loop_max_turns"] = 100
    for name in ("checkpoint", "verify"):
        raw.setdefault("supervisor", {}).setdefault(name, {})["enabled"] = True
    rig = make_rig(work, steps, config=Config(raw))
    (rig.workspace_root / "a.txt").write_text("확인용 한 줄\n", encoding="utf-8")
    split = Split(rig.kernel._model._inner, real)
    rig.kernel._model._inner = split
    holder["kernel"] = rig.kernel
    rig.kernel.handle(REQUEST)
    rig.kernel._supervision.wait(rules.TIMEOUT_SEC + 5)  # G는 답을 보낸 뒤에 돈다
    calls = [c for c in rig.observer.rows("calls") if c["purpose"] == "supervisor"]
    events = rig.observer.rows("events")
    named = {k: [json.loads(e["detail"]) for e in events if e["kind"] == k]
             for k in ("checkpoint", "checkpoint_skipped", "verify", "verify_skipped")}
    notes = [m["content"] for m in rig.session.conversation
             if m["role"] == "user" and str(m["content"]).startswith(NOTICE_HEAD)]
    checkpoint_notes = [n for n in notes if "중간 점검" in n]
    cost = [c["cost_usd"] for c in calls]
    return {
        "감독 호출 수": len(split.sent),
        "호출 상태": [c["status"] for c in calls],
        "F 메뉴": [e["menu"] for e in named["checkpoint"]] or [e["reason"] for e in named["checkpoint_skipped"]],
        "F 출력이 고정 메뉴": bool(named["checkpoint"]) and all(e["menu"] in rules.MENU for e in named["checkpoint"]),
        "F 결과 표시": ("해당 없음(계속)" if not checkpoint_notes else
                    "참고, 사용자 요청 아님" if all("참고(사용자 요청 아님)" in n for n in checkpoint_notes) else "표시 없음"),
        "사용자 요청으로 세지 않음": rig.session.user_texts == [REQUEST],
        "G 지적 수": [e["findings"] for e in named["verify"]] or [e["reason"] for e in named["verify_skipped"]],
        "G 출력 형식": bool(named["verify"]),
        "환산 비용(USD)": None if any(c is None for c in cost) else round(sum(cost), 4),
        "비용 상한 이내": bool(cost) and all(c is not None for c in cost) and sum(cost) <= rules.MAX_MODEL_USD,
        "finish()와 응답 출력": bool(rig.sink.responses) and rig.observer.rows("runs")[-1]["status"] == "answered",
        "로그 기록 오류": [e["kind"] for e in events if e["kind"] in ("meta_error", "checkpoint_error", "verify_error")],
    }


def show_plan() -> str:
    return "\n".join([
        f"실제 호출 최대 {MAX_CALLS}번(F 1번, G 1번), 강도 {rules.EFFORT}, 합계 상한 ${rules.MAX_MODEL_USD:.2f}",
        f"입력은 호출마다 {rules.INPUT_MAX_TOKENS:,}토큰 이하 + 지시문. 도구 없음, 다시 시도 없음, 제한 {rules.TIMEOUT_SEC:.0f}초",
        "일하는 쪽은 가짜 모델이라 청구되지 않습니다.",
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

    import harness  # noqa: PLC0415 - 여기서 실제 홈의 위치를 먼저 잡는다

    with tempfile.TemporaryDirectory(prefix="ohbuba-fg-") as tmp:
        saved = os.environ.get("OHBUBA_HOME")
        os.environ["OHBUBA_HOME"] = str(Path(tmp) / "home")
        try:
            result = check(harness.real_model(), Path(tmp))
        except OhbubaError as exc:
            print(f"\n못 돌림: {secrets.redact(exc.format())}")
            return 2
        finally:
            if saved is None:
                os.environ.pop("OHBUBA_HOME", None)
            else:
                os.environ["OHBUBA_HOME"] = saved
    print()
    for name, value in result.items():
        print(f"- {name}: {value}")
    return 0 if result["호출 상태"] == ["ok", "ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
