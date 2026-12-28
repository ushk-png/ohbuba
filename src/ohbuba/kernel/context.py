"""대화별 컨텍스트(2F-54 PR 1a): 커널이 들고 있던 "대화 하나에 속한 상태"를 한 객체로 묶는다.

2F-52 조사 A표의 커널 소유 상태 중 대화별이어야 하는 것: 대화(`Session`), 실행 상태, 도구 환경(`ToolEnv`와 실행당 카운터),
일시 정지한 작업, 지금 모델·추론 강도·실행 중에 고른 다음 모델.

이 PR은 **동작을 바꾸지 않는다**: 컨텍스트는 한 개만 만들고, `Kernel`은 "활성 컨텍스트"를 통해 이전과 같은 이름
(`_session`, `_run`, `_env`, `_paused`, `_model_name`, `_reasoning`, `_pending_model`)으로 그대로 읽고 쓴다.
공유하는 것(영구 규칙, 예산, 감사, 기억, 작업카드 저장소)은 여기에 두지 않는다.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from ohbuba.kernel.session import Session

# 동시에 일할 수 있는 대화 수의 코드상 최대(설정 limits.max_concurrent_conversations의 상한, 기본값은 1). 2F-54 PR 8b
MAX_CONCURRENT_CONVERSATIONS = 2


@dataclass
class ConversationContext:
    session: Session | None
    run: Any = None  # kernel.loop._RunState | None: 지금 도는 실행
    env: Any = None  # tools.base.ToolEnv: 대화 번호, 실행당 호출 횟수(counters), 백업
    paused: Any = None  # kernel.loop._Paused | None: /재개로 이어 갈 멈춘 작업
    model_name: str = ""  # 이 대화가 쓰는 모델과 추론 강도
    reasoning: str = ""
    pending_model: tuple[str, str] | None = None  # 실행 중에 고른 값: 다음 작업부터 적용
    # 대화마다 따로 가져야 하는 실행 중 값(2F-54 PR 8a-1): 다른 대화의 값과 섞이면 안 되는 것들
    turn_origin: tuple[str | None, str | None] = ("cli", None)  # (채널, 사용자): 이번 요청이 원격에서 왔는가를 가른다
    pending_captures: list[dict[str, Any]] = field(default_factory=list)  # 이번 도구 묶음에서 찍은 화면(이 대화의 다음 메시지에만 붙는다)
    runless_call_id: int | None = None  # 실행 밖 모델 호출(/검토)이 연 기록 번호
    # 실행이 끝난 뒤에도 남는 값과 도구 묶음(2F-54 PR 8a-2): 대화마다 따로 가져야 서로 덮지 않는다
    last_run_id: int | None = None
    last_run_status: str | None = None
    last_stop: dict[str, Any] | None = None  # 방금 끝난 실행의 멈춤 기록(제안 카드가 읽고 비운다)
    last_run_warnings: tuple[str, ...] = ()
    passed_checks: list[str] = field(default_factory=list)
    intent_on: bool | None = None  # 이해 기록을 켠 대화인가(처음 볼 때 설정에서 정하고 대화 동안 고정)
    multi_item_on: bool | None = None  # 5단계(다) 여러 항목·파일 이동·예약 보조를 켠 대화인가(대화 동안 고정)
    step5c_shown: set[Any] = field(default_factory=set)  # 이 대화에서 이미 보인 제안
    step5c_carry: tuple[Any, ...] = ()  # 예약 이어하기: 다음 실행에 넘길 거절 목록
    step5c_last_denied: tuple[Any, ...] = ()  # 마지막 실행의 거절 목록(예약 실행 기록에 남긴다)
    step5c_denied: tuple[Any, ...] = ()  # 한도·일시 정지로 멈춘 실행에서 거절한 행동(이어 갈 때 넘긴다)
    ask_rules_on: bool | None = None  # 질문과 되읽기 규칙을 켠 대화인가(대화 동안 고정)
    signals: Any = None  # kernel.signal_hooks.Conversation: 방법 전환 횟수
    intent_items: Any = None  # kernel.intent.Items: 이 대화의 지금 항목
    method_lines: dict | None = None  # 방법표에서 사용자가 고친 줄(대화 동안 고정)
    methods_on: tuple[bool, bool] | None = None  # (방법표, 기어): 이 대화의 첫 확인 때 고정
    gear: int = 0  # 마지막 실행의 기어(/재개·/계속이 잇는다)
    prohibit_rules: Any = None  # list[kernel.prohibit.Rule]: 이 대화의 금지(처음 볼 때 기록 DB에서 읽는다)
    model_note: str | None = None  # 이번 응답에서 도구 호출 앞에 모델이 한 말(승인 카드에 참고로만 붙는다)
    last_patch_hash: str | None = None
    exec_sec: float = 0.0  # 직전 도구 호출의 실행 시간(승인 대기 제외)
    batch_wait: float = 0.0  # 묶음 승인 카드를 기다린 시간
    deferred: list[str] = field(default_factory=list)  # 이 턴이 끝난 뒤 실행할 말 명령
    plan_token_mark: int = 0
    cloned_dirs: list[str] = field(default_factory=list)
    memory_block: str = ""  # 이 대화의 시스템 지시에 붙인 기억 묶음
    folder_block: str = ""  # 이 대화의 시스템 지시에 붙인 접근 폴더 안내
    experience_block: str = ""  # 이 대화의 시스템 지시에 붙인 승인한 경험 메모(감독관 개선 11-2)
    app_block: str = ""  # 이 대화의 "연결된 외부 앱" 안내(도구 목록과 함께 만든다)
    skill_notes: list[str] = field(default_factory=list)
    tools: Any = None  # 이 대화의 도구 묶음(내장 + 이 대화의 사용자 도구)
    tool_defs: list[dict[str, Any]] = field(default_factory=list)
    hidden_tools: frozenset[str] = frozenset()
    skills: Any = None  # skills.runtime.SkillContext: 이 대화에서 불러온 스킬, 고른 스킬, 시스템 지시의 스킬 묶음
    context_cap: int | None = None  # 이 대화에서 사용자가 승인해 올린 맥락 상한. 없으면 설정 값(2F-54 PR 8a-3)
    ledger_key: str | None = None  # 장부(지시·결정)를 읽고 쓰는 번호. 없으면 대화 번호. /정리만 앞 대화의 번호를 이어받는다
    # 이 대화의 실행 시작·끝과 이 대화를 바꾸는 순간이 겹치지 않게 하는 잠금(2F-54 PR 3). 다른 대화의 실행은 막지 않는다
    run_lock: Any = field(default_factory=threading.RLock)


@contextlib.contextmanager
def bind_conversation(gateway: Any, kernel: Any, ctx: ConversationContext) -> Iterator[None]:
    """이 스레드가 한 동안 허브(작업 상태)와 커널(대화 컨텍스트)을 같은 대화에 함께 묶는다(2F-54 PR 8a-2).
    한쪽만 묶고 다른 쪽을 빠뜨리면 허브는 A의 승인 상한을, 커널은 B의 실행을 보는 식으로 어긋난다. 쓰는 곳은 PR 8b."""
    with gateway.use_state(ctx.session.conversation_id), kernel.use_context(ctx):
        yield
