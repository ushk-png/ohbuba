"""files_delete: 파일 하나를 지운다.

2F-27(A1 후속): 어부바가 만들지 않은 파일(프로세스·파일 장부에 없는 파일)은 영구 삭제하지 않고 어부바 휴지통
(`~/.ohbuba/trash`)으로 옮기고 원래 경로를 기록한다. 카드 없이 진행하며 `/휴지통 복원`으로 되돌릴 수 있다.
어부바가 만든 파일(장부에 있음)은 기존대로 지운다. 휴지통 이동이 실패하면 영구 삭제로 넘어가지 않고, 컴퓨터에서는
영구 삭제 카드로 묻고 원격에서는 거부한다.

이전 설명: 작업 공간 안이라도 삭제는 항상 개별 승인이다.

git 저장소에서는 작업 복사본의 파일을 지운다(원본은 패치를 합칠 때 바뀐다). git 저장소가 아닌 폴더에서는 되돌릴 방법이
없으므로 지우기 직전에 원본을 백업한다(files_edit와 같은 보관소, `/백업 복원`). 비밀값·큰 파일처럼 백업하지 못하는 파일만
카드에 크게 경고하고, 승인되면 그대로 지운다(막지 않는다)."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from ohbuba.config import ohbuba_home
from ohbuba.errors import ToolError
from ohbuba.safety.actions import ActionClass, ActionPreview
from ohbuba.safety.allow_ledger import ProcessFileLedger
from ohbuba.safety.scope import Scope
from ohbuba.safety.trash import OhbubaTrash
from ohbuba.tools.base import ToolEnv, ToolResult, load_description
from ohbuba.tools.fs import fs_error_to_tool_error

NON_GIT_WARNING = "이 폴더는 git 저장소가 아니라서 삭제하면 되돌릴 수 없습니다."


class FilesDelete:
    name = "files_delete"
    extra_folders = "write"  # 설정의 접근 폴더를 받는다
    action_class = ActionClass.WORKSPACE_WRITE
    approval_scope = Scope.IRREVERSIBLE
    approval = "each"
    sensitive_params = ("path",)
    writes_files = True
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {"path": {"type": "string"}},
        "required": ["path"],
    }

    def description(self) -> str:
        return load_description(self.name)

    def preview(self, args: dict[str, Any], env: ToolEnv) -> ActionPreview:
        ws = env.workspace
        path = ws.resolve(args["path"], extra="write")
        shown = ws.display(path)
        try:
            is_file = ws.fs.is_file(path)
        except OSError as exc:
            raise fs_error_to_tool_error(exc, action="삭제", target=shown) from exc
        if not is_file:
            raise ToolError(
                f"지울 파일이 없음: {shown}",
                "파일이 아니거나 없습니다(폴더는 지울 수 없습니다).",
                "files_search로 경로를 확인하세요.",
            )
        try:
            size = len(ws.fs.read_bytes(path))
        except OSError as exc:
            raise fs_error_to_tool_error(exc, action="삭제", target=shown) from exc
        folder = ws.extra_folder(path)
        if folder is not None or not ws.in_git():
            backup = self._backup(env, folder)
            if backup is not None and backup.plan(path)[0] in ("backup", "done"):
                return ActionPreview(  # 지우기 전에 원본을 백업하므로 되돌릴 수 있다
                    command_text=f"파일 삭제: {ws.display(path)}",
                    impact=f"파일 1개({size}바이트)를 이 폴더에서 지웁니다. 지우기 전에 원본을 백업해 둡니다.",
                    reversible="예. 백업해 두므로 `/백업 복원`으로 되돌릴 수 있습니다.",
                    reason="코드가 본 사실: 파일 삭제. 삭제는 항상 개별 승인 대상입니다.",
                )
            return ActionPreview(
                command_text=f"파일 삭제: {ws.display(path)}",
                impact=f"파일 1개({size}바이트)를 이 폴더에서 바로 지웁니다.",
                reversible="아니요. git 저장소가 아니라서 되돌릴 방법이 없습니다.",  # 접근 폴더 포함
                reason="코드가 본 사실: 파일 삭제. 삭제는 항상 개별 승인 대상입니다.",
                warning=NON_GIT_WARNING,
            )
        return ActionPreview(
            command_text=f"파일 삭제: {ws.display(path)}",
            impact=f"파일 1개({size}바이트)를 작업 복사본에서 지웁니다. 원본 저장소는 바뀌지 않습니다.",
            reversible="작업 복사본이 git이므로 커밋된 파일이면 되돌릴 수 있습니다. 커밋 전에 만든 파일은 못 되돌립니다.",
            reason="코드가 본 사실: 파일 삭제. 삭제는 항상 개별 승인 대상입니다.",
        )

    @staticmethod
    def _backup(env: ToolEnv, folder: Any) -> Any:
        if env.backup is None or folder is None:
            return env.backup
        return env.backup.scoped(Path(folder.path))

    @staticmethod
    def _own(path: Any, shown: str, env: ToolEnv) -> bool:
        """어부바가 만든 파일인가(그러면 휴지통 없이 영구 삭제한다)."""
        ledger = getattr(env, "process_file_ledger", None)
        if ledger is None:
            ledger = ProcessFileLedger()
        return ledger.has_file(path) or shown in env.artifacts.created()

    def goes_to_trash(self, args: dict[str, Any], env: ToolEnv) -> bool:
        """이 삭제가 휴지통 이동(복원 가능)으로 실행되는가. 휴지통 이동이 실패하면 카드 없이 영구 삭제하지 않는다."""
        ws = env.workspace
        try:
            path = ws.resolve(args["path"], extra="write")
            return ws.fs.is_file(path) and not self._own(path, ws.display(path), env)
        except (ToolError, OSError):
            return False

    def run(self, args: dict[str, Any], env: ToolEnv) -> ToolResult:
        ws = env.workspace
        in_git = ws.in_git()
        if in_git:
            ws.ensure_worktree(env.session_id)
        path = ws.resolve(args["path"], extra="write")
        shown = ws.display(path)
        folder = ws.extra_folder(path)
        if folder is not None:
            in_git = False  # 접근 폴더는 작업 복사본 밖이라 지우기 전에 백업한다
        try:
            is_file = ws.fs.is_file(path)
        except OSError as exc:
            raise fs_error_to_tool_error(exc, action="삭제", target=shown) from exc
        if not is_file:
            raise ToolError(
                f"지울 파일이 없음: {shown}",
                "파일이 아니거나 없습니다.",
                "경로를 확인하세요. 이미 지워졌다면 할 일이 없습니다.",
            )
        if not self._own(path, shown, env):
            entry = None
            try:
                entry = OhbubaTrash(ohbuba_home()).move_to_trash(path)
            except (OSError, ValueError, shutil.Error):
                entry = None
            if entry is not None and not path.exists():
                env.read_cache.invalidate(path)
                env.artifacts.record(shown, "삭제")
                return ToolResult(True, f"[{shown}] 어부바 휴지통으로 옮겼습니다(영구 삭제 아님. "
                                        f"`/휴지통 복원 {entry.id}`으로 되돌릴 수 있습니다).")
            # 휴지통 이동 실패: 영구 삭제로 넘어가지 않는다. 원래 자리에 남아 있으면 카드(원격은 거부)로 보낸다.
            if not path.exists():
                raise ToolError(
                    f"휴지통으로 옮기지 못함: {shown}",
                    "휴지통 이동 중 파일을 확인하지 못해 멈췄습니다. 영구 삭제는 하지 않았습니다.",
                    "다시 시도하지 말고 사용자에게 알리세요.",
                )
            ask = getattr(env, "trash_fallback_ask", None)
            approved = bool(ask(shown)) if callable(ask) else False
            if not approved:
                return ToolResult(False, f"오류: [{shown}]을(를) 휴지통으로 옮기지 못해 지우지 않았습니다."
                                         "\n이유: 휴지통 이동이 실패하면 영구 삭제로 넘어가지 않고 확인(원격은 거부, 자동 모드는 건너뜀)합니다."
                                         "\n다음: 같은 삭제를 다시 시도하지 말고 사용자에게 알리세요.", keep_full=True)
            # 사용자가 카드에서 영구 삭제를 승인했다: 아래 기존 삭제로 이어 간다
        saved = False
        backup = self._backup(env, folder)
        try:
            if not in_git and backup is not None:  # 되돌릴 방법이 없으므로 지우기 직전에 원본을 백업한다(files_edit와 같은 보관소)
                saved = backup.prepare(path) in ("backup", "done")
            ws.fs.delete(path)
        except OSError as exc:
            raise fs_error_to_tool_error(exc, action="삭제", target=shown) from exc
        env.read_cache.invalidate(path)
        env.artifacts.record(shown, "삭제")
        if not in_git and saved:
            return ToolResult(True, f"[{shown}] 삭제했습니다(지우기 전에 백업해 두었습니다. `/백업 복원`으로 되돌릴 수 있습니다).")
        if not in_git:
            return ToolResult(True, f"[{shown}] 삭제했습니다(git 저장소가 아니고 백업하지 못해 되돌릴 수 없습니다).")
        return ToolResult(True, f"[{shown}] 삭제했습니다(작업 복사본).")
