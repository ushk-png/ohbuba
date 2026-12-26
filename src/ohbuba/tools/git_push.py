"""git_push: 작업 복사본의 브랜치를 원격에 올린다. 밖으로 나가는 변경이라 항상 승인 카드가 뜬다."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from ohbuba.config import ohbuba_home
from ohbuba.errors import ToolError
from ohbuba.safety import canary
from ohbuba.safety.actions import ActionClass, ActionPreview
from ohbuba.safety.scope import Scope
from ohbuba.safety.secrets import redact
from ohbuba.tools.base import ToolEnv, ToolResult, load_description

_REMOTE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]*$")
_BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/\-]*$")
_SECRET_TAG = re.compile(r"\[비밀[^\]]*\]")
_EMAIL = re.compile(r"(?<![A-Za-z0-9._%+\-])[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}")
_SCP_URL = re.compile(r"^(?:[^@/\s]+@)?([^:/\s]+):(.+)$")


def push_limits(safety: dict[str, Any]) -> dict[str, Any]:
    """설정 safety.push.*(보호 설정)를 ToolLimits 필드로 바꾼다."""
    raw = safety.get("push") if isinstance(safety.get("push"), dict) else {}
    out: dict[str, Any] = {}
    if isinstance(raw.get("allowed_remotes"), list):
        out["push_allowed_remotes"] = tuple(str(x) for x in raw["allowed_remotes"] if str(x).strip())
    if isinstance(raw.get("protected_branches"), list):
        out["push_protected_branches"] = tuple(str(x) for x in raw["protected_branches"] if str(x).strip())
    if raw.get("max_added_bytes") is not None:
        out["push_max_added_bytes"] = max(1, int(raw["max_added_bytes"]))
    return out


def normalize_remote_url(url: str) -> str:
    """원격 주소를 비교용 `호스트/경로`로 바꾼다(https·ssh·scp 모양, 끝의 .git과 /는 뺀다). 로컬 경로는 그대로."""
    text = url.strip()
    m = re.match(r"^[A-Za-z][A-Za-z0-9+.\-]*://(?:[^@/]+@)?([^/:]+)(?::\d+)?(/.*)?$", text)
    if m:
        host, path = m.group(1).lower(), (m.group(2) or "")
    else:
        scp = _SCP_URL.match(text)
        if scp and not re.match(r"^[A-Za-z]:[\\/]", text):
            host, path = scp.group(1).lower(), "/" + scp.group(2)
        else:
            return text.rstrip("/\\")
    path = path.rstrip("/")
    if path.endswith(".git"):
        path = path[:-4]
    return host + path


@dataclass(frozen=True)
class PushCheck:
    """푸시 사전 검사 결과(도구 안에서 계산). 값 자체(키·이메일)는 담지 않고 종류와 파일만 담는다."""

    remote_allowed: bool
    protected_branch: bool
    remote_key: str  # 비교용 원격 주소(호스트/경로): 한 실행·한 저장소 승인 묶음의 열쇠
    files: tuple[str, ...]
    commits: int
    added_bytes: int
    too_big: bool
    binary: tuple[str, ...]
    secret_hits: tuple[str, ...]  # "파일: 종류"
    canary_hit: bool = False  # A2 5.5: 추가된 줄에 미끼(카나리) 문자열이 있다(판정 모듈이 거부한다)

    @property
    def passed_except_remote(self) -> bool:
        return not self.protected_branch and not self.too_big and not self.binary and not self.secret_hits

    @property
    def passed(self) -> bool:
        return self.remote_allowed and self.passed_except_remote

    def failures(self) -> list[str]:
        out: list[str] = []
        if not self.remote_allowed:
            out.append("원격 주소가 허용 원격 목록(safety.push.allowed_remotes)에 없습니다")
        if self.protected_branch:
            out.append("보호 브랜치입니다")
        if self.binary:
            out.append("이진 파일이 있어 비밀 검사를 하지 못했습니다: " + ", ".join(self.binary[:5]))
        if self.too_big:
            out.append(f"추가된 줄이 크기 상한을 넘어 비밀 검사를 하지 못했습니다({self.added_bytes:,}바이트)")
        if self.secret_hits:
            out.append("추가된 줄에 키·이메일 모양 문자열: " + ", ".join(self.secret_hits[:5]))
        return out

    def summary(self) -> str:
        shown = ", ".join(self.files[:10]) + (f" 외 {len(self.files) - 10}개" if len(self.files) > 10 else "")
        if self.binary or self.too_big:
            secret = "검사하지 못함(이진 파일 또는 크기 초과)"
        elif self.secret_hits:
            secret = f"발견 {len(self.secret_hits)}건"
        else:
            secret = "발견 없음"
        return f"변경 파일 {len(self.files)}개: {shown or '(없음)'} · 커밋 {self.commits}개 · 비밀 검사: {secret}"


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

    def push_check(self, args: dict[str, Any], env: ToolEnv) -> PushCheck:
        """사전 검사(A2 4.1.2): 허용 원격, 보호 브랜치, 이번에 올라가는 커밋의 추가된 줄만 본 키·이메일 검사, 크기·이진 파일.

        명령 문자열 검사와 마찬가지로 편의 장치다(보안선이 아니다). 검사 결과는 판정 모듈이 카드로 바꾼다."""
        self._refspec(args)
        ws = env.workspace
        if not ws.in_git() or ws.worktree is None:
            self.preview(args, env)  # 같은 전제 조건 오류(ToolError)를 낸다
        cwd = ws.worktree.path
        limits = env.limits
        rng = f"{ws.worktree.base_commit}..HEAD"
        # 실제로 올라가는 주소를 본다: 푸시 주소(pushurl)가 따로 있거나 insteadOf로 바뀌면 가져오기 주소와 다르다
        out = ws.git.run(["remote", "get-url", "--push", "--all", args["remote"]], cwd).out
        urls = [normalize_remote_url(u) for u in out.splitlines() if u.strip()]
        allowed = {normalize_remote_url(u) for u in limits.push_allowed_remotes}
        remote_allowed = bool(urls) and all(u in allowed for u in urls)
        commits = len([ln for ln in ws.git.run(["log", "--oneline", rng], cwd).out.splitlines() if ln.strip()])
        files: list[str] = []
        binary: list[str] = []
        for line in ws.git.run(["diff", "--numstat", "--no-renames", rng], cwd).out.splitlines():
            parts = line.split("\t", 2)
            if len(parts) != 3:
                continue
            files.append(parts[2])
            if parts[0] == "-" and parts[1] == "-":
                binary.append(parts[2])
        added: list[tuple[str, str]] = []
        added_bytes = 0
        current = ""
        for line in ws.git.run(["diff", "-U0", "--no-color", "--no-renames", rng], cwd).out.splitlines():
            if line.startswith("+++ "):
                current = line[6:] if line.startswith("+++ b/") else line[4:]
            elif line.startswith("+"):
                added.append((current, line[1:]))
                added_bytes += len(line[1:].encode("utf-8")) + 1
        too_big = added_bytes > limits.push_max_added_bytes
        hits: list[str] = []
        if not too_big and not binary:
            for path, text in added:
                kinds = _SECRET_TAG.findall(redact(text))
                if _EMAIL.search(text):
                    kinds.append("[이메일]")
                for kind in kinds:
                    item = f"{path}: {kind}"
                    if item not in hits:
                        hits.append(item)
        return PushCheck(remote_allowed=remote_allowed, protected_branch=args["branch"] in limits.push_protected_branches,
                         remote_key=" ".join(urls) if urls else f"remote:{args['remote']}",
                         files=tuple(files), commits=commits, added_bytes=added_bytes, too_big=too_big,
                         binary=tuple(binary), secret_hits=tuple(hits),
                         canary_hit=canary.contains("\n".join(text for _, text in added), ohbuba_home()))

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
        warn = " (보호 브랜치입니다)" if branch in env.limits.push_protected_branches else ""
        return ActionPreview(
            command_text="git " + " ".join(refspec),
            impact=f"원격 `{args['remote']}`의 브랜치 `{branch}`{warn}에 커밋 {len(commits)}개를 올립니다: "
            + ("; ".join(commits[:5]) or "(없음)"),
            reversible="아니오. 올린 뒤에는 다른 사람이 가져갔을 수 있어 완전히 되돌릴 수 없습니다(되돌리려면 별도 푸시가 필요).",
            reason="코드가 본 사실: 변경 내용을 원격 저장소에 올립니다.",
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
