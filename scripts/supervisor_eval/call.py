"""점검 입력 하나를 모델에 한 번 보내고 판정과 실제 사용량을 저장소 밖에 기록한다.

사용: python call.py <점검 A|B|C> <입력 파일> <기록 폴더(저장소 밖)>
상한: 환산 $4 또는 150회 중 먼저 닿는 쪽. 환산액은 저장소 가격표 계산이며 청구액이 아니다.
"""
from __future__ import annotations

import json
import re
import sys
import uuid
from pathlib import Path

from prompt import build_messages

from ohbuba.config import DEFAULTS
from ohbuba.models.base import ModelRequest
from ohbuba.models.xai import XaiModel
from ohbuba.safety.secrets import redact

MAX_CALLS = 150
MAX_USD = 4.0
MAX_INPUT_CHARS = 8000  # 약 4k 토큰(설계서 5절)
FORBIDDEN = re.compile(r"(/Users/|/home/|[A-Za-z]:\\Users\\|[\w.+-]+@[\w-]+\.[A-Za-z]{2,})")


def converted_usd(usage) -> float | None:
    """저장소 가격표 환산(청구액 아님). 토큰이 보고되지 않으면 None."""
    if usage.input_tokens is None or usage.output_tokens is None:
        return None
    price = DEFAULTS["budget"]["prices_usd_per_mtok"]["default"]
    cached = usage.cached_tokens or 0
    return ((usage.input_tokens - cached) * price["input"] + cached * price["cached_input"]
            + usage.output_tokens * price["output"]) / 1_000_000


def call_once(check: str, item: str, body: str, out_dir: Path, extra=lambda: {}) -> None:
    if redact(body) != body or FORBIDDEN.search(body) or len(body) > MAX_INPUT_CHARS:
        sys.exit("입력에 비밀·홈 경로·이메일 형태가 있거나 너무 깁니다. 호출하지 않았습니다.")
    log = out_dir / "calls.jsonl"
    done = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.is_file() else []
    spent = sum(row["converted_usd"] or 0 for row in done)
    if len(done) >= MAX_CALLS or spent >= MAX_USD:
        sys.exit(f"상한에 닿았습니다: {len(done)}회, 환산 ${spent:.4f}")
    model_name = DEFAULTS["model"]["name"]
    response = XaiModel.from_oauth().complete(ModelRequest(
        messages=build_messages(check, body), tools=[], conv_id=str(uuid.uuid4()), model=model_name, timeout_sec=180))
    usage = response.usage
    row = {"check": check, "item": item, "model": model_name, "input_chars": len(body),
           "input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens,
           "cached_tokens": usage.cached_tokens, "converted_usd": converted_usd(usage),
           "answer": redact(response.text or ""), **extra()}
    with log.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"{len(done) + 1} {item} {row.get('seconds')}s in={usage.input_tokens} out={usage.output_tokens}", flush=True)


if __name__ == "__main__":
    source = Path(sys.argv[2])
    call_once(sys.argv[1], source.stem, source.read_text(encoding="utf-8"), Path(sys.argv[3]))
