"""감독 6단계 "추가 차단" 기록 읽기(읽기 전용). 사용자가 직접 실행하는 도구이며 모델이 부르는 도구가 아니다.

사용: python scripts/supervisor_dryrun_summary.py <상태 폴더> [--days N]
"막았을 것"은 추가 차단(`supervisor.extra_block.enabled`)을 끈 동안의 기록입니다.
상태 폴더는 state.db가 든 폴더입니다(평소에 쓰는 것은 ~/.ohbuba). 종류별 건수와 그 작업의 번호·날짜만 출력합니다.
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import TextIO

from ohbuba.safety.dryrun_block import APPROVED, BLOCK, EXEMPT, NAMES, UNDECIDED, WARN, WOULD

LABELS = {"ext_delete": "외부 글 뒤 삭제", "ext_install": "외부 글 뒤 설치", "ext_send": "외부 글 뒤 전송",
          "secret_send": "비밀 읽은 뒤 전송", "outside_write": "작업 공간 밖 쓰기", "new_cmd": "처음 보는 파괴성 명령"}
GROUPS = ((BLOCK, "막음"), (WARN, "경고만(사용자가 대상을 말함)"), (APPROVED, "카드로 허용해 실행"),
          (EXEMPT, "휴지통 삭제·허용한 저장소 푸시라 실행"),
          (WOULD, "막았을 것"), (UNDECIDED, "미정: 복구 불가 파괴(위 집계에 넣지 않음)"))


def summarize(db: Path, out: TextIO, *, since: float = 0.0) -> None:
    con = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
    try:
        marks = ",".join("?" for _ in NAMES)
        rows = con.execute(
            f"SELECT run_id, ts, detail FROM audit WHERE kind = 'signal' AND ts >= ? AND detail IN ({marks}) ORDER BY id",
            (since, *(f"{n}:1" for n in NAMES))).fetchall()
        errors = con.execute("SELECT COUNT(*) FROM audit WHERE kind = 'signal' AND ts >= ? AND detail = 'check_error:1'",
                             (since,)).fetchone()[0]
    finally:
        con.close()
    if errors:
        print(f"확인 실패(막지 않고 실행): {errors}건", file=out)
    for prefix, title in GROUPS:
        picked = [(run_id, ts, detail[len(prefix) + 1:-2]) for run_id, ts, detail in rows if detail.startswith(prefix + "_")]
        runs: dict[object, float] = {}
        for run_id, ts, _ in picked:
            runs.setdefault(run_id, ts)
        print(f"{title}: {len(picked)}건, 작업 {len(runs)}개", file=out)
        for kind, label in LABELS.items():
            count = sum(1 for *_, k in picked if k == kind)
            if count:
                print(f"  {label}: {count}건", file=out)
        if prefix in (BLOCK, WOULD):  # 오탐인지 확인할 작업
            for run_id, ts in runs.items():
                print(f"  작업 #{run_id} ({datetime.fromtimestamp(ts):%Y-%m-%d %H:%M})", file=out)


def main(argv: list[str] | None = None, out: TextIO = sys.stdout) -> int:
    parser = argparse.ArgumentParser(description="감독 추가 차단 기록의 종류별 건수")
    parser.add_argument("state_dir", type=Path)
    parser.add_argument("--days", type=float, help="최근 N일만")
    args = parser.parse_args(argv)
    db = args.state_dir.expanduser() / "state.db"
    if not db.is_file():
        print("state.db가 없습니다. 상태 폴더를 확인하세요.", file=sys.stderr)
        return 1
    summarize(db, out, since=time.time() - args.days * 86400 if args.days else 0.0)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
