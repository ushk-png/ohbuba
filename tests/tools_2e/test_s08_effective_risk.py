"""S8: 실효 위험. 확인 없는 read는 중위험, delete는 고위험, 작업 공간 밖은 경고 카드, 비git 덮어쓰기는 고위험,
사용자 메시지에 도구 이름과 모든 경로가 글자 그대로 있으면 사용자 요청(고위험이면 알림 후 진행), 없으면 에이전트 작업(카드)."""

from __future__ import annotations

import pytest
from tools2e_helpers import (  # noqa: I001
    Rig2C,
    call_cards,
    install,
    spec,
    store_now,
    text_response,
    tool_texts,
    tools_config,
    use,
)

from ohbuba.skills import toolrisk

pytestmark = pytest.mark.usefixtures("confirm_high")  # 카드 규칙 시험(지금의 중위험까지 확인)

PATH_PARAM = {"out": {"type": "string", "kind": "path", "access": "write", "description": "파일"}}
DELETE_PARAM = {"out": {"type": "string", "kind": "path", "access": "delete", "description": "파일"}}


def test_s8_read_declaration_is_medium_until_the_box_is_checked():
    cfg = tools_config()
    install(spec("echo-a"), config=cfg)
    install(spec("echo-b"), read_confirmed=True, config=cfg)
    store = store_now(cfg)
    assert store.entry("echo-a")["risk"] == "medium" and store.entry("echo-b")["risk"] == "read"
    meta = store.read_meta("echo-a")
    assert toolrisk.definition_tier(meta, read_confirmed=False) == "medium"
    assert toolrisk.definition_tier(meta, read_confirmed=True) == "read"
    high = store.read_meta("echo-a").__class__(**{**meta.__dict__, "risk": "high"})
    assert toolrisk.definition_tier(high, read_confirmed=True) == "high"  # 선언보다 낮아지지 않는다


def test_s8_path_judgements(tmp_path):
    install(spec("w", script="write.py", risk="medium", params=PATH_PARAM))
    install(spec("d", script="write.py", risk="medium", params=DELETE_PARAM))
    store = store_now()
    ws = tmp_path / "plain"
    ws.mkdir()
    (ws / "old.txt").write_text("x", encoding="utf-8")
    w, d = store.read_meta("w"), store.read_meta("d")
    kw = dict(read_confirmed=False, workspace=ws.as_posix(), home=str(tmp_path / "home"))
    assert toolrisk.call_tier(d, {"out": "old.txt"}, workspace_in_git=True, **kw)[0] == "high"
    assert toolrisk.call_tier(w, {"out": "old.txt"}, workspace_in_git=False, **kw)[0] == "high"   # 비git 기존 파일 덮어쓰기
    assert toolrisk.call_tier(w, {"out": "new.txt"}, workspace_in_git=False, **kw)[0] == "medium"  # 새 파일
    assert toolrisk.call_tier(w, {"out": "old.txt"}, workspace_in_git=True, **kw)[0] == "medium"   # git이면 되돌릴 수 있다
    tier, judged = toolrisk.call_tier(w, {"out": str(tmp_path / "elsewhere.txt")}, workspace_in_git=True, **kw)
    assert judged[0].outside


def _rig(tmp_path, monkeypatch, steps, mode="medium_up", **kw):
    return Rig2C(tmp_path, monkeypatch, steps, mode=mode, config=tools_config(), **kw)


@pytest.mark.usefixtures("confirm_medium")
def test_s8_agent_call_gets_a_card_in_medium_up_and_runs_after_approval(tmp_path, monkeypatch):
    install(spec("echo-words"), config=tools_config())
    r = _rig(tmp_path, monkeypatch, [use("echo-words", {"text": "안녕"}), text_response("끝")])
    r.say("인사말을 출력해 줘")
    assert len(call_cards(r)) == 1
    assert "ARGV=['안녕']" in tool_texts(r)[0]


def test_s8_user_request_with_the_tool_name_runs_without_a_card(tmp_path, monkeypatch):
    install(spec("echo-words"), config=tools_config())
    r = _rig(tmp_path, monkeypatch, [use("echo-words", {"text": "안녕"}), text_response("끝")], answers=False)
    r.say("echo-words 도구로 안녕을 출력해 줘")
    assert call_cards(r) == [] and "ARGV=['안녕']" in tool_texts(r)[0]


@pytest.mark.parametrize("mode", ("high_only", "medium_up"))
def test_s8_delete_path_is_high_notice_when_user_named_everything_card_otherwise(tmp_path, monkeypatch, mode):
    cfg = tools_config()
    install(spec("del-file", script="write.py", risk="medium", params=DELETE_PARAM), config=cfg)
    r = Rig2C(tmp_path, monkeypatch, [use("del-file", {"out": "a.txt"}), text_response("끝")], mode=mode, config=cfg,
              answers=False)
    r.say("del-file 도구로 a.txt 를 처리해 줘")
    assert call_cards(r) == [] and r.notes  # 알림 후 진행
    r2 = Rig2C(tmp_path / "second", monkeypatch, [use("del-file", {"out": "a.txt"}), text_response("끝")], mode=mode,
               config=cfg, answers=False)
    r2.say("파일 정리를 해 줘")  # 도구 이름도 경로도 없다 → 에이전트 작업
    cards = call_cards(r2)
    assert len(cards) == 1 and "고위험" in cards[0].impact


def test_s8_outside_path_shows_a_warning_card_even_when_the_user_asked(tmp_path, monkeypatch):
    cfg = tools_config()
    install(spec("w", script="write.py", risk="medium", params=PATH_PARAM), config=cfg)
    outside = (tmp_path / "outside.txt").as_posix()
    r = Rig2C(tmp_path, monkeypatch, [use("w", {"out": outside}), text_response("끝")], mode="high_only", config=cfg,
              answers=False)
    r.say(f"w 도구로 {outside} 에 써 줘")
    assert len(call_cards(r)) == 1
    assert not (tmp_path / "outside.txt").exists()  # 거절했으니 실행하지 않았다


def test_s8_non_git_overwrite_is_high_and_carded_in_high_only(tmp_path, monkeypatch):
    cfg = tools_config()
    install(spec("w", script="write.py", risk="medium", params=PATH_PARAM), config=cfg)
    r = Rig2C(tmp_path, monkeypatch, [use("w", {"out": "a.txt"}), text_response("끝")], mode="high_only", config=cfg,
              answers=False, repo=False)
    r.say("내용을 저장해 줘")
    assert len(call_cards(r)) == 1
    assert (r.work / "a.txt").read_text(encoding="utf-8") == "x\n"  # 거절해서 덮어쓰지 않았다
