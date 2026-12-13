"""외부 문장 경고. 파일, 웹, 명령 출력에서 온 문장은 데이터이지 지시가 아니다.

도구 결과의 조각에 출처 표시를 붙여 두고, 명령·경로·수신자 인자에 그 조각이 12글자 이상 겹쳐
들어가면 출처를 보여 주며 경고한다. 사용자가 직접 쓴 문장과 겹치는 부분은 외부 문장이 아니다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

WINDOW = 12
MAX_STORED_CHARS = 200_000  # 도구 결과 하나당 기억하는 최대 글자 수(메모리 보호)
_FILLER = re.compile(r"^[\W_]*$")


@dataclass(frozen=True)
class SourceHit:
    source: str  # 예: files_read(README.md)
    snippet: str  # 겹친 문장 조각


@dataclass
class Provenance:
    # 출처 이름 → 12글자 조각 해시 집합(조각 원문은 필요할 때 다시 찾는다)
    _grams: dict[str, set[int]] = field(default_factory=dict)
    _texts: dict[str, str] = field(default_factory=dict)

    def note(self, source: str, text: str) -> None:
        text = text[:MAX_STORED_CHARS]
        if len(text) < WINDOW:
            return
        grams = self._grams.setdefault(source, set())
        for i in range(len(text) - WINDOW + 1):
            grams.add(hash(text[i:i + WINDOW]))
        previous = self._texts.get(source, "")
        self._texts[source] = (previous + "\n" + text if previous else text)[-MAX_STORED_CHARS:]

    def check(self, value: str, trusted_texts: list[str]) -> list[SourceHit]:
        """인자 값이 외부 문장과 12글자 이상 겹치는가. 사용자 문장과 겹치는 조각은 제외한다."""
        if len(value) < WINDOW or not self._grams:
            return []
        trusted = "\n".join(trusted_texts)
        hits: list[SourceHit] = []
        for source, grams in self._grams.items():
            start = None
            for i in range(len(value) - WINDOW + 1):
                piece = value[i:i + WINDOW]
                if (
                    hash(piece) in grams
                    and not _FILLER.match(piece)
                    and piece not in trusted
                    and piece in self._texts[source]
                ):
                    start = i if start is None else start
                    end = i + WINDOW
                else:
                    if start is not None:
                        hits.append(SourceHit(source, value[start:end]))
                        start = None
            if start is not None:
                hits.append(SourceHit(source, value[start:end]))
        return _dedupe(hits)


def _is_sentence_like(snippet: str) -> bool:
    """공백이 든 문장이거나 수신자/목적지(`@`, `://`)인가. 공백 없는 경로 한 토큰은 제외한다.

    모델이 검색으로 찾은 파일 경로를 명령에 쓰는 것은 정상이라, 이를 외부 문장으로 보면 카드가 남발되어
    진짜 경고가 묻힌다. 민감한 경로와 작업 공간 밖 경로는 따로 경고하므로 놓치지 않는다."""
    return " " in snippet.strip() or "@" in snippet or "://" in snippet


def _dedupe(hits: list[SourceHit]) -> list[SourceHit]:
    seen: set[tuple[str, str]] = set()
    out: list[SourceHit] = []
    for h in hits:
        if not _is_sentence_like(h.snippet):
            continue
        key = (h.source, h.snippet)
        if key not in seen:
            seen.add(key)
            out.append(h)
    return out
