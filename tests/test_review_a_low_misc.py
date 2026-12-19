"""점검 A 낮음(예약·설치·정리 묶음). 가짜 모델·임시 OHBUBA_HOME(conftest)만 쓴다."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "skills_2e"))

from fakes import FakeClock, make_rig  # noqa: E402
from ohbuba.config import ohbuba_home  # noqa: E402
from ohbuba.models.fake import text_response, tool_response  # noqa: E402


# ------------------------------------------------------------------ 5-11 꺼 둔 예약을 다시 켜기
def test_reenabling_a_schedule_counts_from_now_not_from_the_old_slot(ohbuba_home, tmp_path, clock):
    from ohbuba.schedule.scheduler import Scheduler
    from ohbuba.schedule.store import ScheduleStore
    from test_2b1_schedules import cfg, kinds, kst, make, set_clock

    store = ScheduleStore(ohbuba_home, cfg())
    make(store, "daily", {"daily": "09:00"}, tmp_path)
    set_clock(clock, kst(2026, 12, 16, 8, 0))
    Scheduler(store, clock, cfg()).tick()  # 다음 실행 시각(16일 09:00)을 저장했다
    store.set_enabled("daily", False)
    set_clock(clock, kst(2026, 12, 19, 8, 0))  # 꺼 둔 사이 프로그램도 꺼져 있어 tick이 없었다
    store.set_enabled("daily", True)
    sch = Scheduler(store, clock, cfg())
    assert kinds(sch.tick()) == []  # "3회 놓침" 알림이 오지 않는다
    assert store.runs("daily") == []
    set_clock(clock, kst(2026, 12, 19, 9, 0, 5))
    assert [k for _, k, _ in kinds(sch.tick())] != ["missed"]  # 켠 뒤의 첫 칸(19일 09:00)부터 센다
    assert len(sch.queue) == 1


# ------------------------------------------------------------------ 5-12 위 폴더 검색에서 설정 폴더 건너뛰기
def _search(tmp_path, args):
    rig = make_rig(tmp_path, [tool_response(("files_search", args)), text_response("끝")],
                   workspace_root=tmp_path, clock=FakeClock())
    rig.kernel.handle("찾아 줘")
    return [str(m["content"]) for m in rig.session.conversation if m["role"] == "tool"][0]


def test_searching_a_parent_folder_skips_the_ohbuba_folder(tmp_path):
    home = ohbuba_home()
    assert home.is_relative_to(tmp_path)  # 시험의 설정 폴더가 작업 폴더 안에 있다(위 폴더 검색과 같은 모양)
    (home / "skills" / "meeting").mkdir(parents=True)
    (home / "skills" / "meeting" / "SKILL.md").write_text("숨은낱말 스킬 본문\n", encoding="utf-8")
    (tmp_path / "note.txt").write_text("숨은낱말 내 메모\n", encoding="utf-8")
    out = _search(tmp_path, {"pattern": "숨은낱말"})
    assert "note.txt" in out and "스킬 본문" not in out
    assert "OhBuba 설정 폴더 안 파일" in out  # 건너뛴 것을 알린다


# ------------------------------------------------------------------ 5-13 경로 안의 스킬 이름
@pytest.mark.parametrize(("message", "loaded"), [
    ("review 해줘", True),
    ("코드 review.", True),
    ("src/review/x.py 고쳐줘", False),
    ("review.md 읽어 줘", False),
    ("my_review 함수 봐 줘", False),
])
def test_skill_name_inside_a_path_does_not_load_the_skill(tmp_path, monkeypatch, message, loaded):
    from skills2e_helpers import Rig2C, install

    install("review", desc="코드 검토 순서", body="검토순서표시\n")
    r = Rig2C(tmp_path, monkeypatch, [text_response("끝")], mode="high_only", answers=False)
    r.say(message)
    user_msg = next(m for m in r.rig.session.conversation if m["role"] == "user")
    assert ("검토순서표시" in user_msg["content"]) is loaded


# ------------------------------------------------------------------ 5-20 skill_find 설명
def test_skill_find_description_tells_about_the_automatic_retry():
    from ohbuba.tools.base import load_description

    text = load_description("skill_find")
    assert "조사 한 글자를 떼고 저절로 한 번 더 찾으므로" in text


# ------------------------------------------------------------------ I3 업데이트 뒤 색인 안내
def test_doctor_does_not_ask_to_rebuild_an_index_that_fills_itself(tmp_path):
    from ohbuba.memory.doctor import _index
    from ohbuba.sessionlog import SessionLog, trigram_supported

    if not trigram_supported():
        pytest.skip("이 SQLite에는 trigram 색인이 없다")
    db = ohbuba_home() / "state.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    log = SessionLog(db)
    with log._db:
        log._db.execute("INSERT INTO messages (session_id, role, text, ts, indexed) VALUES ('s', 'user', '옛 기록', 1.0, 0)")
    log.close()
    rows = _index(ohbuba_home(), {}, rebuild=False)
    assert rows[0][0] == "ok" and "다음 대화 때 저절로 채워짐" in rows[0][2]  # 재생성 명령을 권하지 않는다
    log = SessionLog(db)
    with log._db:  # 색인이 기다리는 표시도 없이 비면(진짜로 어긋남) 지금처럼 재생성을 권한다
        log._db.execute("UPDATE messages SET indexed = 1")
    log.close()
    rows = _index(ohbuba_home(), {}, rebuild=False)
    assert rows[0][0] == "warn" and rows[0][3] == "ohbuba doctor --rebuild-index"


# ------------------------------------------------------------------ 7-16 Telegram 폴링의 다른 예외
def test_unexpected_poll_error_marks_error_and_keeps_polling():
    import threading

    from ohbuba.gateway.telegram import TelegramAdapter

    adapter = TelegramAdapter.__new__(TelegramAdapter)
    adapter._stop = threading.Event()
    adapter.errors = []
    adapter.status = "connected"
    adapter.max_backoff_sec = 0
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] == 1:
            raise ValueError("update_id가 숫자가 아님")
        adapter._stop.set()
        return 0

    adapter.flush_progress = lambda: None
    adapter.poll_once = flaky
    adapter.poll_backoff = lambda failures: 0
    adapter._loop()
    assert calls["n"] == 2 and adapter.errors == ["poll:ValueError"]  # 스레드가 끝나지 않고 다시 받았다
    assert adapter.status == "connected"


# ------------------------------------------------------------------ 7-21 같은 문장은 한 곳에서
def test_shared_texts_come_from_one_place():
    from ohbuba.command_registry import LOCAL_ONLY_TEXT
    from ohbuba.gateway import hub
    from ohbuba.gateway.cards import EXPIRED_TEXT, HIGH_RISK_REMOTE_TEXT
    from ohbuba.gateway.telegram.adapter import RESULT_TEXT

    assert hub.EXPIRED_TEXT is EXPIRED_TEXT and RESULT_TEXT["expired"] is EXPIRED_TEXT
    assert RESULT_TEXT["high_risk_remote"] is HIGH_RISK_REMOTE_TEXT
    src = Path(__file__).resolve().parents[1] / "src" / "ohbuba"
    texts = {EXPIRED_TEXT: 1, HIGH_RISK_REMOTE_TEXT: 1, LOCAL_ONLY_TEXT: 1,
             "다른 곳에서 같은 봇을 이미 쓰고 있습니다. 그 프로그램을 끈 뒤 다시 시도하세요.": 1}
    for text, want in texts.items():
        found = sum(p.read_text(encoding="utf-8").count(text) for p in src.rglob("*.py"))
        assert found == want, text  # 정의한 곳 한 번만


# ------------------------------------------------------------------ 7-22 설정 읽기 한 곳
def test_config_read_errors_are_the_same_at_start_and_when_saving(tmp_path):
    from ohbuba import config_store
    from ohbuba.config import load_config
    from ohbuba.errors import ConfigError

    path = tmp_path / "config.yaml"
    for bad in ("a: [1\n", "- 1\n- 2\n"):
        path.write_text(bad, encoding="utf-8")
        with pytest.raises(ConfigError) as at_start:
            load_config(path)
        with pytest.raises(ConfigError) as at_save:
            config_store.read_raw(path)
        assert (at_start.value.what, at_start.value.why, at_start.value.next_step) == \
               (at_save.value.what, at_save.value.why, at_save.value.next_step)


# ------------------------------------------------------------------ 7-23 JSONL 기록 한 곳
def test_jsonl_logs_hide_secrets_stay_private_and_trim(tmp_path):
    import os

    from ohbuba.fileio import append_jsonl

    path = tmp_path / "log.jsonl"
    secret = "xai-" + "A" * 40
    for i in range(30):
        append_jsonl(path, {"i": i, "note": f"키 {secret}"}, keep_lines=5, max_bytes=400)
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert rows[-1]["i"] == 29 and rows[0]["i"] > 0 and len(rows) < 30  # 넘치면 마지막 줄들만 남는다
    assert secret not in path.read_text(encoding="utf-8")  # 한도 재검토 기록도 이제 비밀을 가린다
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600
