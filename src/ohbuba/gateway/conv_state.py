"""대화별 작업 상태(2F-54 PR 1b): 허브가 "지금 도는 작업 하나"에 대해 들고 있던 값을 한 객체로 묶는다.

PR 1a의 `ConversationContext`와 짝이다. 이 PR은 **동작을 바꾸지 않는다**: 상태 객체는 한 개만 만들고, `Hub`는 이전과
같은 이름(`_task_wait`, `last_*`, `stop_requested`, `_stop_task`, `_choices`)으로 그대로 읽고 쓴다.
카드 번호로 찾는 부분(카드 중개, 카드 상태)은 옮기지 않는다. 채널 연결, 승인 모드, 진행 표시 목록도 옮기지 않는다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ohbuba.gateway.cards import TaskWait
from ohbuba.gateway.queue import MidrunNote, TaskQueue


@dataclass
class TaskState:
    task_wait: TaskWait = field(default_factory=TaskWait)  # 이 작업의 승인 대기 합계와 승인 횟수 비교(2C-3)
    choices: dict[str, dict[str, Any]] = field(default_factory=dict)  # 카드 번호 → 사용자가 고른 규칙 버튼·제외 항목(2C-4)
    last_choice: str = ""  # 마지막 카드에서 거절과 함께 고른 다른 선택지
    last_reason: str = ""  # 거절하며 적은 이유(데이터)
    last_outcome: str = ""  # 마지막 카드의 결과: approved / denied / expired
    last_skip: str = ""  # 카드를 띄우지 않고 돌려준 이유: auto / limit
    last_card_id: str = ""
    last_channel: str = ""
    last_local: bool = False  # 마지막 카드를 이 컴퓨터(터미널, 로컬 웹)에서 답했는가
    stop_requested: bool = False  # 사용자가 중지를 눌렀다
    stop_task: Any = None  # 중지를 누른 때 실행 중이던 작업(begin_task가 중지를 지울지 정한다)
    waited_sec: float = 0.0  # 승인을 기다린 시간의 누적(커널이 실행 시간 상한에서 뺀다). 대화마다 따로(2F-54 PR 8a-1)
    limit_reached: str | None = None  # 승인 대기 상한에 닿은 이유(커널이 작업을 멈춘다)
    limit_info: tuple[str, float, float, str] | None = None  # 같은 일의 기록용 값: 설정 키, 사용량, 한도, 단위
    conversation_id: str | None = None  # register_conversation이 넣는다. 없으면(기본 상태) 지금 활성 대화를 따른다
    origin: str = "cli"  # 이 대화의 작업이 온 채널
    progress_steps: list[dict[str, Any]] = field(default_factory=list)  # 이 대화의 진행 단계(2F-54 PR 8a-2)
    last_work: str = ""
    progress_started: float | None = None
    queue: TaskQueue = field(default_factory=TaskQueue)  # 이 대화의 작업 대기열(2F-54 PR 3)
    midrun: list[MidrunNote] = field(default_factory=list)  # 지금 작업 중에 온 말(개수 제한 없음)
    midrun_seq: int = 0  # 이번 작업에서 붙인 중간 말 번호
    midrun_active: bool = False  # 이 대화의 커널 작업이 중간 말을 받을 수 있는 상태인가
    midrun_changes: int = 0  # 이번 작업에서 이미 실행해 성공한 변경 수(도착 시점 스냅샷용)
    mixed_channels: set[str] = field(default_factory=set)  # 이번 작업에 말이 섞인 채널들
    mixed_remote: bool = False  # 원격 채널 말이 섞였는가(더 엄격한 규칙 적용)
    mixed_remote_web: bool = False  # 텔레그램 외 원격 채널 말이 섞였는가
    mixed_telegram: bool = False  # 텔레그램 말이 섞였는가
