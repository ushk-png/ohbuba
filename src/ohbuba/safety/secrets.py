"""비밀 값 가리기. 모델 입력, 로그, 감사 기록, 화면 출력에는 가려진 값만 간다.

키 모양(알려진 접두사, JWT, 개인키 블록, `이름=값`)과 알려진 값(저장된 로그인 토큰 등)을 가린다.
"""

from __future__ import annotations

import re

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S), "[비밀:개인키]"),
    (re.compile(r"(?<![A-Za-z0-9])xai-[A-Za-z0-9_\-]{16,}"), "[비밀:xai키]"),
    (re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_\-]{16,}"), "[비밀:sk키]"),
    (re.compile(r"(?<![A-Za-z0-9])ohapp_[A-Za-z0-9_\-]{16,}"), "[비밀:릴레이키]"),  # 외부 앱 릴레이 임시 키
    (re.compile(r"(?<![A-Za-z0-9])gh[pousr]_[A-Za-z0-9]{20,}"), "[비밀:깃허브토큰]"),
    (re.compile(r"(?<![A-Za-z0-9])github_pat_[A-Za-z0-9_]{20,}"), "[비밀:깃허브토큰]"),
    (re.compile(r"(?<![A-Za-z0-9])AKIA[0-9A-Z]{16}\b"), "[비밀:AWS키]"),
    (re.compile(r"(?<![A-Za-z0-9])xox[baprs]-[A-Za-z0-9\-]{10,}"), "[비밀:슬랙토큰]"),
    (re.compile(r"(?<![A-Za-z0-9])AIza[0-9A-Za-z_\-]{30,}"), "[비밀:구글키]"),
    (re.compile(r"(?<![A-Za-z0-9])\d{6,12}:[A-Za-z0-9_\-]{30,}"), "[비밀:텔레그램토큰]"),  # 봇ID:비밀(C4)
    (re.compile(r"(?<![A-Za-z0-9])eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"), "[비밀:JWT]"),
    (re.compile(r"(?i)(?<![A-Za-z0-9])Bearer\s+[A-Za-z0-9._~+/\-]{16,}=*"), "Bearer [비밀]"),
]
# `이름=값`, `"이름": "값"`: 이름에 KEY/TOKEN/SECRET/PASSWORD가 들어 있으면 값을 가린다.
# 이름 앞뒤 글자 수를 64자로 묶는다(묶지 않으면 긴 한 줄 출력에서 되짚기가 길이의 제곱으로 늘어 수십 초가 걸린다).
# 이름이 더 길어도 뒤쪽 64자부터 맞으므로 값은 똑같이 가려진다.
# 파이썬 예외 `KeyError: '항목 이름'`은 이름=값이 아니다(이름의 KEY에 걸려 모델이 없는 항목 이름을 못 봤다). `KeyError:` 자리에서만
# 맞춤을 시작하지 않는다. 값 쪽은 건너뛰지 않으므로 그 뒤에 든 `TOKEN=…` 같은 것은 그대로 가린다.
_ASSIGN = re.compile(
    r"""(?ix)
    (?!(?:["']|(?<![A-Z0-9_.\-]))(?-i:KeyError):)
    (?P<name>["']?[A-Z0-9_.\-]{0,64}(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD)[A-Z0-9_.\-]{0,64}["']?)
    (?P<sep>\s*[=:]\s*)
    (?P<q>["']?)
    (?P<val>[^\s"',;]{6,})
    (?P=q)
    """
)
# 코드에서 `key=lambda ...`, `token=None`처럼 값 자리에 오는 낱말은 비밀이 아니다(가리면 승인 카드의 코드가 깨져 보인다).
_CODE_WORDS = frozenset({"lambda", "None", "True", "False", "null", "true", "false", "undefined", "len", "str", "int", "float",
                         "bool", "max", "min", "sum", "abs", "sorted", "self"})
# 따옴표 없는 값이 코드 모양이면 비밀이 아니다: 함수 호출(`str(folder)`, `secrets.token_urlsafe(16)`), 점으로 이은 이름(`self.token`),
# 배열 꺼내기(`os.environ[`). 이걸 가리면 모델이 읽은 파일 줄이 바뀌어 보여 고치기(old_text 맞추기)가 계속 실패한다.
_ID = r"[A-Za-z_][A-Za-z0-9_]*"
_CODE_SHAPE = re.compile(rf"^(?:{_ID}(?:\.{_ID})*(?:\(.*|\[)|{_ID}(?:\.{_ID})+)$")
_known: set[str] = set()
MIN_KNOWN_LEN = 8


def add_known(value: str | None) -> None:
    """알려진 비밀 값(저장된 토큰, 비밀 환경변수 값)을 가림 대상에 더한다."""
    if value and len(value) >= MIN_KNOWN_LEN:
        _known.add(value)


def forget_known(value: str | None) -> None:
    """더 쓰지 않는 값(밀려난 웹 쿠키 등)을 가림 대상에서 뺀다."""
    _known.discard(value or "")


def clear_known() -> None:
    _known.clear()


def redact(text: str) -> str:
    if not text:
        return text
    out = text
    for value in sorted(_known, key=len, reverse=True):
        out = out.replace(value, "[비밀]")
    for pattern, repl in _PATTERNS:
        out = pattern.sub(repl, out)
    return _ASSIGN.sub(lambda m: m.group(0) if (m["val"] in _CODE_WORDS or (not m["q"] and _CODE_SHAPE.match(m["val"]))) else f"{m['name']}{m['sep']}{m['q']}[비밀]{m['q']}", out)
