"""이름으로 등록하는 확장 지점과 능력·보안 등급 선언.

채널, 첨부 처리기, 모델 공급자, 명령은 같은 등록부(Registry)를 쓴다. 코드는 이름이 아니라
선언한 능력(Capabilities)을 보고 분기한다. 보안 등급 선언이 없으면 가장 엄격한 값으로 등록한다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ohbuba.errors import ConfigError

TRUST_LEVELS = ("low", "medium", "high")  # 낮을수록 좁게 다룬다
RISK_LEVELS = ("low", "medium", "high")


def _check(value: str, allowed: tuple[str, ...], what: str) -> str:
    if value not in allowed:
        raise ConfigError(f"{what} 선언이 올바르지 않음: {value!r}", f"{'/'.join(allowed)} 중 하나여야 합니다.",
                          "등록 코드의 보안 등급 선언을 고치세요.")
    return value


@dataclass(frozen=True)
class SecurityDecl:
    """신뢰 등급, 위험도, 원격 변경 가능 여부. `remote_trust`는 같은 항목이 원격으로 접속될 때의 등급."""

    trust: str
    risk: str
    remote_changeable: bool
    remote_trust: str | None = None

    def __post_init__(self) -> None:
        _check(self.trust, TRUST_LEVELS, "신뢰 등급")
        _check(self.risk, RISK_LEVELS, "위험도")
        if self.remote_trust is not None:
            _check(self.remote_trust, TRUST_LEVELS, "원격 신뢰 등급")

    def trust_for(self, remote: bool) -> str:
        return min((self.remote_trust or self.trust) if remote else self.trust, self.trust, key=TRUST_LEVELS.index)


STRICTEST = SecurityDecl(trust="low", risk="high", remote_changeable=False)


@dataclass(frozen=True)
class Capabilities:
    """항목이 선언하는 능력. 새 능력은 `extra`에 이름으로 더한다(코드 수정 없이 분기에 쓸 수 있다)."""

    approval_buttons: bool = False  # 승인 카드를 버튼으로 받을 수 있다
    blocking_approval: bool = False  # 승인 카드를 그 자리에서 읽고 답을 받는다(CLI처럼 동기)
    file_receive: bool = False
    max_message_chars: int | None = None  # 한 메시지 길이 한도. None이면 나누지 않는다
    rate_limit_per_sec: float | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def has(self, name: str) -> bool:
        if hasattr(self, name) and name != "extra":
            return bool(getattr(self, name))
        return bool(self.extra.get(name))


@dataclass(frozen=True)
class Entry:
    name: str
    obj: Any
    security: SecurityDecl
    capabilities: Capabilities
    declared: bool  # 보안 등급 선언이 있었는가(없으면 가장 엄격한 값으로 등록됨)
    version: int = 1


class Registry:
    def __init__(self, kind: str) -> None:
        self.kind = kind
        self._entries: dict[str, Entry] = {}
        self.warnings: list[str] = []

    def register(self, name: str, obj: Any, *, security: SecurityDecl | None = None,
                 capabilities: Capabilities | None = None, version: int = 1) -> Entry:
        if not name or name in self._entries:
            raise ConfigError(f"{self.kind} 등록 실패: {name!r}", "이름이 비었거나 이미 등록되어 있습니다.",
                              "다른 이름으로 등록하세요.")
        if security is None:
            self.warnings.append(f"{self.kind} `{name}`: 보안 등급 선언이 없어 가장 엄격한 등급으로 등록함")
        entry = Entry(name, obj, security or STRICTEST, capabilities or Capabilities(),
                      declared=security is not None, version=version)
        self._entries[name] = entry
        return entry

    def unregister(self, name: str) -> None:
        self._entries.pop(name, None)

    def get(self, name: str) -> Entry | None:
        return self._entries.get(name)

    def names(self) -> list[str]:
        return list(self._entries)

    def entries(self) -> list[Entry]:
        return list(self._entries.values())

    def with_capability(self, capability: str) -> list[Entry]:
        return [e for e in self._entries.values() if e.capabilities.has(capability)]
