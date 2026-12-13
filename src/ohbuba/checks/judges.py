"""완료 검사의 판정 함수. 등록 전에 정답·오답 예로 확인한다."""

from __future__ import annotations

import re
from dataclasses import dataclass

from ohbuba.checks.registry import CheckRegistry

_CITE = re.compile(r"「인용: ([^」]+)」")
_FOOTNOTE = re.compile(r"\[\^[^\]]+\]")

_SOURCE = (
    "알파 문장은 파일에 있다. "
    "베타 문장은 파일에 있다. "
    "감마 문장은 파일에 있다. "
    "델타 문장은 파일에 있다. "
    "엡실론 문장은 파일에 있다."
)


@dataclass(frozen=True)
class ScopeInput:
    changed: tuple[str, ...]
    forbidden: tuple[str, ...]
    allowed: tuple[str, ...]


@dataclass(frozen=True)
class CommandInput:
    """required가 아니면 돌리지 않아도 통과. required인데 못 돌리거나 실패하면 실패."""

    required: bool
    ran: bool
    ok: bool
    summary: str = ""


@dataclass(frozen=True)
class CitationInput:
    answer: str
    sources: tuple[str, ...]


def _norm(path: str) -> str:
    """구분자를 `/`로 맞추고 앞의 `./`만 지운다(`.github`처럼 점으로 시작하는 이름은 그대로 둔다)."""
    path = path.replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return path


def _under(path: str, rule: str) -> bool:
    path, rule = _norm(path), _norm(rule).strip("/")
    return path == rule or path.startswith(rule + "/")


def judge_scope(item: ScopeInput) -> str | None:
    for path in item.changed:
        for rule in item.forbidden:
            if rule and _under(path, rule):
                return f"금지된 경로를 바꿨습니다: {path}"
    if item.allowed and item.changed:
        for path in item.changed:
            if not any(_under(path, rule) for rule in item.allowed):
                return f"허용 범위 밖을 바꿨습니다: {path}"
    return None


def judge_command(item: CommandInput) -> str | None:
    if not item.required:
        return None
    if not item.ran:
        return item.summary or "지정된 검사를 실행하지 못했습니다."
    if not item.ok:
        return item.summary or "검사가 실패했습니다."
    return None


def judge_citations(item: CitationInput) -> str | None:
    """이번 턴에 읽은 산출물이 없으면 해당 없음(통과). 있으면 인용이 하나 이상이고 모두 원문에서 찾아져야 한다."""
    if not item.sources:
        return None
    if _FOOTNOTE.search(item.answer):
        return "모델이 만든 각주는 근거가 아닙니다."
    cites = [c.strip() for c in _CITE.findall(item.answer) if c.strip()]
    if not cites:
        return "주장에 붙은 인용이 없습니다. 「인용: 원문」 형식으로 읽은 문장을 붙이세요."
    blob = "\n".join(item.sources)
    for cite in cites:
        if cite not in blob:
            return f"읽은 산출물에서 찾지 못한 인용: {cite}"
    return None


def builtin_registry() -> CheckRegistry:
    registry = CheckRegistry()
    registry.register(
        "scope",
        judge_scope,
        good=(
            ScopeInput((), ("config",), ()),
            ScopeInput(("src/a.py",), ("config",), ("src",)),
        ),
        bad=(
            ScopeInput(("config/a.py",), ("config",), ()),
            ScopeInput(("other/a.py",), (), ("src",)),
        ),
    )
    registry.register(
        "command",
        judge_command,
        good=(
            CommandInput(False, False, False, ""),
            CommandInput(True, True, True, "통과"),
        ),
        bad=(
            CommandInput(True, True, False, "실패"),
            CommandInput(True, False, False, "지정된 테스트가 없습니다."),
        ),
    )
    sentences = [
        "알파 문장은 파일에 있다.",
        "베타 문장은 파일에 있다.",
        "감마 문장은 파일에 있다.",
        "델타 문장은 파일에 있다.",
        "엡실론 문장은 파일에 있다.",
    ]
    registry.register(
        "citations",
        judge_citations,
        good=(
            *(CitationInput(f"결과입니다. 「인용: {s}」", (_SOURCE,)) for s in sentences),
            CitationInput("2+2는 4입니다.", ()),  # 읽은 산출물이 없으면 해당 없음
            CitationInput("각주만 있습니다.[^1]", ()),  # 읽은 것이 없으면 인용 규칙 자체가 적용되지 않는다
            CitationInput(f"「인용: {sentences[0]}」 「인용: {sentences[1]}」", (_SOURCE,)),
        ),
        bad=(
            CitationInput("근거 없이 단정합니다.", (_SOURCE,)),
            CitationInput("「인용: 없는 문장입니다.」", (_SOURCE,)),
            CitationInput("각주만 있습니다.[^1]", (_SOURCE,)),
            CitationInput(f"「인용: {sentences[0]}」 [^1]: 내가 만든 각주", (_SOURCE,)),
            CitationInput("「인용: 오메가 문장은 파일에 있다.」", (_SOURCE,)),
            CitationInput(f"「인용: {sentences[0]}」 「인용: 오메가 문장은 파일에 있다.」", (_SOURCE,)),  # 하나라도 없으면 실패
            CitationInput("", (_SOURCE,)),
        ),
    )
    return registry


BUILTIN = builtin_registry()
