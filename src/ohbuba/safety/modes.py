"""위험 세 단계와 승인 모드(2-C A-2, A-4).

- 위험 단계: 읽기 / 중위험 / 고위험. 옛 6분류(`scope.Scope`)는 예약의 승인 범위가 계속 쓰므로 없애지 않고, 이 모듈의
  `tier_for` 한 함수가 새 단계로 대응시킨다. 분류가 없거나 애매하면 고위험(높은 쪽).
- 보호 항목(설정·승인 수준·예산·보안 변경, 자기 수정)은 따로 `PROTECTED` 줄이다: 사용자가 요청하면 알림 후 진행,
  에이전트가 만들었으면 어떤 모드에서도 거부한다(승인 요구가 아니라 거부).
- 승인 모드: `high_only`(기본), `medium_up`, `auto`. 옛 승인 수준(`approvals.default_level`)은 읽기만 하고 지우지 않는다.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from ohbuba.safety.scope import Scope

HIGH_ONLY, MEDIUM_UP, AUTO = "high_only", "medium_up", "auto"
MODES = (HIGH_ONLY, MEDIUM_UP, AUTO)
DEFAULT_MODE = HIGH_ONLY
MODE_LABELS = {HIGH_ONLY: "고위험만 확인", MEDIUM_UP: "중위험까지 확인", AUTO: "자동"}
MODE_HINTS = {
    HIGH_ONLY: "되돌릴 수 없는 일만 승인을 받습니다. 직접 요청하신 작업은 다시 묻지 않습니다.",
    MEDIUM_UP: "파일 수정과 명령 실행처럼 되돌릴 수 있는 일도 에이전트가 만든 것이면 승인을 받습니다.",
    AUTO: "승인 없이 진행합니다. 되돌릴 수 없는 일도 알림만 하고 실행합니다(켤 때 경고가 나옵니다).",
}
# 옛 승인 수준 → 새 모드. "모두 허용"은 자동 모드가 아니라 고위험만 확인으로 옮긴다(자동 모드는 저장하지 않는다)
LEGACY_LEVELS = {"few": HIGH_ONLY, "always": MEDIUM_UP, "all": HIGH_ONLY}
LEGACY_LABELS = {"few": "적게 확인", "always": "매번 확인", "all": "모두 허용"}


class Tier(StrEnum):
    READ = "read"
    MEDIUM = "medium"
    HIGH = "high"
    PROTECTED = "protected"  # 설정·승인 수준·예산·보안 변경, 자기 수정


TIER_LABELS = {Tier.READ: "읽기", Tier.MEDIUM: "중위험", Tier.HIGH: "고위험", Tier.PROTECTED: "설정·보안 변경"}


class Action(StrEnum):
    PROCEED = "proceed"  # 묻지 않고 진행(한 줄 표시)
    NOTICE = "notice"  # 알림 카드를 띄우고 바로 진행
    CARD = "card"  # 승인 카드
    REFUSE = "refuse"  # 거부


def tier_for(scope: str, *, protected_change: bool = False, protected_read: bool = False,
             nongit_new_file: bool = False) -> Tier:
    """분류 → 위험 단계. 보호 항목 변경과 설정·규칙·인증 파일 읽기는 PROTECTED, 비git 새 파일은 중위험."""
    if protected_change or protected_read or scope == Scope.CONFIG.value:
        return Tier.PROTECTED  # 설정·규칙·인증 파일을 읽는 것도 보호 항목: 에이전트가 만들었으면 모든 모드에서 거부
    if nongit_new_file:
        return Tier.MEDIUM
    if scope == Scope.READ.value:
        return Tier.READ
    if scope == Scope.REVERSIBLE.value:
        return Tier.MEDIUM
    return Tier.HIGH  # 되돌릴 수 없음·외부·시스템·분류 없음


def decide(tier: Tier, user_request: bool, mode: str, *, has_reasons: bool = False) -> Action:
    """동작표(A-4). `has_reasons`는 게이트가 경고 이유를 찾았는가(읽기 단계의 경고 카드는 중위험까지 확인에서만 뜬다)."""
    mode = mode if mode in MODES else DEFAULT_MODE
    if tier is Tier.PROTECTED:
        return Action.NOTICE if user_request else Action.REFUSE
    if user_request:
        return Action.NOTICE if tier is Tier.HIGH else Action.PROCEED
    if tier is Tier.READ:
        return Action.CARD if (has_reasons and mode == MEDIUM_UP) else Action.PROCEED
    if tier is Tier.MEDIUM:
        return Action.CARD if mode == MEDIUM_UP else Action.PROCEED
    return Action.NOTICE if mode == AUTO else Action.CARD  # 고위험


def resolve_mode(raw: dict[str, Any]) -> tuple[str, str | None]:
    """설정에서 시작 모드를 정한다. (모드, 옛 수준을 옮겼을 때의 안내 한 줄 또는 None).

    `approvals.mode`가 있으면 그것을 쓴다(자동은 저장하지 않으므로 파일에 있어도 고위험만 확인으로 낮춘다). 없으면 옛 키
    `approvals.default_level`을 대응표대로 읽는다. 옛 키는 읽기만 하고 지우지 않는다."""
    approvals = raw.get("approvals") if isinstance(raw.get("approvals"), dict) else {}
    mode = approvals.get("mode")
    if isinstance(mode, str) and mode in MODES:
        return (HIGH_ONLY, None) if mode == AUTO else (mode, None)
    legacy = approvals.get("default_level")
    if isinstance(legacy, str) and legacy in LEGACY_LEVELS:
        new = LEGACY_LEVELS[legacy]
        if legacy == "few":  # 설정 기본값과 같아서 사용자가 고른 것인지 알 수 없다: 이름만 바뀐 것이라 알리지 않는다
            return new, None
        return new, (f"승인 수준이 새 승인 모드로 바뀌었습니다: {LEGACY_LABELS[legacy]} → {MODE_LABELS[new]}. "
                     "직접 요청하신 작업은 다시 묻지 않습니다. 자동 모드는 켤 때마다 경고가 나옵니다.")
    return DEFAULT_MODE, None


def legacy_level(mode: str) -> str:
    """모드를 승인 게이트가 없는 옛 카드(기억 확인, 한도 확인 등)가 쓰는 옛 수준 이름으로."""
    return {MEDIUM_UP: "always", AUTO: "all"}.get(mode, "few")
