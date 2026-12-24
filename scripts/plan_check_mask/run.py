"""2F-40 실모델 확인: 가려진 입력으로 감독관을 부르고 지적을 판정한다. 호출은 최대 6회, 환산 $0.2.

사용: python run.py <기록 폴더(저장소 밖)> [--diagnostic]
인증은 제품의 저장된 로그인을 읽는 방식(XaiModel.from_oauth)이며 자격 증명 파일은 열거나 출력하지 않는다.
상태 기록(state.db)은 만들지 않는다. 환산액은 저장소 가격표 계산이며 청구액이 아니다.
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

from mask_fixtures import CASES, DIAGNOSTIC, MAX_CALLS, MAX_USD
from mask_score import score

from ohbuba.config import DEFAULTS
from ohbuba.models.base import ModelRequest
from ohbuba.models.xai import XaiModel
from ohbuba.pricing import call_cost_usd, parse_price_table
from ohbuba.supervisor import plan_check


def main(out_dir: Path, cases=CASES) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    log = out_dir / "calls.jsonl"
    table = parse_price_table(DEFAULTS["budget"]["prices_usd_per_mtok"])
    prompt = (Path(plan_check.__file__).parents[1] / "prompts" / "plan_check.md").read_text(encoding="utf-8")
    model = XaiModel.from_oauth()
    spent, calls = 0.0, 0
    for name, request, reqs, steps, expected in cases:
        if calls >= MAX_CALLS or spent >= MAX_USD:
            sys.exit(f"상한에 닿았습니다: {calls}회, 환산 ${spent:.4f}")
        prepared = plan_check.prepare_input(request, reqs, steps)
        response = model.complete(ModelRequest(
            messages=[{"role": "system", "content": prompt}, {"role": "user", "content": prepared.body}],
            tools=[], conv_id=str(uuid.uuid4()), model=DEFAULTS["model"]["name"], purpose=plan_check.PURPOSE, timeout_sec=180))
        usage = response.usage
        cost = call_cost_usd(usage.input_tokens, usage.cached_tokens, usage.output_tokens, table) if table else None
        calls += 1
        spent += cost or 0.0
        parsed = plan_check.parse_findings(response.text or "", prepared.request, [n for n, _ in reqs])
        found, dropped = parsed if parsed else ([], -1)
        row = {"case": name, "counts": prepared.counts, "in": usage.input_tokens, "out": usage.output_tokens,
               "usd": cost, "dropped": dropped, "parsed": parsed is not None,
               "findings": [{"kind": f.kind, "number": f.number, "quote": f.quote} for f in found],
               "score": score(found, expected)}
        with log.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(name, row["score"], f"in={usage.input_tokens} out={usage.output_tokens} usd={cost}", flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]), DIAGNOSTIC if "--diagnostic" in sys.argv else CASES)
