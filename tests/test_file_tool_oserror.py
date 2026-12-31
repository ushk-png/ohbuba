"""파일 도구의 파일 시스템 오류(PermissionError 등 OSError)가 internal_error 대신 도구 실패로 돌아가는지 검증한다."""

from __future__ import annotations

import errno
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from fakes import ScriptedApprover
from ohbuba.errors import ToolError
from ohbuba.models.fake import text_response, tool_response
from ohbuba.safety.approval import Grant, action_hash
from ohbuba.tools.base import ToolEnv, ToolRegistry
from ohbuba.tools.doc_read import DocRead
from ohbuba.tools.files_delete import FilesDelete
from ohbuba.tools.files_edit import FilesEdit
from ohbuba.tools.files_move import FilesMove
from ohbuba.tools.files_read import FilesRead
from ohbuba.tools.files_search import FilesSearch
from ohbuba.tools.fs import RealFileSystem, fs_error_to_tool_error
from ohbuba.tools.workspace import Workspace
from test_task_flow_step5c import _make_kernel

NEEDS_POSIX_NONROOT = pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="POSIX 비루트 환경에서만 chmod 권한 거부가 동작함",
)


class _DummyBackup:
    cfg = SimpleNamespace(mode="auto")

    def prepare(self, _path: Path) -> str:
        return "new"

    def plan(self, _path: Path) -> tuple[str, str]:
        return "backup", ""

    def scoped(self, _root: Path) -> _DummyBackup:
        return self


def _make_env(root: Path, *, fs=None, grant: Grant | None = None) -> ToolEnv:
    ws = Workspace([root], fs=fs)
    return ToolEnv(
        ws,
        session_id="s" * 32,
        backup=_DummyBackup(),
        approved_risks=frozenset({"nongit_edit"}),
        grant=grant,
    )


def _registry() -> ToolRegistry:
    return ToolRegistry([FilesEdit(), FilesRead(), FilesDelete(), FilesMove(), FilesSearch(), DocRead()])


# ---- 1. 실제 chmod 0o500 / 0o000 폴더·파일 재현 시험
@NEEDS_POSIX_NONROOT
def test_files_edit_permission_denied_in_readonly_dir(tmp_path):
    root = tmp_path / "ws"
    ro = root / "ro"
    ro.mkdir(parents=True)
    ro.chmod(0o500)
    try:
        env = _make_env(root)
        r = _registry().execute(
            "files_edit",
            json.dumps({"path": "ro/requirements.txt", "start_line": 1, "end_line": 0, "old_text": "", "new_text": "pytest"}),
            env,
        )
        assert not r.ok and r.tool_error
        assert r.meta.get("fail_reason") == "permission_denied"
        assert "권한이 없어" in r.text
        assert "ro/requirements.txt" in r.text
        assert str(tmp_path) not in r.text  # 호스트 절대 경로가 새지 않아야 함
    finally:
        ro.chmod(0o700)


@NEEDS_POSIX_NONROOT
def test_files_read_and_doc_read_permission_denied(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    locked = root / "locked.txt"
    locked.write_text("secret\n", encoding="utf-8")
    noaccess = root / "noaccess"
    noaccess.mkdir()
    (noaccess / "inner.txt").write_text("inner\n", encoding="utf-8")
    locked.chmod(0o000)
    noaccess.chmod(0o000)
    try:
        env = _make_env(root)
        reg = _registry()

        r_read = reg.execute("files_read", json.dumps({"path": "locked.txt"}), env)
        assert not r_read.ok and r_read.tool_error
        assert r_read.meta.get("fail_reason") == "permission_denied"
        assert str(tmp_path) not in r_read.text

        r_read_dir = reg.execute("files_read", json.dumps({"path": "noaccess/inner.txt"}), env)
        assert not r_read_dir.ok and r_read_dir.tool_error
        assert r_read_dir.meta.get("fail_reason") == "permission_denied"
        assert str(tmp_path) not in r_read_dir.text

        r_doc = reg.execute("doc_read", json.dumps({"path": "locked.txt"}), env)
        assert not r_doc.ok and r_doc.tool_error
        assert r_doc.meta.get("fail_reason") == "permission_denied"
        assert str(tmp_path) not in r_doc.text
    finally:
        noaccess.chmod(0o700)
        locked.chmod(0o600)


@NEEDS_POSIX_NONROOT
def test_files_delete_permission_denied_in_readonly_dir_and_preview(tmp_path):
    root = tmp_path / "ws"
    ro = root / "ro"
    ro.mkdir(parents=True)
    target = ro / "owned.txt"
    target.write_text("bye\n", encoding="utf-8")
    unreadable = root / "unreadable.txt"
    unreadable.write_text("hi\n", encoding="utf-8")
    ro.chmod(0o500)
    unreadable.chmod(0o000)
    try:
        args = {"path": "ro/owned.txt"}
        grant = Grant("files_delete", action_hash("files_delete", args))
        env = _make_env(root, grant=grant)
        env.artifacts.record("ro/owned.txt", "생성")  # 어부바가 만든 파일로 표시해 직접 삭제 경로를 탄다

        r = _registry().execute("files_delete", json.dumps(args), env)
        assert not r.ok and r.tool_error
        assert r.meta.get("fail_reason") == "permission_denied"
        assert str(tmp_path) not in r.text

        # preview도 읽기 권한 없는 파일에서 PermissionError 대신 ToolError를 내야 한다
        with pytest.raises(ToolError) as exc_info:
            FilesDelete().preview({"path": "unreadable.txt"}, _make_env(root))
        assert getattr(exc_info.value, "code", None) == "permission_denied"
        assert str(tmp_path) not in str(exc_info.value)
    finally:
        ro.chmod(0o700)
        unreadable.chmod(0o600)


@NEEDS_POSIX_NONROOT
def test_files_move_permission_denied_in_readonly_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("OHBUBA_HOME", str(tmp_path / "oh"))
    root = tmp_path / "ws"
    ro = root / "ro"
    ro.mkdir(parents=True)
    src = root / "a.txt"
    src.write_text("hello\n", encoding="utf-8")
    ro.chmod(0o500)
    try:
        env = _make_env(root)
        r = _registry().execute(
            "files_move",
            json.dumps({"moves": [{"src": "a.txt", "dst": "ro/sub/a.txt"}]}),
            env,
        )
        assert r.ok
        assert "permission_denied" in r.text
        assert src.exists()
    finally:
        ro.chmod(0o700)


@NEEDS_POSIX_NONROOT
def test_files_search_permission_denied_on_unreadable_dir(tmp_path):
    root = tmp_path / "ws"
    noaccess = root / "noaccess"
    noaccess.mkdir(parents=True)
    (noaccess / "a.txt").write_text("needle\n", encoding="utf-8")
    noaccess.chmod(0o000)
    try:
        env = _make_env(root)
        reg = _registry()

        r_dir = reg.execute("files_search", json.dumps({"pattern": "needle", "path": "noaccess"}), env)
        assert not r_dir.ok and r_dir.tool_error
        assert r_dir.meta.get("fail_reason") == "permission_denied"
        assert str(tmp_path) not in r_dir.text

        r_inner = reg.execute("files_search", json.dumps({"pattern": "needle", "path": "noaccess/a.txt"}), env)
        assert not r_inner.ok and r_inner.tool_error
        assert r_inner.meta.get("fail_reason") == "permission_denied"
        assert str(tmp_path) not in r_inner.text
    finally:
        noaccess.chmod(0o700)


# ---- 2. 다양한 OSError(IsADirectory, NotADirectory, EROFS, ENOSPC 등)와 비-OSError 예외 보존
class _FaultyFS(RealFileSystem):
    def __init__(self, *, on_write=None, on_read=None, on_resolve=None):
        self._on_write = on_write
        self._on_read = on_read
        self._on_resolve = on_resolve

    def resolve(self, path: Path) -> Path:
        if self._on_resolve is not None and path.name == "boom":
            raise self._on_resolve
        return super().resolve(path)

    def read_bytes(self, path: Path) -> bytes:
        if self._on_read is not None:
            raise self._on_read
        return super().read_bytes(path)

    def write_bytes(self, path: Path, data: bytes) -> None:
        if self._on_write is not None:
            raise self._on_write
        super().write_bytes(path, data)


@pytest.mark.parametrize(
    ("exc", "expected_code"),
    [
        (PermissionError(errno.EACCES, "Permission denied", "/secret/host/path"), "permission_denied"),
        (IsADirectoryError(errno.EISDIR, "Is a directory", "/secret/host/path"), "is_a_directory"),
        (NotADirectoryError(errno.ENOTDIR, "Not a directory", "/secret/host/path"), "not_a_directory"),
        (FileNotFoundError(errno.ENOENT, "No such file", "/secret/host/path"), "file_not_found"),
        (FileExistsError(errno.EEXIST, "File exists", "/secret/host/path"), "file_exists"),
        (OSError(errno.EROFS, "Read-only file system", "/secret/host/path"), "read_only_fs"),
        (OSError(errno.ENOSPC, "No space left on device", "/secret/host/path"), "disk_full"),
        (OSError(errno.ENAMETOOLONG, "File name too long", "/secret/host/path"), "name_too_long"),
        (OSError(errno.ELOOP, "Too many levels of symbolic links", "/secret/host/path"), "symlink_loop"),
        (OSError(errno.EIO, "Input/output error", "/secret/host/path"), "os_error"),
    ],
)
def test_fs_error_to_tool_error_codes_and_no_host_path_leak(exc, expected_code):
    err = fs_error_to_tool_error(exc, action="쓰기", target="rel/file.txt")
    assert getattr(err, "code", None) == expected_code
    text = str(err)
    assert "rel/file.txt" in text
    assert "/secret/host/path" not in text


def test_files_edit_not_a_directory_and_rofs(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    (root / "file_as_dir").write_text("x\n", encoding="utf-8")

    # 실제 NotADirectoryError: 파일 아래에 새 파일 생성 시도
    env = _make_env(root)
    r_notdir = _registry().execute(
        "files_edit",
        json.dumps({"path": "file_as_dir/child.txt", "start_line": 1, "end_line": 0, "old_text": "", "new_text": "y"}),
        env,
    )
    assert not r_notdir.ok and r_notdir.tool_error
    assert r_notdir.meta.get("fail_reason") in ("not_a_directory", "file_exists")
    assert str(tmp_path) not in r_notdir.text

    # 읽기 전용 파일 시스템(EROFS)
    env_rofs = _make_env(root, fs=_FaultyFS(on_write=OSError(errno.EROFS, "Read-only file system", str(root / "a.txt"))))
    r_rofs = _registry().execute(
        "files_edit",
        json.dumps({"path": "a.txt", "start_line": 1, "end_line": 0, "old_text": "", "new_text": "y"}),
        env_rofs,
    )
    assert not r_rofs.ok and r_rofs.tool_error
    assert r_rofs.meta.get("fail_reason") == "read_only_fs"
    assert str(tmp_path) not in r_rofs.text


def test_workspace_resolve_oserror_turns_into_tool_error(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    env = _make_env(root, fs=_FaultyFS(on_resolve=OSError(errno.ELOOP, "Too many levels of symbolic links", "/secret/boom")))
    r = _registry().execute("files_read", json.dumps({"path": "boom"}), env)
    assert not r.ok and r.tool_error
    assert r.meta.get("fail_reason") == "symlink_loop"
    assert "/secret/boom" not in r.text


def test_non_oserror_bug_is_not_swallowed(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    (root / "a.txt").write_text("hi\n", encoding="utf-8")
    env = _make_env(root, fs=_FaultyFS(on_read=RuntimeError("unexpected bug")))
    with pytest.raises(RuntimeError, match="unexpected bug"):
        _registry().execute("files_read", json.dumps({"path": "a.txt"}), env)


# ---- 3. 실행 수준(FakeModel + Kernel) 시험: PermissionError 뒤에도 internal_error 없이 이어서 완료
@NEEDS_POSIX_NONROOT
def test_kernel_run_continues_after_files_edit_permission_error(tmp_path):
    captured_tool_results: list[str] = []

    def second_turn(req):
        for msg in req.messages:
            if isinstance(msg, dict) and msg.get("role") == "tool":
                captured_tool_results.append(str(msg.get("content", "")))
        return text_response("권한 없는 폴더에는 쓸 수 없어 결과를 보고합니다.")

    kernel, sink, work, _home, _obs = _make_kernel(
        tmp_path,
        [
            tool_response((
                "files_edit",
                {"path": "ro/requirements.txt", "start_line": 1, "end_line": 0, "old_text": "", "new_text": "pytest"},
            )),
            second_turn,
        ],
        raw_cfg={"intent": {"enabled": False}},
        approver=ScriptedApprover([True] * 5),
    )
    ro = work / "ro"
    ro.mkdir()
    ro.chmod(0o500)
    try:
        kernel.handle("ro/requirements.txt를 만들어 줘")
        assert kernel.last_run_status == "answered"
        assert sink.responses and "권한 없는 폴더에는 쓸 수 없어" in sink.responses[-1].text
        assert any("권한이 없어" in txt and "ro/requirements.txt" in txt for txt in captured_tool_results)
        assert all(str(tmp_path) not in txt for txt in captured_tool_results)
    finally:
        ro.chmod(0o700)
