"""게이트웨이 이벤트. 모든 이벤트에 버전 번호가 있고, 모르는 이벤트는 오류 없이 무시한다."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

EVENT_VERSION = 1

USER_MESSAGE = "user_message"
AGENT_RESPONSE = "agent_response"
PROGRESS = "progress"
APPROVAL_REQUEST = "approval_request"
APPROVAL_RESPONSE = "approval_response"
ERROR = "error"
ATTACHMENT = "attachment"
KNOWN_KINDS = frozenset({USER_MESSAGE, AGENT_RESPONSE, PROGRESS, APPROVAL_REQUEST, APPROVAL_RESPONSE, ERROR,
                         ATTACHMENT})


def new_session_id() -> str:
    """세션 ID 규칙: 소문자 16진수 32자(uuid4). 모든 이벤트와 저장에 붙는다. 지금은 세션 하나만 쓴다."""
    return uuid.uuid4().hex


def valid_session_id(value: object) -> bool:
    return isinstance(value, str) and len(value) == 32 and all(c in "0123456789abcdef" for c in value)


@dataclass(frozen=True)
class Attachment:
    """채널이 넘겨주는 첨부 객체(C5가 검증·저장·추출). 내용 대신 이름, 종류, 크기와 임시 경로만 든다."""

    name: str
    kind: str  # image / document / audio / other 등. 처리기 등록부가 이 종류와 확장자로 처리기를 고른다
    size: int
    path: str | None = None  # 채널이 내려받아 둔 임시 파일 경로
    mime: str | None = None


@dataclass(frozen=True)
class Event:
    kind: str
    session_id: str
    channel: str  # 이벤트를 만든(또는 받을) 채널 이름
    user_id: str | None = None
    payload: dict[str, Any] = field(default_factory=dict)
    ts: float | None = None  # 채널이 안 날짜(없을 수 있음). 시작 전에 쌓인 메시지를 버리는 데 쓴다
    trust: str | None = None  # 채널이 알린 신뢰 등급. 등록부 선언보다 높게 쓸 수 없다
    v: int = EVENT_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {"v": self.v, "kind": self.kind, "session_id": self.session_id, "channel": self.channel,
                "user_id": self.user_id, "payload": dict(self.payload), "ts": self.ts, "trust": self.trust}

    @staticmethod
    def from_dict(raw: object) -> Event | None:
        """모르는 종류, 더 새로운 버전, 깨진 모양은 None(무시)이다. 모르는 필드는 버린다."""
        if not isinstance(raw, dict):
            return None
        kind, version = raw.get("kind"), raw.get("v")
        if kind not in KNOWN_KINDS or isinstance(version, bool) or not isinstance(version, int):
            return None
        if version > EVENT_VERSION or version < 1:
            return None
        payload = raw.get("payload")
        ts = raw.get("ts")
        return Event(
            kind=kind, session_id=str(raw.get("session_id") or ""), channel=str(raw.get("channel") or ""),
            user_id=None if raw.get("user_id") is None else str(raw["user_id"]),
            payload=dict(payload) if isinstance(payload, dict) else {},
            ts=float(ts) if isinstance(ts, (int, float)) and not isinstance(ts, bool) else None,
            trust=raw.get("trust") if isinstance(raw.get("trust"), str) else None, v=version,
        )
