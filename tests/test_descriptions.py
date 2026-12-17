"""도구 설명 파일 자동 점검: 여섯 부분이 모두 있고, 특히 '언제 쓰지 않는가'가 비어 있지 않다."""

from __future__ import annotations

import re

import pytest

from ohbuba.tools.registry import default_registry

PARTS = ["언제 쓰는가", "언제 쓰지 않는가", "파라미터", "반환", "주의"]


def check_description(text: str) -> list[str]:
    """문제 목록을 돌려준다(비어 있으면 통과)."""
    problems: list[str] = []
    if len([ln for ln in text.splitlines() if ln.strip()]) < 6:
        problems.append("줄이 6개 미만(한 줄 요약 + 다섯 부분이 필요)")
    for part in PARTS:
        match = re.search(rf"^{part}[^:]*:[ \t]*(.*)$", text, re.MULTILINE)
        if not match:
            problems.append(f"'{part}' 부분이 없음")
        elif len(match.group(1).strip()) < 10:
            problems.append(f"'{part}'가 비어 있거나 너무 짧음")
    return problems


GOOD = """요약 한 줄이다.
언제 쓰는가: 파일 내용을 읽어야 할 때 쓴다.
언제 쓰지 않는가: 찾을 때는 → files_search. 고칠 때는 → files_edit.
파라미터: path(문자열, 예 "a.py").
반환: 줄 번호가 붙은 내용을 돌려준다.
주의: 길면 잘릴 수 있고 재시도하지 않는다."""


def test_checker_accepts_a_good_description():
    assert check_description(GOOD) == []


@pytest.mark.parametrize(
    "bad",
    [
        GOOD.replace("언제 쓰지 않는가: 찾을 때는 → files_search. 고칠 때는 → files_edit.", "언제 쓰지 않는가:"),
        GOOD.replace("언제 쓰지 않는가: 찾을 때는 → files_search. 고칠 때는 → files_edit.", "언제 쓰지 않는가: 없음"),
        GOOD.replace("언제 쓰지 않는가: 찾을 때는 → files_search. 고칠 때는 → files_edit.\n", ""),
        GOOD.replace("파라미터: path(문자열, 예 \"a.py\").\n", ""),
        "한 줄뿐",
    ],
)
def test_checker_catches_bad_descriptions(bad):
    assert check_description(bad)


def _definitions():
    return {d["function"]["name"]: d["function"] for d in default_registry().definitions()}


def test_registry_has_the_registered_tools():
    assert set(_definitions()) == {
        "files_read", "files_search", "files_edit", "files_delete", "shell_run", "git_push", "git_status", "git_log", "git_diff", "git_show",
        "plan_set", "ledger_record", "web_fetch", "session_search", "memory_save", "memory_update",
        "memory_forget", "memory_search", "schedule_create", "ohbuba_command", "skill_load", "skill_find", "skill_draft_write",
        "tool_draft_write",
    }


@pytest.mark.parametrize("name", sorted(_definitions()))
def test_every_registered_description_passes(name):
    assert check_description(_definitions()[name]["description"]) == []


@pytest.mark.parametrize("name", sorted(_definitions()))
def test_negative_case_points_at_something_concrete(name):
    text = _definitions()[name]["description"]
    negative = re.search(r"^언제 쓰지 않는가:\s*(.+)$", text, re.MULTILINE).group(1)
    assert "→" in negative or "않는다" in negative


@pytest.mark.parametrize("name", sorted(_definitions()))
def test_every_parameter_is_explained_in_the_description(name):
    d = _definitions()[name]
    for param in d["parameters"].get("properties", {}):
        assert param in d["description"], f"{name}: 파라미터 {param} 설명이 없음"
