"""'지금 승인 방식에서 이 호출에 카드가 뜰 일인가'를 조회만 한다(설계서 "섞인 요청 처리하기").

승인 판정이 아니다. 감사 기록, 승인 기록, 학습 횟수, 허용 장부, 백업, 알림 어느 것도 바꾸지 않고, 결과로 실행을 허용하지도
않는다. 쓰는 곳은 "이 항목을 뒤로 미룰까" 하나뿐이다.

확실한 것만 True로 본다. 외부 글 문장, 유출 판정, 푸시 사전 검사처럼 실제 검토를 해 봐야 아는 카드는 False다. 그때는
미루지 않고 전처럼 그 자리에서 카드가 뜬다.
"""

from __future__ import annotations

import os
from typing import Any

from ohbuba.safety import card_cuts, modes, shellrisk
from ohbuba.safety.actions import ActionClass, needs_individual_approval
from ohbuba.safety.approval import action_hash
from ohbuba.safety.scope import Scope, strongest, tool_scope


def would_card(gate: Any, tool: Any, args: dict[str, Any], env: Any) -> bool:
    try:
        return _would_card(gate, tool, args, env)
    except Exception:  # noqa: BLE001 - 조회가 실패하면 미루지 않는다(실제 검토가 그대로 판정한다)
        return False


def _would_card(gate: Any, tool: Any, args: dict[str, Any], env: Any) -> bool:
    from ohbuba.safety.gate import SHELL_SCOPE

    mode = gate._mode()
    if gate._allowed_scopes is not None or mode == modes.AUTO:  # 예약 실행은 미루지 않는다. 자동 모드는 카드가 없다
        return False
    name = tool.name
    if name == "files_delete":  # 휴지통으로 옮겨 카드 없이 진행한다(2F-27)
        return False
    scope = tool_scope(tool)
    protected = bool(getattr(tool, "protected_reason", None))
    dynamic = getattr(tool, "card_reason", None)
    if callable(dynamic):
        got = dynamic(args, env)
        protected = protected or bool(got and got[1])
    if needs_individual_approval(tool):
        outbound = tool.action_class is ActionClass.OUTBOUND
        scope = strongest(scope, Scope.EXTERNAL if outbound else Scope.IRREVERSIBLE)
    command_param = getattr(tool, "shell_command_param", None)
    if command_param:
        workspace, home = env.workspace.primary.as_posix(), os.path.expanduser("~")
        for risk in shellrisk.assess(str(args.get(command_param, "")), shell=gate._shell, workspace=workspace,
                                     home=home, created=frozenset()):
            scope = strongest(scope, SHELL_SCOPE.get(risk.category, Scope.UNKNOWN))
    hint = getattr(tool, "tier_hint", None)
    tier = modes.Tier(hint(args, env)) if callable(hint) else modes.tier_for(scope.value, protected_change=protected)
    origin = gate._origin_of(tool, args, env, tier)
    action = modes.decide(tier, origin.user, mode)
    forced = getattr(tool, "force_card", None)
    if action in (modes.Action.NOTICE, modes.Action.PROCEED) and callable(forced) and forced(args, env):
        action = modes.Action.CARD
    if action is not modes.Action.CARD:  # 읽기·중위험은 모두 PROCEED라 허용 규칙을 볼 필요가 없다(규칙은 그 둘만 덮는다)
        return False
    if tool.action_class is ActionClass.OUTBOUND and getattr(tool, "approval", "none") != "each" \
            and hasattr(tool, "target_key") and tool.target_key(args) in gate._trusted:
        return False  # 신뢰 대상은 카드를 생략한다
    key = card_cuts.action_key(action_hash(name, args), env.workspace.primary.as_posix())
    return not gate._decision.allow_ledger.has_approved_action(key)
