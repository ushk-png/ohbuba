"""묶음 A(엔진·검사·답 문장): 초보자 시험에서 나온 문제의 재현 시험."""

from __future__ import annotations

import re
import shutil
import sys

import pytest

from fakes import ScriptedApprover, make_rig
from gitrepo import make_repo, use_fixture_identity
from ohbuba.checks.runtime import BoundChecks
from ohbuba.models.fake import text_response, tool_response

LINT_BAD = "# -*- coding: utf-8 -*-\nx = 1\n"  # ruff UP009


def create(path, text):
    return ("files_edit", {"path": path, "start_line": 1, "end_line": 0, "old_text": "", "new_text": text})


def coder_rig(tmp_path, monkeypatch, steps, files, approver=None):
    use_fixture_identity(monkeypatch)
    repo = make_repo(tmp_path / "repo", files)
    approver = approver or ScriptedApprover(True)
    rig = make_rig(tmp_path, steps, workspace_root=repo, approver=approver)
    rig.session.profile = "coder"
    rig.kernel.completion_checks = BoundChecks(rig.ledger, 60, approver).as_list()
    return rig, approver


def check_messages(rig):
    """완료 검사에 걸려 모델에게 돌아간 메시지와, 검사 실패로 끝난 답."""
    msgs = [str(m["content"]) for m in rig.session.conversation
            if m["role"] == "user" and str(m["content"]).startswith("[완료 검사 실패]")]
    return msgs + [r.text for r in rig.sink.responses if r.outcome == "error"]


def retry_messages(rig):
    return [str(m["content"]) for m in rig.session.conversation
            if m["role"] == "user" and str(m["content"]).startswith("[완료 검사 실패]")]


# ---------------------------------------------------------------- A1
def test_a1_new_conversation_is_not_checked_against_previous_conversation_files(tmp_path, monkeypatch):
    rig, _ = coder_rig(tmp_path, monkeypatch, [
        tool_response(create("make_ppt.py", LINT_BAD)),
        *[text_response("PPT를 만들었습니다")] * 6,
        tool_response(create("grades.py", "scores = [90, 80]\nprint(sum(scores) / len(scores))\n")),
        *[text_response("평균을 계산했습니다")] * 3,
    ], {"app.py": "value = 1\n"})
    rig.kernel.handle("PPT 만들어 줘")
    assert "make_ppt.py" in rig.sink.responses[0].text and "스타일 지적" in rig.sink.responses[0].text  # 대화 1은 린트에 걸린다
    rig.kernel.new_conversation()
    rig.kernel.handle("성적 평균 계산해 줘")
    reply = rig.sink.responses[-1]
    assert reply.outcome == "answer"
    assert "make_ppt" not in reply.text and "UP009" not in reply.text  # 대화 2의 검사·참고에 대화 1의 파일이 없다
    assert not any("make_ppt" in m for m in check_messages(rig))


def test_a1_lint_still_catches_file_made_in_the_same_run(tmp_path, monkeypatch):
    rig, _ = coder_rig(tmp_path, monkeypatch, [
        tool_response(create("ok.py", "y = 2\n")),
        text_response("만들었습니다"),
        tool_response(create("bad.py", LINT_BAD)),
        *[text_response("또 만들었습니다")] * 6,
    ], {"app.py": "value = 1\n"})
    rig.kernel.handle("파일 만들어 줘")
    rig.kernel.handle("하나 더 만들어 줘")
    reply = rig.sink.responses[-1]
    assert reply.outcome == "answer" and "스타일 지적" in reply.text and "bad.py" in reply.text  # 같은 실행의 린트는 여전히 적발


# ---------------------------------------------------------------- A2
def _raw_fragments(text):
    found = [frag for frag in ("{}", "-->", "help:", "Found 1 error") if frag in text]
    # 406은 따로 선 숫자일 때만 본다. 답에 든 git 해시·세션 ID의 16진수 안에 우연히 들어가면 오탐이다(CI에서 한 번 실패함)
    return found + re.findall(r"(?<![0-9A-Za-z])406(?![0-9A-Za-z])", text)


def test_a2_lint_only_finding_is_a_note_and_answer_is_delivered(tmp_path, monkeypatch):
    rig, _ = coder_rig(tmp_path, monkeypatch, [
        tool_response(create("make_ppt.py", LINT_BAD)),
        *[text_response("PPT 스크립트를 만들었습니다")] * 6,
    ], {"app.py": "value = 1\n"})
    rig.kernel.handle("PPT 만들어 줘")
    reply = rig.sink.responses[0]
    assert reply.outcome == "answer"
    assert "PPT 스크립트를 만들었습니다" in reply.text
    assert "검사 실패" not in reply.text
    notes = [line for line in reply.text.splitlines() if "스타일" in line]
    assert len(notes) == 1 and "1건" in notes[0] and "UP009" in notes[0] and "make_ppt.py" in notes[0]
    assert not _raw_fragments(reply.text)


def test_a2_syntax_error_is_still_a_failure_with_plain_message(tmp_path, monkeypatch):
    rig, _ = coder_rig(tmp_path, monkeypatch, [
        tool_response(create("broken.py", 'x = "abc\n')),
        *[text_response("만들었습니다")] * 6,
    ], {"app.py": "value = 1\n"})
    rig.kernel.handle("파일 만들어 줘")
    reply = rig.sink.responses[0]
    assert reply.outcome == "error" and "검사 실패" in reply.text
    assert "문법 오류" in reply.text and "broken.py" in reply.text
    assert not _raw_fragments(reply.text)


def test_a2_failing_tests_are_still_a_failure_with_plain_message(tmp_path, monkeypatch):
    rig, approver = coder_rig(tmp_path, monkeypatch, [
        tool_response(create("calc.py", "def add(a, b):\n    return a - b\n")),
        *[text_response("만들었습니다")] * 6,
    ], {"app.py": "value = 1\n",
        "tests/test_calc.py": "from calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n"})
    rig.kernel.handle("덧셈 함수 만들어 줘")
    reply = rig.sink.responses[0]
    assert reply.outcome == "error" and "검사 실패" in reply.text
    assert "테스트" in reply.text and "실패" in reply.text
    assert not _raw_fragments(reply.text)


# ---------------------------------------------------------------- A3
def _check_cards(approver):
    return [c for c in approver.cards if c.tool == "completion_check"]


def test_a3_c_file_only_gets_no_pytest_card(tmp_path, monkeypatch):
    rig, approver = coder_rig(tmp_path, monkeypatch, [
        tool_response(create("scores.c", "#include <stdio.h>\nint main(void) { return 0; }\n")),
        *[text_response("C 파일을 만들었습니다")] * 3,
    ], {"app.py": "value = 1\n", "tests/test_a.py": "def test_ok():\n    assert True\n"})
    rig.kernel.handle("C로 성적 프로그램 만들어 줘")
    assert not _check_cards(approver)
    assert rig.sink.responses[0].outcome == "answer"


def test_a3_subproject_with_own_tests_gets_command_for_that_folder(tmp_path, monkeypatch):
    rig, approver = coder_rig(tmp_path, monkeypatch, [
        tool_response(create("lanecheck/lane.py", "def lanes():\n    return 2\n")),
        *[text_response("만들었습니다")] * 3,
    ], {"app.py": "value = 1\n", "tests/test_a.py": "def test_ok():\n    assert True\n",
        "lanecheck/tests/test_lane.py": "def test_lane():\n    assert True\n"})
    rig.kernel.handle("lanecheck 만들어 줘")
    cards = _check_cards(approver)
    assert len(cards) == 1 and "lanecheck" in cards[0].command_text and "pytest" in cards[0].command_text
    assert rig.sink.responses[0].outcome == "answer"


def test_a3_subproject_failing_own_tests_are_run_in_that_folder(tmp_path, monkeypatch):
    rig, approver = coder_rig(tmp_path, monkeypatch, [
        tool_response(create("lanecheck/lane.py", "def lanes():\n    return 2\n")),
        *[text_response("만들었습니다")] * 6,
    ], {"app.py": "value = 1\n", "tests/test_a.py": "def test_ok():\n    assert True\n",
        "lanecheck/tests/test_lane.py": "def test_lane():\n    assert False\n"})
    rig.kernel.handle("lanecheck 만들어 줘")
    assert rig.sink.responses[0].outcome == "error"  # 루트 테스트가 아니라 하위 폴더 테스트를 돌렸다


def test_a3_subfolder_without_own_tests_gets_no_card(tmp_path, monkeypatch):
    rig, approver = coder_rig(tmp_path, monkeypatch, [
        tool_response(create("scripts/make_ppt.py", "x = 1\n")),
        *[text_response("만들었습니다")] * 3,
    ], {"app.py": "value = 1\n", "tests/test_a.py": "def test_ok():\n    assert True\n"})
    rig.kernel.handle("스크립트 만들어 줘")
    assert not _check_cards(approver)


def test_a3_no_card_after_model_already_ran_passing_tests(tmp_path, monkeypatch):
    rig, approver = coder_rig(tmp_path, monkeypatch, [
        tool_response(create("calc.py", "def add(a, b):\n    return a + b\n")),
        tool_response(("shell_run", {"command": f"{sys.executable} -m pytest -q"})),
        *[text_response("만들었습니다")] * 3,
    ], {"app.py": "value = 1\n",
        "tests/test_calc.py": "from calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n"})
    rig.kernel.handle("덧셈 함수 만들어 줘")
    assert not _check_cards(approver)
    assert rig.sink.responses[0].outcome == "answer"


# ---------------------------------------------------------------- A4
UNVERIFIED_OLD = "테스트 미지정: 코드 변경은 검증되지 않음"


def test_a4_model_ran_tests_one_line_says_confirmed(tmp_path, monkeypatch):
    rig, approver = coder_rig(tmp_path, monkeypatch, [
        tool_response(create("calc.py", "def add(a, b):\n    return a + b\n")),
        tool_response(("shell_run", {"command": f"{sys.executable} -m pytest -q"})),
        *[text_response("만들었습니다")] * 3,
    ], {"app.py": "value = 1\n",
        "tests/test_calc.py": "from calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n"
        "\n\ndef test_add_zero():\n    assert add(0, 0) == 0\n"})
    rig.kernel.handle("덧셈 함수 만들어 줘")
    text = rig.sink.responses[0].text
    assert rig.sink.responses[0].outcome == "answer"
    assert text.count("코드를 실행해 확인함(테스트 2개 통과)") == 1
    assert UNVERIFIED_OLD not in text and "실행해 확인하지 않음" not in text
    assert "- tests: 통과" not in text


def test_a4_no_tests_run_one_line_says_not_confirmed(tmp_path, monkeypatch):
    rig, approver = coder_rig(tmp_path, monkeypatch, [
        tool_response(create("calc.py", "def add(a, b):\n    return a + b\n")),
        *[text_response("만들었습니다")] * 3,
    ], {"app.py": "value = 1\n"})
    rig.kernel.handle("덧셈 함수 만들어 줘")
    text = rig.sink.responses[0].text
    assert rig.sink.responses[0].outcome == "answer"
    assert text.count("실행해 확인하지 않음") == 1
    assert UNVERIFIED_OLD not in text and "코드를 실행해 확인함" not in text
    assert "- tests: 통과" not in text


# ---------------------------------------------------------------- A5
def general_rig(tmp_path, steps):
    rig = make_rig(tmp_path, steps)
    rig.session.profile = "general"
    rig.kernel.completion_checks = BoundChecks(rig.ledger, 30).as_list()
    return rig


def _upload(name, text):
    from ohbuba.attachments.names import uploads_root
    folder = uploads_root() / "s1"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"1a2b3c4d-{name}.extracted.txt"
    path.write_text(text, encoding="utf-8")
    return path


def test_a5_attachment_summary_is_not_retried_for_missing_citations(tmp_path):
    path = _upload("보고서.txt", "올해 매출은 늘었다.\n비용은 줄었다.\n")
    rig = general_rig(tmp_path, [
        tool_response(("files_read", {"path": str(path)})),
        text_response("요약: 매출은 늘고 비용은 줄었습니다."),
        text_response("다시 쓴 답"),
        text_response("또 쓴 답"),
    ])
    rig.kernel.handle(f"첨부한 파일을 요약해 줘\n\n[첨부]\n- 파일 보고서.txt — 글자는 files_read로 읽으세요: {path}")
    reply = rig.sink.responses[0]
    assert reply.outcome == "answer" and "요약: 매출은 늘고 비용은 줄었습니다." in reply.text
    assert not any("[완료 검사 실패]" in str(m["content"]) for m in rig.session.conversation)


def test_a5_attachment_summary_answer_hides_internal_upload_path(tmp_path):
    path = _upload("보고서.txt", "올해 매출은 늘었다.\n비용은 줄었다.\n")
    answer = f"요약입니다. 「인용: 올해 매출은 늘었다. | 출처: {path}」"
    rig = general_rig(tmp_path, [tool_response(("files_read", {"path": str(path)})), text_response(answer)])
    rig.kernel.handle(f"첨부한 파일을 요약해 줘\n\n[첨부]\n- 파일 보고서.txt — 글자는 files_read로 읽으세요: {path}")
    reply = rig.sink.responses[0]
    assert reply.outcome == "answer"
    assert ".ohbuba/" not in reply.text and "uploads" not in reply.text
    assert "보고서.txt" in reply.text


def test_a5_research_answer_still_needs_citations(tmp_path):
    rig = general_rig(tmp_path, [
        tool_response(("files_read", {"path": "note.txt"})),
        *[text_response("조사 결과 합계는 2입니다.")] * 6,
    ])
    (rig.workspace_root / "note.txt").write_text("합계는 2다\n", encoding="utf-8")
    rig.kernel.handle("note.txt를 읽고 합계가 얼마인지 조사해서 근거와 함께 알려 줘")
    assert rig.sink.responses[0].outcome == "error"
    assert any("[완료 검사 실패]" in str(m["content"]) for m in rig.session.conversation)


def test_a5_profiles_tell_when_and_how_to_cite():
    from ohbuba.context import profile_documents
    docs = profile_documents()
    assert "인용은 근거가 필요한 조사 답에만 붙인다" in docs
    assert "조사 답의 인용은 한 문장 이하로 줄이고, 인용 앞에 한국어 설명을 먼저 쓴다" in docs
    assert "첨부한 파일 이름을 쓴다" in docs


# ---------------------------------------------------------------- A6
def _png_command(name):
    code = f"open({name!r}, 'wb').write(bytes([137, 80, 78, 71, 13, 10, 26, 10, 0, 0, 0, 13]))"
    return f'{sys.executable} -c "{code}"'


def test_a6_binary_result_is_listed_and_not_offered_for_git_apply(tmp_path, monkeypatch):
    rig, _ = coder_rig(tmp_path, monkeypatch, [
        tool_response(create("calc.py", "x = 1\n")),  # 작업 복사본을 만든다
        tool_response(("shell_run", {"command": _png_command("성적_평균.png")})),
        *[text_response("그래프를 만들었습니다. git apply 로 합치세요.")] * 3,
    ], {"app.py": "value = 1\n"})
    rig.kernel.handle("성적 평균 그래프 그려 줘")
    reply = rig.sink.responses[-1]
    files = getattr(reply, "files", None)
    assert files is not None
    entry = [f for f in files if f["path"] == "성적_평균.png"]
    assert entry and entry[0]["kind"] == "binary"
    assert "만든 파일:" in reply.text and "성적_평균.png" in reply.text and "위치: 작업 복사본" in reply.text
    assert "파일 그대로 내보내기 필요" in reply.text
    for line in reply.text.splitlines():
        if "git apply" in line:
            assert "png" not in line


@pytest.mark.skipif(shutil.which("gcc") is None, reason="gcc 없음")
def test_a6_compiled_executable_is_marked_as_byproduct(tmp_path, monkeypatch):
    rig, _ = coder_rig(tmp_path, monkeypatch, [
        tool_response(create("scores.c", "int main(void) { return 0; }\n")),
        tool_response(("shell_run", {"command": "gcc -o scores scores.c"})),
        *[text_response("컴파일했습니다")] * 3,
    ], {"app.py": "value = 1\n"})
    rig.kernel.handle("C 프로그램 만들어 줘")
    files = {f["path"]: f for f in getattr(rig.sink.responses[-1], "files", ())}
    exe = "scores.exe" if sys.platform == "win32" else "scores"  # Windows의 gcc는 .exe를 붙인다
    assert files.get("scores.c", {}).get("kind") == "text"
    assert (rig.session.workspace.primary / exe).exists()  # 컴파일이 실제로 됐다
    assert files[exe]["kind"] == "byproduct"
    assert "부산물" in rig.sink.responses[-1].text


def test_a6_text_only_run_keeps_patch_guidance(tmp_path, monkeypatch):
    rig, _ = coder_rig(tmp_path, monkeypatch, [
        tool_response(create("hello.py", "print('hi')\n")),
        *[text_response("만들었습니다")] * 3,
    ], {"app.py": "value = 1\n"})
    rig.kernel.handle("파일 만들어 줘")
    text = rig.sink.responses[-1].text
    assert "git apply" in text and "변경 패치(파일 1개)" in text
    assert "파일 그대로 내보내기 필요" not in text
    files = {f["path"]: f for f in getattr(rig.sink.responses[-1], "files", ())}
    assert files.get("hello.py", {}).get("kind") == "text"


# ---------------------------------------------------------------- A7
def test_a7_general_profile_asks_scope_before_broad_cleanup():
    from pathlib import Path
    text = (Path("src/ohbuba/profiles/general.md")).read_text(encoding="utf-8")
    assert "범위가 넓은 삭제·정리 요청은 먼저 어디까지 볼지 되묻는다" in text
    assert "개인 폴더(다운로드, 문서, 사진)는 사용자가 지목하기 전에는 열어 보지 않는다" in text


def test_ran_program_directly_is_not_reported_as_unrun(tmp_path, monkeypatch):
    rig, approver = coder_rig(tmp_path, monkeypatch, [
        tool_response(create("calc.py", "print(1 + 2)\n")),
        tool_response(("shell_run", {"command": f"{sys.executable} calc.py && {sys.executable} calc.py | sort"})),
        *[text_response("만들었습니다")] * 3,
    ], {"app.py": "value = 1\n"})
    rig.kernel.handle("덧셈 출력 프로그램 만들어 줘")
    text = rig.sink.responses[0].text
    assert "실행해 확인하지 않음" not in text
    assert text.count("프로그램을 직접 실행해 확인함") == 1
