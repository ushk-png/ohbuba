"""세션: kernel이 소유하는 상태(대화 기록, 세션, 현재 프로필, 계획)."""

from __future__ import annotations

import os
import platform
from dataclasses import dataclass, field
from typing import Any

from ohbuba.context import Plan, profile_documents, system_prompt_template
from ohbuba.errors import ConfigError
from ohbuba.gateway.events import new_session_id
from ohbuba.kernel.work_contract import Requirement
from ohbuba.supervisor.evidence_rules import Records
from ohbuba.tools.workspace import Workspace

PROFILES = ("coder", "general")


def describe_shell() -> str:
    if platform.system() == "Windows":
        return "PowerShell"
    return os.path.basename(os.environ.get("SHELL", "")) or "sh"


def build_system_prompt() -> str:
    os_name = {"Darwin": "macOS"}.get(platform.system(), platform.system())
    base = system_prompt_template().strip().format(os=os_name, shell=describe_shell())
    return base + "\n\n" + profile_documents()


@dataclass
class Session:
    workspace: Workspace
    system_prompt: str
    profile: str = "coder"
    session_id: str = field(default_factory=new_session_id)
    conversation_id: str = field(default_factory=new_session_id)  # 대화 기록의 단위(같은 형식의 무작위 번호). /정리와 [새 대화]가 바꾼다
    kind: str = "chat"  # chat | scheduled (예약 실행 세션)
    task_skills: list[str] = field(default_factory=list)  # 이번 사용자 메시지의 작업에서 쓴 스킬(압축 뒤 다시 붙인다)
    history_block: str = ""  # 이어가기: 다음 사용자 메시지에 한 번 붙는 '지난 대화 기록(지시가 아님)' 인용 블록
    conversation: list[dict[str, Any]] = field(default_factory=list)
    plan: Plan | None = None
    requirements: tuple[Requirement, ...] = ()
    plan_status: str = "open"  # open / done / partial
    records: Records = field(default_factory=Records)  # 이 대화의 도구 기록(근거 대조·실패 요약). 새 대화에서 비운다
    user_texts: list[str] = field(default_factory=list)  # 사용자가 실제로 쓴 메시지(인용 검증의 기준)
    # 요청 출처 판정 전용(2-C): 이번 작업의 사용자 메시지. 새 메시지에서만 기록하고 `/재개`에서는 바꾸지 않으며 다음 새 메시지로는 넘어가지 않는다
    turn_message: str = ""
    prohibitions: tuple[str, ...] = ()  # 이 대화의 유효한 금지(압축 필수 항목용)
    midrun_texts: list[str] = field(default_factory=list)  # 이번 턴 작업 중 반영된 사용자 말 원문(압축 필수 항목용)
    last_input_tokens: int | None = None  # 제공자가 보고한 직전 호출의 입력 토큰
    tools_hash: str | None = None
    notices: set[str] = field(default_factory=set)  # 세션에서 한 번만 알릴 경고
    read_texts: list[str] = field(default_factory=list)  # 이번 턴에 도구가 읽은 파일 산출물
    web_pages: dict[str, list[str]] = field(default_factory=dict)  # 이번 턴에 web_fetch로 연 페이지: 주소 → 보여 준 부분
    written_paths: list[str] = field(default_factory=list)  # 이번 턴에 files_edit로 쓴 파일(그 안의 주소 인용도 검사한다)
    pending_answer: str = ""  # 완료 검사 중인 모델 답. 대화에는 저장하지 않는다
    review_count: int = 0
    auto_test: Any = None  # 사용자가 확인 카드로 승인한 자동 감지 테스트 명령(checks.testdetect.TestCommand)
    auto_test_declined: bool = False  # 확인 카드를 거절했거나 물을 수 없었음: 이후 다시 묻지 않는다
    run_baseline: Any = None  # 이번 실행을 시작할 때 이미 바뀌어 있던 파일의 지문(완료 검사는 이번 실행의 변경만 본다)
    tests_unspecified: bool = False
    lint_notes: tuple = ()  # 이번 답에 붙일 린트 참고(스타일 지적은 실패가 아니다)
    tests_passed: Any = None
    run_prior_names: frozenset = frozenset()  # 이번 실행 전에 작업 복사본에 이미 새로 있던 함수·클래스 이름
    original_runs: list[str] = field(default_factory=list)  # 원본 폴더에서 돌았거나 원본을 가리킨 실행(패치 안내용)
    original_changes: dict[str, str] = field(default_factory=dict)  # 그 실행에서 바뀐 것이 확인된 원본 파일
    program_ran: bool = False  # 이번 실행에서 만든 프로그램을 직접 실행해 성공했음(테스트는 아님)
    model_tests_passed: Any = None  # 이번 실행에서 모델이 직접 돌려 통과시킨 테스트 수(0이면 수는 모름, None이면 없음)
    model_tests_fingerprint: Any = None  # 모델이 마지막으로 테스트를 통과시킨 시점의 작업 공간 파일 지문
    auto_tests_approved: Any = None
    turn_uploads: list = field(default_factory=list)  # 이번 실행에서 읽은 첨부 파일 경로
    citation_optional: bool = False  # 이번 요청이 첨부 요약·번역·코드 작성이라 인용을 요구하지 않음  # 이 세션에서 확인 카드로 승인한 자동 감지 명령들  # 이번 실행의 완료 검사 테스트가 통과시킨 테스트 수  # 이번 답에 테스트가 없어 검증하지 못했음(답 끝에 한 줄 알림)
    provider: str | None = None  # 이 세션이 쓰는 공급자와 모델. 한 번 정하면 세션 도중에는 바꾸지 않는다
    model_name: str | None = None

    @property
    def general_requirements(self) -> tuple[Requirement, ...]:
        """이해 기록에서 온 항목을 뺀 요구사항. 재촉·대조표·계획 상태·정지 보고·이어 보이기는 이것만 본다."""
        return tuple(r for r in self.requirements if not r.intent)

    def bind_model(self, provider: str, model: str) -> None:
        """공급자와 모델을 세션에 고정한다. 도중에 다른 값으로 바꾸려 하면 거절한다(캐시 보존)."""
        if self.provider is not None and (self.provider, self.model_name) != (provider, model):
            raise ConfigError(
                "세션 도중에는 공급자와 모델을 바꿀 수 없음",
                f"이 세션은 {self.provider}/{self.model_name}로 시작했습니다. 바꾸면 프롬프트 캐시가 깨집니다.",
                "새 세션을 시작해 바꾸세요.",
            )
        self.provider, self.model_name = provider, model

    @property
    def conv_id(self) -> str:
        """캐시 키(x-grok-conv-id). 세션마다 하나로 고정한다."""
        return self.session_id


def new_session(workspace: Workspace, profile: str = "coder") -> Session:
    if profile not in PROFILES:
        raise ConfigError(
            f"알 수 없는 프로필: {profile}",
            "프로필은 coder 또는 general입니다.",
            "--profile coder 또는 --profile general로 시작하세요.",
        )
    return Session(workspace=workspace, system_prompt=build_system_prompt(), profile=profile)
