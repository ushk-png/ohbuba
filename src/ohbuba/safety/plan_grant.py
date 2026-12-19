"""계획 단위 승인(2F-13 §2-2): 한 작업 동안 지정한 명령군을 묻지 않고 실행하는 메모리 전용 허용.

- 승인 규칙 파일(~/.ohbuba/approvals/rules.yaml)에는 절대 쓰지 않는다.
- 작업 종료, [중지], 재시작 시 사라진다.
- 이 컴퓨터에서 사용자가 직접 시작한 작업에서만 만들 수 있다(원격·예약 실행 불가).
- 모델은 제안만 할 수 있고, 허용 생성·변경·연장은 할 수 없다.
- 카드의 허용 범위와 경고문은 100% 코드가 생성한다.
"""

from __future__ import annotations

import os
import re
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ohbuba.safety import rules as rules_mod
from ohbuba.safety import shellrisk
from ohbuba.safety.approval import Card, action_hash
from ohbuba.safety.pathcheck import is_within, real_path
from ohbuba.safety.paths import short_home
from ohbuba.safety.scope import local_api_hit, shell_protected, shell_protected_links
from ohbuba.safety.secrets import redact

PLAN_GRANT_WARNING = (
    "이 작업이 끝날 때까지 이 폴더에서 아래 명령을 묻지 않고 실행합니다. "
    "빌드와 시험은 프로젝트의 코드를 실행합니다."
)

GROUP_IDS = ("read_queries", "build_test", "workspace_scripts")

GROUP_META: dict[str, dict[str, Any]] = {
    "read_queries": {
        "id": "read_queries",
        "label": "읽기 전용 도구 조회",
        "detail": "버전·SDK 경로 조회(--version, xcrun --show-sdk-path, xcode-select -p, sw_vers 등)",
        "default_checked": True,
    },
    "build_test": {
        "id": "build_test",
        "label": "프로젝트 빌드와 시험",
        "detail": "swift build/test, pytest, python -m pytest/unittest/mypy/ruff, npm test, cargo build/test, go build/test, make 등",
        "default_checked": True,
    },
    "workspace_scripts": {
        "id": "workspace_scripts",
        "label": "작업 폴더 안 스크립트 실행(기본 꺼짐)",
        "detail": "작업 폴더 내부의 스크립트 파일 실행만 허용(인라인 코드·폴더 밖 스크립트 제외)",
        "default_checked": False,
    },
}

_CMD_SUB_RE = re.compile(r"\$\(|\x60|\<\(|\>\(|<<")
_NETWORK_TOOLS = frozenset({"curl", "wget", "scp", "rsync", "sftp", "ftp", "nc", "ncat", "netcat", "ssh", "gh", "telnet"})
_SUDO_TOOLS = frozenset({"sudo", "su", "doas", "pkexec", "runas"})
_NPM_SAFE_RUN = frozenset({"build", "test", "lint", "typecheck", "check"})
_PYTHON_SAFE_MODULES = frozenset({"pytest", "unittest", "mypy", "ruff", "compileall"})
_SCRIPT_RUNNERS = frozenset({"sh", "bash", "zsh", "dash", "node", "deno", "bun", "ruby", "perl"})
_INLINE_FLAGS = frozenset({"-c", "-e", "--eval", "-p", "--print", "-r", "/c", "-"})

# 정확한 실행 파일 + 허용 첫 인자(와일드카드 없음)
_BUILD_TEST_FIRST_ARGS: dict[str, frozenset[str]] = {
    "swift": frozenset({"build", "test"}),
    "npm": frozenset({"test"}),
    "pnpm": frozenset({"test", "build"}),
    "yarn": frozenset({"test", "build"}),
    "cargo": frozenset({"build", "test", "check", "clippy"}),
    "go": frozenset({"build", "test", "vet"}),
    "xcodebuild": frozenset({"build", "test"}),
    "dotnet": frozenset({"build", "test"}),
    "mvn": frozenset({"test", "compile", "verify", "package"}),
    "gradle": frozenset({"build", "test", "check"}),
    "gradlew": frozenset({"build", "test", "check"}),
}
_BUILD_TEST_BARE = frozenset({"pytest", "py.test", "swiftc", "make"})
_READ_QUERY_TOOLS = frozenset({
    "xcrun", "xcode-select", "xcodebuild", "sw_vers", "pkg-config",
    "swift", "swiftc", "python", "python3", "node", "npm", "git",
    "cargo", "rustc", "go", "pytest", "ruff", "mypy", "uv", "java",
    "dotnet", "make", "cmake", "clang", "gcc", "g++", "brew",
})


@dataclass
class PlanGrant:
    """실행 메모리에만 존재하는 계획 단위 허용."""

    grant_id: str
    workspace: str  # real_path로 정규화된 작업 폴더 1개
    groups: frozenset[str]
    created_at: float
    expires_at: float
    max_runs: int = 200
    used_runs: int = 0
    revoked: bool = False
    kind_counts: dict[str, int] = field(default_factory=dict)

    def active(self, now: float) -> bool:
        return (
            not self.revoked
            and bool(self.groups)
            and now < self.expires_at
            and self.used_runs < self.max_runs
        )

    def revoke(self) -> None:
        self.revoked = True

    def record_use(self, kind: str) -> None:
        self.used_runs += 1
        self.kind_counts[kind] = self.kind_counts.get(kind, 0) + 1


def create_plan_grant(
    workspace: str,
    groups: set[str] | frozenset[str] | list[str],
    *,
    now: float,
    max_minutes: int = 240,
    max_runs: int = 200,
) -> PlanGrant:
    """사용자가 이 컴퓨터의 승인 카드에서 체크한 명령군으로만 메모리 허용을 만든다."""
    clean_groups = frozenset(g for g in groups if g in GROUP_IDS)
    norm_ws = real_path(workspace)
    mins = max(1, min(int(max_minutes), 480))
    runs = max(1, min(int(max_runs), 1000))
    return PlanGrant(
        grant_id=f"pg-{secrets.token_hex(4)}",
        workspace=norm_ws,
        groups=clean_groups,
        created_at=now,
        expires_at=now + mins * 60.0,
        max_runs=runs,
    )


def normalize_proposed_groups(proposal: Any) -> list[str]:
    """모델이 제안한 명령군 목록을 알려진 그룹 ID로만 정규화한다(workspace_scripts는 기본 꺼짐)."""
    if isinstance(proposal, dict):
        proposal = proposal.get("groups", [])
    if not isinstance(proposal, list):
        return []
    out: list[str] = []
    for item in proposal:
        if isinstance(item, str) and item in GROUP_IDS and item not in out:
            out.append(item)
    return out


def build_plan_grant_card(
    workspace: str,
    proposed_groups: list[str],
    *,
    max_minutes: int = 240,
    max_runs: int = 200,
) -> Card:
    """계획 단위 승인 카드를 생성한다. 허용 범위와 경고문은 모두 코드가 만든다."""
    norm_ws = real_path(workspace)
    shown_ws = short_home(norm_ws, home=os.path.expanduser("~"))
    proposed = set(normalize_proposed_groups(proposed_groups))
    groups_ui: list[dict[str, Any]] = []
    for gid in GROUP_IDS:
        meta = dict(GROUP_META[gid])
        if gid == "workspace_scripts":
            meta["default_checked"] = False
        else:
            meta["default_checked"] = (gid in proposed) if proposed else bool(meta["default_checked"])
        groups_ui.append(meta)

    scope_lines = [
        f"작업 폴더: {shown_ws}",
        f"유지 시간: 작업 종료까지(최대 {max_minutes}분) · 최대 {max_runs}회",
        "허용 대상(체크한 항목만): 읽기 도구 조회 / 프로젝트 빌드·시험 / (선택) 폴더 안 스크립트",
        "항상 계속 묻는 항목: 고위험 명령, sudo, 네트워크 전송, git 원격 푸시, 패키지 설치, 폴더 밖 쓰기, 보호 항목, 외부 문장 경고, 파이프-셸, 명령 치환, 인라인 인터프리터",
    ]
    args = {
        "workspace": norm_ws,
        "groups": sorted(proposed),
        "max_minutes": max_minutes,
        "max_runs": max_runs,
    }
    return Card(
        title="계획 단위 승인",
        tool="plan_grant",
        command_text="\n".join(scope_lines),
        impact="허용한 명령군은 이 작업이 끝날 때까지 묻지 않고 실행됩니다(메모리 전용, 규칙 파일에 저장되지 않음).",
        reversible="작업이 끝나거나 [중지]를 누르거나 재시작하면 즉시 사라집니다.",
        reasons=[PLAN_GRANT_WARNING],
        warning=PLAN_GRANT_WARNING,
        risk="local",
        scope="local",
        action_hash=action_hash("plan_grant", args),
        args=args,
        risk_text="이 작업 동안만 허용(메모리 전용)",
        plain=f"{shown_ws}에서 계획 단위 명령 허용",
        decided=True,
        plan_grant={
            "workspace": shown_ws,
            "warning": PLAN_GRANT_WARNING,
            "max_minutes": max_minutes,
            "max_runs": max_runs,
            "groups": groups_ui,
        },
    )


def _is_inside_workspace(raw_path: str, workspace: str) -> bool:
    if not raw_path:
        return False
    p = Path(os.path.expanduser(raw_path))
    if not p.is_absolute():
        p = Path(workspace) / p
    return is_within(real_path(str(p)), workspace)


def _has_forbidden_syntax(command: str) -> bool:
    if _CMD_SUB_RE.search(command):
        return True
    if any(tok in command for tok in ("|", ";", ">", "\n")):
        return True
    cleaned = command.replace("&&", " ")
    if "&" in cleaned:
        return True
    if rules_mod.opaque_command(cleaned):
        return True
    return False


def _match_read_query(cmd: str, args: list[str], vetter: shellrisk._Vetter) -> bool:
    low = [a.lower() for a in args]
    if cmd in _READ_QUERY_TOOLS and args in (["--version"], ["-V"], ["-v"], ["version"], ["-version"]):
        return True
    if cmd == "xcrun" and low and low[0] in ("--show-sdk-path", "--show-sdk-version", "--show-sdk-platform-path", "--show-sdk-build-version", "--find"):
        return vetter.inside_all(args[1:])
    if cmd == "xcode-select" and low in (["-p"], ["--print-path"], ["-v"], ["--version"]):
        return True
    if cmd == "xcodebuild" and low in (["-version"], ["-showsdks"]):
        return True
    if cmd == "sw_vers" and all(a in ("-productName", "-productVersion", "-buildVersion", "-productVersionExtra") for a in args):
        return True
    if cmd == "pkg-config" and any(a in ("--version", "--modversion", "--exists", "--cflags", "--libs", "--list-all") for a in args):
        return vetter.inside_all(args)
    return False


def _match_build_test(cmd: str, args: list[str], workspace: str, vetter: shellrisk._Vetter) -> bool:
    low = [a.lower() for a in args]
    if any(a in _INLINE_FLAGS or a.startswith(("--eval=", "--print=")) for a in low):
        return False
    if not vetter.inside_all(args):
        return False
    if cmd in _BUILD_TEST_BARE:
        return True
    if shellrisk._PYTHON.fullmatch(cmd):
        if len(args) >= 2 and low[0] == "-m" and low[1] in _PYTHON_SAFE_MODULES:
            return vetter.inside_all(args[2:])
        return False
    if cmd == "npm":
        if low[:1] == ["test"]:
            return True
        if len(low) >= 2 and low[0] == "run" and low[1] in _NPM_SAFE_RUN:
            return True
        return False
    allowed_first = _BUILD_TEST_FIRST_ARGS.get(cmd)
    if allowed_first is not None and low and low[0] in allowed_first:
        return True
    return False


def _match_workspace_script(raw_cmd: str, cmd: str, args: list[str], workspace: str, vetter: shellrisk._Vetter) -> bool:
    low = [a.lower() for a in args]
    if any(a in _INLINE_FLAGS or a.startswith(("--eval=", "--print=")) for a in low):
        return False
    if ("/" in raw_cmd or "\\" in raw_cmd) and _is_inside_workspace(raw_cmd, workspace):
        return vetter.inside_all(args)
    if (cmd in _SCRIPT_RUNNERS or shellrisk._PYTHON.fullmatch(cmd)) and args:
        script_arg = next((a for a in args if not a.startswith("-")), None)
        if script_arg and _is_inside_workspace(script_arg, workspace):
            return vetter.inside_all(args)
    return False


def match_plan_grant(
    grant: PlanGrant | None,
    command: str,
    *,
    shell: str,
    workspace: str,
    home: str,
    now: float,
    external_warning: bool = False,
    created: frozenset[str] = frozenset(),
) -> str | None:
    """명령이 계획 단위 허용 범위에 정확히 맞으면 허용된 명령군 ID를 돌려준다. 아니면 None(계속 묻기)."""
    if grant is None or not grant.active(now):
        return None
    if external_warning:
        return None
    norm_ws = real_path(workspace)
    if norm_ws != grant.workspace:
        return None
    cmd_text = (command or "").strip()
    if not cmd_text or _has_forbidden_syntax(cmd_text):
        return None
    from ohbuba.config import ohbuba_home
    ob_home = str(ohbuba_home())
    if shell_protected(cmd_text, shell=shell, ohbuba_home=ob_home, home=home) or shell_protected_links(cmd_text, shell=shell, ohbuba_home=ob_home, home=home, base=norm_ws) or local_api_hit(cmd_text):
        return None
    if shellrisk.assess(cmd_text, shell=shell, workspace=norm_ws, home=home, created=created):
        return None
    unvetted = shellrisk.unvetted(cmd_text, shell=shell, workspace=norm_ws, home=home, created=created)
    if any(r.category in ("inline_code", "pipe_shell", "eval", "package_install", "schedule") for r in unvetted):
        return None

    segs = shellrisk._split(cmd_text, shell)
    if not segs:
        return None
    vetter = shellrisk._Vetter(shell, norm_ws, home, created)
    matched_group: str | None = None
    for seg in segs:
        if seg.redirects or seg.piped:
            return None
        words = seg.words
        i = shellrisk._first_cmd(words)
        if i >= len(words):
            continue
        for w in words[:i]:
            if shellrisk._ASSIGN_WORD.match(w) and w.split("=", 1)[0].removeprefix("$env:") not in shellrisk._SAFE_ASSIGN:
                return None
        raw_cmd = words[i]
        cmd = shellrisk._base(raw_cmd)
        args = words[i + 1:]
        if cmd in _SUDO_TOOLS or cmd in _NETWORK_TOOLS:
            return None
        if cmd == "git" and args not in (["--version"], ["-V"], ["-v"], ["version"]):
            return None
        if cmd == "cd":
            if not vetter.inside_all([a for a in args if not a.startswith("-")]):
                return None
            continue
        seg_group: str | None = None
        if "read_queries" in grant.groups and _match_read_query(cmd, args, vetter):
            seg_group = "read_queries"
        elif "build_test" in grant.groups and _match_build_test(cmd, args, norm_ws, vetter):
            seg_group = "build_test"
        elif "workspace_scripts" in grant.groups and _match_workspace_script(raw_cmd, cmd, args, norm_ws, vetter):
            seg_group = "workspace_scripts"
        elif vetter.safe(seg):
            continue
        else:
            return None
        matched_group = seg_group
    return matched_group


def format_grant_audit_detail(grant_id: str, kind: str, command: str) -> str:
    """감사 기록용 요약(명령 종류와 허용 번호만, 비밀 값은 기존 규칙대로 가림)."""
    _ = redact(command)
    return f"plan_grant:{grant_id} kind={kind}"
