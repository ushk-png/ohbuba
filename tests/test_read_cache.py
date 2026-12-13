from __future__ import annotations

import json
import os

from ohbuba.tools.base import ToolEnv, ToolLimits, ToolRegistry
from ohbuba.tools.files_read import FilesRead
from ohbuba.tools.workspace import Workspace


def reader(root, limits=None):
    env = ToolEnv(Workspace([root]), limits or ToolLimits())
    reg = ToolRegistry([FilesRead()])
    return env, lambda **a: reg.execute("files_read", json.dumps(a), env)


def test_unchanged_full_reread_returns_short_notice(tmp_path):
    (tmp_path / "a.txt").write_text("one\ntwo\n", encoding="utf-8")
    env, read = reader(tmp_path)
    first = read(path="a.txt")
    second = read(path="a.txt")
    assert "1\tone" in first.text and first.meta["reread"] is False
    assert second.ok and "변경 없음" in second.text and "start_line/end_line" in second.text
    assert second.meta["reread"] is True and len(second.text) < len(first.text) + 60


def test_range_read_always_returns_text_even_after_full_read(tmp_path):
    (tmp_path / "a.txt").write_text("one\ntwo\n", encoding="utf-8")
    _, read = reader(tmp_path)
    read(path="a.txt")
    r = read(path="a.txt", start_line=1, end_line=2)
    assert "1\tone" in r.text and "변경 없음" not in r.text and r.meta["reread"] is True


def test_changed_mtime_gives_fresh_content(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("one\n", encoding="utf-8")
    _, read = reader(tmp_path)
    read(path="a.txt")
    f.write_text("ONE\n", encoding="utf-8")
    st = f.stat()
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    assert "1\tONE" in read(path="a.txt").text


def test_partial_read_does_not_enable_cache_hit(tmp_path):
    (tmp_path / "a.txt").write_text("a\nb\nc\n", encoding="utf-8")
    _, read = reader(tmp_path)
    read(path="a.txt", start_line=1, end_line=2)
    assert "1\ta" in read(path="a.txt").text


def test_big_file_is_cut_with_hint_to_continue(tmp_path):
    (tmp_path / "big.txt").write_text("\n".join(f"line {i}" for i in range(1, 500)), encoding="utf-8")
    env, read = reader(tmp_path, ToolLimits(output_max_chars=100_000, output_max_lines=20))
    r = read(path="big.txt")
    assert r.ok and r.truncated and "start_line=" in r.text and "전체" in r.text
    assert "line 499" not in r.text
    # 잘린 읽기는 전체 읽기로 치지 않으므로 다시 읽으면 내용이 온다
    assert "변경 없음" not in read(path="big.txt").text
