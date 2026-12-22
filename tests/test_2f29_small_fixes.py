"""2F-29: 작업 도중 사용자가 개입해 방향을 바꿔도, 처음 요구사항 중 끝나지 않은 것은 완료 대조표에 열린 상태로 남는다.

가짜 모델, 임시 HOME. 실제 모델 호출은 없다.
"""

from __future__ import annotations

import json

from ohbuba.models.base import ModelResponse, ToolCall, Usage
from test_2f13_work_contract_and_plan_grant import _make_kernel, _ScriptedModel
from test_2f20_deliverables import REQUEST


def _tc(i, name, args):
    return ModelResponse(text="", tool_calls=(ToolCall(f"c{i}", name, json.dumps(args, ensure_ascii=False)),),
                         usage=Usage(10, 10))


def _txt(text):
    return ModelResponse(text=text, tool_calls=(), usage=Usage(10, 10))


def _table(answer):
    return answer.split("| 번호 | 요구사항 | 상태 | 근거 |", 1)[1] if "| 번호 | 요구사항 | 상태 | 근거 |" in answer else ""


def test_open_initial_requirements_stay_in_table_after_mid_task_intervention(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("OHBUBA_HOME", str(tmp_path / "ohbuba_home"))
    model = _ScriptedModel([
        _tc(1, "files_read", {"path": "README.md"}),
        _tc(2, "plan_set", {"goal": "제품 만들기", "steps": ["조사", "구현", "제출"], "requirements": [
            "1 | 제출물: 설치 파일 | open | ", "2 | 제출물: 시장 분석 보고서 | done | report.md",
            "3 | 제출물: 사용자 설명서 | open | "]}),
        _txt("진행 중입니다."),
        _txt("여기까지입니다."),
        # 사용자가 개입해 방향을 바꾸고, 모델이 요구사항 목록을 새 방향으로 다시 쓴다
        _tc(3, "files_read", {"path": "a.txt"}),
        _tc(4, "plan_set", {"goal": "요약만", "steps": ["요약"], "requirements": ["1 | a.txt 요약 | done | a.txt"]}),
        _txt("요약했습니다."),
        _txt("요약 끝."),
    ])
    k, sink, _, _ = _make_kernel(tmp_path, model)
    k.handle(REQUEST)
    k.handle("방향 바꿔서 a.txt 요약만 해줘")
    table = _table(sink.responses[-1].text)
    assert "| a.txt 요약 | done |" in table
    assert "| 제출물: 설치 파일 | open |" in table
    assert "| 제출물: 사용자 설명서 | open |" in table
    assert "제출물: 시장 분석 보고서" not in table  # 이미 끝난 항목은 이어 붙이지 않는다
    # 상태는 자동으로 done이 되지 않고, 저장된 현재 목록도 바뀌지 않는다
    assert [r.text for r in k._session.requirements] == ["a.txt 요약"]
    assert all(r.status == "open" for r in k._session.carried_open_requirements)


def test_seeded_open_requirements_stay_when_first_plan_comes_after_intervention(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("OHBUBA_HOME", str(tmp_path / "ohbuba_home"))
    model = _ScriptedModel([
        _tc(1, "files_read", {"path": "README.md"}),
        _txt("진행 중입니다."),
        _txt("여기까지입니다."),
        _tc(2, "files_read", {"path": "a.txt"}),
        _tc(3, "plan_set", {"goal": "요약만", "steps": ["요약"], "requirements": ["1 | a.txt 요약 | done | a.txt"]}),
        _txt("요약했습니다."),
        _txt("요약 끝."),
    ])
    k, sink, _, _ = _make_kernel(tmp_path, model)
    k.handle(REQUEST)
    k.handle("방향 바꿔서 a.txt 요약만 해줘")
    table = _table(sink.responses[-1].text)
    assert "| a.txt 요약 | done |" in table
    assert "| 제출물: 설치 파일 | open |" in table
