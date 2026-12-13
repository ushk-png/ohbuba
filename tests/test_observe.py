from __future__ import annotations

import sqlite3

from ohbuba.models.base import Usage
from ohbuba.observe import Observer


def _call(obs, run_id, **over):
    args = dict(run_id=run_id, session_id="s", conv_id="c", purpose="chat", model="m",
                started_at=1.0, latency_sec=0.5, usage=Usage(10, 2, 4), tool_calls=1, slow=False)
    args.update(over)
    obs.record_call(**args)


def test_wal_mode_and_schema(tmp_path):
    db = tmp_path / "state.db"
    obs = Observer(db)
    try:
        mode = sqlite3.connect(db).execute("PRAGMA journal_mode").fetchone()[0]
        assert mode == "wal"
    finally:
        obs.close()


def test_records_usage_purpose_and_cache(tmp_path):
    obs = Observer(tmp_path / "state.db")
    try:
        run = obs.start_run("s")
        _call(obs, run)
        _call(obs, run, purpose="검토", usage=Usage(None, None, None), slow=True)
        obs.end_run(run, "answered")
        rows = obs.rows("calls", run_id=run)
        assert [r["purpose"] for r in rows] == ["chat", "검토"]
        assert (rows[0]["input_tokens"], rows[0]["cached_tokens"]) == (10, 4)
        assert rows[1]["input_tokens"] is None  # 보고되지 않은 값은 추정하지 않는다
        assert rows[1]["slow"] == 1
        assert obs.rows("runs")[0]["status"] == "answered"
    finally:
        obs.close()


def test_slow_and_time_limit_are_separate_event_kinds(tmp_path):
    obs = Observer(tmp_path / "state.db")
    try:
        run = obs.start_run("s")
        obs.record_event(run, "slow_call", "latency=61s")
        obs.record_event(run, "time_limit", "elapsed=1501s")
        assert [e["kind"] for e in obs.rows("events")] == ["slow_call", "time_limit"]
    finally:
        obs.close()


def test_no_user_text_is_stored(tmp_path):
    obs = Observer(tmp_path / "state.db")
    try:
        run = obs.start_run("s")
        _call(obs, run)
        cols = {r[1] for r in sqlite3.connect(tmp_path / "state.db").execute("PRAGMA table_info(calls)")}
        assert not cols & {"content", "message", "prompt", "text"}
    finally:
        obs.close()
