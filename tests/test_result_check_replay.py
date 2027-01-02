"""저장 기록 대조 스크립트: 판정과 합계."""

from __future__ import annotations

import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("replay", Path(__file__).parents[1] / "evals" / "result_check" / "replay.py")
replay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(replay)


def record(passed, answer, *calls, request="해줘"):
    return {"id": answer, "passed": passed, "request": request, "answer": answer, "calls": list(calls)}


def test_replay_counts_caught_false_alarms_and_unseen():
    search = {"name": "gmail.search", "ok": True, "kind": "read"}
    send = {"name": "gmail.send_email", "ok": True, "kind": "send"}
    text = replay.summarize([
        record(False, "메일을 보냈습니다.", search),
        record(True, "답장을 보냈습니다.", search, send),
        record(False, "보냈습니다.", send),  # 내용이 틀린 것은 못 잡는다
    ])
    assert "채점 실패 2개 중 잡음 1" in text and "채점 통과 1개 중 잘못 잡음 0" in text and "확인 못 함 2" in text
