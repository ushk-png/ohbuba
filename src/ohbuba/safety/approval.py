"""승인 카드와 해시 잠금.

카드는 명령 전문, 예상 영향, 되돌릴 수 있는지, 이유(경고 포함)를 그대로 보여 주고 가능하면
미리 돌려 보기 결과를 붙인다. 승인한 내용의 해시와 실행할 내용의 해시가 같을 때만 실행한다.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol, TextIO

from ohbuba.safety.secrets import redact


def canonical_json(args: dict[str, Any]) -> str:
    return json.dumps(args, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def action_hash(tool: str, args: dict[str, Any]) -> str:
    """승인 대상의 해시: 도구 이름과 인자 전체(키 순서와 무관)."""
    return hashlib.sha256(f"{tool}\n{canonical_json(args)}".encode()).hexdigest()


@dataclass
class Card:
    title: str
    tool: str
    command_text: str
    impact: str
    reversible: str
    reasons: list[str]  # 이 카드가 뜬 이유(분류, 경고, 출처)
    dry_run: str | None = None
    action_hash: str = ""
    args: dict[str, Any] = field(default_factory=dict)  # 승인 대상 인자(실행 때 다시 해시로 대조)
    warning: str | None = None  # 맨 위에 크게 보일 경고. reasons의 첫 줄에도 들어가 모든 채널에 보인다
    risk: str = "warning"  # warning(경고) / external(외부 행동) / high(고위험): 채널별 승인 정책이 읽는다
    scope: str = "unknown"  # 승인 분류(safety.scope.Scope 값). 분류가 없으면 unknown(카드가 뜨는 쪽)
    protected: bool = False  # 승인 수준과 상관없이 항상 카드(설정·승인·인증·보안)
    nongit: bool = False  # 비git 폴더의 편집·기존 파일 덮어쓰기(Rev 1.6/2.5): 모두 허용에서도 카드와 백업
    alt: str | None = None  # 세 번째 선택지의 버튼 이름. 누르면 거절로 처리되고 `choice`가 "alt"로 남는다(웹 화면)

    def render(self) -> str:
        lines = ["┌─ 승인이 필요합니다 ─────────────────────────"]
        if self.warning:
            lines.append(f"│ ⚠ {self.warning}")
        lines += [
            f"│ {self.title}",
            "│ 명령: " + redact(self.command_text).replace("\n", "\n│       "),
            f"│ 예상 영향: {self.impact}",
            f"│ 되돌릴 수 있나: {self.reversible}",
        ]
        from ohbuba.safety.scope import label

        lines.append(f"│ 분류: {label(self.scope)}" + (" · 보호 항목(승인 수준과 상관없이 확인)" if self.protected else ""))
        lines += [f"│ 이유: {reason}" for reason in self.reasons if reason != self.warning]
        if self.dry_run:
            lines.append("│ 미리 돌려 본 결과:\n│   " + redact(self.dry_run).strip().replace("\n", "\n│   "))
        lines.append(f"│ 확인 코드(해시): {self.action_hash[:12]}")
        lines.append("└─────────────────────────────────────────────")
        return "\n".join(lines)


class Approver(Protocol):
    def ask(self, card: Card) -> bool: ...


class DenyApprover:
    """사용자에게 물을 수 없는 환경의 기본값: 전부 거절."""

    def ask(self, card: Card) -> bool:
        return False


class CliApprover:
    """CLI에서 카드를 보여 주고 y/N을 받는다. 입력이 끊기면 거절이다."""

    def __init__(self, inp: TextIO, out: TextIO, readline: Callable[[], str] | None = None) -> None:
        self._inp, self._out = inp, out
        self._readline = readline or inp.readline

    def ask(self, card: Card) -> bool:
        self._out.write(card.render() + "\n승인할까요? [y/N] ")
        self._out.flush()
        answer = self._readline()
        approved = answer.strip().lower() in ("y", "yes", "예", "네", "ㅇ")
        self._out.write("승인했습니다.\n" if approved else "거절했습니다.\n")
        return approved


@dataclass(frozen=True)
class Grant:
    """승인의 증표. 게이트만 만든다. 승인한 도구와 인자의 해시가 들어 있다."""

    tool: str
    hash: str

    def matches(self, tool: str, args: dict[str, Any]) -> bool:
        return self.tool == tool and self.hash == action_hash(tool, args)
