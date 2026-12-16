"""files_delete: 파일 하나를 지운다. 작업 공간 안이라도 삭제는 항상 개별 승인이다.

git 저장소에서는 작업 복사본의 파일을 지운다(원본은 패치를 합칠 때 바뀐다). git 저장소가 아닌 폴더에서는 되돌릴 방법이
없으므로 카드에 크게 경고하고, 승인되면 그 폴더의 파일을 바로 지운다(막지 않는다)."""

from __future__ import annotations

from typing import Any

from ohbuba.errors import ToolError
from ohbuba.safety.actions import ActionClass, ActionPreview
from ohbuba.safety.scope import Scope
from ohbuba.tools.base import ToolEnv, ToolResult, load_description

NON_GIT_WARNING = "이 폴더는 git 저장소가 아니라서 삭제하면 되돌릴 수 없습니다."


class FilesDelete:
    name = "files_delete"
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
        path = ws.resolve(args["path"])
        if not ws.fs.is_file(path):
            raise ToolError(
                f"지울 파일이 없음: {ws.display(path)}",
                "파일이 아니거나 없습니다(폴더는 지울 수 없습니다).",
                "files_search로 경로를 확인하세요.",
            )
        size = len(ws.fs.read_bytes(path))
        if not ws.in_git():
            return ActionPreview(
                command_text=f"파일 삭제: {ws.display(path)}",
                impact=f"파일 1개({size}바이트)를 이 폴더에서 바로 지웁니다.",
                reversible="아니요. git 저장소가 아니라서 되돌릴 방법이 없습니다.",
                reason="사용자가 파일 삭제를 요청했습니다. 삭제는 항상 개별 승인입니다.",
                warning=NON_GIT_WARNING,
            )
        return ActionPreview(
            command_text=f"파일 삭제: {ws.display(path)}",
            impact=f"파일 1개({size}바이트)를 작업 복사본에서 지웁니다. 원본 저장소는 바뀌지 않습니다.",
            reversible="작업 복사본이 git이므로 커밋된 파일이면 되돌릴 수 있습니다. 커밋 전에 만든 파일은 못 되돌립니다.",
            reason="사용자가 파일 삭제를 요청했습니다. 삭제는 항상 개별 승인입니다.",
        )

    def run(self, args: dict[str, Any], env: ToolEnv) -> ToolResult:
        ws = env.workspace
        in_git = ws.in_git()
        if in_git:
            ws.ensure_worktree(env.session_id)
        path = ws.resolve(args["path"])
        shown = ws.display(path)
        if not ws.fs.is_file(path):
            raise ToolError(
                f"지울 파일이 없음: {shown}",
                "파일이 아니거나 없습니다.",
                "경로를 확인하세요. 이미 지워졌다면 할 일이 없습니다.",
            )
        ws.fs.delete(path)
        env.read_cache.invalidate(path)
        env.artifacts.record(shown, "삭제")
        if not in_git:
            return ToolResult(True, f"[{shown}] 삭제했습니다(git 저장소가 아니라 되돌릴 수 없습니다).")
        return ToolResult(True, f"[{shown}] 삭제했습니다(작업 복사본).")
