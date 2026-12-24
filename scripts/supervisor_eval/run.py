"""확정한 자료를 차례로 호출한다. 25분 전에 멈추고, 오류가 나면 다시 시도하지 않고 멈춘다.

사용: python run.py <저장소 밖 폴더>   (폴더의 *_real.json 항목도 함께 돌린다)
처음 실행할 때 지시문과 자료의 해시를 frozen.txt에 적고, 이후 달라지면 호출하지 않는다.
"""
from __future__ import annotations

import hashlib
import json
import sys
import time
from pathlib import Path

import call
from prompt import build_messages

import ohbuba.models.xai as xai

ITEMS = Path(__file__).parent / "items"
REPEATS = 2
TIME_BOX_SEC = 21 * 60  # 마지막 호출(최대 180초)까지 25분 안


def load_items(folder: Path) -> list[dict]:
    files = [*sorted(folder.glob("*_real.json")), *sorted(ITEMS.glob("*_fake.json"))]
    return [row for f in files for row in json.loads(f.read_text(encoding="utf-8"))]


def fingerprint(items: list[dict]) -> str:
    prompts = [build_messages(c, "")[0]["content"] for c in "ABC"]
    raw = json.dumps([prompts, items], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()


def main(out: Path) -> None:
    items = load_items(out)
    frozen = out / "frozen.txt"
    mark = fingerprint(items)
    if not frozen.is_file():
        frozen.write_text(mark, encoding="utf-8")
    elif frozen.read_text(encoding="utf-8") != mark:
        sys.exit("지시문이나 자료가 바뀌었습니다. 호출하지 않았습니다.")

    raw_usage: dict = {}
    original = xai.parse_usage

    def capture(usage):  # 추론 토큰 수를 따로 기록하려고 원래 사용량을 받아 둔다
        raw_usage.clear()
        raw_usage.update(usage or {})
        return original(usage)

    xai.parse_usage = capture
    started = time.monotonic()
    log = out / "calls.jsonl"
    for repeat in range(1, REPEATS + 1):
        for item in items:
            rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.is_file() else []
            if sum(r["item"] == item["id"] for r in rows) >= repeat:
                continue
            if time.monotonic() - started > TIME_BOX_SEC:
                print(f"시간 상자에서 멈춤: {len(rows)}회 기록")
                return
            begin = time.monotonic()
            call.call_once(item["check"], item["id"], item["body"], out,
                           extra=lambda: {"seconds": round(time.monotonic() - begin, 1),  # noqa: B023
                                          "reasoning_tokens": (raw_usage.get("output_tokens_details") or {})
                                          .get("reasoning_tokens"),
                                          "total_tokens": raw_usage.get("total_tokens")})
    print("모두 끝남")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
