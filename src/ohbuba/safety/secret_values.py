"""비밀 경로에서 읽은 값이 외부 주소에 실리는지 보는 기억(2F-55 PR 1).

`Provenance`의 20글자 창은 짧은 비밀번호·토큰을 놓친다. 그래서 비밀 경로(`.env`, 개인 키, 자격 증명 같은 민감 파일과
보호 항목)에서 읽은 **값 자체**를 따로 기억해 두었다가, 주소에 그 값이 통째로 들어 있으면 카드를 띄운다.
일반 파일에서 읽은 값에는 쓰지 않는다. 값 원문은 카드·감사 기록·오류 문구에 쓰지 않는다(길이와 가린 글자만).
이 검사가 못 막는 것(base64·16진수·조각 나눠 싣기·DNS 이름·다른 도구)은 보고서 표에 있다."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, quote_plus, unquote_plus, urlsplit

MIN_CHARS = 8  # 이보다 짧은 값은 일반 낱말과 구별되지 않아 뺀다. 8은 `safety/secrets.py`의 `MIN_KNOWN_LEN`(알려진 비밀 값을 가리는 최소 길이)과 같다
MAX_VALUES = 500  # 파일 하나에서 기억할 값의 수(메모리 보호)
MAX_VALUE_CHARS = 300
_ASSIGN = re.compile(r"^\s*(?:export\s+)?[A-Za-z_][\w.\-]*\s*[=:]\s*(.+?)\s*$")
_LINE_NO = re.compile(r"^\d+\t")  # 파일 읽기 결과의 줄 번호 머리
_PLAIN = {"localhost", "production", "development", "disabled", "enabled", "internal", "external", "password", "username"}


@dataclass(frozen=True)
class SecretHit:
    source: str  # 어느 파일·명령에서 읽은 값인가
    length: int
    mask: str  # 가린 모양(값 원문이 아니다)
    host: str  # 도착 도메인


def _candidates(text: str) -> list[str]:
    out: list[str] = []
    for line in text.splitlines():
        line = _LINE_NO.sub("", line.strip()).strip()
        if not line or line.startswith(("#", "//", ";")):
            continue
        found = _ASSIGN.match(line)
        value = found.group(1) if found else line
        value = value.split(" #", 1)[0].strip().strip("'\"")
        if found is None and (" " in value or len(value) > MAX_VALUE_CHARS):
            continue  # 값 모양이 아닌 줄(문장, 긴 줄)은 건너뛴다
        if MIN_CHARS <= len(value) <= MAX_VALUE_CHARS and value.lower() not in _PLAIN:
            out.append(value)
    return out


@dataclass
class SecretValues:
    _values: dict[str, tuple[str, str]] = field(default_factory=dict)  # 소문자 값 → (원래 값, 출처)
    _compiled: tuple[Any, dict[str, str]] | None = None  # 가리기용 정규식과 모양→가린 글(값이 늘면 비운다)

    def note(self, source: str, text: str) -> None:
        for value in _candidates(text)[:MAX_VALUES]:
            self._values.setdefault(value.lower(), (value, source))
        self._compiled = None

    def check(self, url: str, trusted_texts: list[str]) -> list[SecretHit]:
        """주소(퍼센트 인코딩을 푼 것과 풀지 않은 것)에 기억한 값이 그대로 들어 있는가. 사용자가 적은 값은 뺀다."""
        if not self._values:
            return []
        forms = {url.lower(), unquote_plus(url).lower()}
        trusted = "\n".join(trusted_texts).lower()
        try:
            host = urlsplit(url).hostname or ""
        except ValueError:
            host = ""
        hits = []
        for key, (value, source) in self._values.items():
            if any(key in form for form in forms) and key not in trusted:
                hits.append(SecretHit(source, len(value), value[:1] + "●" * min(len(value) - 1, 7), host))
        return hits

    def mask(self, text: str) -> str:
        """글 속의 기억한 값(원문·퍼센트 인코딩 모양)을 가린 모양으로 바꾼다. 카드와 기록에 값 원문이 나가지 않게 한다.

        값이 많아도 느려지지 않게 한 번 만든 정규식 하나로 바꾼다(값을 더하면 다시 만든다)."""
        compiled = self._compiled
        if compiled is None:
            forms: dict[str, str] = {}
            for value, _source in list(self._values.values()):  # 감사 기록을 쓰는 다른 스레드와 겹쳐도 순회가 깨지지 않게 복사해서 돈다
                shown = value[:1] + "●" * min(len(value) - 1, 7)
                for form in (value, quote(value, safe=""), quote_plus(value)):
                    forms.setdefault(form.lower(), shown)
            pattern = re.compile("|".join(re.escape(f) for f in sorted(forms, key=len, reverse=True)), re.IGNORECASE) if forms else None
            compiled = self._compiled = (pattern, forms)
        pattern, forms = compiled
        return text if pattern is None else pattern.sub(lambda m: forms[m.group(0).lower()], text)
