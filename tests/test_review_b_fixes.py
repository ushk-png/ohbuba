"""점검 B(문서·비용·데이터 안전) 수정 시험. 항목 번호는 점검 보고서의 번호(S=데이터, C=비용, D=문서)."""

from __future__ import annotations

import pytest

from fakes import make_rig
from ohbuba.memory.store import CONFIRMED, Entry, MemoryStore
from ohbuba.models.fake import text_response

# --- S1: 손으로 고친 기억 파일 줄을 다음 저장 때 지우지 않는다 ------------------------------------


def _entry(eid: str, text: str) -> Entry:
    return Entry(eid, CONFIRMED, "2026-12-18 10:00", "s1", text, "user")


def test_s1_manual_lines_survive_add_and_remove(tmp_path):
    store = MemoryStore(tmp_path / "home", "p1")
    store.add(_entry("m-000001", "존댓말 선호"))
    path = store.path("user")
    manual = ["# 내 메모: 이 파일은 손으로도 고친다", "회의는 오전이 좋음", "\t- 탭으로 들여쓴 항목", "  들여쓴 고아 줄"]
    path.write_text("\n".join(manual) + "\n" + path.read_text(encoding="utf-8"), encoding="utf-8")

    store.add(_entry("m-000002", "짧은 설명 선호"))
    store.remove("m-000001")
    store.add(_entry("m-000003", "세 번째"))

    text = path.read_text(encoding="utf-8")
    for line in manual:
        assert text.count(line) == 1, line  # 남아 있고, 저장할 때마다 늘어나지도 않는다
    again = MemoryStore(tmp_path / "home", "p1")
    assert [e.id for e in again.load("user")] == ["m-000002", "m-000003"]
    assert [e.text for e in again.load("user")] == ["짧은 설명 선호", "세 번째"]  # 고아 줄이 본문으로 섞이지 않는다


def test_s1_previous_version_is_backed_up(tmp_path):
    store = MemoryStore(tmp_path / "home", "p1")
    store.add(_entry("m-000001", "첫 기억"))
    before = store.path("user").read_text(encoding="utf-8")
    store.add(_entry("m-000002", "둘째 기억"))
    assert store.path("user").with_name("user.md.bak").read_text(encoding="utf-8") == before


def test_s1_clean_file_has_no_kept_section(tmp_path):
    store = MemoryStore(tmp_path / "home", "p1")
    store.add(_entry("m-000001", "첫 기억"))
    store.add(_entry("m-000002", "둘째 기억"))
    assert "지우지 않고 남겨" not in store.path("user").read_text(encoding="utf-8")


# --- C1: /정리·[새 대화] 뒤에는 직전 대화의 맥락 크기로 상한을 판정하지 않는다 ----------------------


def test_c1_new_conversation_forgets_previous_context_size(tmp_path):
    rig = make_rig(tmp_path, [text_response("새 대화의 답입니다.")])
    rig.session.last_input_tokens = 130_000  # 상한(120,000)을 넘은 직전 대화
    rig.kernel.tidy()
    assert rig.session.last_input_tokens is None
    rig.kernel.handle("안녕")
    assert rig.sink.responses[-1].outcome == "answer"
    assert len(rig.model.requests) == 1


# ---------------------------------------------------------------- 데이터 안전(점검 B 중간)
def test_s5_corrupt_state_db_gives_a_guided_error_not_a_traceback(tmp_path, monkeypatch):
    import io

    from ohbuba.cli import main
    from ohbuba.config import ohbuba_home
    from ohbuba.models.fake import FakeModel

    (tmp_path / "ws").mkdir()
    monkeypatch.chdir(tmp_path / "ws")
    ohbuba_home().mkdir(parents=True, exist_ok=True)
    (ohbuba_home() / "state.db").write_bytes(b"not a database" * 200)
    out, err = io.StringIO(), io.StringIO()
    code = main(["run", "x"], model_factory=lambda _cfg: FakeModel([text_response("x")]),
                stdin=io.StringIO(""), stdout=out, stderr=err)
    assert code == 2
    assert "state.db" in err.getvalue() and "ohbuba doctor" in err.getvalue()
    assert "Traceback" not in err.getvalue()


def test_s4_secure_delete_is_on_and_wal_is_emptied_after_delete_forever(tmp_path):
    from ohbuba.sessionlog import SessionLog

    log = SessionLog(tmp_path / "state.db")
    assert log._db.execute("PRAGMA secure_delete").fetchone()[0] == 1
    log.record("s1", "/p", "user", "지울 비밀 문장 가나다", ts=1.0, conversation_id="c1", channel="web", kind="chat")
    log.delete_forever("c1")
    wal = tmp_path / "state.db-wal"
    assert not wal.exists() or "지울 비밀 문장".encode() not in wal.read_bytes()


def test_s2_snapshot_is_private_names_its_conversation_and_goes_with_delete_forever(tmp_path):
    import json
    import os

    from ohbuba.config import ohbuba_home
    from ohbuba.models.recovery import QUOTA, ProviderError

    def quota(_request):
        raise ProviderError("한도", "없음", "기다리기", kind=QUOTA, status=429)

    rig = make_rig(tmp_path, [quota])
    rig.kernel.handle("비밀 일")
    snap = ohbuba_home() / "paused" / f"{rig.session.session_id}.json"
    assert snap.is_file()
    if os.name != "nt":
        assert snap.stat().st_mode & 0o077 == 0
    assert json.loads(snap.read_text(encoding="utf-8"))["conversation_id"] == rig.kernel.conversation_id
    rig.kernel._session_log.delete_forever(rig.kernel.conversation_id)
    assert not snap.exists()


def test_s3_trash_message_names_what_stays(tmp_path):
    from ohbuba import history

    rig = make_rig(tmp_path, [text_response("답")])
    rig.kernel.handle("안녕")
    text = history.delete_one(rig.kernel, None, rig.kernel.conversation_id)
    assert "검색 기록" in text and "장부" in text


def test_s7_first_change_keeps_the_users_original_config(tmp_path):
    from ohbuba import config_store

    target = tmp_path / "config.yaml"
    original = "# 내가 쓴 주석\nmodel: {name: grok-4}\n"
    target.write_text(original, encoding="utf-8")
    config_store.update({"limits.hard_max_minutes": 20}, path=target)
    config_store.update({"limits.hard_max_minutes": 21}, path=target)
    assert (tmp_path / "config.yaml.orig").read_text(encoding="utf-8") == original
    assert "hard_max_minutes: 21" in target.read_text(encoding="utf-8")


def test_s8_corrupt_rules_file_is_kept_aside_before_overwrite(tmp_path):
    from ohbuba.safety.rules import RuleStore

    path = tmp_path / "approvals" / "rules.yaml"
    path.parent.mkdir(parents=True)
    broken = "rules: [ {id: 1, scope: global\n"
    path.write_text(broken, encoding="utf-8")
    store = RuleStore(tmp_path)
    assert store.corrupt
    store.add("folder", "files_read", "tool", "", "read", str(tmp_path))
    kept = list(path.parent.glob("rules.yaml.corrupt-*"))
    assert len(kept) == 1 and kept[0].read_text(encoding="utf-8") == broken


def test_s8_two_stores_keep_each_others_rules(tmp_path):
    from ohbuba.safety.rules import RuleStore

    a, b = RuleStore(tmp_path), RuleStore(tmp_path)
    a.add("folder", "files_read", "tool", "", "read", str(tmp_path))
    b.add("folder", "files_write", "tool", "", "read", str(tmp_path))
    fresh = RuleStore(tmp_path)
    assert sorted(r.tool for r in fresh.all()) == ["files_read", "files_write"]
    b.delete(next(r.id for r in b.all() if r.tool == "files_write"))
    assert [r.tool for r in RuleStore(tmp_path).all()] == ["files_read"]


# ---------------------------------------------------------------- 비용과 속도(점검 B 중간)
def test_c2_review_cost_is_counted_and_a_pause_does_not_escape(tmp_path):
    from ohbuba.models.recovery import QUOTA, ProviderPause

    rig = make_rig(tmp_path, [text_response("답"), text_response("기준: 전체\n판정: PASS\n인용: -\n이유: -\n수정: -")])
    rig.kernel.handle("안녕")
    rig.kernel.review()
    row = rig.observer._db.execute("SELECT cost_usd, model FROM calls WHERE purpose = 'review'").fetchone()
    assert row is not None and row["cost_usd"] is not None and row["cost_usd"] > 0

    def paused(_request):
        raise ProviderPause("한도", "없음", "기다리기", kind=QUOTA)

    (tmp_path / "b").mkdir()
    rig2 = make_rig(tmp_path / "b", [text_response("답"), paused])
    rig2.kernel.handle("안녕")
    assert rig2.kernel.review() is None  # 밖으로 새지 않는다
    assert rig2.sink.responses[-1].outcome == "error"


def test_c3_timeout_is_not_retried_when_no_time_is_left():
    from ohbuba.models.base import ModelRequest
    from ohbuba.models.fake import FakeModel
    from ohbuba.models.recovery import RATE, TIMEOUT, ProviderError, RecoveringModel, RetryPolicy

    seen: list[float | None] = []
    clock = [0.0]

    def step(kind):
        def run(request):
            seen.append(request.timeout_sec)
            if kind == TIMEOUT:
                clock[0] += request.timeout_sec  # 남은 시간을 다 쓰고 끊겼다
            raise ProviderError("오류", "이유", "다음", kind=kind)
        return run

    def ok(request):
        seen.append(request.timeout_sec)
        return text_response("ok")

    req = ModelRequest(messages=[{"role": "user", "content": "hi"}], tools=[], conv_id="c", model="m", timeout_sec=900)
    sleeps: list[float] = []
    model = RecoveringModel(FakeModel([step(TIMEOUT), ok]), RetryPolicy(), sleep=sleeps.append, jitter=lambda: 0.0,
                            monotonic=lambda: clock[0])
    with pytest.raises(ProviderError):
        model.complete(req)
    assert seen == [900] and sleeps == []  # 900초를 다 쓴 뒤 900초를 더 주지 않는다

    seen.clear()
    model = RecoveringModel(FakeModel([step(RATE), ok]), RetryPolicy(), sleep=sleeps.append, jitter=lambda: 0.0)
    model.complete(req)
    assert seen == [900, 899]  # 기다린 1초만큼 줄여 다시 보낸다


def test_c4_image_is_sent_only_in_its_own_turn(tmp_path):
    rig = make_rig(tmp_path, [text_response("봤어요"), text_response("둘째")])
    img = tmp_path / "ws" / "pic.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
    rig.kernel.handle("이 그림 봐", images=[str(img)])
    rig.kernel.handle("고마워")
    second = rig.model.requests[-1].messages
    assert not any(m.get("x_images") for m in second)
    assert any("pic.png" in str(m.get("content")) for m in second if m.get("role") == "user")


def test_c5_check_timeout_stops_without_another_model_call(tmp_path):
    from ohbuba.checks.runner import TIMED_OUT_NOTE

    def slow_check(_session):
        return f"pytest가 120{TIMED_OUT_NOTE}"

    rig = make_rig(tmp_path, [text_response("고쳤어요"), text_response("다시")], checks=[slow_check])
    rig.kernel.handle("고쳐 줘")
    assert len(rig.model.requests) == 1
    assert rig.sink.responses[-1].outcome == "error"
    assert "검사를 끝내지 못" in rig.sink.responses[-1].text


# ---------------------------------------------------------------- 문서와 오류 문구(점검 B 중간)
def test_d1_readme_matches_login_and_names_data_place():
    from pathlib import Path

    text = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
    assert "XAI_API_KEY" not in text and "ohbuba login" in text
    assert "~/.ohbuba" in text and "docs/history.md" in text


def test_d2_help_command_lists_registry_commands(tmp_path):
    from ohbuba.command_registry import COMMANDS
    from ohbuba.commands import handle_command

    rig = make_rig(tmp_path, [text_response("x")])
    for word in ("/도움말", "/help"):
        text = handle_command(word, rig.kernel, rig.observer)
        assert text is not None and "알 수 없는 명령" not in text
        assert all(c.slash in text for c in COMMANDS if c.available)
        assert "/기록" in text


def test_d3_internal_error_tells_the_user_what_to_do(tmp_path):
    def boom(_request):
        raise ValueError("버그")

    rig = make_rig(tmp_path, [boom])
    rig.kernel.handle("안녕")
    text = rig.sink.responses[-1].text
    assert "ohbuba doctor" in text and "사용자에게 알리고" not in text


def test_d4_daily_budget_is_a_checked_setting():
    from ohbuba import config_schema
    from ohbuba.errors import ConfigError

    assert "budget.daily_usd" in config_schema.BY_PATH
    with pytest.raises(ConfigError):
        config_schema.validate({"budget": {"daily_usd": "abc"}}, known_roots=frozenset({"budget"}))
