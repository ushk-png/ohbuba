"""채널 어댑터 인터페이스. 어댑터는 입출력만 맡고 판단(승인 여부, 정책)은 하지 않는다."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Protocol

from ohbuba.gateway.events import Event
from ohbuba.safety.approval import Card


@dataclass(frozen=True)
class ApprovalView:
    """어댑터가 그릴 승인 카드. 서버가 정한 값만 든다(해시 전체는 서버만 가진다)."""

    card_id: str
    card: Card
    risk: str  # warning / external / high
    can_approve: bool  # 이 채널에서 승인할 수 있는가(정책이 정함)
    blocked_reason: str  # can_approve가 False일 때 보여 줄 안내
    confirm_chars: int  # 승인하려면 입력해야 하는 해시 앞자리 수(0이면 버튼만)
    hash_prefix: str
    expires_at: float
    conversation_label: str = ""  # 대화가 둘 이상일 때만 값이 있다(2F-54). 한 대화만 있으면 비어 카드가 지금과 같다
    conversation_id: str = ""  # 이 카드를 띄운 대화(대화별 중지가 그 대화의 카드만 닫는다)
    schedule: str = ""  # 예약 실행의 카드면 그 작업 이름


@dataclass(frozen=True)
class ApprovalReply:
    card_id: str
    approved: bool
    user_id: str | None = None
    confirm: str = ""  # 사용자가 입력한 해시 앞자리
    choice: str = ""  # 거절 대신 고른 다른 선택지("alt": 카드의 세 번째 버튼). 승인과 함께 오면 무시한다
    reason: str = ""  # 거절하면서 적은 이유(모델에게 데이터로만 전달한다. 승인과 함께 오면 무시한다)


class Inbox(Protocol):
    """어댑터가 받은 이벤트를 넘기는 곳(게이트웨이가 구현한다)."""

    def submit(self, event: Event) -> str: ...


class ChannelAdapter(ABC):
    """채널 어댑터가 구현할 약속. 능력과 보안 등급은 등록할 때 선언한다."""

    name: str = ""

    def start(self, inbox: Inbox) -> None:  # noqa: B027 - 받기 시작(롱 폴링, 서버 시작 등). 동기 채널은 필요 없음
        """받기를 시작한다."""

    def stop(self) -> None:  # noqa: B027
        """종료한다."""

    @abstractmethod
    def send(self, event: Event) -> None:
        """답, 진행 상태, 오류 이벤트를 채널 형식으로 보낸다. 답을 새로 만들지 않는다."""

    def present_approval(self, view: ApprovalView) -> ApprovalReply | None:
        """승인 카드를 보여 준다. 그 자리에서 답을 받는 채널은 답을 돌려주고, 아니면 None(나중에 respond)."""
        return None

    def close_approval(self, card_id: str, outcome: str) -> None:  # noqa: B027
        """다른 채널에서 처리됐거나 만료된 카드를 '처리됨'으로 바꾼다."""
