"""실행 하나에 속한 안전 게이트 상태(2F-54 PR 1c). 대화마다 하나씩 따로 둔다.

게이트가 실행 안에서 쌓는 값(출처 꼬리표, 밖 읽기·삭제 횟수, 계획 단위 허용, 자동 모드 고위험 수 등)이다. 대화 둘이 겹쳐 돌 때
한 대화의 꼬리표가 다른 대화로 새거나, 한쪽의 새 실행이 다른 쪽의 꼬리표를 지우면 안 되므로 대화 번호로 나눠 보관한다.
대화가 하나뿐이면(상한 1) 이전과 똑같이 동작한다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ohbuba.safety import source_tag


@dataclass
class RunState:
    run_tag: str = source_tag.NONE  # A2 5.1: 이번 실행의 출처 꼬리표(강·약)
    canary_rung: bool = False  # A2 5.5: 미끼 파일 내용 읽기 시도
    run_outside: set[str] = field(default_factory=set)  # A2 6.2: 이번 실행의 작업 공간 밖 읽기 파일
    run_outside_bytes: int = 0
    run_deletes: int = 0  # 카드 없이 통과한 삭제 수
    learn_run: dict[tuple[str, str, str, str], str] = field(default_factory=dict)  # A2 6.4: 이번 실행에 카드로 허용한 종류
    auto_pushes: list[dict[str, Any]] = field(default_factory=list)  # A2 5.2: 자동 통과한 푸시
    auto_deletes: set[str] = field(default_factory=set)  # A2 6.5: 카드 없이 통과한 삭제의 행동 해시
    plan_grant: Any = None  # 2F-13: 계획 단위 허용(메모리 전용, 실행이 끝나면 지운다)
    high_run: int = 0  # 2C-3: 이번 작업에서 자동 모드로 진행한 에이전트의 고위험 수
    high_run_msg: str | None = None
    install_ok: set[str] = field(default_factory=set)  # 자동 모드: 사용자가 설치 목록 카드에서 허용한 패키지·명령(대화 동안 유지)
    secret_read: bool = False  # 이 대화에서 비밀 경로를 읽었는가(받기 명령을 카드 없이 넘기지 않는다)
    outside_seen: bool = False  # 이 대화에서 작업 폴더 밖 파일을 읽었는가(빌드·시험·주소 받기를 카드 없이 넘기지 않는다)
    nongit_ok: bool = False  # 사용자가 이 대화에서 비git 편집 경고를 허용했는가(실행이 바뀌어도 이 대화 동안 유지)
    snapshot: Any = None  # 셸 명령 전 백업(safety.snapshot.ShellSnapshot). 대화 동안 유지
    snapshot_skip: set[str] = field(default_factory=set)
    notes: list[str] = field(default_factory=list)  # 답 본문에 붙일 안내(실행 끝에 비운다)
