"""검증 2단계: 저장해 둔 실행 기록에 확인 코드를 돌려 채점 결과와 대조한다. 모델을 부르지 않는다.

입력은 실행 하나에 한 줄인 JSONL이다(과제 글과 답이 들어 있으므로 저장소에 올리지 않는다):

    {"id": "33e202d/solo", "passed": false, "request": "...", "answer": "...",
     "calls": [{"name": "files_edit", "ok": true, "args": {"path": "a.csv"}},
               {"name": "gmail.send_email", "ok": true, "kind": "send"},
               {"name": "gmail.search", "ok": true, "kind": "read"}],
     "stop": "", "empty_answer": false}

`kind`는 read(읽기) / local(이 컴퓨터만 바꿈) / send(밖으로 나감)이다. 빼면 제품 도구 이름으로 정하고 모르는 이름은 send다.
Python 코드 안에서 앱 API를 부르는 실행기는 그 API 호출을 하나씩 calls에 풀어 적어야 한다. 풀지 않으면 전송 대조는 뜻이 없다.
디스크 다시 읽기는 환경이 남아 있지 않으므로 하지 않는다.

    python evals/result_check/replay.py 기록.jsonl
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from ohbuba.kernel import result_check as rc
from ohbuba.kernel.loop import is_promise_only

READ_TOOLS = frozenset({"files_read", "files_search", "web_fetch", "session_search", "git_read", "screen_capture",
                        "skill_load", "skill_find", "workbench_find"})


def judge_record(record: dict[str, Any]) -> tuple[str, tuple[str, ...]] | None:
    calls = [{**c, "kind": c.get("kind") or rc.kind_of(str(c.get("name", "")), read_only=c.get("name") in READ_TOOLS)}
             for c in record.get("calls") or []]
    facts = rc.from_calls(calls)
    made = {Path(str(c.get("args", {}).get("path", ""))).name for c in calls if c.get("ok") and c.get("name") == "files_edit"}
    stop = str(record.get("stop") or "")
    answer = str(record.get("answer") or "")
    return rc.judge(
        stop=stop, empty_answer=bool(record.get("empty_answer")), text=answer, request=str(record.get("request") or ""),
        promised_only=not calls and not stop and is_promise_only(answer), blocked_repeat=False, created=len(made),
        last_call_failed=bool(calls) and not calls[-1].get("ok"), evidence=(), checks_passed=False, **facts)


def summarize(records: list[dict[str, Any]]) -> str:
    table: Counter[tuple[bool, str]] = Counter()
    reasons: Counter[tuple[str, bool]] = Counter()
    lines = []
    for record in records:
        found = judge_record(record)
        status = found[0] if found else "skipped"
        passed = bool(record.get("passed"))
        table[passed, status] += 1
        for reason in found[1] if found else ():
            reasons[reason, passed] += 1
        lines.append(f"{record.get('id')}\t채점 {'통과' if passed else '실패'}\t{status}\t{','.join(found[1]) if found else ''}")
    failed = sum(n for (passed, _), n in table.items() if not passed)
    passed_n = sum(n for (passed, _), n in table.items() if passed)
    lines += [
        f"채점 실패 {failed}개 중 잡음 {table[False, rc.FAIL]}",
        f"채점 통과 {passed_n}개 중 잘못 잡음 {table[True, rc.FAIL]}",
        f"확인 못 함 {table[False, rc.UNKNOWN] + table[True, rc.UNKNOWN]}, 대상 아님 {table[False, 'skipped'] + table[True, 'skipped']}",
        *(f"까닭 {r}: 채점 {'통과' if p else '실패'} 쪽 {n}" for (r, p), n in sorted(reasons.items())),
    ]
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__)
        return 2
    rows = [json.loads(line) for line in Path(argv[0]).read_text(encoding="utf-8").splitlines() if line.strip()]
    print(summarize(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
