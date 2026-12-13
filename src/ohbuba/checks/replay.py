"""저장된 실패 사례를 다시 돌린다. 실행 가능한 경로는 tests/ 아래 pytest 노드만 받는다."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from ohbuba.checks.runner import run_module

_EXECUTABLE = re.compile(r"tests/[\w./:-]+\.py(?:::[\w]+)?")


@dataclass(frozen=True)
class ReplayReport:
    ok: bool
    text: str


def is_executable(check: str) -> bool:
    return _EXECUTABLE.fullmatch(check.strip()) is not None


def load_cases(db_path: Path) -> list[tuple[str, str]]:
    if not db_path.is_file():
        return []
    db = sqlite3.connect(db_path)
    try:
        rows = db.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'failure_cases'"
        ).fetchall()
        if not rows:
            return []
        return [(r[0], r[1]) for r in db.execute(
            "SELECT wrong_result, catching_check FROM failure_cases ORDER BY id"
        )]
    finally:
        db.close()


def run_cases(cases: list[tuple[str, str]], cwd: Path, timeout_sec: int) -> ReplayReport:
    if not cases:
        return ReplayReport(True, "재생할 실패 사례가 없습니다.")
    executable = [check.strip() for _wrong, check in cases if is_executable(check)]
    prose = [check for _wrong, check in cases if not is_executable(check)]
    if not executable:
        shown = " / ".join(prose[:5])
        return ReplayReport(
            False,
            "실행할 수 있는 검사가 없습니다. /고침 의 검사 칸에는 tests/ 로 시작하는 pytest 경로를 적으세요. "
            f"지금 값: {shown}",
        )
    ok, summary = run_module("pytest", ["-q", "--tb=line", *executable], cwd, timeout_sec)
    if prose:
        summary += "\n실행하지 않은 문장 검사: " + " / ".join(prose[:5])
    if not ok:
        return ReplayReport(False, "실패 사례 재생이 실패했습니다.\n" + summary)
    return ReplayReport(True, "실패 사례 재생을 통과했습니다.\n" + summary)
