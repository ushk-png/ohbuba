"""사용 기록 집계(하네스 묶음 3 J·N): 숫자만 보여 준다. 읽기 전용, 모델 호출 0, 표준 라이브러리만 쓴다.

  python scripts/harness_usage_stats.py
저장소를 옮기지 않고 돌리려면: git show origin/feat/harness-c3:scripts/harness_usage_stats.py | python3 -
기록 위치는 OHBUBA_HOME(없으면 ~/.ohbuba)의 state.db다. 대화 내용, 도구 인자, 경로는 읽어 내지 않는다.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from collections import Counter
from pathlib import Path

MIN_RUNS = 20  # 이보다 적으면 상수를 바꾸지 않는다
LONG_INPUT_TOKENS = 200_000
READ_STREAK = 8  # N: 검색·읽기가 이만큼 이어진 뒤의 첫 비검색 행동
MIN_SOURCES = 3
READ_TOOLS = frozenset({"files_read", "files_search", "doc_read", "git_status", "git_log", "git_diff", "git_show",
                        "memory_search", "session_search", "web_fetch", "workbench_find"})
NEUTRAL_TOOLS = frozenset({"plan_set", "ledger_record", "memory_save", "memory_update", "memory_forget",
                           "skill_load", "skill_find"})
KINDS = ("same_call", "same_error", "plan_stall", "no_progress", "compaction", "evidence", "checkpoint", "verify")
EVIDENCE_KEYS = ("confirmed", "mismatch", "unknown")


def share(part: float, whole: float) -> float | None:
    return part / whole if whole else None


def off_candidates(notices: dict[str, Counter]) -> list[str]:
    """무반응이 발동의 반 이상인 알림 종류. 끄지 않고 후보로만 보고한다."""
    return [kind for kind, c in notices.items() if c["발동"] and c["무반응"] * 2 >= c["발동"]]


def decision_points(tools: list[tuple[str, str]]) -> tuple[int, int]:
    """한 실행의 (도구 이름, 인자 해시) 차례에서: (검색·읽기 8회 이상 뒤 첫 비검색 행동 수,
    그 가운데 서로 다른 출처가 3개 이상이던 수)."""
    points = with_sources = streak = 0
    sources: set[str] = set()
    for name, args_hash in tools:
        if name in READ_TOOLS:
            streak += 1
            sources.add(args_hash)
        elif name not in NEUTRAL_TOOLS:
            if streak >= READ_STREAK:
                points += 1
                with_sources += len(sources) >= MIN_SOURCES
            streak, sources = 0, set()
    return points, with_sources


def collect(db: sqlite3.Connection) -> dict:
    """집계 대상은 실행 요약이 있는 실행(묶음 1-1 이후의 기록)이다."""
    summaries = {}
    columns = {r[1] for r in db.execute("PRAGMA table_info(runs)")}
    if "summary" in columns:
        for run_id, text in db.execute("SELECT id, summary FROM runs WHERE summary IS NOT NULL"):
            try:
                summaries[run_id] = json.loads(text)
            except ValueError:
                continue
    notices: dict[str, Counter] = {}
    compaction = {"compared": 0, "suspect": 0, "before": Counter(), "after": Counter()}
    for kind, detail in db.execute(
            "SELECT kind, detail FROM events WHERE kind IN ('meta_notice', 'meta_reaction', 'meta_compaction')"):
        data = json.loads(detail)
        if kind == "meta_compaction":
            if data.get("compared"):
                compaction["compared"] += 1
                compaction["suspect"] += bool(data.get("suspect"))
                compaction["before"].update(data["before"])
                compaction["after"].update(data["after"])
        else:
            column = "발동" if kind == "meta_notice" else data["result"]
            notices.setdefault(data["kind"], Counter())[column] += 1
    total_cost = long_cost = 0.0
    calls = searches = 0
    for run_id, tokens, cost, search in db.execute("SELECT run_id, input_tokens, cost_usd, search_calls FROM calls"):
        if run_id not in summaries:
            continue
        calls += 1
        searches += search or 0
        total_cost += cost or 0.0
        if (tokens or 0) >= LONG_INPUT_TOKENS:
            long_cost += cost or 0.0
    tools: dict[int, list[tuple[str, str]]] = {}
    for run_id, name, args_hash in db.execute("SELECT run_id, name, args_hash FROM tool_calls ORDER BY id"):
        if run_id in summaries:
            tools.setdefault(run_id, []).append((name, args_hash))
    points = [decision_points(t) for t in tools.values()]
    tags = Counter(tag for s in summaries.values() for tag in s.get("tags", ()))
    evidence = Counter()
    evidence_runs = 0
    for s in summaries.values():
        if "evidence" in s:
            evidence_runs += 1
            evidence.update(s["evidence"])
    marks: dict[str, Counter] = {}
    if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'notice_marks'").fetchone():
        for kind, mark in db.execute("SELECT kind, mark FROM notice_marks"):
            marks.setdefault(kind, Counter())[mark] += 1
    return {
        "runs": len(summaries), "short": sum(bool(s.get("short")) for s in summaries.values()),
        "calls": calls, "total_cost": total_cost, "long_cost": long_cost, "searches": searches,
        "notices": notices, "marks": marks, "compaction": compaction, "tags": tags,
        "evidence": evidence, "evidence_runs": evidence_runs,
        "points": sum(p for p, _ in points), "points_with_sources": sum(w for _, w in points),
    }


def _percent(value: float | None) -> str:
    return "기록 없음" if value is None else f"{value * 100:.0f}%"


def render(data: dict) -> str:
    runs = data["runs"]
    lines = [f"집계 대상 실행: {runs}건, 모델 호출 {data['calls']}번"]
    if runs < MIN_RUNS:
        lines.append(f"기록 부족: 실행 {MIN_RUNS}건 미만이라 상수를 바꾸지 않습니다.")
    lines += ["", "| 알림 | 발동 | 반응함 | 무반응 | 확인 불가 | 무관함 | 실제 문제 |", "|---|---|---|---|---|---|---|"]
    for kind in KINDS:
        c, m = data["notices"].get(kind, Counter()), data["marks"].get(kind, Counter())
        lines.append(f"| {kind} | {c['발동']} | {c['반응함']} | {c['무반응']} | {c['확인 불가']} | {m['irrelevant']} | {m['real']} |")
    off = off_candidates(data["notices"])
    lines += ["", "끌까요 후보(무반응이 반 이상): " + (", ".join(off) if off else "없음"),
              f"입력 20만 토큰 이상 호출의 비용 비중: {_percent(share(data['long_cost'], data['total_cost']))}"
              f" (${data['long_cost']:.2f} / ${data['total_cost']:.2f})",
              f"짧은 작업(호출 15회 미만) 비율: {_percent(share(data['short'], runs))} ({data['short']}/{runs})"]
    c = data["compaction"]
    lines.append(f"압축 직전·직후 5호출 비교: {c['compared']}번, 품질 의심 {c['suspect']}번")
    for key in ("same_call", "same_error", "blocked"):
        if c["compared"]:
            lines.append(f"  {key}: 직전 {c['before'][key]} → 직후 {c['after'][key]}")
    lines.append("실패 유형 태그: " + (", ".join(f"{t} {n}" for t, n in data["tags"].most_common()) or "기록 없음"))
    total = sum(data["evidence"][k] for k in EVIDENCE_KEYS)
    if total:
        lines.append(f"근거 대조({data['evidence_runs']}건의 실행, 완료 항목 {total}개): "
                     f"불일치 {_percent(share(data['evidence']['mismatch'], total))}, "
                     f"확인 불가 {_percent(share(data['evidence']['unknown'], total))}")
    else:
        lines.append("근거 불일치·확인 불가 비율: 기록 없음(대조 수는 묶음 3부터 남깁니다)")
    lines += [f"결정 직전 지점(검색·읽기 {READ_STREAK}회 이상 뒤 첫 비검색 행동): {data['points']}번, "
              f"그 가운데 출처 {MIN_SOURCES}개 이상: {data['points_with_sources']}번",
              f"  공급자 내장 검색 {data['searches']}번은 순서를 알 수 없어 위 지점에 세지 않았습니다. 셸 명령은 행동으로 셉니다."]
    return "\n".join(lines)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    path = Path(os.environ.get("OHBUBA_HOME") or Path.home() / ".ohbuba") / "state.db"
    if not path.exists():
        print("기록 부족: 기록 파일(state.db)이 없습니다.")
        return
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        print(render(collect(db)))
    finally:
        db.close()


if __name__ == "__main__":
    main()
