"""2F-53 PR 4: 주간 숫자 표. 임시 폴더의 가짜 기록만 읽는다."""

from __future__ import annotations

import hashlib
import io
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import weekly_summary as ws  # noqa: E402
from ohbuba.observe import Observer  # noqa: E402
from ohbuba.safety.approvallog import ApprovalLog  # noqa: E402

END = datetime(2026, 3, 16).timestamp()  # --until 2026-03-15
NOW, BEFORE = END - 3 * 86400, END - 10 * 86400
SECRET = "CANARY-private-text"


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def time(self) -> float:
        return self.now


def build(folder: Path, *, extra: bool = True) -> Path:
    """이번 주: 작업 2개, 카드 3장. 지난 주: 작업 1개, 카드 1장."""
    Observer(folder / "state.db").close()  # 제품과 같은 표 구조
    con = sqlite3.connect(folder / "state.db")

    def run(run_id, ts, status, seconds, wait=0.0):
        con.execute("INSERT INTO runs (id, session_id, started_at, ended_at, status) VALUES (?,?,?,?,?)",
                    (run_id, "s", ts, ts + seconds, status))
        con.execute("INSERT INTO tool_calls (run_id, name, args_hash, ok, approval_wait_sec) VALUES (?,?,?,1,?)",
                    (run_id, "shell_run", "h", wait))

    def call(run_id, ts, tokens, cost, *, status="ok", purpose="lead", known=1):
        con.execute("INSERT INTO calls (run_id, session_id, conv_id, purpose, model, started_at, latency_sec, input_tokens,"
                    " output_tokens, cost_usd, usage_known, status) VALUES (?,?,?,?,?,?,1,?,?,?,?,?)",
                    (run_id, "s", "c", purpose, SECRET, ts, tokens, 0, cost, known, status))

    def event(run_id, ts, kind, detail):
        con.execute("INSERT INTO events (run_id, ts, kind, detail) VALUES (?,?,?,?)", (run_id, ts, kind, detail))

    run(1, BEFORE, "done", 60)
    call(1, BEFORE, 100, 0.1)
    run(2, NOW, "done", 120, 60)
    run(3, NOW + 100, "check_failed", 240)
    run(4, NOW + 200, "relay", 9999)  # 외부 앱 중계는 작업이 아니다
    call(2, NOW, 100, 0.2)
    call(3, NOW + 100, 500, 0.3)  # 첫 검사 실패 전
    call(3, NOW + 120, 700, 0.4)  # 재시도
    call(3, NOW + 130, 40, None, status="rate_limit:429", purpose="failed_unbilled")
    call(3, NOW + 140, 900, 0.05, purpose="supervisor")
    call(3, NOW + 150, 0, None, known=0)
    if extra:
        event(3, NOW + 110, "check_retry", f"{SECRET} | 재시도토큰=0")
        event(3, NOW + 200, "stop_reason", '{"reason":"check_failed","used":2}')
        event(3, NOW + 201, "stop_reason", SECRET)
        event(2, NOW + 5, "plan_check_done", "shown=2 hidden=1")
    con.commit()
    con.close()

    clock = Clock()
    log = ApprovalLog(folder, clock=clock)
    for ts, result in ((BEFORE, "허용"), (NOW, "허용"), (NOW, "거절"), (NOW, "시간 초과"), (NOW, "규칙으로 자동 허용")):
        clock.now = ts
        log.write(tool="shell_run", target=SECRET, tier="medium", source="에이전트", result=result, channel="cli")
    with log.path.open("a", encoding="utf-8") as fh:
        fh.write("{깨진 줄\n")
    return folder


def table(folder: Path) -> tuple[int, str]:
    out = io.StringIO()
    code = ws.main([str(folder), "--until", "2026-03-15"], out)
    return code, out.getvalue()


def row(text: str, label: str) -> list[str]:
    line = next(x for x in text.splitlines() if x.startswith(f"| {label} |"))
    return [c.strip() for c in line.strip("|").split("|")][1:]


def test_numbers_match_the_records(tmp_path):
    result = ws.summarize(build(tmp_path), END)
    now = result["now"]
    assert (now["tasks"], now["cards"], now["check_failed"]) == (2, 3, 1)
    assert now["retry_tokens"] == 700 + 40 + 0  # 감독관 호출은 뺀다
    assert (now["failed_calls"], now["failed_tokens"], now["unknown_cost"]) == (1, 40, 1)
    assert now["usd"] == pytest.approx(0.95)
    assert (now["minutes"], now["wait_minutes"]) == (3.0, 0.5)
    assert now["stops"] == {"check_failed": 1, "기타": 1} and now["warnings"] == 2
    assert (result["before"]["tasks"], result["before"]["cards"]) == (1, 1)


def test_table_marks_only_what_got_worse(tmp_path):
    code, text = table(build(tmp_path))
    assert code == 0
    assert row(text, "작업당 승인 카드") == ["1.50장(합 3)", "1.00장(합 1)", "나빠짐"]
    assert row(text, "검사 실패로 멈춘 작업") == ["1/2 (50%)", "0/1 (0%)", "나빠짐"]
    assert row(text, "환산 비용")[2] == "나빠짐" and "일부 비어 있음 1회" in row(text, "환산 비용")[0]
    assert row(text, "작업 수")[2] == ""


def test_a_better_week_is_not_marked(tmp_path):
    build(tmp_path)
    con = sqlite3.connect(tmp_path / "state.db")
    con.execute("UPDATE calls SET cost_usd = 100 WHERE run_id = 1")
    con.commit()
    con.close()
    assert row(table(tmp_path)[1], "환산 비용")[2] == ""


def test_missing_records_are_said_so(tmp_path):
    build(tmp_path, extra=False)
    (tmp_path / "approvals" / "log.jsonl").unlink()
    text = table(tmp_path)[1]
    for label in ("작업당 승인 카드", "멈춤 이유", "계획 검토 경고"):
        assert row(text, label) == ["기록 없음", "기록 없음", ""]


def test_output_has_no_stored_text_or_path(tmp_path):
    text = table(build(tmp_path))[1]
    assert SECRET not in text and "CANARY" not in text and str(tmp_path) not in text and str(Path.home()) not in text


def test_records_are_not_changed(tmp_path):
    build(tmp_path)

    def digests():
        return {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in (tmp_path / "state.db", tmp_path / "approvals" / "log.jsonl")}

    before = digests()
    assert table(tmp_path)[0] == 0
    assert digests() == before


def test_folder_must_be_named_and_nothing_is_created(tmp_path, capsys):
    with pytest.raises(SystemExit):
        ws.main([])
    empty = tmp_path / "none"
    empty.mkdir()
    assert table(empty)[0] == 2 and list(empty.iterdir()) == []
    (empty / "state.db").write_bytes(b"not a database")
    assert table(empty)[0] == 2
