"""카드를 줄이는 판정(사용자 결정). 새 위험 분류는 만들지 않고 기존 분류의 결과만 읽는다.

- 외부 문장 카드: 기본 모드는 되돌릴 수 없는 행동에만, 자동 모드는 알림으로. 유출·설치·예약·보호 항목과
  실행 계열(셸, 사용자·앱 도구의 스크립트 실행)은 그대로 카드.
- 안전 목록 밖 셸 명령은 처음 보는 프로그램까지 카드(영향을 알 수 없음). 알림으로 내리지 않는다.
- 예약 명령은 세션 한 번 승인·허용 규칙·재승인에서 빼고 매번 묻는다.
- 자동 모드(사용자 결정): 정 어쩔 수 없을 때만 카드. 휴지통으로 가는 삭제, 상한 초과, 지목 폴더 읽기, 외부 글 뒤 기억 저장,
  단순 받기 네트워크 명령 등은 알림과 기록으로 내린다(`auto_quiet`, `plain_fetch`).
- 같은 행동 재승인: 이 컴퓨터의 카드 [허용]으로 승인한 같은 도구·인자는 이번 대화 동안 다시 묻지 않는다.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from typing import Any

from ohbuba.safety import modes, plan_grant, shellrisk
from ohbuba.safety.decision import A2_RULES, VerdictKind
from ohbuba.safety.paths import resolve_home

_INSTALL_OR_SCHEDULE = frozenset({"package_install", "global_install", "schedule"})
_PUSH_RULES = frozenset({"a2_shell_push_or_send_card", "a2_push_precheck_failed_card", "a2_push_strong_tag_card",
                         "a2_push_auto_pass_off_card"})  # 텔레그램 외부 행동 규칙은 넣지 않는다(자동 모드에서도 카드)
_TAG_RULES = frozenset({"a2_strong_tag_outbound_or_secret_card", "a2_weak_tag_send_or_secret_card"})
_NETWORK_RULE = "a2_shell_network_card"
_A2_CARD_RULES = frozenset(r.name for r in A2_RULES if r.verdict is VerdictKind.CARD)

REUSED = "같은 행동 재승인"
REUSE_HINT = "이 컴퓨터에서 [허용]하면 이번 대화 동안 똑같은 행동은 다시 묻지 않습니다."


def installs_or_schedules(command: str, *, shell: str, workspace: str, home: str) -> bool:
    found = [*shellrisk.assess(command, shell=shell, workspace=workspace, home=home),
             *shellrisk.unvetted(command, shell=shell, workspace=workspace, home=home)]
    return any(r.category in _INSTALL_OR_SCHEDULE for r in found)


# 글을 써 두면 나중에 저절로 실행되는 곳: git 훅과 홈의 셸 시작 파일
_STARTUP_FILES = (".bashrc", ".bash_profile", ".bash_login", ".bash_logout", ".profile", ".zshrc", ".zshenv", ".zprofile",
                  ".zlogin", ".zlogout", ".config/fish/config.fish",
                  "Documents/PowerShell/Microsoft.PowerShell_profile.ps1",
                  "Documents/WindowsPowerShell/Microsoft.PowerShell_profile.ps1")


def persists(raw: str, *, root: str, primary: str, home: str) -> bool:
    """파일 쓰기 대상이 git 훅이거나 홈의 셸 시작 파일인가. 작업 복사본(primary)의 경로는 원래 폴더(root)로 되돌려 본다."""
    path = os.path.normpath(os.path.join(primary, resolve_home(raw, home=home)))
    inside_copy = os.path.relpath(path, primary) if path.startswith(os.path.join(primary, "")) else ""
    if inside_copy:
        path = os.path.join(root, inside_copy)
    real = os.path.realpath(path).replace("\\", "/").casefold()
    for candidate in (path.replace("\\", "/").casefold(), real):
        parts = candidate.split("/")
        if any(parts[i:i + 2] == [".git", "hooks"] for i in range(len(parts) - 2)):
            return True
    return any(real == os.path.realpath(os.path.join(home, name)).replace("\\", "/").casefold()
               for name in _STARTUP_FILES)


def plain_read(tool: Any, *, outside: bool, upload: bool) -> bool:
    """작업 폴더의 파일을 읽기만 하는 호출인가(승인 기록에 이유 줄을 남기지 않는다). 첨부·밖·주소·실행은 아니다."""
    return tool.action_class.value == "read" and bool(getattr(tool, "path_params", ())) and not outside and not upload \
        and not getattr(tool, "url_params", ()) and not getattr(tool, "shell_command_param", None) \
        and not getattr(tool, "user_tool", False)


def schedules(command: str, *, shell: str, _depth: int = 0) -> bool:
    """예약을 만들거나 바꾸거나 지우는 명령(crontab, at, launchctl, schtasks, systemd 타이머)이 들어 있는가.
    `sudo …`, `bash -c '…'` 안도 본다."""
    for seg in shellrisk._split(command, shell):
        words = seg.words[shellrisk._first_cmd(seg.words):]
        while words and shellrisk._base(words[0]) in shellrisk._ADMIN:
            words = words[1:]
            while words and shellrisk._is_option(words[0]):
                words = words[1:]
        if not words:
            continue
        cmd, args = shellrisk._base(words[0]), words[1:]
        low = [a.lower() for a in args]
        if shellrisk._kind(cmd, args, low, seg) == "schedule":
            return True
        if cmd in shellrisk._SHELLS and "-c" in args and _depth < 3:
            inner = args[args.index("-c") + 1:][:1]
            if inner and schedules(inner[0], shell="posix", _depth=_depth + 1):
                return True
    return False


def push_only(matched: Iterable[str], *, outbound: bool, secret_read: bool, shell_push: bool,
              push_check: Any = None) -> bool:
    """A2가 카드로 정한 이유가 푸시·발송 규칙뿐인가. 푸시의 비밀 검사가 걸렸거나 검사하지 못했으면 아니다(유출 쪽)."""
    if push_check is not None and (push_check.secret_hits or push_check.binary or push_check.too_big):
        return False
    cards = [r for r in matched if r in _A2_CARD_RULES]
    return bool(cards) and all(
        r in _PUSH_RULES or (r in _TAG_RULES and outbound and not secret_read) or (r == _NETWORK_RULE and shell_push)
        for r in cards)


# 자동 모드에서 카드 대신 알림으로 내려도 되는 A2 규칙(푸시·발송 규칙은 push_only, 나머지 둘은 조건이 있다)
_AUTO_QUIET_RULES = frozenset({"a2_auto_pass_cap_card", "a2_named_folder_read_card", "a2_tainted_memory_write_card",
                               "a2_memory_copies_read_card", "a2_canary_read_card"})
_FETCH_OPTIONS = {
    "curl": re.compile(r"-[sSLfIOvi]+|--(?:silent|show-error|location|fail|head|remote-name|verbose|include|compressed)"),
    "wget": re.compile(r"-[qcv]+|--(?:quiet|continue|verbose|spider)"),
    "git": re.compile(r"-[qp]|--(?:quiet|all|prune|tags|rebase|ff-only|no-rebase|single-branch|depth=\d+|branch=[\w./-]+)"),
}
_FETCH_VALUE_OPTIONS = {"curl": {"-o", "--output", "--max-time", "--retry", "--connect-timeout"}, "wget": {"-O", "-P"},
                        "git": {"-b", "--branch", "--depth"}}


def plain_fetch(command: str, *, shell: str, workspace: str, home: str) -> bool:
    """받아 오기만 하는 네트워크 명령인가: curl·wget GET, git clone·fetch·pull(과 cd)만 있고, 치환·변수·파일 입력·
    위험 분류가 없으며 아는 옵션만 쓴다. 모르면 아니다(카드 유지). 명령 문자열 검사라 보안선이 아니다."""
    if shell == "powershell" or any(c in command for c in "$`<"):
        return False
    if shellrisk.assess(command, shell=shell, workspace=workspace, home=home) \
            or any(r.category != "unvetted" for r in shellrisk.unvetted(command, shell=shell, workspace=workspace, home=home)):
        return False
    if shellrisk.outside_paths(command, shell=shell, workspace=workspace, home=home):
        return False  # 작업 폴더 밖 파일을 덮어쓰면 되살릴 수 없다
    fetched = False
    for seg in shellrisk._split(command, shell):
        if not seg.words or seg.redirects or seg.piped:
            return False
        head, args = seg.words[0], seg.words[1:]
        if head == "cd":
            continue
        if head == "git":
            if not args or args[0] not in ("clone", "fetch", "pull"):
                return False
            args = args[1:]
        elif head not in ("curl", "wget"):
            return False
        value_of = ""
        for arg in args:
            if arg.startswith("@") or "=@" in arg or "::" in arg:
                return False  # 파일을 실어 보내거나(@) 원격 도우미로 명령을 실행하는(::) 모양
            if value_of:
                if value_of in ("-o", "--output", "-O", "-P") and (
                        ".git" in arg or persists(arg, root=workspace, primary=workspace, home=home)):
                    return False  # 받은 글이 저절로 실행되는 곳
                value_of = ""
            elif arg in _FETCH_VALUE_OPTIONS[head]:
                value_of = arg
            elif arg.startswith("-") and not _FETCH_OPTIONS[head].fullmatch(arg):
                return False
        fetched = True
    return fetched


# ------------------------------------------------------------ 고위험만·중위험까지 확인: 받기 명령은 알림, 빌드·시험은 카드 없음
_MAKE_TARGETS = frozenset({"build", "test", "tests", "check", "lint", "all"})


def _looks_like_data(part: str) -> bool:
    return len(part) >= 24 and "." not in part and any(c.isdigit() for c in part) and any(c.isalpha() for c in part) \
        and "-" not in part


def receive_only(command: str, *, shell: str, workspace: str, home: str) -> str:
    """받기만 하는 명령인가: "git"(설정된 원격의 fetch·pull, 주소 없음) / "url"(주소를 적는 받기) / ""(아니다).
    주소에 물음표·골뱅이·조각(#)이 있으면 데이터를 실어 보낼 수 있어 아니다."""
    if not plain_fetch(command, shell=shell, workspace=workspace, home=home) or any(c in command for c in "?@#"):
        return ""
    if any(_looks_like_data(part) for w in command.split() if "://" in w for part in w.split("://", 1)[1].split("/")[1:]):
        return ""  # 경로에 긴 무작위 값: 데이터를 실어 보낼 수 있다
    for seg in shellrisk._split(command, shell):
        if seg.words[0] == "cd":
            continue
        if seg.words[0] != "git" or seg.words[1] == "clone" or any(":" in w for w in seg.words[2:]):
            return "url"
    return "git"


def build_or_test(command: str, *, shell: str, workspace: str, home: str) -> bool:
    """git 폴더의 빌드·시험 명령인가. 계획 단위 승인의 빌드·시험 판정을 그대로 쓰고, make는 빌드·시험 대상만,
    cd는 받지 않는다(받아 온 다른 폴더의 스크립트를 돌리지 않게)."""
    for seg in shellrisk._split(command, shell):
        words = seg.words[shellrisk._first_cmd(seg.words):]
        if not words or words[0] == "cd":
            return False
        if shellrisk._base(words[0]) == "make" and not set(words[1:]) <= _MAKE_TARGETS:
            return False
    grant = plan_grant.create_plan_grant(workspace, {"build_test"}, now=0.0)
    return plan_grant.match_plan_grant(grant, command, shell=shell, workspace=workspace, home=home, now=0.0) == "build_test"


def auto_quiet(matched: Iterable[str], *, outbound: bool, secret_read: bool, shell_push: bool, fetch: bool,
               push_check: Any = None) -> bool:
    """자동 모드: A2가 카드로 정한 이유가 모두 알림으로 내려도 되는 것인가.
    외부 글(강한 꼬리표)이나 셸 출력·내려받은 파일(약한 꼬리표)을 본 뒤의 비밀 읽기, 밖으로 나가는 새 도구,
    비밀 검사에 걸린 푸시는 내리지 않는다."""
    if push_check is not None and (push_check.secret_hits or push_check.binary or push_check.too_big):
        return False
    cards = [r for r in matched if r in _A2_CARD_RULES]

    def quiet(rule: str) -> bool:
        if rule in _AUTO_QUIET_RULES or rule in _PUSH_RULES:
            return True
        if rule in _TAG_RULES:
            return outbound and not secret_read
        return rule == _NETWORK_RULE and (shell_push or fetch)

    return bool(cards) and all(quiet(r) for r in cards)


# ------------------------------------------------------------ 자동 모드: 사용자가 요청한 설치(처음 한 번만 확인)
INSTALL_ASK = re.compile(r"설치|깔아|인스톨|셋업|\binstall\b|\bset ?up\b", re.IGNORECASE)
_INSTALL_RISKS = frozenset({"admin", "global_install", "package_install", "pipe_shell"})  # 설치 단계에 있어도 되는 분류
_OTHER_SOURCE = frozenset({"-i", "--index-url", "--extra-index-url", "--registry", "-f", "--find-links"})
_DOC_PREFIX = re.compile(r"^\s*(?:\d+\t)?\s*(?:[>*`-]+\s*)?(?:\$\s+)?")  # 줄 번호, 인용·목록 표시, `$ `


def install_step(command: str, *, shell: str, workspace: str, home: str) -> tuple[frozenset[str], bool] | None:
    """설치만 하는 명령이면 (패키지 `관리자:이름` 모음, 관리자 권한이 드는가), 아니면 None.

    패키지 설치, 설치 스크립트를 받아 셸로 넘기기(curl … | sh), 그 앞의 cd만 인정한다. 삭제·전송·비밀 읽기·폴더 밖 쓰기 같은
    분류가 하나라도 있거나 다른 명령이 섞이면 설치 단계가 아니다. 이름이 비면(스크립트) 명령 글자 그대로만 허용할 수 있다."""
    found = [*shellrisk.assess(command, shell=shell, workspace=workspace, home=home),
             *shellrisk.unvetted(command, shell=shell, workspace=workspace, home=home)]
    cats = {r.category for r in found}
    if not cats & {"package_install", "global_install", "pipe_shell"} or cats - _INSTALL_RISKS - {"unvetted"} \
            or "`" in command or "$(" in command:
        return None
    names: set[str] = set()
    other_source = "://" in command
    for seg in shellrisk._split(command, shell):
        words = seg.words[shellrisk._first_cmd(seg.words):]
        while words and (shellrisk._base(words[0]) in shellrisk._ADMIN or shellrisk._is_option(words[0])):
            words = words[1:]
        if not words or seg.redirects:
            return None
        head = shellrisk._base(words[0])
        if head == "cd" or (head in ("curl", "wget") and "pipe_shell" in cats) \
                or (seg.piped and head in shellrisk._SHELLS):
            continue
        listed = shellrisk.package_installs(" ".join(words), shell=shell)
        if not listed:
            return None
        other_source = other_source or any(w.split("=", 1)[0] in _OTHER_SOURCE for w in words)
        for line in listed:
            manager, _, rest = line.partition(": ")
            if not rest.startswith("("):
                names.update(f"{manager}:{re.split(r'[=<>@~!]', n)[0] or n}" for n in rest.split())
    return (frozenset() if other_source or "pipe_shell" in cats else frozenset(names)), "admin" in cats


def install_granted(command: str, step: tuple[frozenset[str], bool], granted: set[str]) -> bool:
    """허용한 목록 안의 설치인가: 명령 글자가 그대로이거나, 패키지 이름이 모두 허용한 이름이다(관리자 권한은 따로 허용)."""
    names, admin = step
    if command.strip() in granted:
        return True
    return bool(names) and names <= granted and (not admin or "admin" in granted)


def install_plan(command: str, lines: Iterable[str], *, shell: str, workspace: str, home: str) -> tuple[list[str], set[str], bool]:
    """처음 확인 카드에 보일 (설치 명령 목록, 허용할 항목, 관리자 권한 필요). 지금 명령과 읽은 안내 글의 설치 줄을 모은다."""
    commands: list[str] = []
    grant: set[str] = set()
    admin = False
    for raw in [command, *lines]:
        line = _DOC_PREFIX.sub("", raw).strip().rstrip("`")
        if not line or len(line) > 300 or line in commands:
            continue
        try:
            step = install_step(line, shell=shell, workspace=workspace, home=home)
        except ValueError:
            continue
        if step is None:
            continue
        commands.append(line)
        grant |= {line, *step[0]}
        admin = admin or step[1]
        if len(commands) >= 15:  # 보여 준 것만 허용한다
            break
    if admin:
        grant.add("admin")
    return commands, grant, admin


def demotion(*, mode: str, tier: modes.Tier, sentence: bool, leak: bool, a2_card: bool, push: bool,
             install: bool, execution: bool, quiet: bool = False) -> str:
    """외부 문장·A2 때문에 뜨던 카드를 알림으로 내릴 이유 이름. 내리지 않으면 빈 글자.
    execution: 셸·스크립트를 실행하는 호출. 외부 문장이 든 실행은 되돌릴 수 있어도 카드를 남긴다."""
    if leak or install or (sentence and execution) or tier is modes.Tier.PROTECTED \
            or (a2_card and not (push or (quiet and mode != modes.MEDIUM_UP))):
        return ""
    if mode != modes.MEDIUM_UP:
        if a2_card:
            return "자동모드 알림(푸시·발송)" if push else "자동모드 알림(확인 생략)"
        return "자동모드 알림(외부 문장)" if sentence else ""
    if mode == modes.MEDIUM_UP and sentence and not a2_card and tier in (modes.Tier.READ, modes.Tier.MEDIUM):
        return "외부 문장·복구 가능"
    return ""


def reusable(tool: Any, *, protected: bool, leak: bool, external: bool, sensitive: bool, pushes: bool,
             a2_rules: Iterable[str], install: bool) -> bool:
    """이 카드의 [허용]을 같은 행동 재승인으로 기억해도 되는가. 삭제 도구·매번 확인 도구·정의가 바뀔 수 있는 도구는 뺀다."""
    if protected or leak or external or sensitive or pushes or install:
        return False
    if tool.name == "files_delete" or getattr(tool, "approval", "") == "each" or tool.action_class.value == "outbound":
        return False
    if callable(getattr(tool, "force_card", None)) or callable(getattr(tool, "tier_hint", None)):
        return False
    return not any(r in _A2_CARD_RULES and r != _NETWORK_RULE for r in a2_rules)


def action_key(digest: str, workspace: str) -> str:
    """도구·인자 해시에 작업 폴더를 더한다(같은 명령이라도 다른 폴더면 다른 행동)."""
    return f"{digest}\n{workspace}"
