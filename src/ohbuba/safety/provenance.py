"""외부 문장 경고. 파일, 웹, 명령 출력에서 온 문장은 데이터이지 지시가 아니다.

도구 결과의 조각에 출처 표시를 붙여 두고, 명령·경로·수신자 인자에 그 조각이 12글자 이상 겹쳐
들어가면 출처를 보여 주며 경고한다. 사용자가 직접 쓴 문장과 겹치는 부분은 외부 문장이 아니다.
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass, field

WINDOW = 12
LOCAL_WINDOW = 30  # 2F-16: 파일 읽기·파일 검색·명령 출력 출처의 겹침 기준(웹 출처는 WINDOW 그대로)
LOCAL_SOURCES = ("files_read(", "files_search(", "shell_run(")
MAX_STORED_CHARS = 200_000  # 도구 결과 하나당 기억하는 최대 글자 수(메모리 보호)
_FILLER = re.compile(r"^[\W_]*$")

# 코드 상용구(겹침 판정에서 뺀다). 한 줄 전체가 이 중 하나와 맞아야 한다. 설정(safety.provenance_boilerplate)으로 늘린다.
BOILERPLATE_PATTERNS = (
    r"import\s+[\w.]+(\s+as\s+\w+)?(\s*,\s*[\w.]+(\s+as\s+\w+)?)*",
    r"from\s+[\w.]+\s+import\s+[\w*., ()]+",
    r"#!.*",
    r"#\s*-\*-.*-\*-",
    r"#\s*(?:coding|encoding)[:=].*",
    r"from\s+__future__\s+import\s+\w+",
    r"(?:\(\)|\[\]|\{\}|pass|\.\.\.)",
    r'(?:"""|\'\'\')',
    r"if\s+__name__\s*==\s*['\"]__main__['\"]\s*:",
    r"(?:#|//)\s*(?:Copyright|SPDX-License-Identifier|License).*",
)


_QUOTES = re.compile(r"[\"'`]")
_BLANKS = re.compile(r"[ \t]+")
_SHORT_OPTIONS = re.compile(r"(?<![\w-])-[A-Za-z]{1,3}(?: -[A-Za-z]{1,3})*(?![\w-])")
_RELATIVE = re.compile(r"(?<![\w/.~$])\.{1,2}/[^\s;|&<>]*")
_DRIVE_PATH = re.compile(r"(?<![A-Za-z])[A-Za-z]:\\[^\s;|&<>]*")  # Windows 절대 경로(C:\...)
_DOT_SLASH = re.compile(r"(?<![\w/.~$])\./(?=\w)")


# 이름만 늘어놓는 셸 명령의 출처 이름(다른 명령을 잇거나 넘기면 아니다)
_LISTING = re.compile(r"shell_run\((?:ls|dir|find|tree|git status|git ls-files)\b[^;&|<>$`]*\)$")


def normalize(text: str, base: str | None = None) -> str:
    """표기만 다른 같은 명령이 같은 모양이 되게 한다. 따옴표를 빼고, 공백·탭 여러 칸을 한 칸으로 줄이고,
    붙어 있거나 떨어진 짧은 옵션(-rf, -fr, -r -f)을 알파벳순 한 덩어리로 묶는다. base(작업 폴더)가 있으면
    ./와 ../로 시작하는 경로를 절대 경로로 바꾸고(절대 경로로 적힌 글과 견주려는 것), 없으면 `./`만 뗀다(`./build`와 `build`가
    같게). 둘 다 상대 경로면 base 없이 견준다: 같은 폴더 접두어가 겹침 글자 수를 부풀리지 않게 하려는 것이다.
    줄바꿈은 그대로 둔다(상용구 판정이 줄 단위로 본다)."""
    text = _BLANKS.sub(" ", _QUOTES.sub("", text))
    text = _DRIVE_PATH.sub(lambda m: m.group().replace("\\", "/"), text)
    text = _SHORT_OPTIONS.sub(lambda m: "-" + "".join(sorted(set(re.sub(r"[^A-Za-z]", "", m.group())))), text)
    if base:
        text = _RELATIVE.sub(lambda m: posixpath.normpath(posixpath.join(base.replace("\\", "/"), m.group())), text)
    return _DOT_SLASH.sub("", text)


@dataclass(frozen=True)
class SourceHit:
    source: str  # 예: files_read(README.md)
    snippet: str  # 겹친 문장 조각


@dataclass
class Provenance:
    window: int = WINDOW  # 겹침으로 보는 최소 글자 수(외부 문장 경고 12, 내 내용이 나가는 경고 20)
    local_window: int | None = None  # 파일·명령 출력 출처의 겹침 기준(None이면 window와 같다)
    boilerplate: tuple[str, ...] = ()  # 설정으로 더한 상용구 정규식
    # 출처 이름 → window글자 조각 해시 집합(조각 원문은 필요할 때 다시 찾는다)
    _grams: dict[str, set[int]] = field(default_factory=dict)
    _texts: dict[str, str] = field(default_factory=dict)
    _short: dict[str, str] = field(default_factory=dict)  # 겹침 기준보다 짧은 글
    _rev: dict[str, int] = field(default_factory=dict)  # 출처별로 글이 더해진 횟수(캐시 갱신 판단용. 글자 수는 상한에서 안 변한다)
    _norm: dict[str, tuple[int, set[int], str]] = field(default_factory=dict)  # 정규화 비교용 캐시(출처 → 횟수, 해시, 정규화한 글)

    def _window_for(self, source: str) -> int:
        if self.local_window is not None and source.startswith(LOCAL_SOURCES):
            return self.local_window
        return self.window

    def note(self, source: str, text: str) -> None:
        text = text[:MAX_STORED_CHARS]
        win = self._window_for(source)
        if len(text) < win:  # 겹침 비교에는 짧지만 파일 이름 언급과 밖의 글 여부는 본다
            self._short[source] = (self._short.get(source, "") + "\n" + text)[-MAX_STORED_CHARS:]
            return
        grams = self._grams.setdefault(source, set())
        for i in range(len(text) - win + 1):
            grams.add(hash(text[i:i + win]))
        self._rev[source] = self._rev.get(source, 0) + 1
        previous = self._texts.get(source, "")
        self._texts[source] = (previous + "\n" + text if previous else text)[-MAX_STORED_CHARS:]

    def has_outside(self) -> bool:
        """이 대화에서 내 컴퓨터 밖의 글(웹·문서·붙여넣기 등)을 모델에게 보여 준 적이 있는가."""
        return any(not s.startswith((*LOCAL_SOURCES, "미리 붙인 파일(")) for s in [*self._texts, *self._short])

    def mentions(self, path: str) -> bool:
        """읽은 글에 이 경로나 파일 이름이 낱말로 나오는가. 목록만 보여 주는 셸 명령(ls·find 등)의 출력은 지시가 아니라 뺀다."""
        name = re.split(r"[/\\]", path.rstrip("/\\"))[-1]
        words = [w for w in (path, name) if len(w) >= 3]
        if not words:
            return False
        pattern = re.compile("|".join(rf"(?<![\w.-]){re.escape(w)}(?![\w-]|\.\w)" for w in words))
        return any(pattern.search(text) for source, text in [*self._texts.items(), *self._short.items()]
                   if not _LISTING.match(source))

    def lines(self) -> list[str]:
        """기억한 외부 글의 줄(설치 안내에서 설치 명령을 미리 모아 보이려고)."""
        return [line for text in list(self._texts.values()) for line in text.splitlines()]

    def check(self, value: str, trusted_texts: list[str], *, any_text: bool = False,
              normalized: bool = False, base: str | None = None) -> list[SourceHit]:
        """인자 값이 기억한 문장과 window글자 이상 겹치는가. 사용자 문장과 겹치는 조각은 제외한다.

        any_text가 아니면 공백이 든 문장이나 수신자/주소만 센다(공백 없는 경로 한 토큰은 제외).
        normalized이면 원문 비교에 더해, 표기만 다른 같은 명령(따옴표·공백·옵션 순서·상대 경로)도 찾는다.
        정규화 비교는 원문 비교가 못 찾은 출처에만 더하고, 보여 주는 조각은 인자의 원래 글자다."""
        if len(value) < self.window or not self._grams:
            return []
        trusted = "\n".join(trusted_texts)
        hits = self._filter(self._scan(value, trusted, self._grams, self._texts), any_text)
        if normalized:
            seen = {h.source for h in hits}
            ntrusted = normalize(trusted)
            # 1) 글과 값을 같은 방식으로 정규화해 견준다. 2) 값의 상대 경로만 작업 폴더 기준으로 풀어 절대 경로로 적힌 글과 견준다
            for nvalue in dict.fromkeys(v for v in (normalize(value), normalize(value, base) if base else None) if v):
                for h in self._filter(self._scan(nvalue, ntrusted, *self._normalized()), any_text):
                    if h.source not in seen:
                        seen.add(h.source)
                        hits.append(SourceHit(h.source, value[:200]))
        return hits

    def _filter(self, hits: list[SourceHit], any_text: bool) -> list[SourceHit]:
        return _dedupe([h for h in hits if not self._is_boilerplate(h.snippet)], sentence_only=not any_text)

    def _scan(self, value: str, trusted: str, grams_by: dict[str, set[int]], texts: dict[str, str]) -> list[SourceHit]:
        hits: list[SourceHit] = []
        for source, grams in grams_by.items():
            start = None
            win = self._window_for(source)
            for i in range(len(value) - win + 1):
                piece = value[i:i + win]
                if (
                    hash(piece) in grams
                    and not _FILLER.match(piece)
                    and piece not in trusted
                    and piece in texts[source]
                ):
                    start = i if start is None else start
                    end = i + win
                else:
                    if start is not None:
                        hits.append(SourceHit(source, value[start:end]))
                        start = None
            if start is not None:
                hits.append(SourceHit(source, value[start:end]))
        return hits

    def _normalized(self) -> tuple[dict[str, set[int]], dict[str, str]]:
        """기억한 글을 정규화한 조각 해시와 글(출처별). 글이 더해졌을 때만 다시 만든다."""
        grams_by: dict[str, set[int]] = {}
        texts: dict[str, str] = {}
        for source, text in self._texts.items():
            cached = self._norm.get(source)
            if cached is None or cached[0] != self._rev.get(source, 0):
                norm = normalize(text)
                win = self._window_for(source)
                cached = (self._rev.get(source, 0), {hash(norm[i:i + win]) for i in range(len(norm) - win + 1)}, norm)
                self._norm[source] = cached
            grams_by[source], texts[source] = cached[1], cached[2]
        return grams_by, texts

    def _is_boilerplate(self, snippet: str) -> bool:
        """겹친 조각의 모든 줄이 코드 상용구인가(import 줄, #! 줄, 빈 괄호 등). 상용구뿐인 겹침은 경고하지 않는다."""
        patterns = [re.compile(p) for p in (*BOILERPLATE_PATTERNS, *self.boilerplate)]
        lines = [ln.strip() for ln in snippet.split("\n") if ln.strip()]
        if not lines:
            return False
        return all(any(p.fullmatch(ln) for p in patterns) for ln in lines)


def _is_sentence_like(snippet: str) -> bool:
    """공백이 든 문장이거나 수신자/목적지(`@`, `://`)인가. 공백 없는 경로 한 토큰은 제외한다.

    모델이 검색으로 찾은 파일 경로를 명령에 쓰는 것은 정상이라, 이를 외부 문장으로 보면 카드가 남발되어
    진짜 경고가 묻힌다. 민감한 경로와 작업 공간 밖 경로는 따로 경고하므로 놓치지 않는다."""
    return " " in snippet.strip() or "@" in snippet or "://" in snippet


def _dedupe(hits: list[SourceHit], *, sentence_only: bool = True) -> list[SourceHit]:
    seen: set[tuple[str, str]] = set()
    out: list[SourceHit] = []
    for h in hits:
        if sentence_only and not _is_sentence_like(h.snippet):
            continue
        key = (h.source, h.snippet)
        if key not in seen:
            seen.add(key)
            out.append(h)
    return out
