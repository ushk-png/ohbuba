"""승인 분류(Rev 2.2). 도구 호출 하나를 여섯 분류 중 하나로 정하고, 보호 대상인지 판정한다.

분류 이름(코드 값 → 화면 이름)은 다음 단계(예약 작업의 approval_scope)도 그대로 쓴다.

- read          읽기
- reversible    되돌릴 수 있음(git 작업 복사본 안 수정 등)
- irreversible  되돌릴 수 없음(삭제, 비git 덮어쓰기)
- external      외부 전송
- system        서버·시스템 명령
- config        설정 변경
- unknown       분류 없음(도구가 분류를 선언하지 않음. 카드가 뜨는 쪽으로 처리)

"적게 확인"은 read와 reversible만 카드 없이 진행한다. 보호 대상(protected)은 승인 수준과 상관없이 항상 카드가 뜬다:
OhBuba 설정 폴더(~/.ohbuba/) 아래 쓰기, 승인·기억 저장 모드·예산·실행 한도·토큰·인증·보안 설정, 실행 중인 웹 서버의
API 호출, ohbuba 명령 실행. 셸 명령은 문자열로 판단하므로 놓치는 경우가 있다(커널의 설정 감시가 한 번 더 막는다).
"""

from __future__ import annotations

import os
import re
import sys
import threading
from collections.abc import Callable
from enum import StrEnum
from typing import Any


class Scope(StrEnum):
    READ = "read"
    REVERSIBLE = "reversible"
    IRREVERSIBLE = "irreversible"
    EXTERNAL = "external"
    SYSTEM = "system"
    CONFIG = "config"
    UNKNOWN = "unknown"


LABELS: dict[str, str] = {
    Scope.READ: "읽기",
    Scope.REVERSIBLE: "되돌릴 수 있음",
    Scope.IRREVERSIBLE: "되돌릴 수 없음",
    Scope.EXTERNAL: "외부 전송",
    Scope.SYSTEM: "서버·시스템 명령",
    Scope.CONFIG: "설정 변경",
    Scope.UNKNOWN: "분류 없음",
}

# 여러 근거가 겹치면 더 조심해야 하는 쪽을 고른다
_PRIORITY = (Scope.CONFIG, Scope.IRREVERSIBLE, Scope.EXTERNAL, Scope.SYSTEM, Scope.UNKNOWN, Scope.REVERSIBLE, Scope.READ)

FEW_AUTO = frozenset({Scope.READ, Scope.REVERSIBLE})  # "적게 확인"에서 카드 없이 진행하는 분류

# 셸 위험 종류 → 분류
SHELL_SCOPE: dict[str, Scope] = {
    "delete": Scope.IRREVERSIBLE,
    "delete_outside": Scope.IRREVERSIBLE,
    "overwrite_outside": Scope.IRREVERSIBLE,
    "exfil": Scope.EXTERNAL,
    "sensitive_read": Scope.READ,
    "scan_outside": Scope.READ,
    "admin": Scope.SYSTEM,
    "process_kill": Scope.SYSTEM,
    "restart": Scope.SYSTEM,
    "global_install": Scope.SYSTEM,
    "git_identity": Scope.CONFIG,
}

# 항상 카드(모두 허용에서도)가 뜨는 설정 키. 점으로 끝나면 그 아래 전부
PROTECTED_CONFIG_KEYS: tuple[str, ...] = (
    "approvals.",  # 승인 수준과 승인 기본값, 승인 우회 설정 전부
    "approval_channel",
    "prohibit.",  # 금지 사항 확인(모델이 끄지 못한다)
    "compare.",  # 방법 비교 켜기와 비용 상한(사용자만 바꾼다)
    "model.",  # 기본 모델과 공급자(모델의 도구가 바꾸지 못한다, Rev 2.13)
    "reasoning.",  # 추론 강도 시작값(비용에 닿음, 하네스 1-1c)
    "plan.",  # 단계 순서 강제(비용에 닿음)
    "guards.",  # 같은 실패 호출 차단
    "escalation.",  # 강한 추론에 넘기기(비용에 닿음)
    "memory.save_mode",
    "memory.enabled",
    "budget.",  # 하루 예산
    "run_time_limit_min",  # 실행 한도
    "limits.",
    "provider.on_quota_exhausted",
    "policy.",  # 작업 공간, 신뢰 대상, 밖 읽기 승인(보안)
    "tools.shell.",  # 위험 명령 경고, 삭제 면제(보안)
    "safety.",  # 비git 폴더 편집 경고와 백업(Rev 1.6, 보안)
    "channels.telegram.",  # 토큰·허용 사용자·잠금(인증)
    "channels.web.lan",
    "channels.web.host",
    "pairing.",
    "history.",  # 대화 기록 사용·보관·LAN 공개(Rev 2.12): 기록에는 비밀이 섞일 수 있어 모델이 바꾸지 못한다
    "schedule.",  # 예약 사용 여부, 예약 비용·시간 상한(2-B)
    "commands.",  # 말 명령 사용 여부와 확인 방식(Rev 2.4 파트 B)
    "skills.",  # 스킬·도구 사용 여부, 개수·불러오기 한도, 버전·휴지통(2-E)
    "apps.",  # 외부 앱 사용 여부, 릴레이(구독 로그인 중계)·한도
    "supervisor.",  # 감독관(계획 검토) 사용 여부와 문턱: 모델이 끄거나 켜지 못한다(2F-39)
    "gear3.",  # 기어 3의 시간·비용 상한: 사용자만 바꾼다(설계서 6단계)
)


def label(scope: str) -> str:
    return LABELS.get(scope, LABELS[Scope.UNKNOWN])


def strongest(*scopes: str) -> Scope:
    present = {Scope(s) for s in scopes if s in Scope._value2member_map_}
    for s in _PRIORITY:
        if s in present:
            return s
    return Scope.UNKNOWN


def tool_scope(tool: Any) -> Scope:
    """도구가 선언한 기본 분류. 없거나 틀리면 unknown(카드가 뜨는 쪽)."""
    value = getattr(tool, "approval_scope", None)
    return Scope(value) if isinstance(value, str) and value in Scope._value2member_map_ else Scope.UNKNOWN


def is_protected_key(path: str) -> bool:
    for key in PROTECTED_CONFIG_KEYS:
        if key.endswith("."):
            if path.startswith(key) or path == key[:-1]:
                return True
        elif path == key or path.startswith(key + "."):
            return True
    return False


# ------------------------------------------------------------------ 경로
def _norm(path: str) -> str:
    text = path.replace("\\", "/")
    if not text:
        return text
    text = os.path.normpath(text).replace("\\", "/")
    return text.rstrip("/") or "/"


def home_dirs(ohbuba_home: str) -> list[str]:
    """OhBuba 설정 폴더를 가리키는 표기들(쓴 그대로, 심볼릭 링크를 푼 경로)."""
    out = [_norm(ohbuba_home)]
    try:
        real = _norm(os.path.realpath(ohbuba_home))
        if real not in out:
            out.append(real)
    except OSError:
        pass
    return out


def _expand(raw: str, home: str) -> str:
    text = raw.strip()
    if text == "~" or text.startswith(("~/", "~\\")):
        text = home + text[1:]
    for var in ("${HOME}", "$HOME"):
        if text.startswith(var):
            text = home + text[len(var):]
    return text


def under_ohbuba_home(raw: str, *, ohbuba_home: str, home: str) -> bool:
    """경로가 OhBuba 설정 폴더(~/.ohbuba 또는 OHBUBA_HOME) 아래인가."""
    if not isinstance(raw, str) or not raw.strip():
        return False
    path = _norm(_expand(raw, home))
    candidates = [path]
    try:
        candidates.append(_norm(os.path.realpath(path)))
    except OSError:
        pass
    for root in home_dirs(ohbuba_home):
        for c in candidates:
            if c == root or c.startswith(root + "/"):
                return True
    return False  # 프로젝트 안의 .ohbuba/worktrees(작업 복사본)는 설정 폴더가 아니다


def in_captures(raw: str, *, ohbuba_home: str) -> bool:
    """화면 캡처 보관 폴더(~/.ohbuba/captures) 안인가. 모델의 파일 도구가 읽거나 쓰지 못한다(2F-17)."""
    path = _norm(raw)
    candidates = [path]
    try:
        candidates.append(_norm(os.path.realpath(raw)))
    except OSError:
        pass
    for root in home_dirs(ohbuba_home):
        base = root + "/captures"
        if any(c == base or c.startswith(base + "/") for c in candidates):
            return True
    return False


_SECRET_PART = re.compile(r"secret|token|session|auth|login|cookie|key|credential", re.I)


# 모델이 읽을 수 있는 기록·설정(사용자 결정 2026-12-26: 읽기는 설정·보안 변경이 아니다). 바꾸기는 그대로 보호 항목이다.
# 키·토큰·인증 파일, 승인 규칙, safety/, trash/, captures/는 여기에 없다(읽기도 계속 막는다).
_READABLE_RECORDS = ("state.db", "config.yaml", "apps/registry.json")


def is_readable_record(raw: str, *, ohbuba_home: str, home: str, base: str | None = None) -> bool:
    """경로(링크를 푼 실제 경로)가 OhBuba 설정 폴더의 읽을 수 있는 기록·설정 파일인가."""
    if not isinstance(raw, str) or not raw.strip():
        return False
    text = _expand(raw, home)
    if base and not os.path.isabs(text):
        text = f"{base}/{text}"
    try:
        real = _norm(os.path.realpath(text))
    except (OSError, ValueError):
        return False
    return any(real == f"{root}/{name}" for root in home_dirs(ohbuba_home) for name in _READABLE_RECORDS)


def _sqlite_read(seg: Any, *, ohbuba_home: str, home: str) -> bool:
    """`sqlite3 -readonly -safe <state.db> "<질의>"` 한 조각인가. -readonly는 DB 쓰기를, -safe는 파일 읽기·쓰기 함수와
    셸 실행(.shell, .output, ATTACH, readfile, writefile)을 막는다. 둘 다 있어야 한다."""
    words = seg.words
    if seg.redirects or not words or words[0].rsplit("/", 1)[-1] != "sqlite3":
        return False
    flags = [w for w in words[1:] if w.startswith("-")]
    rest = [w for w in words[1:] if not w.startswith("-")]
    allowed = {"-readonly", "-safe", "-header", "-json", "-csv", "-column", "-line", "-list"}
    return {"-readonly", "-safe"} <= set(flags) <= allowed and len(rest) == 2 and rest[0].endswith("state.db") \
        and is_readable_record(rest[0], ohbuba_home=ohbuba_home, home=home)


def is_auth_file(raw: str) -> bool:
    """OhBuba 폴더 안의 토큰·인증·세션 파일(읽기도 보호)."""
    path = _norm(raw)
    if path.endswith("/approvals/rules.yaml"):
        return True  # 승인 허용 규칙 파일(2-C): 모델의 파일 도구가 읽거나 고치지 못한다
    if "/safety/" in path or path.endswith("/safety") or "/trash/" in path or path.endswith("/trash"):
        return True  # A1 8절 보호 항목: 판정 규칙·비밀 경로 목록·장부·승인 해시 기록·휴지통
    if path.endswith(("/state.db", "/state.db-wal", "/state.db-shm")):
        return True  # 대화 기록·감사 기록 DB(Rev 2.12): 대화 내용과 도구 인자 원문이 들어 있어 모델의 파일 도구가 읽거나 고치지 못한다
    if path.endswith("/apps/registry.json"):
        return True  # 외부 앱 등록부: 승인 선택(묻지 않기)이 들어 있어 모델이 읽거나 고치지 못한다
    if path.endswith("/config.yaml"):
        return True  # 설정 파일: approvals.·safety.·예산 같은 보호 설정이 들어 있어 모델의 파일 도구가 읽지 못한다
    name = path.rsplit("/", 1)[-1]
    return bool(_SECRET_PART.search(name))


# ------------------------------------------------------------------ 셸
_LOCAL_HOST = re.compile(r"(?:127\.0\.0\.1|localhost|0\.0\.0\.0|\[::1\])(?::(\d+))?", re.I)
_WEB_PATHS = re.compile(r"/(?:api/|approve\b|command\b|settings\b|message\b|stop\b|unstage\b|upload\b|events\b|\?token=)")
_READ_CMDS = {"cat", "head", "tail", "less", "more", "grep", "egrep", "rg", "ls", "wc", "stat", "file", "diff", "type",
              "get-content", "gc", "select-string", "sls"}
_CLI_READONLY = {"doctor", "channels", "--help", "-h", "help", "--version", "-v"}
_KEY_TOOLS = {"security", "keyring", "secret-tool", "cmdkey"}


# 이 프로세스의 OhBuba 웹 서버가 실제로 묶은 포트(2F-26). 서버 코드(WebServer.start/stop)만 등록·해제한다.
# 메모리에만 있어 모델의 파일·셸·설정 도구로는 읽거나 바꿀 수 없다. 비어 있으면 기본 포트 +19 범위 전체를 막는다.
# 다른 어부바 서버의 포트는 보호 폴더 safety/ports/에서 읽어 함께 막는다(2F-28, safety/portshare.py).
_SERVER_PORTS: dict[int, int] = {}
_PORTS_LOCK = threading.Lock()


def register_server_port(owner: object, port: int) -> None:
    """서버가 포트를 묶은 뒤 부른다. 값이 이상하면 등록을 모두 비워 넓게 막는 쪽으로 돌아간다."""
    with _PORTS_LOCK:
        if isinstance(port, bool) or not isinstance(port, int) or not 0 < port < 65536:
            _SERVER_PORTS.clear()
            return
        _SERVER_PORTS[id(owner)] = port


def unregister_server_port(owner: object) -> None:
    with _PORTS_LOCK:
        _SERVER_PORTS.pop(id(owner), None)


def clear_server_ports() -> None:
    with _PORTS_LOCK:
        _SERVER_PORTS.clear()


def _blocked_port(port: int, base: int) -> bool:
    from ohbuba.config import ohbuba_home
    from ohbuba.safety.portshare import shared_ports

    with _PORTS_LOCK:
        known = set(_SERVER_PORTS.values())
    shared = shared_ports(ohbuba_home())  # 다른 어부바 서버의 포트(2F-28). 읽다가 오류면 None
    if port in known or (shared is not None and port in shared):
        return True
    if known and shared is not None:  # 이 프로세스의 실제 포트를 알고 공유 폴더도 읽었으면 그 포트들만
        return False
    return base <= port < base + 20  # 모르거나 공유 폴더를 못 읽으면 넓게(안전한 쪽으로 실패)


def local_api_hit(text: str, web_port: int | None = None) -> str | None:
    """실행 중인 OhBuba 웹 서버(로컬 주소)를 부르는가. 부르면 그 조각."""
    base = web_port or 8765
    for m in _LOCAL_HOST.finditer(text):
        port = int(m.group(1)) if m.group(1) else None
        rest = text[m.end():m.end() + 40]
        if (port is not None and _blocked_port(port, base)) or _WEB_PATHS.match(rest):
            words = rest.split()
            return m.group(0) + (words[0] if words and not rest[:1].isspace() else "")
    return None


def _cli_sub(words: list[str]) -> tuple[bool, str | None]:
    """조각이 ohbuba 명령을 부르는가와 그 하위 명령."""
    from ohbuba.safety.shellrisk import _base, _first_cmd, _is_option

    i = _first_cmd(words)
    if i >= len(words):
        return False, None
    base = _base(words[i])
    rest = words[i + 1:]
    if base in ("uv", "pipx", "poetry") and rest[:1] == ["run"]:
        return _cli_sub(rest[1:])
    if base.startswith("python") or base == "py":
        if len(rest) >= 2 and rest[0] == "-m" and rest[1] == "ohbuba":
            rest = rest[2:]
        else:
            return False, None
    elif base != "ohbuba":
        return False, None
    skip = False
    for w in rest:
        if skip:
            skip = False
            continue
        if w == "--config":
            skip = True
            continue
        if w.startswith("--config="):
            continue
        if _is_option(w) and w.lower() not in _CLI_READONLY:
            continue
        return True, w.lower()
    return True, None


def shell_protected(command: str, *, shell: str, ohbuba_home: str, home: str, web_port: int | None = None,
                    skip: Callable[[str], bool] | None = None) -> list[str]:
    """셸 명령이 보호 대상(설정 폴더 쓰기·인증 파일, 웹 서버 API, ohbuba 명령, 키체인)을 건드리면 이유 목록."""
    from ohbuba.safety.shellrisk import _ASSIGN_WORD, _base, _first_cmd, _resolved, _split

    reasons: list[str] = []
    roots = [r.replace("\\", "/").lower() for r in home_dirs(ohbuba_home)]
    roots.append((home.replace("\\", "/").rstrip("/") + "/.ohbuba").lower())
    expanded = _expand(command, home).replace("${HOME}", home).replace("$HOME", home).replace("~/", home + "/").lower()
    for var in ("$env:userprofile", "$env:home", "%userprofile%"):
        expanded = expanded.replace(var, home.lower())
    expanded = expanded.replace("\\", "/")  # Windows 경로도 같은 모양으로 비교한다
    mentions_home = any(r in expanded for r in roots)  # 프로젝트 안의 .ohbuba/worktrees는 해당하지 않는다
    segs = [_resolved(s, home) for s in _split(command, shell)]
    if mentions_home:
        read_only = True
        auth = False
        substitution = "`" in command or "$(" in command  # 질의 글 안의 명령 치환은 셸이 실행한다
        for seg in segs:
            i = _first_cmd(seg.words)
            reads = i < len(seg.words) and _base(seg.words[i]) in _READ_CMDS and not any(w.startswith("--pre") for w in seg.words)
            if substitution or seg.redirects or not (reads or _sqlite_read(seg, ohbuba_home=ohbuba_home, home=home)):
                read_only = False
            for w in seg.words[i + 1:]:
                if under_ohbuba_home(w, ohbuba_home=ohbuba_home, home=home) and is_auth_file(w) \
                        and not is_readable_record(w, ohbuba_home=ohbuba_home, home=home) \
                        and not (skip is not None and skip(w)):  # A2 5.5: 미끼 파일은 카나리 규칙이 따로 판정
                    auth = True
        if auth:
            reasons.append("OhBuba의 토큰·인증·세션 파일을 다룹니다.")
        elif not read_only:
            reasons.append("OhBuba 설정 폴더(~/.ohbuba/)의 파일을 바꿀 수 있는 명령입니다.")
    hit = local_api_hit(command, web_port)
    if hit:
        reasons.append(f"실행 중인 OhBuba 웹 서버를 직접 부릅니다({hit}). 승인 수준·설정은 사용자 화면에서만 바꿉니다.")
    for seg in segs:
        is_cli, sub = _cli_sub(seg.words)
        if is_cli and sub not in _CLI_READONLY:
            reasons.append(f"ohbuba 명령을 실행합니다({sub or '대화'}). 설정·연결·인증을 바꾸거나 다른 에이전트를 켤 수 있습니다.")
            break
    for seg in segs:
        i = _first_cmd(seg.words)
        if any(_ASSIGN_WORD.match(w) and w.upper().startswith("OHBUBA_") for w in seg.words[:i]):
            reasons.append("OHBUBA_ 환경변수를 바꿔 실행합니다(설정 폴더·서버 주소가 바뀔 수 있음).")
            break
        if i < len(seg.words) and _base(seg.words[i]) in _KEY_TOOLS and "ohbuba" in seg.raw.lower():
            reasons.append("OS 보안 저장소의 OhBuba 토큰을 다룹니다.")
            break
    return reasons


# ------------------------------------------------------------------ 링크로 닿는 보호 항목(2F-7 B4)
_PROTECTED_DIRS = ("skills", "tools", "registry.json", "skill_trash", "approvals", "captures", "safety", "trash",
                   "workbench")  # 스킬·도구 활성 폴더, 등록부, 휴지통, 승인 규칙


def protected_link_target(raw: str, *, ohbuba_home: str, home: str, base: str) -> str | None:
    """경로를 링크까지 끝까지 풀어(깊이 상한 40) 보호 항목에 닿으면 그 실제 경로, 아니면 None.

    글자 그대로 설정 폴더 안을 적은 경로(직접 접근)와 풀 수 없는 경로는 None: 이전처럼 글자 기준 판정에 맡긴다."""
    from ohbuba.safety.paths import follow_links, resolve_home

    if not isinstance(raw, str) or not raw.strip():
        return None
    word = resolve_home(raw.strip(), home=home)
    if not (word.startswith(("/", "\\")) or os.path.isabs(word)):
        word = os.path.join(base, word)
    roots = home_dirs(ohbuba_home)
    fold = os.name == "nt" or sys.platform == "darwin"

    def first_under(path: str) -> str | None:
        p = _norm(path)
        for root in roots:
            a, b = (p.lower(), root.lower()) if fold else (p, root)
            if a == b:
                return ""
            if a.startswith(b + "/"):
                return a[len(b) + 1:]
        return None

    if first_under(word) is not None:
        return None  # 직접 적은 경로: 기존 판정(보호 항목 카드·거부)이 맡는다
    real = follow_links(word)
    if real is None:
        return None
    rel = first_under(real)
    if rel is None:
        return None
    if is_auth_file(_norm(real)) or rel.split("/")[0].lower() in _PROTECTED_DIRS:
        return real
    return None


def shown_target(real: str, *, ohbuba_home: str, home: str) -> str:
    """거부 문구에 보일 실제 경로: 홈 아래면 `~/…`, 아니면 설정 폴더 기준 이름만(절대 경로를 보이지 않는다)."""
    from ohbuba.safety.paths import short_home

    shown = short_home(real, home=home).replace("\\", "/")
    if shown.startswith("~/"):
        return shown
    tail = _norm(real)
    for root in home_dirs(ohbuba_home):
        if tail.lower().startswith(root.lower() + "/"):
            return "(OhBuba 설정 폴더)/" + tail[len(root) + 1:]
    return "(OhBuba 설정 폴더)"


def shell_protected_links(command: str, *, shell: str, ohbuba_home: str, home: str, base: str) -> list[tuple[str, str]]:
    """셸 명령의 단어(옵션 값, 리다이렉트 대상 포함) 가운데 링크로 보호 항목에 닿는 것: (단어, 실제 경로)."""
    from ohbuba.safety.shellrisk import _is_option, _resolved, _split

    hits: list[tuple[str, str]] = []
    for seg in _split(command, shell):
        seg = _resolved(seg, home)
        words = [*seg.words, *(t for _, t in seg.redirects)]
        for w in words:
            if _is_option(w):
                if "=" not in w:
                    continue
                w = w.split("=", 1)[1]
            real = protected_link_target(w, ohbuba_home=ohbuba_home, home=home, base=base)
            if real is not None and (w, real) not in hits:
                hits.append((w, real))
    return hits


def is_a1_protected_path(raw: str, *, ohbuba_home: str, home: str, base: str | None = None) -> bool:
    """A1 8절 보호 항목(판정 규칙·비밀 경로 목록·허용 장부·프로세스/파일 장부·승인 해시 기록·휴지통) 여부."""
    from ohbuba.safety.paths import follow_links, resolve_home

    if not isinstance(raw, str) or not raw.strip():
        return False
    word = resolve_home(raw.strip(), home=home)
    if not os.path.isabs(word) and base:
        word = os.path.join(base, word)
    candidates = [_norm(word)]
    real = follow_links(word)
    if real:
        candidates.append(_norm(real))
    protected_suffixes = ("/safety", "/trash", "/approvals/rules.yaml", "/workbench")  # 작업대(Rev 2.39)도 보호 항목
    for root_dir in home_dirs(ohbuba_home):
        for c in candidates:
            if not (c == root_dir or c.startswith(root_dir + "/")):
                continue
            rel = c[len(root_dir):]
            for suf in protected_suffixes:
                if rel == suf or rel.startswith(suf + "/"):
                    return True
    return False
