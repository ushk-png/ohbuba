"""승인 카드의 핵심 내용은 모델이 아니라 코드가 만든다(2-C A-6).

여기 있는 함수는 도구 호출과 분류에서 사실만 뽑는다: 쉬운 제목, 위험 글자, 변경 미리보기, "모델 설명과 실제 동작이
다름" 경고, 영향을 해석하지 못한 명령. 모델이 쓴 말은 `model_note`로 따로 보여 주고 어떤 판단에도 쓰지 않는다
(불일치 경고만 예외: 경고는 차단하지 않는다).
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from typing import Any

from ohbuba.safety.scope import Scope
from ohbuba.safety.secrets import redact

NOTE_MAX = 200
PREVIEW_MAX_LINES = 40  # 설정 approvals.card.diff_max_lines 기본값

RISK_TEXT = {
    Scope.READ.value: "읽기",
    Scope.REVERSIBLE.value: "되돌릴 수 있음",
    Scope.IRREVERSIBLE.value: "되돌릴 수 없음",
    Scope.EXTERNAL.value: "되돌릴 수 없음(외부로 나감)",
    Scope.SYSTEM.value: "되돌릴 수 없음(시스템 명령)",
    Scope.CONFIG.value: "되돌릴 수 없음(설정·승인·보안 변경)",
    Scope.UNKNOWN.value: "되돌릴 수 없음(분류 없음 — 높은 쪽으로 봄)",
}
UNKNOWN_IMPACT_TEXT = "영향을 알 수 없음"

# 모델이 "읽기만 한다"는 뜻으로 쓰는 말. 이 말이 있는데 실제 분류가 읽기가 아니면 경고한다
_READ_ONLY_CLAIM = re.compile(
    r"읽기\s*만|읽기\s*전용|조회\s*만|확인\s*만|보기\s*만|바꾸지\s*않|수정하지\s*않|변경하지\s*않|건드리지\s*않|"
    r"read[- ]?only|just\s+(?:read|look|check)|only\s+(?:read|reads|look|check)|without\s+(?:changing|modifying)",
    re.IGNORECASE,
)

# 해석하지 못하는 셸 구조: 변수 확장, 명령 치환, eval, 인터프리터의 -c, 스크립트 실행
_OPAQUE_SHELL = re.compile(
    r"\$\(|`|\$\{|\$[A-Za-z_]|(?:^|[\s;&|])eval\b|(?:^|[\s;&|])(?:source|\.)\s+\S|"
    r"\b(?:python3?|node|ruby|perl|php|bash|sh|zsh|pwsh|powershell)\b[^\n;&|]*\s-(?:c|e|Command|command)\b|"
    r"(?:^|[\s;&|])\./\S+|\|\s*(?:ba|z)?sh\b",
)


@dataclass(frozen=True)
class CardConfig:
    """설정 approvals.card.* (카드에 변경 미리보기를 보일지, 최대 줄 수)."""

    show_diff: bool = True
    diff_max_lines: int = PREVIEW_MAX_LINES

    @classmethod
    def from_raw(cls, raw: dict[str, Any]) -> CardConfig:
        card = (raw.get("approvals") or {}).get("card") if isinstance(raw.get("approvals"), dict) else None
        card = card if isinstance(card, dict) else {}
        lines = card.get("diff_max_lines", PREVIEW_MAX_LINES)
        lines = lines if isinstance(lines, int) and not isinstance(lines, bool) and 1 <= lines <= 200 else PREVIEW_MAX_LINES
        show = card.get("show_diff", True)
        return cls(show if isinstance(show, bool) else True, lines)


def risk_text(scope: str, *, unknown_impact: bool = False) -> str:
    """위험 글자(색만으로 구분하지 않는다). 영향을 해석하지 못하면 한 단계 높여 보인다."""
    base = RISK_TEXT.get(scope, RISK_TEXT[Scope.UNKNOWN.value])
    if unknown_impact and scope in (Scope.READ.value, Scope.REVERSIBLE.value):
        return "되돌릴 수 없을 수 있음" if scope == Scope.REVERSIBLE.value else "되돌릴 수 있음(읽기라고 단정할 수 없음)"
    return base


def opaque_shell(command: str) -> bool:
    """코드가 영향을 해석하지 못하는 명령(스크립트 실행, eval, 변수 확장, 명령 치환, `python -c`)."""
    return bool(_OPAQUE_SHELL.search(command or ""))


def model_note(text: str | None) -> str | None:
    """도구 호출 앞에 모델이 한 말. 참고로만 보인다: 비밀을 가리고 한 줄 200자로 줄인다."""
    if not text or not text.strip():
        return None
    one = " ".join(redact(text).split())
    return one if len(one) <= NOTE_MAX else one[: NOTE_MAX - 1] + "…"


def mismatch(note: str | None, scope: str, *, unknown_impact: bool = False) -> str | None:
    """모델 설명과 코드가 계산한 영향이 다르면 경고 문구. 차단하지 않는다."""
    if not note:
        return None
    claims_read_only = bool(_READ_ONLY_CLAIM.search(note))
    if claims_read_only and scope != Scope.READ.value:
        return f"설명과 실제 동작이 다릅니다: 모델은 읽기만 한다고 했지만 코드가 본 분류는 '{RISK_TEXT.get(scope, scope)}'입니다."
    if claims_read_only and unknown_impact:
        return "설명과 실제 동작이 다를 수 있습니다: 모델은 읽기만 한다고 했지만 코드가 이 명령의 영향을 해석하지 못했습니다."
    return None


def title_for(tool: str, args: dict[str, Any], *, batch: int = 0, scope: str = "") -> str:
    """쉬운 한 줄 제목. 코드가 도구와 인자에서 만든다."""
    if batch > 1:
        verb = {"files_delete": "삭제합니다", "files_edit": "고칩니다"}.get(tool, "실행합니다")
        what = f"파일 {batch}개를 {verb}" if tool.startswith("files_") else f"{batch}건을 {verb}"
        return f"{what} ({batch}건 묶음)"
    if tool == "files_edit":
        return "파일 1개를 고칩니다"
    if tool == "files_delete":
        return "파일을 삭제합니다"
    if tool == "shell_run":
        return "명령 하나를 실행합니다"
    if tool == "git_push":
        return "변경 내용을 원격 저장소에 올립니다"
    if tool == "web_fetch":
        return "웹 페이지 하나를 가져옵니다"
    if tool in ("files_read", "files_search", "git_read"):
        return "내 컴퓨터의 내용을 읽습니다"
    if tool == "ohbuba_command":
        return "오부바 명령을 실행합니다"
    return f"도구 `{tool}`을(를) 실행합니다"


def diff_preview(tool: str, args: dict[str, Any], *, max_lines: int = PREVIEW_MAX_LINES) -> tuple[list[str], int]:
    """변경 전후 차이. (보일 줄, 넘쳐서 못 보인 줄 수). 새 파일은 첫 부분만 보인다. 비밀은 가린다."""
    if tool != "files_edit":
        return [], 0
    old, new = args.get("old_text"), args.get("new_text")
    if not isinstance(old, str) or not isinstance(new, str):
        return [], 0
    max_lines = max(1, int(max_lines))
    if not old.strip():  # 새로 만들거나 끼워 넣는 내용: 첫 부분만
        lines = [f"+ {line}" for line in redact(new).splitlines()]
    else:
        lines = [
            line.rstrip("\n")
            for line in difflib.unified_diff(
                redact(old).splitlines(keepends=False), redact(new).splitlines(keepends=False),
                fromfile="수정 전", tofile="수정 후", lineterm="", n=1,
            )
        ]
    shown = lines[:max_lines]
    return shown, max(0, len(lines) - len(shown))


def shown_text(text: str) -> tuple[str, bool]:
    """화면에 나가는 문자열의 비밀을 가린다. (가린 문자열, 가렸는가)."""
    clean = redact(text)
    return clean, clean != text
