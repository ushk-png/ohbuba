"""저장된 기록 사본에서 점검 A 입력을 허용 항목만 뽑아 만든다(원문 요청, 요구사항 번호·글·상태, 계획 항목).

사용: python record_input.py <state.db 사본> <출력 파일(저장소 밖)>
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path


def build(db: Path) -> str:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        request = con.execute("SELECT text FROM messages WHERE role='user' ORDER BY id LIMIT 1").fetchone()[0]
        plan = json.loads(con.execute(
            "SELECT args FROM audit WHERE kind='call' AND tool='plan_set' ORDER BY id LIMIT 1").fetchone()[0])
    finally:
        con.close()
    requirements = []
    for row in plan["requirements"]:
        number, text, status = row.split("|")[:3]  # 뒤의 근거 글(모델이 씀)은 넣지 않는다
        requirements.append(f"{number}. {text} [{status}]")
    steps = [f"{i}. {s}" for i, s in enumerate(plan["steps"], 1)]
    return "\n".join(["## 사용자 원문 요청", request, "", "## 요구사항 목록", *requirements, "", "## 계획 항목", *steps])


if __name__ == "__main__":
    Path(sys.argv[2]).write_text(build(Path(sys.argv[1])), encoding="utf-8")
