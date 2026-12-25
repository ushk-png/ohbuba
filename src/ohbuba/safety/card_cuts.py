"""카드를 줄이는 판정(사용자 결정). 새 위험 분류는 만들지 않고 기존 분류의 결과만 읽는다.

- 외부 문장 카드: 기본 모드는 되돌릴 수 없는 행동에만, 자동 모드는 알림으로. 유출·설치·예약·보호 항목과
  실행 계열(셸, 사용자·앱 도구의 스크립트 실행)은 그대로 카드.
- 안전 목록 밖 셸 명령은 처음 보는 프로그램까지 카드(영향을 알 수 없음). 알림으로 내리지 않는다.
- 예약 명령은 세션 한 번 승인·허용 규칙·재승인에서 빼고 매번 묻는다.
- 같은 행동 재승인: 이 컴퓨터의 카드 [허용]으로 승인한 같은 도구·인자는 이번 대화 동안 다시 묻지 않는다.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ohbuba.safety import modes, shellrisk
from ohbuba.safety.decision import A2_RULES, VerdictKind

_INSTALL_OR_SCHEDULE = frozenset({"package_install", "global_install", "schedule"})
_PUSH_RULES = frozenset({"a2_shell_push_or_send_card", "a2_push_precheck_failed_card", "a2_push_strong_tag_card",
                         "a2_push_auto_pass_off_card"})
_TAG_RULES = frozenset({"a2_strong_tag_outbound_or_secret_card", "a2_weak_tag_send_or_secret_card"})
_NETWORK_RULE = "a2_shell_network_card"
_A2_CARD_RULES = frozenset(r.name for r in A2_RULES if r.verdict is VerdictKind.CARD)

REUSED = "같은 행동 재승인"
REUSE_HINT = "이 컴퓨터에서 [허용]하면 이번 대화 동안 똑같은 행동은 다시 묻지 않습니다."


def installs_or_schedules(command: str, *, shell: str, workspace: str, home: str) -> bool:
    found = [*shellrisk.assess(command, shell=shell, workspace=workspace, home=home),
             *shellrisk.unvetted(command, shell=shell, workspace=workspace, home=home)]
    return any(r.category in _INSTALL_OR_SCHEDULE for r in found)


def schedules(command: str, *, shell: str, _depth: int = 0) -> bool:
    """예약을 만들거나 바꾸거나 지우는 명령(crontab, at, launchctl, schtasks, systemd 타이머)이 들어 있는가.
    `sudo …`, `bash -c '…'` 안도 본다."""
    for seg in shellrisk._split(command, shell):
        words = seg.words[shellrisk._first_cmd(seg.words):]
        while words and shellrisk._base(words[0]) in shellrisk._ADMIN:
            words = words[1:]
            while words and shellrisk._is_option(words[0]):
                words = words[1:]
        if not words:
            continue
        cmd, args = shellrisk._base(words[0]), words[1:]
        low = [a.lower() for a in args]
        if shellrisk._kind(cmd, args, low, seg) == "schedule":
            return True
        if cmd in shellrisk._SHELLS and "-c" in args and _depth < 3:
            inner = args[args.index("-c") + 1:][:1]
            if inner and schedules(inner[0], shell="posix", _depth=_depth + 1):
                return True
    return False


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
             install: bool, execution: bool) -> str:
    """외부 문장·A2 때문에 뜨던 카드를 알림으로 내릴 이유 이름. 내리지 않으면 빈 글자.
    execution: 셸·스크립트를 실행하는 호출. 외부 문장이 든 실행은 되돌릴 수 있어도 카드를 남긴다."""
    if leak or install or (sentence and execution) or tier is modes.Tier.PROTECTED or (a2_card and not push):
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
