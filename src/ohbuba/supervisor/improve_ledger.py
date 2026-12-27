"""감독관 개선 11-1: 개선 후보 적립과 개선 장부(감독관 설계서 Rev 1.21 11절). 모델 호출이 없다.

- 후보 신호 파일 `safety/improve_signals.jsonl`: 실행이 끝날 때 코드가 (날짜, 실행 번호, 신호 종류)만 남긴다.
  대화 내용, 도구 이름·인자, 이름·경로가 들어갈 자리가 없다(사례 파일과 같은 규칙).
- 개선 장부 `safety/improve_ledger.jsonl`: 승인한 제안 한 건이 한 줄(쓰는 곳은 11-2의 [적용]).
- 두 파일 모두 보호 폴더 안이라 모델의 도구가 읽거나 바꾸지 못한다.
"""

from __future__ import annotations

import contextlib
import json
import re
import threading
from collections.abc import Iterable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from ohbuba.config import ohbuba_home
from ohbuba.fileio import write_private
from ohbuba.supervisor import cases, meta_rules

CARD_DENIED, USER_STOP = "card_denied", "user_stop"
USER_KINDS = (CARD_DENIED, USER_STOP)
KINDS = (*cases.SIGNALS, *USER_KINDS)
NAMES = {
    meta_rules.SAME_CALL: "같은 호출 반복", meta_rules.SAME_ERROR: "같은 오류 반복",
    meta_rules.PLAN_STALL: "계획 항목 정체", meta_rules.NO_PROGRESS: "진척 부진",
    meta_rules.COMPACTION: "압축 품질 의심", meta_rules.EVIDENCE: "완료 근거 불일치",
    "checkpoint": "중간 점검", "verify": "답 검증", CARD_DENIED: "승인 카드 거절", USER_STOP: "직접 중지",
}
USER, CODE = "user", "code"

CODE_MIN_RUNS = 3  # 코드 신호는 서로 다른 실행 이만큼에서 반복돼야 후보
USER_MIN_RUNS = 1  # 사용자 신호는 1건이면 후보
TOP = 3

# 감사 기록 거부 줄 가운데 사용자가 직접 거절·중지한 것(safety/gate.py의 문구)
_USER_DENIAL = ("사용자가 ", "자동 모드: 고위험 작업이 많아 멈췄고 사용자가")
_NOT_DENIAL = "사용자가 카드의 다른 선택지"  # 다른 버튼을 고른 것이라 거절이 아니다
_BATCH_DENIAL = "사용자가 묶음 카드를 거절"  # 예전 문구(시간 만료도 같았다)라 만료가 있었던 실행에서는 세지 않는다. 지금은 "사용자가 거절함(묶음 카드"

_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_LOCK = threading.Lock()


def signals_path(home: Path) -> Path:
    return home / "safety" / "improve_signals.jsonl"


def ledger_path(home: Path) -> Path:
    return home / "safety" / "improve_ledger.jsonl"


def load(path: Path) -> list[dict[str, Any]]:
    """JSON 줄 파일. 없으면 빈 목록, 깨진 줄은 건너뛴다."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return []
    rows: list[dict[str, Any]] = []
    for line in text.splitlines():
        with contextlib.suppress(ValueError):
            row = json.loads(line)
            if isinstance(row, dict):
                rows.append(row)
    return rows


def write_rows(path: Path, rows: Iterable[dict[str, Any]]) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_private(path, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


# ---------------------------------------------------------------- 수집
def _detail(text: Any) -> dict[str, Any]:
    with contextlib.suppress(ValueError, TypeError):
        data = json.loads(text)
        if isinstance(data, dict):
            return data
    return {}


def signals_of(run_id: int, date: str, events: Sequence[tuple[str, str]], denials: Sequence[str],
               status: str) -> list[dict[str, Any]]:
    """실행 하나의 기록(이벤트 (종류, 내용), 거부 줄의 글, 끝 상태)에서 후보 신호. 종류마다 한 줄."""
    found: list[str] = []
    for kind, detail in events:
        data = _detail(detail)
        if kind in ("meta_signal", "meta_card") and data.get("kind") in cases.SIGNALS:
            found.append(data["kind"])
        elif kind == "stop_reason" and data.get("code") == "user_stop":
            found.append(USER_STOP)
    if status == "interrupted":
        found.append(USER_STOP)
    timed_out = any(kind == "approval_timeout" for kind, _ in events)
    if any(d.startswith(_USER_DENIAL) and not d.startswith(_NOT_DENIAL)
           and not (timed_out and d.startswith(_BATCH_DENIAL)) for d in denials):
        found.append(CARD_DENIED)
    return [{"date": date, "run_id": run_id, "kind": kind} for kind in dict.fromkeys(found)]


def signal_problems(row: dict[str, Any]) -> list[str]:
    if set(row) != {"date", "run_id", "kind"}:
        return ["fields"]
    bad = []
    if not (isinstance(row["date"], str) and _DATE.fullmatch(row["date"])):
        bad.append("date")
    if not (type(row["run_id"]) is int and row["run_id"] >= 0):
        bad.append("run_id")
    if row["kind"] not in KINDS:
        bad.append("kind")
    return bad


def add_signals(path: Path, run_id: int, rows: Sequence[dict[str, Any]]) -> None:
    """실행 하나의 신호를 바꿔 쓴다(같은 실행을 두 번 적립해도 줄이 늘지 않는다)."""
    for row in rows:
        if bad := signal_problems(row):
            raise ValueError(f"후보 신호 형식이 맞지 않습니다: {', '.join(bad)}")
    with _LOCK:
        before = load(path)
        after = [r for r in before if r.get("run_id") != run_id] + list(rows)
        if after != before:
            write_rows(path, after)


def record_run(kernel: Any, run_id: int) -> None:
    """실행이 끝난 뒤 커널이 부른다. 여기서 난 오류는 작업에 영향을 주지 않는다."""
    try:
        observer = kernel._observer
        events = [(e["kind"], e["detail"]) for e in observer.rows("events", run_id=run_id)]
        runs = observer.rows("runs", id=run_id)
        if not runs:
            return
        date = datetime.fromtimestamp(runs[0]["started_at"]).strftime("%Y-%m-%d")
        rows = signals_of(run_id, date, events, kernel._audit.denial_details(run_id), runs[0]["status"])
        add_signals(signals_path(ohbuba_home()), run_id, rows)
    except Exception as exc:  # noqa: BLE001
        with contextlib.suppress(Exception):
            kernel._observer.note_event(run_id, "improve_error", type(exc).__name__)


# ---------------------------------------------------------------- 묶기
def group(signals: Sequence[dict[str, Any]], real_cases: Sequence[dict[str, Any]] = (),
          irrelevant: Iterable[tuple[int, str]] = (), top: int = TOP) -> list[dict[str, Any]]:
    """신호를 종류별 후보로 묶어 상위 것만 돌려준다.

    사용자 신호(카드 거절, 직접 중지, [실제 문제였음] 사례)가 있는 종류는 1건이면, 코드 신호만 있으면 서로 다른 실행
    3건이면 후보다. [무관함]을 누른 (실행, 종류)는 세지 않는다. 순서: 사용자 신호, 실행 수, 최근 날짜.
    """
    skip = set(irrelevant)
    found: dict[str, dict[int, str]] = {}  # 종류 → 실행 번호 → 날짜
    confirmed: dict[str, int] = {}
    for row in real_cases:
        kind, run_id = row.get("signal"), row.get("run_id")
        if kind in KINDS and type(run_id) is int:
            found.setdefault(kind, {})[run_id] = str(row.get("date", ""))
            confirmed[kind] = confirmed.get(kind, 0) + 1
    for row in signals:
        if signal_problems(row) or (row["run_id"], row["kind"]) in skip:
            continue
        found.setdefault(row["kind"], {})[row["run_id"]] = row["date"]
    out = []
    for kind, runs in found.items():
        source = USER if kind in USER_KINDS or kind in confirmed else CODE
        if len(runs) >= (USER_MIN_RUNS if source == USER else CODE_MIN_RUNS):
            out.append({"kind": kind, "name": NAMES[kind], "source": source, "runs": sorted(runs),
                        "real_cases": confirmed.get(kind, 0), "last_date": max(runs.values())})
    out.sort(key=lambda c: (c["source"] == USER, len(c["runs"]), c["last_date"], c["kind"]), reverse=True)
    return out[:top]


def candidates(home: Path, irrelevant: Iterable[tuple[int, str]] = ()) -> list[dict[str, Any]]:
    return group(load(signals_path(home)), cases.load(cases.path_in(home)), irrelevant)


# ---------------------------------------------------------------- 효과 판정과 장부
EFFECT_RUNS = 3  # 적용 뒤 이만큼 쌓여야 판정한다
KEEP, NO_EFFECT, SIDE_EFFECT, UNDECIDED = "유지", "효과 없음", "부작용 의심", "판정 불가"
VERDICTS = (KEEP, NO_EFFECT, SIDE_EFFECT, UNDECIDED)


def _gain(metric: dict[str, Any], after: Sequence[float]) -> float:
    """좋아진 쪽이 양수."""
    diff = metric["baseline"] - sum(after) / len(after)
    return diff if metric["lower_is_better"] else -diff


def judge_effect(expected: dict[str, Any], expected_after: Sequence[float | None],
                 balance: dict[str, Any] | None = None, balance_after: Sequence[float | None] = ()) -> str:
    """적용 전 기준값과 적용 뒤 실행별 값의 평균을 견준다. 같은 작업 종류의 실행만 넣는 것은 부르는 쪽 몫이다.

    값이 없는 실행(None)은 뺀다. 기준값이 없거나 값이 3건 미만이면 판정 불가. 균형 지표가 나빠지면 부작용 의심,
    기대 지표가 나아지지 않으면 효과 없음.
    """
    values = [v for v in expected_after if v is not None]
    if expected["baseline"] is None or len(values) < EFFECT_RUNS:
        return UNDECIDED
    if balance is not None:
        others = [v for v in balance_after if v is not None]
        if balance["baseline"] is None or len(others) < EFFECT_RUNS:
            return UNDECIDED
        if _gain(balance, others) < 0:
            return SIDE_EFFECT
    return KEEP if _gain(expected, values) > 0 else NO_EFFECT


MEANS = ("memo", "skill", "config", "code")
ENTRY_FIELDS = ("number", "kind", "runs", "means", "approved", "ref", "expected", "balance",
                "applied_run", "previous", "confounded", "verdict")
_REF = re.compile(r"[A-Za-z0-9._#-]{0,40}")


def _metric_ok(m: Any) -> bool:
    return (isinstance(m, dict) and set(m) == {"name", "baseline", "lower_is_better"}
            and isinstance(m["name"], str) and isinstance(m["lower_is_better"], bool)
            and (m["baseline"] is None or type(m["baseline"]) in (int, float)))


def entry_problems(entry: dict[str, Any]) -> list[str]:
    """장부 한 줄의 형식에 어긋나는 필드 이름."""
    if bad := sorted(set(entry) ^ set(ENTRY_FIELDS)):
        return bad
    checks = {
        "number": lambda v: type(v) is int and v >= 0,
        "kind": lambda v: v in KINDS,
        "runs": lambda v: isinstance(v, list) and all(type(r) is int for r in v),
        "means": lambda v: v in MEANS,
        "approved": lambda v: isinstance(v, str) and bool(_DATE.fullmatch(v)),
        "ref": lambda v: isinstance(v, str) and bool(_REF.fullmatch(v)),
        "expected": _metric_ok,
        "balance": lambda v: v is None or _metric_ok(v),
        "applied_run": lambda v: v is None or type(v) is int,  # 적용 시점: 이 번호 뒤의 실행이 "적용 뒤"
        "previous": lambda v: v is None or type(v) in (int, float, str),  # [원래대로]에 쓰는 적용 전 값
        "confounded": lambda v: isinstance(v, bool),
        "verdict": lambda v: v is None or v in VERDICTS,
    }
    return [name for name in ENTRY_FIELDS if not checks[name](entry[name])]


def save_entry(path: Path, entry: dict[str, Any]) -> int:
    """number가 0이면 새 번호를 매겨 덧붙이고, 아니면 그 줄을 바꾼다. 번호를 돌려준다."""
    if bad := entry_problems(entry):
        raise ValueError(f"장부 형식이 맞지 않습니다: {', '.join(bad)}")
    with _LOCK:
        rows = load(path)
        number = entry["number"] or max((r.get("number", 0) for r in rows), default=0) + 1
        rows = [r for r in rows if r.get("number") != number] + [{**entry, "number": number}]
        write_rows(path, rows)
    return number
