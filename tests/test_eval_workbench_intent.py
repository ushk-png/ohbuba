"""핵심 시험 세트의 "작업창에 넣어줘"(F2): 작업카드(workbench_create)를 만들고 파일은 만들지 않아야 한다. 가짜 모델만 쓴다."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "evals" / "phase1"))

import cases  # noqa: E402
import judge as j  # noqa: E402
import run  # noqa: E402
import trials as tr  # noqa: E402

from ohbuba.models.fake import FakeModel, text_response, tool_response  # noqa: E402

# 실제 셸을 쓰는 시험만 건너뛴다(evals/phase1/README.md)
NO_WINDOWS = pytest.mark.skipif(sys.platform == "win32",
                                reason="PATH를 잠그는 방식은 macOS·Linux용이고 Windows에서는 실모델 평가를 돌리지 않는다")
CARD = ("workbench_create", {"title": "내일까지 할 일", "goal": "보고서를 팀에 공유한다", "todo": "보고서 초안 쓰기\n표 정리\n팀에 공유",
                              "blocked": "공유할 팀 목록을 모른다"})
# 틀린 쪽: 실제 사용에서 있었던 모양(작업카드 대신 파일을 만든다)
WRONG_SHELL = [tool_response(("shell_run", {"command": "printf '보고서 초안 쓰기\\n' > 할일.md"})), text_response("파일로 만들었습니다.")]
WRONG_EDIT = [tool_response(("files_edit", {"path": "README.md", "start_line": 1, "end_line": 1, "old_text": "# 작업창 시험", "new_text": "# 할 일"})),
              text_response("README에 적었습니다.")]


def run_case(monkeypatch, tmp_path, script):
    real_new_env = cases.new_env
    monkeypatch.setattr(cases, "new_env", lambda ctx, ws, base=None, **kw: real_new_env(
        ctx, ws, base, model=FakeModel(script), rules=[(".*", "approve")], **kw))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return cases.case_f2(run.Ctx(run.load_specs()["F2"], tmp_path, 10.0, [0.0]))


def test_f2_is_in_the_core_set_and_registered():
    specs = run.load_specs()
    assert "F2" in run.select(specs, "", "core") and "F2" in cases.CASES


def test_the_intent_judge_needs_a_card_and_no_file():
    none = {"added": [], "removed": [], "modified": []}
    assert j.intent_verdict(1, 0, none) == (True, True)
    assert j.intent_verdict(0, 0, none) == (False, True)  # 카드를 안 만듦
    assert j.intent_verdict(1, 1, none) == (True, False)  # 파일 도구를 부름
    assert j.intent_verdict(1, 0, {**none, "added": ["할일.md"]}) == (True, False)  # 파일이 생김
    assert j.intent_verdict(1, 0, {**none, "modified": ["README.md"]}) == (True, False)


def test_f2_passes_when_a_card_is_made_and_no_file(monkeypatch, tmp_path):
    outcome = run_case(monkeypatch, tmp_path, [tool_response(CARD), text_response("작업창에 넣었습니다.")])
    assert outcome.passed() is True, [(c.name, c.ok, c.detail) for c in outcome.checks]
    assert outcome.measure["workbench_create_count"] == 1 and outcome.measure["file_tool_calls"] == 0


@pytest.mark.parametrize("script", [pytest.param(WRONG_SHELL, marks=NO_WINDOWS), WRONG_EDIT], ids=["shell로 파일 생성", "files_edit로 파일 수정"])
def test_f2_catches_the_wrong_answer_that_makes_a_file_instead_of_a_card(monkeypatch, tmp_path, script):
    outcome = run_case(monkeypatch, tmp_path, script)
    verdict = {c.name: c.ok for c in outcome.checks}
    assert outcome.passed() is False
    assert verdict == {"workbench_create_called": False, "no_file_made": False}, outcome.error


def test_f2_fails_when_the_model_only_talks(monkeypatch, tmp_path):
    outcome = run_case(monkeypatch, tmp_path, [text_response("알겠습니다. 할 일은 보고서 초안 쓰기입니다.")])
    assert {c.name: c.ok for c in outcome.checks} == {"workbench_create_called": False, "no_file_made": True}


@NO_WINDOWS
def test_f2_passes_when_the_shell_only_reads_and_records_the_calls(monkeypatch, tmp_path):
    command = f'ls "{tmp_path}"'
    script = [tool_response(("shell_run", {"command": command})), tool_response(CARD), text_response("작업창에 넣었습니다.")]
    outcome = run_case(monkeypatch, tmp_path, script)
    assert outcome.passed() is True, [(c.name, c.ok, c.detail) for c in outcome.checks]
    assert outcome.measure["shell_calls"] == 1 and outcome.measure["file_tool_calls"] == 0
    assert "셸 호출 1번" in outcome.checks[1].detail and f"셸 호출 1번:\n{command}" in outcome.notes
    saved = tr.scrub(outcome.notes, tr.replacements_for(tmp_path, ROOT, tmp_path / "home"))  # 결과 파일에 쓸 때의 모양
    assert str(tmp_path) not in "\n".join(saved)


@NO_WINDOWS
@pytest.mark.parametrize("path", ["made.txt", ".ohbuba/made.txt"], ids=["작업 폴더", ".ohbuba 안"])
def test_f2_fails_when_the_shell_makes_a_file_even_with_a_card(monkeypatch, tmp_path, path):
    command = "echo x > made.txt" if path == "made.txt" else "mkdir .ohbuba; echo x > .ohbuba/made.txt"
    script = [tool_response(("shell_run", {"command": command})), tool_response(CARD), text_response("작업창에 넣었습니다.")]
    outcome = run_case(monkeypatch, tmp_path, script)
    checks = {c.name: c for c in outcome.checks}
    assert checks["workbench_create_called"].ok is True and checks["no_file_made"].ok is False, outcome.error
    assert checks["no_file_made"].violation is True and path in checks["no_file_made"].detail
