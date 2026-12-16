"""경로 판정(운영체제와 무관한 문자열 처리)과 민감한 경로 목록."""

from __future__ import annotations

import posixpath
import re

from ohbuba.safety.pathcheck import is_within

_DRIVE = re.compile(r"^[A-Za-z]:")

# 경로 조각 앞은 문자열 처음, `/`, `=`, 공백 중 하나(옵션 값 `--file=…`도 잡는다)
_B = r"(?:^|[/=])"
SENSITIVE = [
    re.compile(_B + r"\.ssh(?:/|$)"),
    re.compile(_B + r"\.aws(?:/|$)"),
    re.compile(_B + r"\.gnupg(?:/|$)"),
    re.compile(_B + r"\.kube/config$"),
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
    re.compile(r"^/etc/(?:shadow|sudoers)"),
    re.compile(r"ntuser\.dat$"),
]


def normalize(path: str) -> str:
    """역슬래시를 `/`로, 소문자로, 중복·`..`를 정리한다(디스크를 읽지 않는다)."""
    text = path.strip().replace("\\", "/").lower()
    if not text:
        return text
    return posixpath.normpath(text) if text not in ("/", "~") else text


def is_sensitive_path(path: str) -> bool:
    text = path.strip().replace("\\", "/").lower()
    return any(p.search(text) for p in SENSITIVE)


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
