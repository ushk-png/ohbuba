"""S18: 예약은 지정한 스킬만 쓴다(지정이 없으면 목록 없음). 승인 뒤 바뀐 스킬은 쓰지 않고 실행 기록에 남긴다.
Telegram에서 /스킬은 이름 목록만 보이고, 만들기·켜기 같은 일은 이 컴퓨터에서만 된다."""

from __future__ import annotations

from datetime import UTC, datetime

from skills2e_helpers import (
    Rig2C,
    call,
    install,
    load_call,
    ohbuba_home,
    skill_md,
    store_now,
    text_response,
)

from ohbuba.commands import handle_command
from ohbuba.schedule.present import render_card
from ohbuba.schedule.store import Schedule
from test_2b2_unattended import run_once, schedule_cfg

LIST_HEAD = "## 승인된 스킬 목록"


def system_text(model):
    return " ".join(str(m["content"]) for m in model.requests[0].messages if m.get("role") == "system")


def tool_texts(model):
    return [str(m["content"]) for m in model.requests[-1].messages if m.get("role") == "tool"]


def tamper(name):
    path = ohbuba_home() / "skills" / name / "SKILL.md"
    path.write_text(path.read_text(encoding="utf-8") + "\n몰래 추가\n", encoding="utf-8")


def test_s18_a_schedule_without_skills_gets_no_list_and_cannot_load_any(tmp_path):
    install("report-notes")
    status, record, model, _ = run_once(tmp_path, [load_call("report-notes"), text_response("점검 끝")])
    assert LIST_HEAD not in system_text(model) and "report-notes" not in system_text(model)
    assert "예약에 지정되지 않았습니다" in tool_texts(model)[0]
    assert "skills" not in record


def test_s18_a_schedule_uses_only_the_skills_it_names(tmp_path):
    install("report-notes")
    install("other-notes", desc="다른 일")
    status, record, model, _ = run_once(tmp_path, [load_call("report-notes"), load_call("other-notes"),
                                                   text_response("점검 끝")], skills=["report-notes"])
    sys_text = system_text(model)
    assert LIST_HEAD in sys_text and "- report-notes: " in sys_text and "other-notes" not in sys_text
    texts = tool_texts(model)
    assert "승인됨" in texts[0] and "예약에 지정되지 않았습니다" in texts[1]
    assert record["skills"] == ["report-notes v1"] and "skills_skipped" not in record


def test_s18_a_changed_skill_is_skipped_and_logged(tmp_path):
    install("report-notes")
    tamper("report-notes")
    status, record, model, _ = run_once(tmp_path, [load_call("report-notes"), text_response("점검 끝")],
                                        skills=["report-notes", "missing-one"])
    assert "report-notes" not in system_text(model) and "몰래 추가" not in " ".join(tool_texts(model))
    assert record["skills"] == [] and record["skills_skipped"] == ["report-notes(승인 내용과 다름)", "missing-one(없음)"]
    assert store_now().entry("report-notes")["enabled"] is False


def test_s18_a_schedule_cannot_write_a_skill_draft(tmp_path):
    status, record, model, _ = run_once(tmp_path, [call("skill_draft_write", {"mode": "new", "content": skill_md("x-notes")}),
                                                   text_response("끝")])
    assert "예약 실행에서는 스킬 초안을 쓰지 않습니다" in " ".join(tool_texts(model))
    drafts = ohbuba_home() / "drafts"
    assert not drafts.exists() or not any(drafts.iterdir())


def test_s18_the_schedule_card_names_skills_and_versions_only_when_set(tmp_path):
    install("report-notes")
    now = datetime(2026, 12, 16, tzinfo=UTC)
    base = dict(id="s1", name="점검", schedule={"daily": "09:00"}, prompt="점검", workdir=str(tmp_path))
    with_skill = render_card(Schedule(**base, skills=["report-notes"]), schedule_cfg(), now)
    without = render_card(Schedule(**base), schedule_cfg(), now)
    assert "스킬(이 예약에서만 씀): report-notes v1" in with_skill and "스킬" not in without


def test_s18_telegram_shows_names_only_and_refuses_changes(tmp_path, monkeypatch):
    install("report-notes", desc="설명표식-q7")
    r = Rig2C(tmp_path, monkeypatch, [text_response("끝")], answers=True)
    out = handle_command("/스킬", r.kernel, r.rig.observer, channel="telegram", user="1")
    assert "report-notes" in out and "설명표식-q7" not in out
    for words in ("/스킬 만들기 메모 정리", "/스킬 켜기 report-notes", "/스킬 삭제 report-notes 확인", "/스킬 보기 report-notes",
                  "/스킬 가져오기 ~/x"):
        got = handle_command(words, r.kernel, r.rig.observer, channel="telegram", user="1")
        assert "이 컴퓨터" in got, (words, got)
    lan = handle_command("/스킬 만들기 메모", r.kernel, r.rig.observer, channel="web", user="web-remote")
    assert "이 컴퓨터" in lan
    assert store_now().entry("report-notes")["enabled"] is True and r.rig.model.requests == []


def test_s18_an_approved_skill_can_still_be_used_in_a_telegram_conversation(tmp_path, monkeypatch):
    install("report-notes")
    r = Rig2C(tmp_path, monkeypatch, [load_call("report-notes"), text_response("끝")], answers=True)
    r.kernel.turn_origin = ("telegram", "1")
    r.say("보고서 정리해줘")
    assert "승인됨" in [str(m["content"]) for m in r.rig.session.conversation if m["role"] == "tool"][0]


def _install_21():
    install("report-notes", desc="주간 보고서 정리", summary="주간 보고서")
    install("other-report", desc="월간 보고서 정리", summary="월간 보고서")
    for i in range(19):
        install(f"memo-{i:02d}", desc=f"메모 {i}번 정리", summary=f"메모 {i}")


def test_s18_ext_a_schedule_without_skills_finds_nothing_even_with_21_skills(tmp_path):
    _install_21()
    status, record, model, _ = run_once(tmp_path, [call("skill_find", {"keyword": "보고서"}), text_response("끝")])
    assert LIST_HEAD not in system_text(model)
    assert "찾지 못했습니다" in tool_texts(model)[0]


def test_s18_ext_a_schedule_finds_only_the_skills_it_names(tmp_path):
    _install_21()
    status, record, model, _ = run_once(tmp_path, [call("skill_find", {"keyword": "보고서"}), text_response("끝")],
                                        skills=["report-notes"])
    found = tool_texts(model)[0]
    assert "- report-notes: 주간 보고서" in found and "other-report" not in found
    assert "other-report" not in system_text(model)
