"""카드를 줄이는 판정(사용자 결정). 새 위험 분류는 만들지 않고 기존 분류의 결과만 읽는다.

- 기본 모드: 안전 목록 밖 셸 명령은 '되돌릴 수 있음'이면 알림과 기록으로. 영향을 알 수 없거나 설치·예약이면 카드.
- 외부 문장 카드: 기본 모드는 되돌릴 수 없는 행동에만, 자동 모드는 알림으로. 유출·설치·예약·보호 항목은 그대로.
- 같은 행동 재승인: 이 컴퓨터의 카드 [허용]으로 승인한 같은 도구·인자는 이번 대화 동안 다시 묻지 않는다.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ohbuba.safety import cardfacts, modes, shellrisk
from ohbuba.safety.decision import A2_RULES, VerdictKind

# 해석 못 하는 실행, 설치, 예약(계획 단위 허용도 같은 종류를 덮지 않는다)
SHELL_CARD_KINDS = frozenset({"inline_code", "pipe_shell", "eval", "package_install", "schedule"})
_INSTALL_OR_SCHEDULE = frozenset({"package_install", "global_install", "schedule"})
_PUSH_RULES = frozenset({"a2_shell_push_or_send_card", "a2_push_precheck_failed_card", "a2_push_strong_tag_card",
                         "a2_push_auto_pass_off_card"})
_TAG_RULES = frozenset({"a2_strong_tag_outbound_or_secret_card", "a2_weak_tag_send_or_secret_card"})
_NETWORK_RULE = "a2_shell_network_card"
_A2_CARD_RULES = frozenset(r.name for r in A2_RULES if r.verdict is VerdictKind.CARD)

REUSED = "같은 행동 재승인"
REUSE_HINT = "이 컴퓨터에서 [허용]하면 이번 대화 동안 똑같은 행동은 다시 묻지 않습니다."


def shell_needs_card(command: str, *, shell: str, workspace: str, home: str,
                     created: frozenset[str] = frozenset()) -> bool:
    """안전 목록 밖 셸 명령 가운데 기본 모드에서 카드를 남길 것: 영향을 알 수 없음, 설치, 예약."""
    if cardfacts.opaque_shell(command) or shellrisk._opaque(command, shell):
        return True
    found = shellrisk.unvetted(command, shell=shell, workspace=workspace, home=home, created=created)
    return any(r.category in SHELL_CARD_KINDS or _runs_a_script(r.detail, shell) for r in found)


def _runs_a_script(segment: str, shell: str) -> bool:
    """해석기로 파일을 실행하는 조각(`sh setup.sh`, `python3 tidy.py`): 무엇을 할지 알 수 없다."""
    for seg in shellrisk._split(segment, shell):
        i = shellrisk._first_cmd(seg.words)
        if i < len(seg.words):
            cmd = shellrisk._base(seg.words[i])
            if cmd in ("source", ".") or cmd in shellrisk._STDIN_RUNNERS or shellrisk._PYTHON.fullmatch(cmd):
                return True
    return False


def installs_or_schedules(command: str, *, shell: str, workspace: str, home: str) -> bool:
    found = [*shellrisk.assess(command, shell=shell, workspace=workspace, home=home),
             *shellrisk.unvetted(command, shell=shell, workspace=workspace, home=home)]
    return any(r.category in _INSTALL_OR_SCHEDULE for r in found)


def push_only(matched: Iterable[str], *, outbound: bool, secret_read: bool, shell_push: bool,
              push_check: Any = None) -> bool:
    """A2가 카드로 정한 이유가 푸시·발송 규칙뿐인가. 푸시의 비밀 검사가 걸렸거나 검사하지 못했으면 아니다(유출 쪽)."""
    if push_check is not None and (push_check.secret_hits or push_check.binary or push_check.too_big):
        return False
    cards = [r for r in matched if r in _A2_CARD_RULES]
    return bool(cards) and all(
        r in _PUSH_RULES or (r in _TAG_RULES and outbound and not secret_read) or (r == _NETWORK_RULE and shell_push)
        for r in cards)


def demotion(*, mode: str, tier: modes.Tier, sentence: bool, leak: bool, a2_card: bool, push: bool,
             install: bool) -> str:
    """외부 문장·A2 때문에 뜨던 카드를 알림으로 내릴 이유 이름. 내리지 않으면 빈 글자."""
    if leak or install or tier is modes.Tier.PROTECTED or (a2_card and not push):
        return ""
    if mode == modes.AUTO:
        return "자동모드 알림(푸시·발송)" if a2_card else "자동모드 알림(외부 문장)" if sentence else ""
    if mode == modes.HIGH_ONLY and sentence and not a2_card and tier in (modes.Tier.READ, modes.Tier.MEDIUM):
        return "외부 문장·복구 가능"
    return ""


def reusable(tool: Any, *, protected: bool, leak: bool, external: bool, sensitive: bool, pushes: bool,
             a2_rules: Iterable[str], install: bool) -> bool:
    """이 카드의 [허용]을 같은 행동 재승인으로 기억해도 되는가. 삭제 도구·매번 확인 도구·정의가 바뀔 수 있는 도구는 뺀다."""
    if protected or leak or external or sensitive or pushes or install:
        return False
    if tool.name == "files_delete" or getattr(tool, "approval", "") == "each" or tool.action_class.value == "outbound":
        return False
    if callable(getattr(tool, "force_card", None)) or callable(getattr(tool, "tier_hint", None)):
        return False
    return not any(r in _A2_CARD_RULES and r != _NETWORK_RULE for r in a2_rules)


def action_key(digest: str, workspace: str) -> str:
    """도구·인자 해시에 작업 폴더를 더한다(같은 명령이라도 다른 폴더면 다른 행동)."""
    return f"{digest}\n{workspace}"
