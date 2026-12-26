"""승인 카드의 서버 쪽 기록과 채널별 승인 정책.

채널에서 오는 응답에는 카드 ID와 결정(과 확인 입력)만 담긴다. 해시 대조는 서버가 한다.
카드는 일회용이고 만료(기본 15분)가 있다. 먼저 응답한 쪽만 유효하다.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass, field
from enum import StrEnum

from ohbuba.gateway.registry import TRUST_LEVELS

# 채널마다 같은 문장을 쓰도록 한 곳에 둔다(점검 A 낮음 7-21)
EXPIRED_TEXT = "승인 시간이 지나 거절되었습니다. 계속하려면 요청을 다시 보내세요."
HIGH_RISK_REMOTE_TEXT = "고위험 작업은 이 채널에서 승인할 수 없습니다. 이 컴퓨터에서 확인해 주세요."


class Risk(StrEnum):
    WARNING = "warning"  # 경고(밖 재귀 탐색, 사설 주소 열기 등)
    EXTERNAL = "external"  # 외부 행동(푸시, 발송)
    HIGH = "high"  # 고위험(삭제, 재시작, 관리자 권한, 전역 설치, 커밋 작성자 변경)
    LOCAL = "local"  # 이 컴퓨터에서만 승인(스킬·도구 검토 카드). approve_high_risk_remote로도 원격 승인을 열 수 없다


def risk_of(value: str | None) -> Risk:
    try:
        return Risk(value or "warning")
    except ValueError:
        return Risk.HIGH  # 모르는 값은 가장 엄격하게


@dataclass(frozen=True)
class ApprovalPolicy:
    card_ttl_min: float = 15  # 재알림 5분·10분 두 번 뒤 15분에 만료(2F-28)
    confirm_hash_chars: int = 0  # 0이면 버튼만. 원격의 외부 행동 카드에서 해시 앞자리를 입력받을 길이(로컬 전용 설정)
    confirm_timeout_sec: float = 120
    approve_high_risk_remote: bool = False
    approve_high_risk_telegram: bool = True  # channels.telegram.approve_high_risk: 텔레그램에서는 고위험·로컬 검토 카드도 승인(사용자 결정)
    approve_user_tools_remote: bool = False  # skills.tools_remote_any: 사용자 도구 호출의 고위험 카드는 원격에서도 승인(사용자 결정)
    max_total_wait_min: float = 30
    max_approvals_per_task: int = 30
    remind_after_min: float = 5  # 원격 채널 카드가 이만큼 대기하면 같은 채널로 재알림(0이면 끔)
    max_reminds: int = 2  # 카드당 재알림 최대 횟수
    warn_wait_min: float = 20  # 한 작업의 승인 대기 합계가 이만큼이면 사전 안내(0이면 끔)
    alert_after_sec: float = 90  # 카드에 답이 없으면 한 번 알리기까지의 시간(0이면 끔)

    def decide(self, risk: Risk, trust: str, *, user_tool: bool = False, phone: bool = False) -> tuple[bool, int, str]:
        """(승인 가능, 확인 입력 자리수, 불가 안내). 신뢰 등급이 높으면(CLI, 로컬 웹) 모두 승인할 수 있다.

        user_tool: 사용자 도구 호출 카드(보호 항목이 아닌 것). approve_user_tools_remote가 켜져 있으면 고위험이어도
        원격에서 승인할 수 있다. 로컬 전용(LOCAL: 스킬·도구 검토 카드)은 원격 웹에서는 어떤 설정으로도 열리지 않는다.
        phone(페어링한 폰 채널: 자기 대화만 받는 메신저)이고 approve_high_risk_telegram이 켜져 있으면 고위험과 LOCAL 카드도 승인할 수 있다."""
        if trust not in TRUST_LEVELS:
            trust = "low"
        if trust == "high":
            return True, 0, ""
        phone = phone and self.approve_high_risk_telegram
        if risk is Risk.LOCAL and not phone:
            return False, 0, "이 카드는 이 컴퓨터(CLI나 이 컴퓨터의 웹 화면)에서만 승인할 수 있습니다."
        if risk is Risk.HIGH and not phone and not self.approve_high_risk_remote and not (user_tool and self.approve_user_tools_remote):
            return False, 0, HIGH_RISK_REMOTE_TEXT
        if risk is Risk.EXTERNAL:
            return True, max(0, self.confirm_hash_chars), ""
        return True, 0, ""


class CardState(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    DENIED = "denied"
    EXPIRED = "expired"


@dataclass
class CardRecord:
    card_id: str
    tool: str
    action_hash: str  # 서버가 저장한 승인 대상 내용의 해시
    risk: Risk
    created: float
    expires: float
    channels: tuple[str, ...]  # 카드를 띄운 채널
    origin: str | None = None  # 요청이 온 채널(만료 안내를 보낼 곳)
    user_tool: bool = False  # 사용자 도구 호출 카드(원격 승인 정책이 읽는다)
    state: CardState = CardState.PENDING
    used: bool = False
    resolved_by: str | None = None
    choice: str = ""  # 거절과 함께 고른 다른 선택지("alt")
    reason: str = ""  # 거절하면서 적은 이유(데이터)


@dataclass(frozen=True)
class Reply:
    result: str  # approved / denied / expired / used / unknown / not_allowed / high_risk_remote /
    #             confirm_required / confirm_wrong / hash_mismatch
    message: str = ""

    @property
    def ok(self) -> bool:
        return self.result in ("approved", "denied")


class CardBroker:
    def __init__(self, policy: ApprovalPolicy, clock) -> None:
        self.policy = policy
        self._clock = clock
        self._cards: dict[str, CardRecord] = {}

    def create(self, tool: str, action_hash: str, risk: Risk, channels: tuple[str, ...],
               origin: str | None = None, *, user_tool: bool = False) -> CardRecord:
        now = self._clock.time()
        record = CardRecord(secrets.token_urlsafe(8), tool, action_hash, risk, now,
                            now + self.policy.card_ttl_min * 60, channels, origin, user_tool=user_tool)
        self._cards[record.card_id] = record
        return record

    def get(self, card_id: str) -> CardRecord | None:
        return self._cards.get(card_id)

    def expire_due(self) -> list[CardRecord]:
        now, expired = self._clock.time(), []
        for record in self._cards.values():
            if record.state is CardState.PENDING and now >= record.expires:
                record.state = CardState.EXPIRED
                expired.append(record)
        return expired

    def respond(self, card_id: str, approved: bool, *, channel: str, trust: str, user_allowed: bool = True,
                confirm: str = "", choice: str = "", reason: str = "", phone: bool = False) -> Reply:
        """응답 하나를 검사한다. 승인은 카드 하나, 호출 한 건에만 붙는다."""
        record = self._cards.get(card_id)
        if record is None:
            return Reply("unknown", "알 수 없는 카드입니다.")
        if not user_allowed:
            return Reply("not_allowed", "허용되지 않은 사용자의 응답입니다.")
        if record.used or record.state in (CardState.APPROVED, CardState.DENIED):
            return Reply("used", "이미 처리된 카드입니다.")
        self.expire_due()
        if record.state is CardState.EXPIRED:
            return Reply("expired", EXPIRED_TEXT)
        if approved:
            can, chars, why = self.policy.decide(record.risk, trust, user_tool=record.user_tool, phone=phone)
            if not can:
                return Reply("high_risk_remote", why)
            if chars:
                if not confirm:
                    return Reply("confirm_required", f"해시 앞 {chars}자를 입력하세요.")
                if confirm.strip().lower() != record.action_hash[:chars].lower():
                    return Reply("confirm_wrong", "입력한 해시 앞자리가 맞지 않습니다.")
        record.used = True
        record.state = CardState.APPROVED if approved else CardState.DENIED
        record.resolved_by = channel
        record.choice = "" if approved else (choice if choice == "alt" else "")
        record.reason = "" if approved else " ".join(str(reason).split())[:300]
        return Reply("approved" if approved else "denied")

    def verify_before_run(self, card_id: str, current_hash: str) -> bool:
        """실행 직전: 저장해 둔 해시와 지금 실행할 내용의 해시가 같고 승인된 카드여야 한다."""
        record = self._cards.get(card_id)
        if record is None or record.state is not CardState.APPROVED:
            return False
        return hashlib.sha256(record.action_hash.encode()).digest() == hashlib.sha256(current_hash.encode()).digest()


@dataclass
class TaskWait:
    """한 작업에서 승인을 기다린 시간의 합계와 승인 요청 건수."""

    seconds: float = 0.0
    count: int = 0
    warned: bool = False  # 대기 합계 사전 안내를 이미 보냈는가
    reasons: list[str] = field(default_factory=list)
