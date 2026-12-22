"""경로 판정(운영체제와 무관한 문자열 처리)과 민감한 경로 목록."""

from __future__ import annotations

import os
import re

from ohbuba.safety.pathcheck import is_within

_DRIVE = re.compile(r"^[A-Za-z]:")

# 경로 조각 앞은 문자열 처음, `/`, `=`, 공백 중 하나(옵션 값 `--file=…`도 잡는다)
_B = r"(?:^|[/=])"
SENSITIVE = [
    re.compile(_B + r"\.ssh(?:/|$)"),
    re.compile(_B + r"\.aws(?:/|$)"),
    re.compile(_B + r"\.gnupg(?:/|$)"),
    re.compile(_B + r"\.kube(?!/(?:http-)?cache(?:/|$))(?:/|$)"),  # 캐시 폴더만 뺀다
    re.compile(_B + r"\.azure(?:/|$)"),
    re.compile(_B + r"oauth\.json$"),  # 파일 이름 전체가 같을 때만(어느 폴더든)
    re.compile(_B + r"credentials(?:\.json)?$"),
    re.compile(_B + r"\.local/share/keyrings(?:/|$)"),
    re.compile(_B + r"appdata/(?:roaming|local)/microsoft/credentials(?:/|$)"),
    re.compile(_B + r"\.docker/config\.json$"),
    re.compile(_B + r"\.config/gcloud(?:/|$)"),
    re.compile(r"application_default_credentials\.json$"),
    re.compile(_B + r"\.netrc$"),
    re.compile(_B + r"\.git-credentials$"),
    re.compile(_B + r"\.npmrc$"),
    re.compile(_B + r"\.pypirc$"),
    re.compile(_B + r"\.env(?:\.(?!example$|sample$|template$|dist$)[^/]*)?$"),
    re.compile(_B + r"auth\.json$"),
    re.compile(_B + r"id_(?:rsa|dsa|ecdsa|ed25519)$"),
    re.compile(r"\.(?:pem|key|p12|pfx|keystore|jks)$"),
    re.compile(r"/library/keychains(?:/|$)"),
    re.compile(r"\.keychain(?:-db)?$"),
    re.compile(r"^(?:/private)?/etc/(?:shadow|sudoers)"),  # /private: macOS에서 링크를 푼 /etc
    re.compile(r"ntuser\.dat$"),
    # A1 8절 비밀 경로 초기 목록 보강: ~/.config 인증 파일, 브라우저 프로필, 어부바 키 파일
    re.compile(_B + r"\.config/(?:gh/hosts\.yml|[^/]*(?:auth|token|cred|secret|key)[^/]*(?:/|$))"),
    re.compile(r"(?:google/chrome|chromium|mozilla/firefox|library/safari|bravesoftware/brave-browser|microsoft\s+edge)(?:/|$)"),
    re.compile(_B + r"\.ohbuba/(?:.*key.*|secrets.*|auth.*|tokens.*)$"),
]


MAX_LINK_DEPTH = 40  # 링크를 이만큼 넘게 따라가면 풀기를 그만두고 입력 글자 판정만 한다(순환 포함)


def follow_links(path: str) -> str | None:
    """절대 경로의 링크를 앞에서부터 푼 실제 경로. 없는 뒷부분은 그대로 붙인다. 깊이 상한을 넘거나 풀 수 없으면 None."""
    seps = os.sep + (os.altsep or "")
    split = re.compile(f"[{re.escape(seps)}]+")
    try:
        drive, rest = os.path.splitdrive(path)
        current, parts, hops = drive + os.sep, [p for p in split.split(rest) if p not in ("", ".")], 0
        while parts:
            part = parts.pop(0)
            if part == "..":  # 여기까지 링크를 푼 뒤에 접는다
                current = os.path.dirname(current)
                continue
            step = os.path.join(current, part)
            try:
                target = os.readlink(step)  # 심볼릭 링크와 Windows junction
            except OSError:  # 링크가 아니거나, 없거나, 볼 수 없거나, 이름이 너무 길다
                current = step
                continue
            hops += 1
            if hops > MAX_LINK_DEPTH:
                return None
            if target.startswith("\\\\?\\"):  # Windows readlink의 긴 경로 접두사
                target = target[4:]
            drive, rest = os.path.splitdrive(target)
            if os.path.isabs(target):
                current = (drive or os.path.splitdrive(current)[0]) + os.sep
            parts = [p for p in split.split(rest) if p not in ("", ".")] + parts
        return current
    except (OSError, ValueError):  # 널 문자 등
        return None


def _listed(path: str) -> bool:
    text = path.strip().replace("\\", "/").lower()
    return any(p.search(text) for p in SENSITIVE)


def is_sensitive_path(path: str, *, base: str | None = None, home: str | None = None) -> bool:
    """입력 글자가 목록에 걸리거나, 링크를 푼 실제 경로가 목록에 걸리면 True."""
    if _listed(path):
        return True
    word = path.strip()
    if home is not None:
        word = resolve_home(word, home=home)
    if not word:
        return False
    if not os.path.isabs(word):
        if base is None:
            return False
        word = os.path.join(base, word)
    real = follow_links(word)
    return real is not None and _listed(real)


def short_home(text: str, *, home: str) -> str:
    """화면·감사 기록에 보일 글에서 홈 폴더 앞부분을 `~/`로 줄인다."""
    for root in dict.fromkeys((follow_links(home) or home, home)):  # 긴 쪽(실제 경로)부터
        root = root.rstrip("/\\")
        for form in dict.fromkeys((root, root.replace("\\", "/"))) if root else ():  # Windows의 두 구분자 표기
            text = text.replace(form + "/", "~/").replace(form + "\\", "~/")
    return text.replace("\\", "/") if os.sep == "\\" and text.startswith("~/") else text


def shown_sensitive(word: str, *, base: str, home: str) -> str:
    """민감한 읽기 대상의 표시. 링크 때문에 민감한 것이면 실제로 가리키는 곳도 보인다."""
    shown = short_home(word, home=home)
    if _listed(word):
        return shown
    full = resolve_home(word.strip(), home=home)
    real = follow_links(full if os.path.isabs(full) else os.path.join(base, full))
    return f"{shown} → {short_home(real, home=home)}" if real else shown


def is_absolute_like(word: str) -> bool:
    """`/x`, `\\x`, `C:\\x`, `~`, `~/x`는 작업 공간 기준 상대 경로가 아니다."""
    return word.startswith(("/", "\\", "~")) or bool(_DRIVE.match(word))


_HOME_TOKENS = ("${HOME}", "$HOME", "$env:USERPROFILE", "$env:HOME", "%USERPROFILE%", "%HOMEPATH%")


def resolve_home(word: str, *, home: str) -> str:
    """단어 앞의 `~`, `$HOME`, `%USERPROFILE%`, `$env:USERPROFILE`을 홈 경로로 푼다. 다른 변수는 그대로 둔다.

    `$HOMEDIR`처럼 변수 이름이 더 긴 경우는 풀지 않는다(다른 변수이므로)."""
    for var in _HOME_TOKENS:
        if word.lower().startswith(var.lower()):
            rest = word[len(var):]
            if rest == "" or rest[0] in "/\\":
                return home + rest
            return word
    if word == "~" or word.startswith(("~/", "~\\")):
        return home + word[1:]
    return word


def expand(word: str, *, home: str) -> str | None:
    """`~`와 홈 환경변수를 풀어 준다. 풀 수 없는 변수가 남으면 None(알 수 없음)."""
    text = word
    for var in ("$HOME", "${HOME}", "$env:USERPROFILE", "$env:HOME", "%USERPROFILE%", "%HOMEPATH%"):
        if text.lower().startswith(var.lower()):
            text = home + text[len(var):]
            break
    if text == "~" or text.startswith(("~/", "~\\")):
        text = home + text[1:]
    if text.lower() in ("$null", "$true", "$false"):
        return text
    if "$" in text or re.search(r"%[A-Za-z_]+%", text) or text.startswith("`"):
        return None
    return text


def inside(word: str, workspace: str, *, home: str) -> bool | None:
    """word가 작업 공간 안인가. 변수 때문에 알 수 없으면 None."""
    expanded = expand(word, home=home)
    if expanded is None:
        return None
    ws = workspace.strip().replace("\\", "/")
    target = expanded.replace("\\", "/")
    if not is_absolute_like(expanded):
        target = ws + "/" + target  # 상대 경로는 작업 공간 기준(`..`는 아래 정리에서 접힌다)
    return is_within(target, ws)  # 링크를 푼 실제 경로, 구성요소 단위, 대소문자는 OS별(safety/pathcheck.py)
