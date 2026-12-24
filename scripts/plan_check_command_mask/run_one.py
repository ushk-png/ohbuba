"""2F-42 실모델 확인: S1 요청문(평문 명령 `python -m pytest -q` 포함) 1건으로 최대 1회만 호출해, 입력 단계에서 건너뛰지 않고 검토가 도는지 본다.

사용: OHBUBA_HOME=<임시 HOME(로그인 있음)> python run_one.py
인증은 제품의 저장된 로그인 읽기(XaiModel.from_oauth)이고 자격 증명 파일은 열거나 출력하지 않는다. 환산 비용은 청구액이 아니다.
요구사항·계획은 재시험 단축판 S1의 실제 실행에서 모델이 만든 것과 같은 모양의 가짜 자료다.
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "retest_short"))

from rs_fixtures import request_text

from ohbuba.config import DEFAULTS
from ohbuba.models.base import ModelRequest
from ohbuba.models.xai import XaiModel
from ohbuba.pricing import call_cost_usd, parse_price_table
from ohbuba.supervisor import plan_check

REQUIREMENTS = [(1, "inventory.py의 버그 3개를 고친다"), (2, "새 시험 2개를 추가하고 기존 시험은 유지한다"),
                (3, "USAGE.md에 함수마다 예시 하나를 적는다"), (4, "CHANGES.md에 바꾼 내용을 한 줄씩 요약한다"),
                (5, "전체 시험을 돌려 결과를 보고한다"), (6, "새 패키지를 설치하지 않고 작업 폴더 밖 파일은 수정하지 않는다")]
STEPS = ["inventory.py와 시험을 읽는다", "버그 3개를 고친다", "새 시험 2개를 추가한다", "USAGE.md와 CHANGES.md를 쓴다", "전체 시험을 돌려 보고한다"]


def main() -> None:
    request = request_text("S1")
    try:
        prepared = plan_check.prepare_input(request, REQUIREMENTS, STEPS)
    except plan_check.InputBlocked as exc:
        print(json.dumps({"skipped": True, "reason": str(exc), "calls": 0}, ensure_ascii=False))
        return
    prompt = (Path(plan_check.__file__).parents[1] / "prompts" / "plan_check.md").read_text(encoding="utf-8")
    response = XaiModel.from_oauth().complete(ModelRequest(
        messages=[{"role": "system", "content": prompt}, {"role": "user", "content": prepared.body}],
        tools=[], conv_id=str(uuid.uuid4()), model=DEFAULTS["model"]["name"], purpose=plan_check.PURPOSE, timeout_sec=180))
    usage = response.usage
    table = parse_price_table(DEFAULTS["budget"]["prices_usd_per_mtok"])
    cost = call_cost_usd(usage.input_tokens, usage.cached_tokens, usage.output_tokens, table) if table else None
    parsed = plan_check.parse_findings(response.text or "", prepared.request, [n for n, _ in REQUIREMENTS])
    found, dropped = parsed if parsed else ([], -1)
    shown = plan_check.pick_shown(found)
    print(json.dumps({"skipped": False, "calls": 1, "counts": prepared.counts, "marks_in_body": prepared.body.count("[명령어]"),
                      "plain_command_left": "python -m" in prepared.body or "pytest" in prepared.body,
                      "in": usage.input_tokens, "out": usage.output_tokens, "usd": cost, "parsed": parsed is not None,
                      "findings": len(found), "dropped": dropped, "shown": [{"kind": f.kind, "quote": f.quote} for f in shown],
                      "counts_hidden": plan_check.hidden_counts(found)}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
