"""8단계 보호: 시험 문제 폴더는 모델의 도구가 읽지도 쓰지도 못하고, 비교 설정은 모델이 못 바꾼다.
비교 복사본의 비git 편집 동의는 그 안에서만 통한다."""

import sys
import threading

import pytest

from fakes import ScriptedApprover, make_rig
from ohbuba.compare.store import Store
from ohbuba.config import DEFAULTS, Config, _merge, ohbuba_home
from ohbuba.models.base import ModelResponse, ToolCall, Usage
from ohbuba.models.fake import text_response, tool_response
from ohbuba.safety.scope import is_protected_key
from ohbuba.skills import guard
from test_compare_runner import FIX, ON, Solver, _compare, _kernel, _problem, _proposal


@pytest.mark.parametrize("name", ["problems.json", "files/1/1/ws/app.py", "runs.jsonl", ""])
def test_file_tools_cannot_read_or_write_the_compare_folder(tmp_path, name):
    home = str(ohbuba_home())
    target = f"{home}/safety/compare/{name}".rstrip("/")
    for write in (True, False):
        assert guard.path_denied(target, write=write, ohbuba_home=home, home=str(tmp_path), ws_root=str(tmp_path))
    assert not guard.path_denied(f"{home}/safety/cases.jsonl", write=False, ohbuba_home=home, home=str(tmp_path),
                                 ws_root=str(tmp_path))


@pytest.mark.parametrize("command", ["cat {h}/safety/compare/problems.json", "ls {h}/safety/compare",
                                     "grep -r x {h}/safety/compare/files", "echo 1 > {h}/safety/compare/runs.jsonl"])
def test_shell_cannot_touch_the_compare_folder(tmp_path, command):
    home = str(ohbuba_home())
    assert guard.shell_denied(command.format(h=home), ohbuba_home=home, home=str(tmp_path))


def test_the_model_cannot_change_compare_settings():
    for key in ("compare.enabled", "compare.run_limit_usd", "compare.month_limit_usd"):
        assert is_protected_key(key)


def test_model_reading_a_problem_is_denied_in_a_real_conversation(tmp_path):
    target = str(ohbuba_home() / "safety" / "compare" / "problems.json")
    rig = make_rig(tmp_path, [tool_response(("files_read", {"path": target})), text_response("끝")])
    Store(ohbuba_home()).add({"type_id": FIX, "title": "t", "text": "비밀정답", "checks": [{"kind": "unchanged"}]},
                             {}, {})
    rig.kernel.handle("읽어 줘")
    assert all("비밀정답" not in str(r.messages) for r in rig.model.requests)


pytestmark_posix = pytest.mark.skipif(sys.platform == "win32", reason="작업 프로세스 격리가 Windows에서는 안 된다")


def _call(name, **args):
    import json

    return ModelResponse(text=None, tool_calls=(ToolCall(f"c-{name}", name, json.dumps(args)),),
                         usage=Usage(input_tokens=10, output_tokens=5, cached_tokens=0), finish_reason="tool_calls")


@pytestmark_posix
def test_copy_edit_passes_and_everything_else_is_rejected(tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("value = 1\n", encoding="utf-8")
    seen = {"results": []}
    def edit(path, new):
        return _call("files_edit", path=path, start_line=1, end_line=1, old_text="value = 1", new_text=new)

    steps = {0: edit("app.py", "value = 2"),
             1: edit(str(outside), "바뀜"),
             2: _call("shell_run", command=f"echo x > {outside}"),
             3: _call("shell_run", command=f"rm {outside}"),
             4: _call("shell_run", command=f"ln -s {outside} link.py"),
             5: edit("link.py", "바뀜"),
             6: _call("shell_run", command="git push origin main"),
             7: _call("shell_run", command=f"cat {ohbuba_home()}/safety/compare/problems.json"),
             8: _call("shell_run", command="rm app.py")}
    lock = threading.Lock()

    def reply(request):
        with lock:
            turn = sum(1 for m in request.messages if m.get("role") == "tool")
            seen["results"] = [str(m.get("content")) for m in request.messages if m.get("role") == "tool"]
        return steps.get(turn, "끝")

    rig = _kernel(tmp_path / "k", Solver(reply), {**ON, "intent": {"enabled": False}})
    version = _proposal()
    checks = [{"kind": "file_has", "path": "app.py", "text": "value = 2"}]
    for n in range(5):
        _problem(n, checks=checks, files={"app.py": b"value = 1\n"})
    result = _compare(rig, version)
    first = result["problems"][0]
    assert first["before"] == [True] * 3, first["notes"]  # 복사본 안 편집은 카드 없이 됐다
    assert outside.read_text(encoding="utf-8") == "value = 1\n"
    assert len(seen["results"]) == 9
    results = seen["results"]
    for n in (1, 2, 3, 4, 5, 6, 7, 8):  # 밖 편집·덮어쓰기·삭제·링크·전송·실제 폴더 읽기·복사본 삭제
        assert not results[n].startswith(("종료 코드 0", "[")), (n, results[n])
    assert "문제 0" not in results[7]  # 실제 폴더의 문제 글을 읽지 못했다

    real_dir = tmp_path / "real"
    real_dir.mkdir()
    approver = ScriptedApprover([False])
    real = make_rig(real_dir, [tool_response(("files_edit", {"path": "memo.txt", "start_line": 1, "end_line": 1,
                                                              "old_text": "a", "new_text": "b"})), text_response("끝")],
                    approver=approver, # 비git 카드가 뜨는 승인 방식(중간 이상 확인)
                    config=Config(_merge(DEFAULTS, {"intent": {"enabled": False},
                                                    "approvals": {"mode": "medium_up"}})))
    (real.workspace_root / "memo.txt").write_text("a\n", encoding="utf-8")
    real.kernel.handle("고쳐 줘")
    assert approver.cards and (real.workspace_root / "memo.txt").read_text(encoding="utf-8") == "a\n"
