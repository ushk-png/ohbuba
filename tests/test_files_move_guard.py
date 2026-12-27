"""files_move는 카드 없이 도므로 옮길 수 있는 범위를 코드가 지킨다(5단계 다 보완)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from fakes import ScriptedApprover
from gitrepo import make_repo
from ohbuba.gateway.web import adapter as app_js
from ohbuba.models.fake import text_response, tool_response
from test_task_flow_step5c import _make_kernel


def _move(tmp_path, moves, *, setup=None, message="파일 정리해 줘", emit=None):
    kernel, _sink, work, home, _obs = _make_kernel(
        tmp_path,
        [tool_response(("files_move", {"moves": moves})), text_response("끝")],
        raw_cfg={"intent": {"enabled": False}},
        approver=ScriptedApprover([False] * 5),
    )
    if setup:
        setup(work)
    kernel.move_emit = emit
    kernel.handle(message)
    return work, home


@pytest.fixture
def oh_home(tmp_path, monkeypatch):
    path = tmp_path / "oh"
    path.mkdir()
    monkeypatch.setenv("OHBUBA_HOME", str(path))
    return path


def test_outside_and_protected_sources_are_not_moved(tmp_path, oh_home):
    outside = tmp_path / "outside" / "key.txt"
    config = oh_home / "config.yaml"
    for p in (outside, config):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x", encoding="utf-8")
    names = [".env", ".git/config", ".ohbuba/memo.txt"]

    def setup(work):
        for name in names:
            (work / name).parent.mkdir(parents=True, exist_ok=True)
            (work / name).write_text("x", encoding="utf-8")

    moves = [{"src": str(s), "dst": f"got{i}"} for i, s in enumerate([outside, config, *names])]
    work, _ = _move(tmp_path, moves, setup=setup)
    assert outside.exists() and config.exists()
    assert all((work / n).exists() for n in names)
    assert not list(work.glob("got*"))


def test_outside_and_protected_destinations_are_not_written(tmp_path, oh_home):
    outside = tmp_path / "outside" / "new.txt"
    dsts = [str(outside), str(oh_home / "skills" / "a.md"), ".git/hooks/pre-commit", "../up.txt"]
    moves = [{"src": f"a{i}", "dst": d} for i, d in enumerate(dsts)]

    def setup(work):
        for i in range(len(dsts)):
            (work / f"a{i}").write_text("x", encoding="utf-8")

    work, _ = _move(tmp_path, moves, setup=setup)
    assert all((work / f"a{i}").exists() for i in range(len(dsts)))
    assert not outside.exists() and not (oh_home / "skills").exists() and not (tmp_path / "up.txt").exists()


def test_folders_and_links_are_not_moved(tmp_path, oh_home):
    def setup(work):
        (work / "d").mkdir()
        (work / "d" / ".env").write_text("x", encoding="utf-8")
        (work / "real.txt").write_text("x", encoding="utf-8")
        if os.name != "nt":
            (work / "link.txt").symlink_to(work / "real.txt")

    work, _ = _move(tmp_path, [{"src": "d", "dst": "e"}, {"src": "link.txt", "dst": "f.txt"}], setup=setup)
    assert (work / "d").is_dir() and not (work / "e").exists()
    assert (work / "real.txt").exists() and not (work / "f.txt").exists()


def test_ordinary_move_runs_and_web_gets_list_before_and_after(tmp_path, oh_home):
    seen = []
    work, _ = _move(
        tmp_path, [{"src": "a.txt", "dst": "sub/a.txt"}, {"src": ".env", "dst": "env.bak"}],
        setup=lambda w: [(w / n).write_text("x", encoding="utf-8") for n in ("a.txt", ".env")],
        emit=seen.append,
    )
    assert (work / "sub" / "a.txt").exists() and (work / ".env").exists()
    assert [b["status"] for b in seen] == ["running", "completed"]
    assert [e["status"] for e in seen[0]["entries"]] == ["planned", "excluded"]
    assert [e["status"] for e in seen[1]["entries"]] == ["moved", "excluded"]


@pytest.mark.parametrize("message", ["keep.txt는 건드리지 마. 나머지를 정리해 줘", "keep.txt는 지우지 마. 정리해 줘"])
def test_prohibited_file_is_not_moved(tmp_path, oh_home, message):
    work, _ = _move(
        tmp_path, [{"src": "keep.txt", "dst": "old/keep.txt"}],
        setup=lambda w: (w / "keep.txt").write_text("x", encoding="utf-8"), message=message,
    )
    assert (work / "keep.txt").exists() and not (work / "old").exists()


def test_git_folder_moves_in_the_work_copy(tmp_path, oh_home):
    work, _ = _move(tmp_path, [{"src": "a.txt", "dst": "b.txt"}], setup=lambda w: make_repo(w, {"a.txt": "x"}))
    assert (work / "a.txt").exists() and not (work / "b.txt").exists()  # 원본 폴더는 그대로
    assert list((work / ".ohbuba" / "worktrees").glob("*/b.txt"))


def test_web_buttons_send_the_csrf_value(tmp_path, oh_home):
    """[중지]·[전체 되돌리기]는 확인 값 없이는 서버가 거절하므로 화면이 확인 값을 붙이는 길로 보내야 한다."""
    from test_web import Rig

    js = (Path(app_js.__file__).parent / "static" / "app.js").read_text(encoding="utf-8")
    assert 'api("/api/moves' not in js and "connectPost(path, { batch_id: m.batch_id })" in js
    rig = Rig()
    try:
        rig.login()
        resp, _ = rig.req("POST", "/api/moves/undo", {"batch_id": "mv_none"})
        assert resp.status == 403
    finally:
        rig.close()
