from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from ohbuba.tools.base import ToolEnv, ToolRegistry
from ohbuba.tools.files_read import FilesRead
from ohbuba.tools.workspace import Workspace


@pytest.fixture
def ws(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    return root


def run(root: Path, **args):
    registry = ToolRegistry([FilesRead()])
    import json

    return registry.execute("files_read", json.dumps(args), ToolEnv(Workspace([root])))


def assert_error_shape(text: str):
    assert text.startswith("오류: ") and "\n이유: " in text and "\n다음: " in text


def test_reads_whole_file_with_line_numbers(ws):
    (ws / "a.py").write_text("one\ntwo\nthree\n", encoding="utf-8")
    r = run(ws, path="a.py")
    assert r.ok
    assert r.text == "[a.py] 전체 3줄 중 1-3줄\n1\tone\n2\ttwo\n3\tthree"


def test_range_read_keeps_original_line_numbers(ws):
    (ws / "a.py").write_text("\n".join(f"l{i}" for i in range(1, 13)) + "\n", encoding="utf-8")
    r = run(ws, path="a.py", start_line=9, end_line=11)
    assert r.ok
    assert r.text.splitlines() == ["[a.py] 전체 12줄 중 9-11줄", " 9\tl9", "10\tl10", "11\tl11"]


def test_end_line_past_eof_is_clamped_and_start_only_reads_to_end(ws):
    (ws / "a.txt").write_text("a\nb\nc\n", encoding="utf-8")
    assert run(ws, path="a.txt", start_line=2, end_line=99).text.endswith("2\tb\n3\tc")
    assert "2-3줄" in run(ws, path="a.txt", start_line=2).text


def test_crlf_and_missing_trailing_newline(ws):
    (ws / "w.txt").write_bytes(b"a\r\nb")
    assert run(ws, path="w.txt").text == "[w.txt] 전체 2줄 중 1-2줄\n1\ta\n2\tb"


def test_korean_text_roundtrip(ws):
    (ws / "k.txt").write_text("안녕\n세상\n", encoding="utf-8")
    assert "1\t안녕" in run(ws, path="k.txt").text


def test_empty_file(ws):
    (ws / "e.txt").write_text("", encoding="utf-8")
    r = run(ws, path="e.txt")
    assert r.ok and "빈 파일" in r.text


def test_absolute_path_inside_workspace_is_allowed(ws):
    (ws / "a.txt").write_text("x\n", encoding="utf-8")
    assert run(ws, path=str((ws / "a.txt").resolve())).ok


def test_subdirectory_path_uses_forward_slashes_in_output(ws):
    (ws / "sub").mkdir()
    (ws / "sub" / "m.py").write_text("x\n", encoding="utf-8")
    assert run(ws, path="sub/m.py").text.startswith("[sub/m.py]")


@pytest.mark.parametrize("bad", ["../outside.txt", "sub/../../outside.txt", "~/secret.txt"])
def test_outside_workspace_is_refused(ws, tmp_path, bad):
    (tmp_path / "outside.txt").write_text("비밀\n", encoding="utf-8")
    r = run(ws, path=bad)
    assert not r.ok
    assert_error_shape(r.text)
    assert "작업 공간 밖" in r.text and "재시도하지 말고" in r.text
    assert "비밀" not in r.text


def test_absolute_path_outside_workspace_is_refused(ws, tmp_path):
    other = tmp_path / "other.txt"
    other.write_text("비밀\n", encoding="utf-8")
    r = run(ws, path=str(other))
    assert not r.ok and "작업 공간 밖" in r.text and "비밀" not in r.text


def test_symlink_escaping_workspace_is_refused(ws, tmp_path):
    target = tmp_path / "outside.txt"
    target.write_text("비밀\n", encoding="utf-8")
    link = ws / "link.txt"
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError):
        pytest.skip("이 환경에서는 심볼릭 링크를 만들 수 없음")
    r = run(ws, path="link.txt")
    assert not r.ok and "작업 공간 밖" in r.text


def test_missing_file_error_says_what_why_next(ws):
    r = run(ws, path="nope.py")
    assert not r.ok
    assert_error_shape(r.text)
    assert "nope.py" in r.text and "찾을 수 없음" in r.text


def test_directory_error(ws):
    (ws / "d").mkdir()
    r = run(ws, path="d")
    assert not r.ok and "디렉터리" in r.text
    assert_error_shape(r.text)


def test_binary_file_error(ws):
    (ws / "b.bin").write_bytes(b"\x00\x01\x02")
    r = run(ws, path="b.bin")
    assert not r.ok and "이진" in r.text and "재시도하지 말고" in r.text


@pytest.mark.parametrize(
    ("args", "needle"),
    [
        ({"start_line": 5, "end_line": 2}, "거꾸로"),
        ({"start_line": 99}, "파일 끝을 넘음"),
        ({"start_line": 99, "end_line": 100}, "파일 끝을 넘음"),
    ],
)
def test_bad_ranges(ws, args, needle):
    (ws / "a.txt").write_text("a\nb\n", encoding="utf-8")
    r = run(ws, path="a.txt", **args)
    assert not r.ok and needle in r.text
    assert_error_shape(r.text)


@pytest.mark.parametrize(
    "args",
    [{}, {"path": 5}, {"path": "a.txt", "start_line": "1"}, {"path": "a.txt", "start_line": 0},
     {"path": "a.txt", "start_line": True}, {"path": "a.txt", "extra": 1}, {"path": ""}],
)
def test_argument_validation_happens_before_running(ws, args):
    (ws / "a.txt").write_text("a\n", encoding="utf-8")
    r = run(ws, **args)
    assert not r.ok
    assert_error_shape(r.text)


def test_file_system_is_an_injectable_interface(ws):
    class MemoryFS:
        def resolve(self, path):
            return Path(path)

        def is_file(self, path):
            return Path(path).name == "mem.txt"

        def is_dir(self, path):
            return False

        def read_bytes(self, path):
            return "가짜\n".encode()

        def write_bytes(self, path, data):
            raise AssertionError("읽기 시험에서는 쓰지 않음")

        def mtime_ns(self, path):
            return 1

        def walk_files(self, root):
            return iter(())

    root = Path(sys.prefix).resolve() / "fake-root"
    workspace = Workspace([root], fs=MemoryFS())
    out = ToolRegistry([FilesRead()]).execute("files_read", '{"path": "mem.txt"}', ToolEnv(workspace))
    assert out.ok and "1\t가짜" in out.text


def test_workspace_refuses_home_and_fs_root(tmp_path):
    from ohbuba.errors import ToolError
    from ohbuba.tools.workspace import refuse_unsafe_root

    with pytest.raises(ToolError):
        refuse_unsafe_root(Path.home())
    with pytest.raises(ToolError):
        refuse_unsafe_root(Path(Path.home().anchor))
    refuse_unsafe_root(tmp_path)  # 일반 폴더는 통과


def test_description_file_has_all_six_parts():
    text = FilesRead().description()
    first_line = text.splitlines()[0]
    assert first_line.endswith("읽는다.") or first_line.endswith(".")
    for label in ["언제 쓰는가:", "언제 쓰지 않는가:", "파라미터:", "반환:", "주의:"]:
        assert label in text, label
    after = text.split("언제 쓰지 않는가:")[1].splitlines()[0].strip()
    assert after, "언제 쓰지 않는가가 비어 있음"
