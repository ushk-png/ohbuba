"""S7: 도구 정의 검증. S15: not_for. tools_enabled가 꺼져 있으면 모델에게 도구 목록이 가지 않는다."""

from __future__ import annotations

import pytest
import yaml
from tools2e_helpers import (  # noqa: I001
    Rig2C,
    install,
    model_tool_names,
    spec,
    store_now,
    text_response,
    tool_files,
    tools_config,
)

from ohbuba.errors import ToolError


def _problems(data, files=None):
    store = store_now()
    draft = store.write_draft(files or tool_files(data), mode="new", requested=True)
    return store.check(draft)["problems"]


def test_s7_a_good_definition_passes():
    assert _problems(spec("echo-words")) == []


@pytest.mark.parametrize("bad, words", [
    (dict(command="python echo.py {text}"), "목록"),                  # 쉘 문자열 command
    (dict(params={"path": {"type": "string"}}), "경로"),               # access 없는 경로 인자(이름이 경로처럼 보임)
    (dict(params={"target": {"type": "string", "kind": "path"}}), "access"),
    (dict(not_for=""), "not_for"),
    (dict(name="files_read"), "name"),  # 내장 이름은 형식부터 맞지 않는다
])
def test_s7_bad_definitions_are_refused(bad, words):
    data = spec("echo-words")
    if "params" in bad:
        data["parameters"] = bad.pop("params")
        data["command"] = ["python", "{tool_dir}/echo.py", "{" + next(iter(data["parameters"])) + "}"]
    data.update(bad)
    problems = _problems(data, tool_files(data, "echo.py"))
    assert problems and any(words in p for p in problems), problems


def test_s7_builtin_and_existing_names_collide():
    store = store_now()
    builtin = sorted(store.builtin)[0]
    assert builtin  # 내장 도구 이름 목록이 있다
    install(spec("echo-words"))
    problems = _problems(spec("echo-words"))  # 같은 이름의 새 도구
    assert any("이미" in p or "같은 이름" in p or "겹" in p for p in problems), problems


def test_s7_tools_disabled_sends_no_tool_list(tmp_path, monkeypatch):
    cfg = tools_config(tools_enabled=False)  # 사용자가 끈 경우(기본은 켜짐: 사용자 결정)
    install(spec("echo-words"), read_confirmed=True, config=cfg)
    r = Rig2C(tmp_path, monkeypatch, [text_response("끝")], config=cfg)
    names = model_tool_names(r)
    assert not any(n.startswith("user_") for n in names) and "tool_draft_write" not in names


def test_s7_tools_enabled_lists_the_approved_tool(tmp_path, monkeypatch):
    cfg = tools_config()
    install(spec("echo-words"), read_confirmed=True, config=cfg)
    r = Rig2C(tmp_path, monkeypatch, [text_response("끝")], config=cfg)
    names = model_tool_names(r)
    assert "user_echo-words" in names and "tool_draft_write" in names


def test_s7_approve_refuses_a_broken_draft():
    store = store_now()
    data = spec("echo-words", command="python echo.py")
    draft = store.write_draft({"tool.yaml": yaml.safe_dump(data, allow_unicode=True), "echo.py": "print(1)\n"},
                              mode="new", requested=True)
    with pytest.raises(ToolError):
        store.approve(draft.id)


def test_s15_missing_not_for_is_refused_and_present_not_for_reaches_the_model(tmp_path, monkeypatch):
    data = spec("echo-words")
    data.pop("not_for")
    assert any("not_for" in p for p in _problems(data))
    cfg = tools_config()
    install(spec("echo-words"), config=cfg)
    r = Rig2C(tmp_path, monkeypatch, [text_response("끝")], config=cfg)
    desc = next(d["function"]["description"] for d in r.kernel._visible_defs() if d["function"]["name"] == "user_echo-words")
    assert "쓰지 말 것: 파일을 지우거나 네트워크를 쓰는 일" in desc
