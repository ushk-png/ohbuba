"""계획 검토 기록 요약(읽기 전용). 사용자가 직접 실행하는 도구이며 모델이 부르는 도구가 아니다.

사용: python scripts/plan_check_summary.py [DB 경로] [--since YYYY-MM-DD]
기본 대상은 ~/.ohbuba/state.db. SQLite를 읽기 전용으로 열고(쓰기·수정·삭제 없음) 숫자만 출력한다.
요청 원문, 경로, 파일 이름은 읽지도 출력하지도 않는다(events의 detail은 숫자와 짧은 이유 코드만 쓴다).
환산 비용은 저장된 토큰으로 계산한 값이며 청구액이 아니다.
"""
from __future__ import annotations

import argparse
import re
import sqlite3
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import TextIO

_NUM = re.compile(r"(\w+)=(\d+)")
_REASON = re.compile(r"[A-Za-z0-9_]{1,40}")
_DONE_KEYS = ("shown", "hidden_numbered", "hidden_wording", "hidden", "dropped")


def default_db() -> Path:
    return Path.home() / ".ohbuba" / "state.db"


def since_ts(day: str | None) -> float:
    return datetime.strptime(day, "%Y-%m-%d").timestamp() if day else 0.0  # 이 컴퓨터 시간대의 그날 0시


def _reason(detail: str) -> str:
    match = _REASON.match(detail.strip())
    return match.group(0) if match else "기타"


def _rows(con: sqlite3.Connection, sql: str, args: tuple) -> list[tuple]:
    try:
        return con.execute(sql, args).fetchall()
    except sqlite3.OperationalError:  # 표가 없는 DB(빈 파일 등)
        return []


def summarize(db: Path, since: float = 0.0) -> dict:
    con = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True, timeout=5)  # 읽기 전용: 없으면 만들지 않고 실패한다
    try:
        events = _rows(con, "SELECT ts, kind, detail FROM events WHERE kind LIKE 'plan_check_%' AND ts >= ? ORDER BY id", (since,))
        rereads = _rows(con, "SELECT detail FROM events WHERE kind = 'reread_detected' AND ts >= ?", (since,))
        calls = _rows(con, "SELECT COUNT(*), COALESCE(SUM(cost_usd),0), MIN(started_at), MAX(started_at) FROM calls "
                           "WHERE purpose='supervisor' AND started_at >= ?", (since,))
    finally:
        con.close()
    done = [dict(_NUM.findall(detail)) for _ts, kind, detail in events if kind == "plan_check_done"]
    total = dict.fromkeys(_DONE_KEYS, 0)
    for row in done:
        for key in _DONE_KEYS:
            total[key] += int(row.get(key, 0))
    stamps = [ts for ts, _k, _d in events]
    count, usd, first, last = calls[0] if calls else (0, 0.0, None, None)
    stamps += [t for t in (first, last) if t is not None]
    return {
        "first": min(stamps) if stamps else None, "last": max(stamps) if stamps else None,
        "done": len(done), "done_with_shown": sum(1 for row in done if int(row.get("shown", 0)) > 0), **total,
        "skipped": Counter(_reason(d) for _t, k, d in events if k == "plan_check_skipped"),
        "failed": Counter(_reason(d) for _t, k, d in events if k == "plan_check_failed"),
        "calls": int(count or 0), "usd": float(usd or 0.0),
        "rereads": len(rereads), "reread_tokens": sum(int(dict(_NUM.findall(d)).get("tokens", 0)) for (d,) in rereads),
    }


def _day(ts: float | None) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d") if ts is not None else "-"


def _counts(counter: Counter) -> str:
    return ", ".join(f"{name} {n}" for name, n in sorted(counter.items())) or "없음"


def render(result: dict) -> str:
    return "\n".join([
        f"기간: {_day(result['first'])} ~ {_day(result['last'])}",
        f"계획 검토 완료(plan_check_done): {result['done']}회, 그중 경고가 보인 횟수(shown>0): {result['done_with_shown']}회",
        f"보인 경고 합계(shown): {result['shown']}",
        f"숨긴 지적: 번호 있음(hidden_numbered) {result['hidden_numbered']}, 문구 규칙(hidden_wording) {result['hidden_wording']}, "
        f"기타(hidden) {result['hidden']}",
        f"인용 검증 탈락 합계(dropped): {result['dropped']}",
        f"건너뜀(plan_check_skipped) 이유별: {_counts(result['skipped'])}",
        f"실패(plan_check_failed) 이유별: {_counts(result['failed'])}",
        f"같은 파일 재읽기(reread_detected): {result['rereads']}회, 추정 토큰 합계 {result['reread_tokens']}",
        f"감독관 호출: {result['calls']}회, 환산 비용 합계 ${result['usd']:.4f} (저장된 토큰으로 계산한 값이며 청구액이 아닙니다)",
    ])


def main(argv: list[str] | None = None, out: TextIO | None = None) -> int:
    out = out or sys.stdout
    parser = argparse.ArgumentParser(description="계획 검토 기록 요약(읽기 전용)")
    parser.add_argument("db", nargs="?", type=Path, default=None, help="state.db 경로(기본: ~/.ohbuba/state.db)")
    parser.add_argument("--since", metavar="YYYY-MM-DD", default=None, help="이 날짜 0시부터의 기록만")
    args = parser.parse_args(argv)
    try:
        since = since_ts(args.since)
    except ValueError:
        out.write("--since는 YYYY-MM-DD 형식으로 적으세요.\n")
        return 2
    db = args.db or default_db()
    if not db.is_file():
        out.write("기록 파일을 찾지 못했습니다(읽기 전용이라 새로 만들지 않습니다).\n")
        return 2
    try:
        out.write(render(summarize(db, since)) + "\n")
    except sqlite3.DatabaseError:
        out.write("기록 파일을 읽지 못했습니다.\n")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
