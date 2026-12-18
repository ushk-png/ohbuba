"""점검 B 낮음 항목 수정 시험. 항목 번호는 점검 보고서의 번호(S=데이터, C=비용, D=문서)."""

from __future__ import annotations

import errno
import re
import sqlite3
from pathlib import Path

import pytest

from fakes import make_rig
from ohbuba.models.fake import text_response

ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------- 문서와 오류 문구
def test_d5_doctor_reports_login_state():
    from ohbuba import auth
    from ohbuba.setup_commands import FAIL, OK, WARN, _login_check

    missing = _login_check()
    assert missing.level == WARN and "ohbuba login" in missing.hint
    auth.save_token(auth.Token(access="a" * 20, refresh="r" * 20, expires=auth.now_ms() - 1000))
    assert _login_check().level == OK  # 만료돼도 갱신 토큰이 있으면 실행 때 새로 받는다
    auth.save_token(auth.Token(access="a" * 20, refresh=None, expires=auth.now_ms() - 1000))
    stale = _login_check()
    assert stale.level == WARN and "ohbuba login" in stale.hint
    assert stale.level != FAIL and "a" * 20 not in stale.message  # 토큰 값은 보이지 않는다


def test_d6_docs_match_code():
    from ohbuba.config_schema import CONFIG_VERSION

    for doc in (ROOT / "docs").glob("*.md"):
        if doc.name.startswith("OhBuba-"):
            continue  # 지시서는 쓸 때의 기록이라 그대로 둔다
        text = doc.read_text(encoding="utf-8")
        for found in re.findall(r"`config_version`은 (\d+)", text):
            assert int(found) == CONFIG_VERSION, doc.name
        assert "화면에 두지 않습니다" not in text, doc.name
    assert "점검 6개" not in (ROOT / "docs" / "mac-quickstart.md").read_text(encoding="utf-8")


def test_d6_wrong_provider_message_has_no_internal_stage_name():
    from ohbuba.cli import default_model_factory
    from ohbuba.config import Config
    from ohbuba.errors import ConfigError

    config = Config()
    config.raw["model"]["provider"] = "other"
    with pytest.raises(ConfigError) as info:
        default_model_factory(config)
    assert "1단계" not in info.value.why


def test_d7_telegram_help_explains_each_command():
    from ohbuba.gateway.telegram.adapter import COMMANDS, HELP_TEXT

    for name in COMMANDS:
        line = next(line for line in HELP_TEXT.splitlines() if line.startswith(f"/{name}"))
        assert len(line) > len(name) + 4  # 이름 뒤에 설명이 있다


def test_d8_cli_help_uses_plain_words():
    from ohbuba.cli import build_parser

    text = build_parser().format_help()
    assert "고정 앞부분" not in text and "실패 사례 검사" not in text
    run = build_parser().parse_args(["run", "x"])
    assert run.command == "run"
    sub_help = next(a for a in build_parser()._actions if a.dest == "command").choices["run"].format_help()
    assert "작업 폴더" in sub_help and "읽기 범위" not in sub_help


def test_d9_quickstart_explains_the_one_time_address():
    text = (ROOT / "docs" / "mac-quickstart.md").read_text(encoding="utf-8")
    assert "토큰 필요 없음" not in text and "한 번 쓰는 열쇠" in text


def test_s12_disk_full_is_named_in_plain_words():
    from ohbuba.errors import is_disk_full

    assert is_disk_full(OSError(errno.ENOSPC, "No space left on device"))
    assert is_disk_full(sqlite3.OperationalError("database or disk is full"))
    assert not is_disk_full(sqlite3.OperationalError("database is locked"))
    assert not is_disk_full(ValueError("x"))


def test_s12_kernel_says_disk_is_full(tmp_path):
    def full(_request):
        raise sqlite3.OperationalError("database or disk is full")

    rig = make_rig(tmp_path, [full, text_response("x")])
    rig.kernel.handle("안녕")
    assert "디스크 공간이 부족" in rig.sink.responses[-1].text


# ---------------------------------------------------------------- 데이터 안전
def _old_backup(home: Path, sid: str, days: int = 8) -> Path:
    import os
    import time

    d = home / "backups" / sid
    d.mkdir(parents=True)
    (d / "manifest.json").write_text("{}", encoding="utf-8")
    t = time.time() - days * 86400
    os.utime(d, (t, t))
    return d


def test_s9_doctor_only_reports_old_backups():
    from ohbuba.config import Config, ohbuba_home
    from ohbuba.setup_commands import _backup_cleanup_check

    d = _old_backup(ohbuba_home(), "old")
    check = _backup_cleanup_check(Config())
    assert d.exists()  # 점검 명령은 지우지 않는다
    assert "1개" in check.message


def test_s9_kernel_cleans_up_once_a_day(tmp_path):
    from fakes import FakeClock
    from ohbuba.config import ohbuba_home

    clock = FakeClock()
    rig = make_rig(tmp_path, [text_response("a"), text_response("b"), text_response("c")], clock=clock)
    home = ohbuba_home()
    d = _old_backup(home, "old")
    rig.kernel.handle("하나")
    assert d.exists()  # 하루가 안 지났으면 다시 돌지 않는다
    clock.advance(86400)
    rig.kernel.handle("둘")
    assert not d.exists()


def test_s9_kernel_start_cleans_old_backups(tmp_path):
    from ohbuba.config import ohbuba_home

    d = _old_backup(ohbuba_home(), "old")
    make_rig(tmp_path, [text_response("a")])
    assert not d.exists()


def _store(tmp_path, sid="s1"):
    from ohbuba.config import ohbuba_home
    from ohbuba.safety.backup import BackupConfig, BackupStore

    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    return ws, BackupStore(ohbuba_home(), sid, ws, BackupConfig())


def test_s11_broken_manifest_is_moved_aside_not_overwritten(tmp_path):
    ws, store = _store(tmp_path)
    (ws / "a.txt").write_text("a", encoding="utf-8")
    store.prepare(ws / "a.txt")
    mf = store.session_dir / "manifest.json"
    mf.write_text("{깨짐", encoding="utf-8")
    (ws / "b.txt").write_text("b", encoding="utf-8")
    store.prepare(ws / "b.txt")
    aside = [p for p in store.session_dir.iterdir() if p.name.startswith("manifest.json.broken")]
    assert len(aside) == 1 and aside[0].read_text(encoding="utf-8") == "{깨짐"
    assert not list(store.session_dir.glob("*.tmp"))


def test_s10_restore_backs_up_current_files_first(tmp_path):
    from ohbuba.config import ohbuba_home
    from ohbuba.safety import backup

    ws, store = _store(tmp_path)
    f = ws / "a.txt"
    f.write_text("원본", encoding="utf-8")
    store.prepare(f)
    f.write_text("백업 뒤 고친 내용", encoding="utf-8")
    out = backup.restore(ohbuba_home(), "s1")
    assert f.read_text(encoding="utf-8") == "원본"
    before = [s for s in backup.list_sessions(ohbuba_home()) if s["session"] != "s1"]
    assert len(before) == 1 and before[0]["backed_up"] == 1
    assert before[0]["session"] in out
    backup.restore(ohbuba_home(), before[0]["session"])
    assert f.read_text(encoding="utf-8") == "백업 뒤 고친 내용"


def test_s10_restore_without_changes_makes_no_extra_backup(tmp_path):
    from ohbuba.config import ohbuba_home
    from ohbuba.safety import backup

    ws, store = _store(tmp_path)
    f = ws / "a.txt"
    f.write_text("같음", encoding="utf-8")
    store.prepare(f)
    backup.restore(ohbuba_home(), "s1")
    assert [s["session"] for s in backup.list_sessions(ohbuba_home())] == ["s1"]


def test_s13_backup_with_key_inside_is_marked(tmp_path):
    from ohbuba.config import ohbuba_home
    from ohbuba.safety import backup

    ws, store = _store(tmp_path)
    (ws / "settings.json").write_text('{"api_key": "' + "x" * 12 + '"}', encoding="utf-8")
    (ws / "plain.txt").write_text("hello", encoding="utf-8")
    store.prepare(ws / "settings.json")
    store.prepare(ws / "plain.txt")
    rows = backup.list_sessions(ohbuba_home())
    assert rows[0]["backed_up"] == 2 and rows[0]["secret"] == 1


@pytest.mark.skipif(__import__("os").name == "nt", reason="Windows에는 권한 비트가 없다")
def test_s14_new_home_and_config_are_private(tmp_path, monkeypatch):
    from ohbuba import config_store

    home = tmp_path / "새홈"
    monkeypatch.setenv("OHBUBA_HOME", str(home))
    path = config_store.update({"limits.hard_max_minutes": 20})
    assert path.parent == home
    assert home.stat().st_mode & 0o777 == 0o700
    assert path.stat().st_mode & 0o777 == 0o600
    config_store.update({"limits.hard_max_minutes": 21})
    for name in ("config.yaml", "config.yaml.bak", "config.yaml.orig"):
        assert (home / name).stat().st_mode & 0o777 == 0o600, name


@pytest.mark.skipif(__import__("os").name == "nt", reason="Windows에는 권한 비트가 없다")
def test_s14_state_db_home_is_created_private(tmp_path, monkeypatch):
    from ohbuba.observe import Observer

    home = tmp_path / "새홈2"
    Observer(home / "state.db")
    assert home.stat().st_mode & 0o777 == 0o700


# ---------------------------------------------------------------- 비용
def test_c6_usage_table_has_indexes(tmp_path):
    from ohbuba.observe import Observer

    obs = Observer(tmp_path / "state.db")
    db = sqlite3.connect(tmp_path / "state.db")
    cols = {db.execute(f"PRAGMA index_info({row[1]})").fetchone()[2] for row in db.execute("PRAGMA index_list(calls)")}
    db.close()
    assert {"started_at", "run_id", "session_id"} <= cols
    assert obs is not None


def _rec(steps, policy=None):
    from ohbuba.models.fake import FakeModel
    from ohbuba.models.recovery import RecoveringModel, RetryPolicy

    attempts: list[int] = []
    model = RecoveringModel(FakeModel(steps), policy or RetryPolicy(), sleep=lambda s: None, jitter=lambda: 0.0,
                            on_failed_attempt=lambda req, err, n: attempts.append(n))
    return model, attempts


def _err(kind):
    from ohbuba.models.recovery import ProviderError

    def step(_request):
        raise ProviderError("오류", "이유", "다음", kind=kind)
    return step


def _req():
    from ohbuba.models.base import ModelRequest

    return ModelRequest(messages=[{"role": "user", "content": "hi"}], tools=[], conv_id="c", model="m")


def test_c12_mixed_errors_share_one_attempt_cap():
    from ohbuba.models.recovery import MAX_TOTAL_ATTEMPTS, RATE, SERVER, TIMEOUT, ProviderPause

    steps = [_err(RATE), _err(RATE), _err(RATE), _err(SERVER), _err(SERVER), _err(TIMEOUT), _err(RATE),
             _err(SERVER), _err(RATE), text_response("x")]
    model, attempts = _rec(steps)
    with pytest.raises(ProviderPause):
        model.complete(_req())
    assert len(attempts) == MAX_TOTAL_ATTEMPTS == 5


def test_c12_one_kind_keeps_its_own_setting():
    from ohbuba.models.recovery import RATE, RetryPolicy

    model, attempts = _rec([_err(RATE)] * 7 + [text_response("x")], RetryPolicy(max_attempts_429=8, base_delay_sec=0.01))
    assert model.complete(_req()).text == "x"
    assert len(attempts) == 7


def test_c9_failed_attempt_estimate_includes_tool_definitions(tmp_path):
    from ohbuba.models.recovery import SERVER

    def server_then_ok(request):
        if not hasattr(server_then_ok, "done"):
            server_then_ok.done = True
            _err(SERVER)(request)
        return text_response("x")(request)

    rig = make_rig(tmp_path, [server_then_ok], sleep=lambda s: None)
    rig.kernel.handle("안녕")
    from ohbuba.context import estimate_messages_tokens, estimate_tokens

    req = rig.model.requests[-1]
    row = rig.observer._db.execute("SELECT input_tokens FROM calls WHERE purpose = 'failed'").fetchone()
    assert req.tools
    import json
    assert row[0] >= estimate_messages_tokens(req.messages) + estimate_tokens(json.dumps(req.tools, ensure_ascii=False)) - 5


def test_c11_docs_say_limits_are_checked_before_a_call():
    text = (ROOT / "docs" / "approvals.md").read_text(encoding="utf-8")
    assert "부르기 **전에** 확인" in text


# ---------------------------------------------------------------- 점검 A와 겹치는 짝(B가 맡음)
def _sched_store():
    from ohbuba.config import ohbuba_home
    from ohbuba.schedule.store import ScheduleStore

    return ScheduleStore(ohbuba_home(), {})


def _run(st, sid, when, cost):
    from ohbuba.schedule.scheduler import run_id

    rid = run_id(when)
    st.claim_run(sid, rid, {"schedule_id": sid, "run_id": rid, "slot": when.isoformat(),
                            "started_at": when.isoformat(), "status": "completed", "cost_usd": cost})
    return rid


def test_c7_budget_reads_only_recent_run_records(monkeypatch):
    from datetime import UTC, datetime, timedelta

    from ohbuba.schedule.limits import Budget

    st = _sched_store()
    now = datetime(2026, 12, 18, 3, 0, tzinfo=UTC)
    for i in range(1, 200):
        _run(st, "s1", now - timedelta(days=i), 0.01)
    _run(st, "s1", now - timedelta(minutes=30), 0.5)
    read: list[str] = []
    real = Path.read_text

    def counting(self, *a, **k):
        if self.suffix == ".json" and "runs" in self.parts:
            read.append(self.name)
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", counting)
    budget = Budget(st, {"schedule": {"default_timezone": "UTC"}})
    assert budget.total_today(now) == pytest.approx(0.5)
    assert len(read) <= 5  # 2백 개 전부가 아니라 오늘 근처 기록만 읽는다
    read.clear()
    assert budget.spent("s1", now - timedelta(days=40)) == pytest.approx(0.5 + 0.01 * 40, abs=0.011)
    assert len(read) <= 45
    assert len(list(st.runs_dir("s1").glob("*.json"))) == 200  # 지우지 않는다(사용자가 정하지 않은 자동 삭제는 만들지 않음)


def test_c7_runs_last_n_and_since_keep_order():
    from datetime import UTC, datetime, timedelta

    st = _sched_store()
    base = datetime(2026, 12, 1, tzinfo=UTC)
    rids = [_run(st, "s1", base + timedelta(hours=i), 0) for i in range(10)]
    assert [r["run_id"] for r in st.runs("s1", last=3)] == rids[-3:]
    assert [r["run_id"] for r in st.runs("s1")] == rids
    manual = rids[0] + "M"
    st.claim_run("s1", manual, {"schedule_id": "s1", "run_id": manual, "status": "completed"})
    assert manual in [r["run_id"] for r in st.runs("s1", since=base)]


def test_a_s13_restore_refuses_odd_session_id_and_paths_outside_workspace(tmp_path):
    import json

    from ohbuba.config import ohbuba_home
    from ohbuba.safety import backup

    home = ohbuba_home()
    assert "찾지 못했습니다" in backup.restore(home, "../x") or "쓸 수 없는" in backup.restore(home, "../x")
    ws, store = _store(tmp_path)
    f = ws / "a.txt"
    f.write_text("원본", encoding="utf-8")
    store.prepare(f)
    outside = tmp_path / "outside.txt"
    outside.write_text("밖", encoding="utf-8")
    mf = store.session_dir / "manifest.json"
    data = json.loads(mf.read_text(encoding="utf-8"))
    h = data["backed_up"][0]["workspace"]
    (store.session_dir / h / ".." / "evil.txt").parent.mkdir(parents=True, exist_ok=True)
    (store.session_dir / h / "../outside.txt").write_text("덮어씀", encoding="utf-8")
    data["backed_up"].append({"workspace": h, "path": "../outside.txt", "ts": 0})
    mf.write_text(json.dumps(data), encoding="utf-8")
    out = backup.restore(home, "s1")
    assert outside.read_text(encoding="utf-8") == "밖"
    assert "../outside.txt" in out and "작업 폴더 밖" in out


def test_cleanup_policy_is_written_down():
    text = (ROOT / "docs" / "history.md").read_text(encoding="utf-8")
    assert "자동으로 지우지 않습니다" in text and "git worktree remove" in text and "schedules/runs" in text


def test_c10_schedule_caps_reset_at_computer_midnight(monkeypatch):
    from datetime import UTC, datetime, timedelta
    from zoneinfo import ZoneInfo

    from ohbuba.schedule import limits

    st = _sched_store()
    now = datetime(2026, 12, 18, 3, 0, tzinfo=UTC)  # 서울은 12:00, UTC는 03:00
    _run(st, "s1", now - timedelta(hours=5), 1.0)  # UTC로는 어제 22:00, 서울로는 오늘 07:00
    budget = limits.Budget(st, {"schedule": {"default_timezone": "Asia/Seoul"}})
    monkeypatch.setattr(limits, "computer_zone", lambda n: UTC)
    assert budget.total_today(now) == 0  # 예약 시간대(서울)가 아니라 컴퓨터 시간대(UTC) 자정 기준
    monkeypatch.setattr(limits, "computer_zone", lambda n: ZoneInfo("Asia/Seoul"))
    assert budget.total_today(now) == pytest.approx(1.0)


def test_c10_computer_zone_is_the_local_zone():
    from datetime import UTC, datetime

    from ohbuba.schedule import limits

    now = datetime(2026, 12, 18, 3, 0, tzinfo=UTC)
    assert limits.computer_zone(now).utcoffset(now) == now.astimezone().utcoffset()
