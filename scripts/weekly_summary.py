"""주간 숫자 표(읽기 전용). 사용자가 직접 실행하는 도구이며 모델이 부르는 도구가 아니다.

사용: python scripts/weekly_summary.py <상태 폴더> [--until YYYY-MM-DD]
상태 폴더는 state.db가 든 폴더입니다(평소에 쓰는 것은 ~/.ohbuba). 기본값이 없어 직접 적어야 합니다.
state.db는 읽기 전용으로 열고 approvals/log.jsonl은 읽기만 합니다. 숫자와 정해진 이름만 출력합니다(대화, 명령, 경로는 출력하지 않음).
마지막 7일과 그 앞 7일을 견줘, 작업당 값이 늘어난 항목에 "나빠짐"을 붙입니다.
실패 사례를 찾으면 ①가짜 모델 시험으로 고정하고 ②핵심 세트(evals/phase1)에 더합니다.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import TextIO

from ohbuba.kernel.stopreason import REASONS

WEEK = 7 * 24 * 3600
CARD_RESULTS = ("허용", "거절", "시간 초과")  # 사용자가 카드에서 정해진 줄. 규칙·자동 통과는 카드가 아니다
WORSE = "나빠짐"
HINT = "실패 사례는 ①가짜 모델 시험으로 고정하고 ②핵심 세트(evals/phase1)에 더하세요."
_SHOWN = re.compile(r"\bshown=(\d+)")


def _cards(path: Path, start: float, end: float) -> int | None:
    if not path.is_file():
        return None
    count = 0
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
            count += start <= float(row["ts"]) < end and row["result"] in CARD_RESULTS
        except (ValueError, KeyError, TypeError):
            continue  # 깨진 줄
    return count


def _stop_code(detail: str) -> str:
    try:
        code = json.loads(detail).get("reason")
    except (ValueError, AttributeError):
        return "기타"
    return code if code in REASONS else "기타"


def _window(con: sqlite3.Connection, start: float, end: float) -> dict:
    def q(sql: str, *args: object) -> list[tuple]:
        return con.execute(sql, args).fetchall()

    tasks = q("SELECT id, status, started_at, ended_at, "
              "(SELECT SUM(approval_wait_sec) FROM tool_calls WHERE run_id = runs.id) FROM runs "
              "WHERE started_at >= ? AND started_at < ? AND status != 'relay'", start, end)
    retry_tokens = 0
    for run_id, first in q("SELECT run_id, MIN(ts) FROM events WHERE kind = 'check_retry' AND run_id IN "
                           "(SELECT id FROM runs WHERE started_at >= ? AND started_at < ?) GROUP BY run_id", start, end):
        retry_tokens += q("SELECT COALESCE(SUM(COALESCE(input_tokens,0) + COALESCE(output_tokens,0)),0) FROM calls "
                          "WHERE run_id = ? AND started_at >= ? AND purpose != 'supervisor'", run_id, first)[0][0]
    failed_n, failed_tokens = q("SELECT COUNT(*), COALESCE(SUM(COALESCE(input_tokens,0) + COALESCE(output_tokens,0)),0) "
                                "FROM calls WHERE status != 'ok' AND started_at >= ? AND started_at < ?", start, end)[0]
    usd, unknown = q("SELECT COALESCE(SUM(cost_usd),0), COALESCE(SUM(status = 'ok' AND (usage_known = 0 OR cost_usd IS NULL)),0) "
                     "FROM calls WHERE started_at >= ? AND started_at < ?", start, end)[0]
    done = [(e - s, w or 0.0) for _i, _st, s, e, w in tasks if e is not None]
    stops = Counter(_stop_code(d) for (d,) in q("SELECT detail FROM events WHERE kind = 'stop_reason' AND ts >= ? AND ts < ?",
                                                start, end))
    warnings = sum(int(m.group(1)) for (d,) in q("SELECT detail FROM events WHERE kind = 'plan_check_done' AND ts >= ? "
                                                 "AND ts < ?", start, end) if (m := _SHOWN.search(d)))
    return {
        "tasks": len(tasks), "check_failed": sum(1 for row in tasks if row[1] == "check_failed"),
        "retry_tokens": int(retry_tokens), "failed_calls": int(failed_n), "failed_tokens": int(failed_tokens),
        "usd": float(usd), "unknown_cost": int(unknown),
        "minutes": sum(d for d, _w in done) / len(done) / 60 if done else None,
        "wait_minutes": sum(w for _d, w in done) / len(done) / 60 if done else None,
        "stops": stops, "warnings": warnings,
    }


def summarize(folder: Path, end: float) -> dict:
    db = folder / "state.db"
    con = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=5)  # 읽기 전용: 없으면 만들지 않고 실패한다
    try:
        has_stops = bool(con.execute("SELECT 1 FROM events WHERE kind = 'stop_reason' LIMIT 1").fetchone())
        has_review = bool(con.execute("SELECT 1 FROM events WHERE kind LIKE 'plan_check_%' LIMIT 1").fetchone())
        weeks = [_window(con, end - WEEK, end), _window(con, end - 2 * WEEK, end - WEEK)]
    finally:
        con.close()
    log = folder / "approvals" / "log.jsonl"
    for week, start in zip(weeks, (end - WEEK, end - 2 * WEEK), strict=True):
        week["cards"] = _cards(log, start, start + WEEK)
    return {"end": end, "now": weeks[0], "before": weeks[1], "has_stops": has_stops, "has_review": has_review}


def _per_task(week: dict, key: str) -> float | None:
    value = sum(week[key].values()) if key == "stops" else week[key]
    if value is None or not week["tasks"]:
        return None
    return value if key == "minutes" else value / week["tasks"]


def _cell(week: dict, key: str) -> str:
    n = week["tasks"]
    each = _per_task(week, key)
    if key == "tasks":
        return f"{n}개"
    if key == "failed_calls":
        return f"{week[key]}회(토큰 추정 {week['failed_tokens']:,})"
    if key == "minutes":
        return "-" if each is None else f"{each:.1f}분(승인 대기 {week['wait_minutes']:.1f}분)"
    if key == "cards" and week[key] is None:
        return "기록 없음"
    if each is None:
        return "-"
    if key == "cards":
        return f"{each:.2f}장(합 {week[key]})"
    if key == "check_failed":
        return f"{week[key]}/{n} ({each:.0%})"
    if key == "retry_tokens":
        return f"{week[key]:,}"
    if key == "usd":
        note = f", 일부 비어 있음 {week['unknown_cost']}회" if week["unknown_cost"] else ""
        return f"${week[key]:.2f}(작업당 ${each:.3f}{note})"
    total = sum(week[key].values()) if key == "stops" else week[key]
    return f"{total}개"


ROWS = (("tasks", "작업 수"), ("cards", "작업당 승인 카드"), ("check_failed", "검사 실패로 멈춘 작업"),
        ("retry_tokens", "검사 실패 뒤 재시도 토큰"), ("failed_calls", "모델 호출 실패 시도"), ("usd", "환산 비용"),
        ("minutes", "작업당 걸린 시간"), ("stops", "멈춤 이유"), ("warnings", "계획 검토 경고"))


def render(result: dict) -> str:
    now, before = result["now"], result["before"]
    end = datetime.fromtimestamp(result["end"])
    span = f"{end - timedelta(days=7):%Y-%m-%d %H:%M} ~ {end:%Y-%m-%d %H:%M}"
    lines = [f"# 주간 숫자 표 ({span}, 앞 7일과 비교)", "", "| 항목 | 이번 주 | 지난 주 | 비교 |", "|---|---|---|---|"]
    for key, label in ROWS:
        missing = (key == "stops" and not result["has_stops"]) or (key == "warnings" and not result["has_review"])
        cells = ["기록 없음"] * 2 if missing else [_cell(now, key), _cell(before, key)]
        a, b = (None, None) if missing or key == "tasks" else (_per_task(now, key), _per_task(before, key))
        mark = WORSE if a is not None and b is not None and a > b else ""
        lines.append(f"| {label} | {cells[0]} | {cells[1]} | {mark} |")
    if now["stops"]:
        lines += ["", "이번 주 멈춤 이유: " + ", ".join(f"{REASONS.get(c, c)} {n}" for c, n in now["stops"].most_common())]
    lines += ["", "비용은 저장된 토큰으로 계산한 환산값이며 청구액이 아닙니다.", HINT]
    return "\n".join(lines)


def main(argv: list[str] | None = None, out: TextIO | None = None) -> int:
    out = out or sys.stdout
    parser = argparse.ArgumentParser(description="주간 숫자 표(읽기 전용)", epilog=HINT)
    parser.add_argument("folder", type=Path, help="state.db가 든 폴더(평소에 쓰는 것은 ~/.ohbuba)")
    parser.add_argument("--until", metavar="YYYY-MM-DD", help="이 날짜 끝까지의 7일(기본: 지금까지)")
    args = parser.parse_args(argv)
    try:
        end = (datetime.strptime(args.until, "%Y-%m-%d") + timedelta(days=1)) if args.until else datetime.now()
    except ValueError:
        out.write("--until은 YYYY-MM-DD 형식으로 적으세요.\n")
        return 2
    folder = args.folder.expanduser()
    if not (folder / "state.db").is_file():
        out.write("그 폴더에 state.db가 없습니다(읽기 전용이라 새로 만들지 않습니다).\n")
        return 2
    try:
        out.write(render(summarize(folder, end.timestamp())) + "\n")
    except (sqlite3.DatabaseError, OSError):
        out.write("기록 파일을 읽지 못했습니다.\n")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
