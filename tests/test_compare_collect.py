"""지난 작업에서 시험 문제 담기: 작업 직전 내용, 빼는 파일, 비밀, 패키지, 재현."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from fakes import ScriptedApprover, make_rig
from gitrepo import make_repo
from ohbuba.compare import collect
from ohbuba.compare.store import Store
from ohbuba.config import DEFAULTS, Config, _merge, ohbuba_home
from ohbuba.models.fake import text_response, tool_response
from ohbuba.tools.base import ToolResult

FIX = 7
BUG = "def add(a, b):\n    return a - b\n"
TEST = "from app import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n"
CONFTEST = "import sys\nfrom pathlib import Path\n\nsys.path.insert(0, str(Path(__file__).parent))\n"


def _edit(path, old, new, line):
    return tool_response(("files_edit", {"path": path, "start_line": line, "end_line": line,
                                         "old_text": old, "new_text": new}))


def _run(tmp_path, steps, request="add 함수가 틀려. 고쳐 줘", files=None, git=True):
    tmp_path.mkdir(exist_ok=True)
    root = tmp_path / "ws"
    files = files or {"app.py": BUG, "tests/test_app.py": TEST, "conftest.py": CONFTEST}
    if git:
        make_repo(root, files)
    else:
        for rel, text in files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text, encoding="utf-8")
    rig = make_rig(tmp_path, steps, approver=ScriptedApprover([True]), workspace_root=root,
                   config=Config(_merge(DEFAULTS, {"intent": {"enabled": False}})))
    rig.kernel.handle(request)
    return rig, rig.observer.rows("runs")[-1]["id"]


def _fix_run(tmp_path, **kw):
    return _run(tmp_path, [tool_response(("files_read", {"path": "app.py"})),
                           _edit("app.py", "    return a - b", "    return a + b", 2), text_response("고쳤어요")], **kw)


def _data(rig, run_id, **extra):
    shown = collect.draft(rig.kernel, run_id, ohbuba_home())
    return {"run_id": run_id, "title": shown["title"], "text": shown["text"], "type_id": FIX,
            "checks": [{"kind": "pytest"}], "files": [f["path"] for f in shown["files"] if f["ok"]] + ["conftest.py"],
            **extra}


@pytest.mark.parametrize("git", [True, False])
def test_saves_the_content_from_before_the_task(tmp_path, git):
    rig, run_id = _fix_run(tmp_path, git=git)
    now = (rig.workspace_root / "app.py").read_text(encoding="utf-8")
    assert ("a - b" if git else "a + b") in now  # git이면 작업은 ohbuba 가지에 있고 원래 가지는 그대로다
    shown = collect.draft(rig.kernel, run_id, ohbuba_home())
    assert {f["path"] for f in shown["files"]} >= {"app.py", "tests/test_app.py"}
    assert {"kind": "only_changed", "paths": ["app.py"]} in shown["checks"]
    row, files, _ = collect.build(rig.kernel, _data(rig, run_id), ohbuba_home())
    assert files["app.py"].decode() == BUG
    assert row["project"] and row["type_id"] == FIX
    saved = Store(ohbuba_home()).add(row, files, {})
    assert Store(ohbuba_home()).files(saved)["app.py"].decode() == BUG


def test_refuses_a_problem_that_does_not_reproduce(tmp_path):
    rig, run_id = _fix_run(tmp_path)
    data = _data(rig, run_id, checks=[{"kind": "file_has", "path": "app.py", "text": "def add"}])
    with pytest.raises(collect.Refused, match="재현되지 않음"):
        collect.build(rig.kernel, data, ohbuba_home())


def test_secret_personal_binary_and_link_files_are_left_out(tmp_path):
    rig, run_id = _fix_run(tmp_path)
    src, _ = collect.source(rig.kernel, run_id, ohbuba_home())
    assert src.read("app.py")[0] is not None
    for rel, why in ((".env", "비밀"), (".venv/lib.py", "가상환경"), ("../x", "밖")):
        body, reason = src.read(rel)
        assert body is None and why in reason, (rel, reason)
    mail = "owner = 'someone" + "@" + "mail-server.co.kr'\n"
    assert collect.content_problem(mail.encode()).startswith("비밀이나 개인 정보")
    assert collect.content_problem(b"\x00\x01") == "바이너리 파일"
    assert collect.content_problem(b"x = 1\n") == ""
    base = tmp_path / "links"
    base.mkdir()
    (base / "link.py").symlink_to(tmp_path / "ws" / "app.py")
    assert collect.excluded(base, "link.py") == "링크"


def test_refuses_missing_packages_and_unlisted_checks(tmp_path):
    rig, run_id = _run(tmp_path, [tool_response(("files_read", {"path": "app.py"})), text_response("봤어요")],
                       files={"app.py": "import not_installed_pkg_zz\n", "conftest.py": CONFTEST})
    data = {**_data(rig, run_id), "type_id": 1, "checks": [{"kind": "answer_has", "any": ["x"]}]}
    with pytest.raises(collect.Refused, match="not_installed_pkg_zz"):
        collect.build(rig.kernel, data, ohbuba_home())
    with pytest.raises(collect.Refused):
        collect.build(rig.kernel, {**data, "checks": []}, ohbuba_home())
    with pytest.raises(collect.Refused):
        collect.build(rig.kernel, {**data, "checks": [{"kind": "shell", "command": "ls"}]}, ohbuba_home())


def test_stuck_and_disliked_tasks_are_candidates_only(tmp_path):
    rig, run_id = _fix_run(tmp_path)
    assert collect.candidates(rig.kernel, set()) == []
    rig.observer.record_event(run_id, "meta_signal", "")
    found = collect.candidates(rig.kernel, set())
    assert [c["run_id"] for c in found] == [run_id]
    assert collect.candidates(rig.kernel, {run_id}) == []


def test_verified_tasks_are_listed_after_disliked_ones(tmp_path):
    from ohbuba.kernel import verify_status

    rig, run_id = _fix_run(tmp_path)
    db = verify_status.store(rig.kernel)._db
    db.execute("DELETE FROM verify_results")
    assert collect.candidates(rig.kernel, set()) == []
    db.execute("INSERT INTO verify_results (run_id, conversation_id, item_id, item_no, type_id, status, reason, "
               "held, test_changed, has_code_check, ts) VALUES (?, 'c', 1, 1, 7, 'verified', '', 0, 0, 1, 0)", (run_id,))
    assert [(c["run_id"], c["why"]) for c in collect.candidates(rig.kernel, set())] == [(run_id, "확인됨")]


def test_only_successfully_opened_pages_are_saved():
    class Web:
        def risks(self, args, env):
            return []

        def run(self, args, env):
            return ToolResult(args["url"].endswith("ok"), "본문 " + args["url"])

    kernel = SimpleNamespace(_tools=SimpleNamespace(get=lambda name: Web()), _env=None)
    pages = collect._pages(kernel, ["https://example.com/ok", "https://example.com/gone"], 10_000)
    assert list(pages) == ["https://example.com/ok"] and pages["https://example.com/ok"].startswith("본문")
