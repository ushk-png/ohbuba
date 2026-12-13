from __future__ import annotations

import json
import os

import pytest

from ohbuba.tools.base import ToolEnv, ToolLimits, ToolRegistry
from ohbuba.tools.files_search import FilesSearch
from ohbuba.tools.workspace import Workspace


@pytest.fixture
def ws(tmp_path):
    root = tmp_path / "ws"
    (root / "pkg" / "sub").mkdir(parents=True)
    (root / "pkg" / "a.py").write_text("def parse_x():\n    pass\n# TODO 하나\n", encoding="utf-8")
    (root / "pkg" / "sub" / "b.py").write_text("def parse_y():\n    return 1\n", encoding="utf-8")
    (root / "notes.md").write_text("parse 문서\n", encoding="utf-8")
    return root


def search(root, limits=None, **args):
    env = ToolEnv(Workspace([root]), limits or ToolLimits())
    return ToolRegistry([FilesSearch()]).execute("files_search", json.dumps(args), env)


def test_finds_matches_with_path_line_and_text(ws):
    r = search(ws, pattern=r"def parse_\w+")
    assert r.ok
    assert "pkg/a.py:1:def parse_x():" in r.text and "pkg/sub/b.py:1:def parse_y():" in r.text


def test_paths_use_forward_slash_on_every_os(ws):
    """Windows에서도 결과 경로는 `/` 구분이어야 모델이 다시 쓸 수 있다."""
    r = search(ws, pattern="parse_y")
    assert "pkg/sub/b.py" in r.text and "\\" not in r.text.split("\n", 1)[1]


def test_glob_and_path_restrict_results(ws):
    assert "notes.md" not in search(ws, pattern="parse", glob="*.py").text
    only_sub = search(ws, pattern="parse", path="pkg/sub").text
    assert "b.py" in only_sub and "a.py" not in only_sub


def test_ignore_case_and_korean(ws):
    assert "DEF" not in search(ws, pattern="DEF").text.split("\n", 1)[1]
    assert "pkg/a.py:1" in search(ws, pattern="DEF PARSE_X", ignore_case=True).text
    assert "pkg/a.py:3" in search(ws, pattern="하나").text


def test_count_cap_with_more_notice(ws):
    (ws / "many.txt").write_text("\n".join(f"hit {i}" for i in range(30)), encoding="utf-8")
    r = search(ws, pattern="hit", max_results=5)
    lines = [ln for ln in r.text.splitlines() if ln.startswith("many.txt:")]
    assert len(lines) == 5 and "더 있음" in r.text and r.truncated


def test_default_cap_comes_from_limits(ws):
    (ws / "many.txt").write_text("\n".join(f"hit {i}" for i in range(30)), encoding="utf-8")
    r = search(ws, ToolLimits(search_max_results=7), pattern="hit")
    assert len([ln for ln in r.text.splitlines() if ln.startswith("many.txt:")]) == 7


def test_no_match_says_so_and_is_not_an_error(ws):
    r = search(ws, pattern="zzz없음")
    assert r.ok and "일치하는 줄이 없습니다" in r.text


def test_invalid_regex_is_a_clear_error(ws):
    r = search(ws, pattern="(unclosed")
    assert not r.ok and r.text.startswith("오류: ") and "정규식" in r.text


def test_missing_path_and_outside_workspace_are_errors(ws):
    assert not search(ws, pattern="x", path="nope").ok
    assert not search(ws, pattern="x", path="..").ok


def test_long_lines_are_clipped(ws):
    (ws / "wide.txt").write_text("needle " + "x" * 1000 + "\n", encoding="utf-8")
    line = [ln for ln in search(ws, pattern="needle").text.splitlines() if ln.startswith("wide.txt")][0]
    assert len(line) < 260 and line.endswith("…")


def test_skips_binary_git_and_venv_dirs(ws):
    (ws / "bin.dat").write_bytes(b"needle\x00\x01")
    (ws / ".git").mkdir()
    (ws / ".git" / "cfg").write_text("needle\n", encoding="utf-8")
    (ws / "node_modules").mkdir()
    (ws / "node_modules" / "m.js").write_text("needle\n", encoding="utf-8")
    assert "일치하는 줄이 없습니다" in search(ws, pattern="needle").text


@pytest.mark.skipif(os.name == "nt", reason="심볼릭 링크 생성에 권한이 필요함")
def test_symlink_out_of_workspace_is_not_followed(ws, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "s.txt").write_text("needle\n", encoding="utf-8")
    (ws / "link").symlink_to(outside, target_is_directory=True)
    assert "일치하는 줄이 없습니다" in search(ws, pattern="needle").text
