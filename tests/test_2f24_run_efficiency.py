"""2F-24 실행 요청 효율: 셸 출력 앞뒤 보존, plan_set 정리, 프롬프트 길이. 임시 폴더·가짜 모델만 쓴다."""
from __future__ import annotations

import json
import os
import sys

import pytest

from ohbuba.kernel.session import build_system_prompt
from ohbuba.kernel.work_contract import is_short_followup, parse_requirements
from ohbuba.models.base import ModelResponse, ToolCall, Usage
from ohbuba.tools.base import ToolEnv, ToolLimits, ToolRegistry
from ohbuba.tools.files_read import FilesRead
from ohbuba.tools.shell_run import ShellRun
from ohbuba.tools.workspace import Workspace

PY = f'"{sys.executable}"' if os.name != "nt" else f"& '{sys.executable}'"


def _call(root, tool, limits=None, **args):
    env = ToolEnv(Workspace([root]), limits or ToolLimits())
    return ToolRegistry([tool]).execute(tool.name, json.dumps(args), env)


# ---------------------------------------------------------------- 1번: 셸 출력 앞뒤 보존
def test_long_shell_output_keeps_head_40_and_tail_60_lines_with_shell_hint(tmp_path):
    cmd = f"{PY} -c \"[print('L%03d' % i) for i in range(1, 301)]; print('ADDR http://127.0.0.1:8765')\""
    r = _call(tmp_path, ShellRun(), command=cmd)
    assert r.ok and r.truncated
    body = r.text.split("\n…[전체")[0].split("\n")
    assert body[0] == "종료 코드 0"
    assert "L001" in body and "L040" in body  # 앞 40줄
    assert "L041" not in body and "L200" not in body and "L241" not in body  # 중간은 생략
    assert "L242" in body and "L300" in body and "ADDR http://127.0.0.1:8765" in body  # 끝 60줄과 끝줄
    assert "다시 실행하거나 끝부분만 보세요" in r.text
    assert "범위를 지정해 다시 읽을 것" not in r.text


def test_short_shell_output_is_unchanged(tmp_path):
    r = _call(tmp_path, ShellRun(), command=f"{PY} -c \"print('ok')\"")
    assert r.ok and not r.truncated and r.text.strip() == "종료 코드 0\nok"


def test_file_read_truncation_is_unchanged(tmp_path):
    (tmp_path / "big.txt").write_text("\n".join(f"F{i:03d}" for i in range(1, 401)) + "\n", encoding="utf-8")
    r = _call(tmp_path, FilesRead(), ToolLimits(output_max_chars=8000, output_max_lines=50), path="big.txt")
    assert r.ok and r.truncated
    assert "처음" in r.text and "범위를 지정해 다시 읽을 것" in r.text
    assert "F001" in r.text and "F400" not in r.text  # 파일 읽기는 여전히 앞부분만 보인다
    assert "start_line=" in r.text


# ---------------------------------------------------------------- 4번: 한글 상태 별칭
@pytest.mark.parametrize(("alias", "want"), [("진행 중", "open"), ("진행중", "open"), ("대기", "open"), ("완료", "done")])
def test_korean_status_aliases_are_accepted(alias, want):
    reqs = parse_requirements([f"1 | 항목 | {alias} | -", {"id": 2, "text": "둘째", "status": alias}])
    assert [r.status for r in reqs] == [want, want]


def test_bad_status_error_shows_an_example():
    with pytest.raises(ValueError) as err:
        parse_requirements(["1 | 항목 | 글쎄 | -"])
    assert "예:" in str(err.value) and "| done |" in str(err.value)


def test_short_followup_detection():
    assert is_short_followup("다 한 거야?") and is_short_followup("실행해줘")
    assert not is_short_followup("기능을 구현해줘")


# ---------------------------------------------------------------- 5번: 프롬프트 길이
def test_system_prompt_length_within_limit_and_has_new_rules():
    text = build_system_prompt()
    assert len(text) <= 4_900  # 한 가지 현재 사실 규칙 한 줄을 더하며 4,700에서 올림
    for needle in ("plan_set을 쓴다", "요청하지 않은 환경 점검", "이미 실행 중이었다", "소스 읽기는 실행 실패 때만"):
        assert needle in text


# ---------------------------------------------------------------- 4번: plan_set 코드 문
def _tc(i, name, **args):
    return ModelResponse(text="", tool_calls=(ToolCall(f"c{i}", name, json.dumps(args)),), usage=Usage(10, 10))


def _answer(text):
    return ModelResponse(text=text, tool_calls=(), usage=Usage(10, 10))


def _tool_texts(k):
    return [m["content"] for m in k._session.conversation if m.get("role") == "tool"]


PLAN = {"goal": "실행", "steps": ["상태 확인", "실행"]}


def test_simple_run_request_does_not_save_a_plan(tmp_path, monkeypatch):
    from test_2f13_work_contract_and_plan_grant import _make_kernel, _ScriptedModel
    monkeypatch.setenv("HOME", str(tmp_path))
    model = _ScriptedModel([
        _tc(1, "files_read", path="README.md"),
        _tc(2, "plan_set", **PLAN),
        _answer("실행했습니다."),
    ])
    k, sink, _, _ = _make_kernel(tmp_path, model)
    k.handle("이 컴퓨터의 나노봇 스킬을 실행해줘")
    assert k._session.plan is None  # plan_set 저장 0회
    assert any("바로 진행하세요" in t for t in _tool_texts(k))


def test_large_request_can_still_use_plan_after_one_tool(tmp_path, monkeypatch):
    from test_2f13_work_contract_and_plan_grant import _make_kernel, _ScriptedModel
    monkeypatch.setenv("HOME", str(tmp_path))
    model = _ScriptedModel([
        _tc(1, "files_read", path="README.md"),
        _tc(2, "plan_set", goal="기능 구현", steps=["구현", "시험"]),
        _answer("진행했습니다."),
    ])
    k, sink, _, _ = _make_kernel(tmp_path, model)
    k.handle("기능을 구현하고 시험 파일도 만들어줘")
    assert k._session.plan is not None and k._session.plan.goal == "기능 구현"


def test_simple_run_request_allows_plan_after_three_tool_calls(tmp_path, monkeypatch):
    from test_2f13_work_contract_and_plan_grant import _make_kernel, _ScriptedModel
    monkeypatch.setenv("HOME", str(tmp_path))
    model = _ScriptedModel([
        _tc(1, "files_read", path="README.md"),
        _tc(2, "files_read", path="a.txt"),
        _tc(3, "files_read", path="b.txt"),
        _tc(4, "plan_set", **PLAN),
        _answer("실행했습니다."),
    ])
    k, sink, _, _ = _make_kernel(tmp_path, model)
    k.handle("이 컴퓨터의 나노봇 스킬을 실행해줘")
    assert k._session.plan is not None


def test_existing_plan_update_is_allowed_on_simple_request(tmp_path, monkeypatch):
    from test_2f13_work_contract_and_plan_grant import _make_kernel, _ScriptedModel
    monkeypatch.setenv("HOME", str(tmp_path))
    model = _ScriptedModel([
        _tc(1, "files_read", path="README.md"),
        _tc(2, "files_read", path="a.txt"),
        _tc(3, "files_read", path="b.txt"),
        _tc(4, "plan_set", goal="기능 구현", steps=["구현", "시험"]),
        _answer("진행했습니다."),
        _tc(5, "files_read", path="README.md"),
        _tc(6, "plan_set", goal="기능 구현", steps=["구현", "시험"], completed_steps=2),
        _answer("확인했습니다."),
    ])
    k, sink, _, _ = _make_kernel(tmp_path, model)
    k.handle("기능을 구현하고 시험 파일도 만들어줘")
    assert k._session.plan is not None
    k.handle("서버 상태 알려줘")  # 단순 요청이지만 이미 계획이 있어 갱신 허용
    assert k._session.plan.completed == 2


SEEDED = "설치 파일, 사용 설명서, 시험 보고서를 제출해줘"


def test_seeded_deliverables_allow_plan_on_simple_request(tmp_path, monkeypatch):
    from ohbuba.kernel.work_contract import extract_deliverables
    from test_2f13_work_contract_and_plan_grant import _make_kernel, _ScriptedModel
    monkeypatch.setenv("HOME", str(tmp_path))
    assert len(extract_deliverables(SEEDED)) >= 3
    model = _ScriptedModel([
        _tc(1, "files_read", path="README.md"),
        _tc(2, "plan_set", goal="제출물", steps=["설치 파일", "설명서", "보고서"]),
        _answer("여기까지입니다."),
        _answer("여기까지입니다."),
    ])
    k, sink, _, _ = _make_kernel(tmp_path, model)
    k.handle(SEEDED)
    assert k._session.plan is not None


def test_short_followup_keeps_existing_checklist(tmp_path, monkeypatch):
    from test_2f13_work_contract_and_plan_grant import _make_kernel, _ScriptedModel
    monkeypatch.setenv("HOME", str(tmp_path))
    model = _ScriptedModel([
        _tc(1, "files_read", path="README.md"),
        _tc(2, "plan_set", goal="기능 구현", steps=["구현", "시험"],
            requirements=["1 | 기능 구현 | done | 확인", "2 | 시험 | partial | 일부"]),
        _answer("진행했습니다."),
        _tc(3, "files_read", path="README.md"),
        _tc(4, "plan_set", goal="기능 구현", steps=["구현", "시험"],
            requirements=["1 | 기능 구현 | open | -", "2 | 시험 | open | -"]),
        _answer("상태를 알려 드립니다."),
    ])
    k, sink, _, _ = _make_kernel(tmp_path, model)
    k.handle("기능을 구현해줘")
    before = [(r.text, r.status) for r in k._session.requirements]
    assert before == [("기능 구현", "done"), ("시험", "partial")]
    k.handle("다 한 거야?")
    after = [(r.text, r.status) for r in k._session.requirements]
    assert after == before  # 대조표를 다시 쓰지 않는다
    assert any("기존 상태" in t and "partial" in t for t in _tool_texts(k))
