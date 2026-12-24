"""2F-41 실모델 확인: 2F-40의 고정 자료 5건을 새 호출로 다시 판정하고, **보이는 지적**만 채점한다. 호출 최대 8회, 환산 $0.2.

사용: python filter_run.py <기록 폴더(저장소 밖)>
인증은 제품의 저장된 로그인 읽기(XaiModel.from_oauth)이며 자격 증명 파일은 열거나 출력하지 않는다. 상태 기록은 만들지 않는다.
환산액은 저장소 가격표 계산이며 청구액이 아니다.
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "plan_check_mask"))

from filter_score import score_dropped, score_full
from mask_fixtures import CASES, DIAGNOSTIC

from ohbuba.config import DEFAULTS
from ohbuba.models.base import ModelRequest
from ohbuba.models.xai import XaiModel
from ohbuba.pricing import call_cost_usd, parse_price_table
from ohbuba.supervisor import plan_check

MAX_CALLS = 8
MAX_USD = 0.2
ORDER = ["R1-full", "R2-full", "R1-plain-full", "R1-dropped", "R2-dropped"]


def main(out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    by_name = {case[0]: case for case in [*CASES, *DIAGNOSTIC]}
    table = parse_price_table(DEFAULTS["budget"]["prices_usd_per_mtok"])
    prompt = (Path(plan_check.__file__).parents[1] / "prompts" / "plan_check.md").read_text(encoding="utf-8")
    model = XaiModel.from_oauth()
    spent, calls = 0.0, 0
    for name in ORDER:
        _, request, reqs, steps, expected = by_name[name]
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
        visible = plan_check.pick_shown(found)
        result = score_full(name, visible) if expected is None else score_dropped(name, visible, expected)
        row = {"case": name, "in": usage.input_tokens, "out": usage.output_tokens, "usd": cost, "parsed": parsed is not None,
               "n": len(found) + max(dropped, 0), "dropped": dropped, "shown": len(visible), **plan_check.hidden_counts(found),
               "visible": [{"kind": f.kind, "quote": f.quote} for f in visible], "score": result}
        with (out_dir / "calls.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(name, result, f"shown={len(visible)} in={usage.input_tokens} out={usage.output_tokens} usd={cost}", flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
