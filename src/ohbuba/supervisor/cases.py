"""하네스 묶음 3 K: 알림 표시와 사례 파일(~/.ohbuba/safety/cases.jsonl).

- 사례는 [실제 문제였음]을 누른 알림만이다. 한 줄에 JSON 하나이고, 필드는 아래 것뿐이다(사용자 결정).
  글자 값은 날짜와 정해진 낱말뿐이라 도구 출력, 대화 내용, 이름·경로가 들어갈 자리가 없다.
- 파일은 보호 폴더(safety/) 안이라 모델의 도구가 읽거나 바꾸지 못한다.
"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Any

from ohbuba.fileio import write_private
from ohbuba.supervisor import meta_rules

IRRELEVANT, REAL = "irrelevant", "real"
MARK_COLUMNS = {IRRELEVANT: "오탐", REAL: "실제 문제"}
SIGNALS = (*meta_rules.KINDS, "checkpoint", "verify")
BANDS = (*(name for _, name in meta_rules.INPUT_BANDS), meta_rules.LONG_BAND)
COMPACTION_KEYS = ("before_repeats", "before_blocked", "after_repeats", "after_blocked")

# 판정 입력 숫자: 이름 → (설명, 값이 없어도 되는가)
SIGNAL_FIELDS = {
    "model_calls": ("모델 호출 수", False),
    "cost_usd": ("누적 비용", True),
    "time_ratio": ("시간 한도 대비 경과 비율", True),
    "repeats": ("반복 횟수", True),
    "requirements_done": ("완료 요구사항 수", False),
    "requirements_total": ("전체 요구사항 수", False),
    "input_band": ("입력 크기 구간", True),
    "compaction": ("압축 직전·직후 반복·막힘 수", True),
    "has_plan": ("계획 유무", False),
}
FIELDS = ("number", "date", "run_id", "notice_id", "signal", *SIGNAL_FIELDS, "mark")

_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_LOCK = threading.Lock()


def path_in(home: Path) -> Path:
    return home / "safety" / "cases.jsonl"


def _count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0


def problems(case: dict[str, Any]) -> list[str]:
    """저장 형식에 어긋나는 필드 이름. 비어 있으면 저장해도 된다."""
    bad = sorted(set(case) ^ set(FIELDS))
    if bad:
        return bad
    checks = {
        "number": _count, "run_id": _count, "notice_id": _count, "model_calls": _count,
        "requirements_done": _count, "requirements_total": _count,
        "date": lambda v: isinstance(v, str) and bool(_DATE.fullmatch(v)),
        "signal": lambda v: v in SIGNALS,
        "cost_usd": _number, "time_ratio": _number, "repeats": _count,
        "input_band": lambda v: v in BANDS,
        "compaction": lambda v: isinstance(v, dict) and set(v) == set(COMPACTION_KEYS) and all(map(_count, v.values())),
        "has_plan": lambda v: isinstance(v, bool),
        "mark": lambda v: v == REAL,
    }
    return [name for name in FIELDS
            if not (case[name] is None and SIGNAL_FIELDS.get(name, ("", False))[1]) and not checks[name](case[name])]


def build(date: str, run_id: int, notice_id: int, signal: str, signals: dict[str, Any]) -> dict[str, Any]:
    """번호는 저장할 때 정한다. 알림 때 떠 둔 숫자 가운데 정해진 필드만 옮긴다."""
    return {"number": 0, "date": date, "run_id": run_id, "notice_id": notice_id, "signal": signal,
            **{name: signals.get(name) for name in SIGNAL_FIELDS}, "mark": REAL}


def upsert(cases: list[dict[str, Any]], run_id: int, notice_id: int,
           case: dict[str, Any] | None) -> list[dict[str, Any]]:
    """(실행 번호, 알림 번호)의 사례를 case로 바꾼다. None이면 지운다. 다시 저장하면 번호를 그대로 쓴다."""
    old = next((c for c in cases if (c.get("run_id"), c.get("notice_id")) == (run_id, notice_id)), None)
    rest = [c for c in cases if c is not old]
    if case is None:
        return rest
    number = old["number"] if old is not None else max((c.get("number", 0) for c in rest), default=0) + 1
    return [*rest, {**case, "number": number}]


def load(path: Path) -> list[dict[str, Any]]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def save(path: Path, run_id: int, notice_id: int, case: dict[str, Any] | None) -> None:
    if case is not None and (bad := problems(case)):
        raise ValueError(f"사례 필드가 형식에 맞지 않습니다: {', '.join(bad)}")
    with _LOCK:
        before = load(path)
        after = upsert(before, run_id, notice_id, case)
        if after == before:
            return
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private(path, "".join(json.dumps(c, ensure_ascii=False) + "\n" for c in after))
