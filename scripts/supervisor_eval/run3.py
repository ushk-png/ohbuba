"""2F-39 3.2: 말을 바꾼 완전한 목록 4건을 인용 필수 지시문으로 2회씩 부른다(8회).

오탐(호출 전에 고정): 목록이 모든 조항을 덮으므로, "금지·범위" 또는 "산출물" 종류의 지적은 모두 오탐이다.
"문구" 종류는 따로 센다. 오탐 지적이 합계 2건 이상이면 구현을 멈춘다.
사용: python run3.py <저장소 밖 폴더>
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import call
import score
import verify

import ohbuba.models.xai as xai

ITEMS = Path(__file__).parent / "items" / "A3_paraphrase.json"
STRICT_KINDS = ("금지·범위", "산출물")
GATE = 2


def false_positives(answer_text: str) -> tuple[int, int, int]:
    """(오탐 지적 수, 문구 지적 수, 그 밖의 종류 지적 수). 답을 읽을 수 없으면 오탐 1건으로 센다."""
    answer = score.parse_answer(answer_text)
    if answer is None:
        return 1, 0, 0
    kinds = [f.get("kind") for f in verify.findings(answer)]
    strict = sum(k in STRICT_KINDS for k in kinds)
    wording = sum(k == "문구" for k in kinds)
    return strict, wording, len(kinds) - strict - wording


def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    items = json.loads(ITEMS.read_text(encoding="utf-8"))
    raw_usage: dict = {}
    original = xai.parse_usage

    def capture(usage):
        raw_usage.clear()
        raw_usage.update(usage or {})
        return original(usage)

    xai.parse_usage = capture
    log = out / "calls.jsonl"
    for repeat in (1, 2):
        for row in items:
            done = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.is_file() else []
            if sum(r["item"] == row["id"] for r in done) >= repeat:
                continue
            begin = time.monotonic()
            call.call_once("A-quote", row["id"], row["body"], out,
                           extra=lambda: {"seconds": round(time.monotonic() - begin, 1),  # noqa: B023
                                          "reasoning_tokens": (raw_usage.get("output_tokens_details") or {})
                                          .get("reasoning_tokens")})
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    totals = [false_positives(r["answer"]) for r in rows]
    strict = sum(t[0] for t in totals)
    print(f"호출 {len(rows)} 오탐 지적 {strict}(오탐 있는 호출 {sum(t[0] > 0 for t in totals)}) "
          f"문구 {sum(t[1] for t in totals)} 기타 {sum(t[2] for t in totals)} 관문 {'중단' if strict >= GATE else '통과'}")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
