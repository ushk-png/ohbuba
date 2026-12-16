"""git_push: 작업 복사본의 브랜치를 원격에 올린다. 밖으로 나가는 변경이라 항상 승인 카드가 뜬다."""

from __future__ import annotations

import re
from typing import Any

from ohbuba.errors import ToolError
from ohbuba.safety.actions import ActionClass, ActionPreview
from ohbuba.safety.scope import Scope
from ohbuba.safety.secrets import redact
from ohbuba.tools.base import ToolEnv, ToolResult, load_description

_REMOTE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]*$")
_BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/\-]*$")
_DEFAULT_BRANCHES = {"main", "master", "trunk", "develop"}


class GitPush:
    name = "git_push"
    action_class = ActionClass.OUTBOUND
    approval_scope = Scope.EXTERNAL
    sensitive_params = ("remote", "branch")
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {"remote": {"type": "string"}, "branch": {"type": "string"}},
        "required": ["remote", "branch"],
    }

    def description(self) -> str:
        return load_description(self.name)

    def target_key(self, args: dict[str, Any]) -> str:
        return f"git_push:{args['remote']}"

    @staticmethod
    def _refspec(args: dict[str, Any]) -> list[str]:
        remote, branch = args["remote"], args["branch"]
        if not _REMOTE.match(remote) or ".." in branch or not _BRANCH.match(branch) or branch.endswith(("/", ".lock")):
            raise ToolError(
                "푸시 대상이 올바르지 않음",
                f"remote=`{remote}`, branch=`{branch}`: 원격은 이름만(URL 불가), 브랜치는 영문·숫자·`._/-`만 쓸 수 있습니다.",
                "이미 등록된 원격 이름과 새 브랜치 이름으로 다시 호출하세요.",
            )
        return ["push", remote, f"HEAD:refs/heads/{branch}"]

    def preview(self, args: dict[str, Any], env: ToolEnv) -> ActionPreview:
        refspec = self._refspec(args)
        ws = env.workspace
        if not ws.in_git():
            raise ToolError(
                "이 폴더는 git 저장소가 아니라 push할 수 없음",
                "git 저장소가 아니거나 첫 커밋이 없어 올릴 변경(커밋)이 없습니다.",
                "재시도하지 말고, push가 필요하면 사용자에게 `git init`과 첫 커밋이 먼저 필요하다고 알리세요.",
            )
        if ws.worktree is None:
            raise ToolError(
                "푸시할 변경이 없음",
                "이 세션에서 작업 복사본에 수정한 내용이 아직 없습니다.",
                "files_edit로 수정한 뒤에 푸시하세요.",
            )
        cwd = ws.worktree.path
        dry = ws.git.run([*refspec[:1], "--dry-run", *refspec[1:]], cwd)
        log = ws.git.run(["log", "--oneline", f"{ws.worktree.base_commit}..HEAD"], cwd)
        commits = [ln for ln in log.out.splitlines() if ln.strip()]
        branch = args["branch"]
        warn = " (기본 브랜치입니다)" if branch in _DEFAULT_BRANCHES else ""
        return ActionPreview(
            command_text="git " + " ".join(refspec),
            impact=f"원격 `{args['remote']}`의 브랜치 `{branch}`{warn}에 커밋 {len(commits)}개를 올립니다: "
            + ("; ".join(commits[:5]) or "(없음)"),
            reversible="아니오. 올린 뒤에는 다른 사람이 가져갔을 수 있어 완전히 되돌릴 수 없습니다(되돌리려면 별도 푸시가 필요).",
            reason="사용자가 변경 내용을 원격 저장소에 올리기를 요청했습니다.",
            dry_run=(dry.out + dry.err).strip() or f"(종료 코드 {dry.rc})",
        )

    def run(self, args: dict[str, Any], env: ToolEnv) -> ToolResult:
        refspec = self._refspec(args)
        ws = env.workspace
        if not ws.in_git():
            raise ToolError(
                "이 폴더는 git 저장소가 아니라 push할 수 없음",
                "git 저장소가 아니거나 첫 커밋이 없어 올릴 변경(커밋)이 없습니다.",
                "재시도하지 말고, push가 필요하면 사용자에게 `git init`과 첫 커밋이 먼저 필요하다고 알리세요.",
            )
        if ws.worktree is None:
            raise ToolError("푸시할 변경이 없음", "작업 복사본이 없습니다.", "files_edit로 수정한 뒤에 푸시하세요.")
        done = ws.git.run(refspec, ws.worktree.path)
        text = redact((done.out + done.err).strip()) or "(출력 없음)"
        if done.rc != 0:
            return ToolResult(False, f"푸시 실패(종료 코드 {done.rc})\n{text}", keep_full=True)
        return ToolResult(True, f"푸시했습니다: {args['remote']} {args['branch']}\n{text}", keep_full=True)
