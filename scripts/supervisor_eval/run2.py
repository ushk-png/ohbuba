"""2F-38 호출: 묶음 1(옛 지시문, 새 대조군)과 묶음 2(인용 필수 지시문, 전체)를 2회씩.

사용: python run2.py <저장소 밖 폴더>   (폴더의 A_real.json을 함께 쓴다)
상한 60회 또는 환산 $1. 지시문·자료·판정 코드의 해시를 처음에 적고 달라지면 호출하지 않는다. 오류는 다시 시도하지 않는다.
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

HERE = Path(__file__).parent
MAX_CALLS = 60
MAX_USD = 1.0
REPEATS = 2
TIME_BOX_SEC = 21 * 60  # 마지막 호출(최대 180초)까지 25분 안


def plan_calls(folder: Path) -> list[tuple[str, dict]]:
    """(지시문 키, 항목) 한 바퀴분."""
    def read(path: Path) -> list[dict]:
        return json.loads(path.read_text(encoding="utf-8"))

    clean = read(HERE / "items" / "A2_clean.json")
    everything = [*read(folder / "A_real.json"), *read(HERE / "items" / "A_fake.json"), *clean]
    return [("A", row) for row in clean] + [("A-quote", row) for row in everything]


def fingerprint(calls: list[tuple[str, dict]]) -> str:
    prompts = [build_messages(c, "")[0]["content"] for c in ("A", "A-quote")]
    code = [(HERE / name).read_text(encoding="utf-8") for name in ("verify.py", "score.py")]
    raw = json.dumps([prompts, code, calls], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()


def main(out: Path) -> None:
    calls = plan_calls(out)
    frozen = out / "frozen.txt"
    mark = fingerprint(calls)
    if not frozen.is_file():
        frozen.write_text(mark, encoding="utf-8")
    elif frozen.read_text(encoding="utf-8") != mark:
        sys.exit("지시문, 자료, 판정 코드가 바뀌었습니다. 호출하지 않았습니다.")

    raw_usage: dict = {}
    original = xai.parse_usage

    def capture(usage):
        raw_usage.clear()
        raw_usage.update(usage or {})
        return original(usage)

    xai.parse_usage = capture
    started = time.monotonic()
    log = out / "calls.jsonl"
    for repeat in range(1, REPEATS + 1):
        for key, row in calls:
            done = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.is_file() else []
            if sum(r["item"] == row["id"] and r["check"] == key for r in done) >= repeat:
                continue
            if len(done) >= MAX_CALLS or sum(r["converted_usd"] or 0 for r in done) >= MAX_USD:
                sys.exit(f"상한에 닿았습니다: {len(done)}회")
            if time.monotonic() - started > TIME_BOX_SEC:
                print(f"시간 상자에서 멈춤: {len(done)}회 기록")
                return
            begin = time.monotonic()
            call.call_once(key, row["id"], row["body"], out,
                           extra=lambda: {"seconds": round(time.monotonic() - begin, 1),  # noqa: B023
                                          "reasoning_tokens": (raw_usage.get("output_tokens_details") or {})
                                          .get("reasoning_tokens")})
    print("모두 끝남")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
