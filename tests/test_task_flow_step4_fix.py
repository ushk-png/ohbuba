"""작업 설계서 4단계 보완: 금지 풀기, 추측 보이기, 산출물 대조, 질문 규칙, 유형 어긋남, 읽기 유형의 쓰기 확인."""

from __future__ import annotations

import pytest

from ohbuba.kernel import intent, intent_checks, prohibit
from ohbuba.models.fake import text_response, tool_response
from test_task_flow_step5c import _make_kernel


def _kernel(tmp_path, responses, raw_cfg=None):
    kernel, sink, work, _home, obs = _make_kernel(tmp_path, responses, raw_cfg=raw_cfg)
    (work / "config.py").write_text("x = 0\n", encoding="utf-8")
    return kernel, sink, work, obs


def _record(type_name, goal="느린 까닭 찾기", guesses=()):
    return ("intent_set", {"relation": "새 일", "items": [{"goal": goal, "type": type_name}], "guesses": list(guesses)})


EDIT = ("files_edit", {"path": "config.py", "start_line": 1, "end_line": 1, "old_text": "x = 0", "new_text": "x = 1"})


# ------------------------------------------------------------------ 1. 금지 풀기
@pytest.mark.parametrize("text", [
    "config.py에 타임아웃 옵션을 추가해 줘", "config.py에 타임아웃 옵션 추가해", "config.py의 타임아웃을 30초로 바꿔 주세요",
    "add a timeout option to config.py", "In config.py, add a timeout option", "`config.py`에 옵션을 추가해 줘.",
])
def test_pointing_at_the_file_and_asking_releases_it(text):
    rules = prohibit.extract("config.py는 고치지 마")
    freed, _ = prohibit.releases(text, rules)
    assert [t for _, t in freed] == ["config.py"]


@pytest.mark.parametrize("text", [
    "config.py", "config.py에 뭐가 있어?", "config.py에 옵션을 추가하면 안 되나?", "\"config.py에 옵션을 추가해 줘\"라고 적혀 있어",
    "config.py에 옵션을 추가해 달라는 글이 있어", "config.py는 건드리지 말고 utils.py에 추가해 줘",
    "config.py에 있는 값을 참고해서 utils.py에 추가해 줘", "config.py에서 값을 가져와 추가해 줘", "myconfig.py에 옵션을 추가해 줘",
    "src/config.py에 옵션을 추가해 줘", "config.py의 설정을 utils.py에 추가해 줘", "config.py의 내용을 문서에 추가해 줘",
    "config.py에 대해 설명을 추가해 줘", "add a note to utils.py about config.py",
])
def test_mentions_questions_quotes_and_other_targets_keep_the_ban(text):
    freed, _ = prohibit.releases(text, prohibit.extract("config.py는 고치지 마"))
    assert freed == []


def test_only_the_pointed_target_is_released():
    rules = prohibit.extract("config.py는 고치지 마. db.py도 고치지 마")
    freed, _ = prohibit.releases("config.py에 옵션을 추가해 줘", rules)
    assert [t for _, t in freed] == ["config.py"]


# ------------------------------------------------------------------ 2. 추측 보이기
def test_guess_line_is_shown_but_not_kept_in_the_context(tmp_path):
    kernel, sink, _work, _obs = _kernel(tmp_path, [
        tool_response(_record("조사·비교", guesses=["모든 브라우저라고 가정함"])), text_response("정리했습니다.")])
    kernel.handle("비교해 줘")
    assert "추측: 모든 브라우저라고 가정함" in sink.responses[-1].text
    assert all("추측: " not in str(m.get("content")) for m in kernel._session.conversation)


def test_no_guess_leaves_the_answer_as_it_is(tmp_path):
    kernel, sink, _work, _obs = _kernel(tmp_path, [tool_response(_record("조사·비교")), text_response("정리했습니다.")])
    kernel.handle("비교해 줘")
    assert "추측" not in sink.responses[-1].text


# ------------------------------------------------------------------ 3. 산출물 대조
def test_missing_deliverables():
    request = "최종적으로 보고서, 요약표, 실행 스크립트를 제출해 줘"
    assert intent_checks.missing_deliverables(request, ["보고서와 요약표, 실행 스크립트 만들기"]) == []
    assert intent_checks.missing_deliverables(request, ["보고서와 요약표 만들기"]) == ["제출물: 실행 스크립트"]
    assert intent_checks.missing_deliverables("고쳐 줘", []) == []


def test_missing_deliverable_is_told_once_without_an_extra_call(tmp_path):
    kernel, _sink, _work, _obs = _kernel(tmp_path, [
        tool_response(_record("만들기", goal="보고서와 요약표 만들기")), tool_response(("files_read", {"path": "config.py"})),
        text_response("끝")])
    kernel.handle("최종적으로 보고서, 요약표, 실행 스크립트를 제출해 줘")
    notes = [m for m in kernel._session.conversation if "항목 목록에 없는 것" in str(m.get("content"))]
    assert len(notes) == 1 and "실행 스크립트" in notes[0]["content"]


# ------------------------------------------------------------------ 5. 질문 규칙
def test_ask_rules_off_keeps_the_instructions_and_on_appends_them(tmp_path):
    prompts = []
    for name, cfg in (("default", None), ("off", {"ask_rules": {"enabled": False}}), ("on", {"ask_rules": {"enabled": True}})):
        kernel, *_ = _kernel(tmp_path / name, [text_response("네")], cfg)
        kernel.handle("안녕")
        prompts.append(kernel._session.system_prompt.replace(str(tmp_path / name), ""))
    assert intent_checks.ASK_PROMPT not in prompts[0] and prompts[0] == prompts[1]
    assert intent_checks.ASK_PROMPT in prompts[2]


# ------------------------------------------------------------------ 6. 유형 어긋남
def test_type_mismatch_judgement():
    state = intent_checks.State
    number = intent.TYPES.index
    assert intent_checks.type_mismatch(number("원인 찾기"), state(changed_existing=True))
    assert not intent_checks.type_mismatch(number("원인 찾기"), state(commands=True, ran=True))
    assert intent_checks.type_mismatch(number("조사·비교"), state(created=True))
    assert not intent_checks.type_mismatch(number("조사·비교"), state(tools=5))
    assert intent_checks.type_mismatch(number("고치기"), state())
    assert not intent_checks.type_mismatch(number("고치기"), state(changed_existing=True))
    assert intent_checks.type_mismatch(number("바로 답"), state(tools=3))
    assert not intent_checks.type_mismatch(number("실행·정리"), state(ran=True))


@pytest.mark.parametrize("enabled,expected", [(True, 1), (False, 0)])
def test_type_mismatch_is_recorded_as_a_number_only(tmp_path, enabled, expected):
    kernel, sink, _work, obs = _kernel(tmp_path, [tool_response(_record("고치기")), text_response("끝")],
                                       {"type_check": {"enabled": enabled}})
    kernel.handle("고쳐 줘")
    rows = obs.db.execute("SELECT detail FROM events WHERE kind = 'type_mismatch'").fetchall()
    assert len(rows) == expected and all(r[0] == f"type={intent.TYPES.index('고치기')}" for r in rows)
    assert "어긋" not in sink.responses[-1].text


# ------------------------------------------------------------------ 7. 읽기 유형의 쓰기 확인
def test_first_write_of_a_read_item_is_sent_back_once(tmp_path):
    kernel, _sink, work, _obs = _kernel(tmp_path, [
        tool_response(_record("원인 찾기"), EDIT), tool_response(EDIT), text_response("끝")])
    kernel.handle("왜 느린지 알려 줘")
    sent_back = [m for m in kernel._session.conversation if "읽기만 하는 일" in str(m.get("content"))]
    assert len(sent_back) == 1 and (work / "config.py").read_text(encoding="utf-8") == "x = 1\n"


@pytest.mark.parametrize("type_name,cfg", [("고치기", None), ("원인 찾기", {"read_write_check": {"enabled": False}})])
def test_write_items_and_the_off_switch_run_at_once(tmp_path, type_name, cfg):
    kernel, _sink, work, _obs = _kernel(tmp_path, [tool_response(_record(type_name), EDIT), text_response("끝")], cfg)
    kernel.handle("타임아웃 봐 줘")
    assert (work / "config.py").read_text(encoding="utf-8") == "x = 1\n"


def test_temporary_repro_files_are_not_a_write(tmp_path):
    repro = ("files_edit", {"path": ".ohbuba/repro/a.py", "start_line": 1, "end_line": 0, "old_text": "", "new_text": "print(1)"})
    kernel, _sink, work, _obs = _kernel(tmp_path, [tool_response(_record("원인 찾기"), repro), text_response("끝")])
    kernel.handle("왜 느린지 알려 줘")
    assert not any("읽기만 하는 일" in str(m.get("content")) for m in kernel._session.conversation)
