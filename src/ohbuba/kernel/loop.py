"""kernel 루프. 한 턴의 경로(지시서 3.1)를 하나로 고정해 따른다.

접수 → 미리 붙이기 → 맥락 조립 → 한도 검사 → 모델 호출·기록 → 도구 실행(순차) → 완료 검사 → 출구.
모델은 끝났다고 선언하지 못한다. 끝낼지는 완료 검사 목록과 출구가 정한다.
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ohbuba import folders, locks, prefetch, telegram_limits, workbench, worktree
from ohbuba.apps.aliases import block as build_app_block
from ohbuba.attachments.names import uploads_root
from ohbuba.checks.constraints import constraints_from
from ohbuba.checks.replay import run_cases
from ohbuba.checks.runner import TIMED_OUT_NOTE
from ohbuba.checks.runtime import (
    changed_paths,
    citation_optional_for,
    hide_upload_paths,
    local_tk_version,
    model_tests_fresh,
    run_result_files,
    snapshot_changes,
    tests_forbidden_now,
    unverified_notes,
    workspace_fingerprint,
)
from ohbuba.clock import Clock, SystemClock
from ohbuba.config import Config, ohbuba_home
from ohbuba.context import (
    TAIL_HEADER,
    Plan,
    TailState,
    assemble,
    estimate_messages_tokens,
    estimate_tokens,
)
from ohbuba.errors import (
    DISK_FULL_TEXT,
    ConversationBusy,
    ModelError,
    OhbubaError,
    ToolError,
    is_disk_full,
)
from ohbuba.fileio import write_private
from ohbuba.gateway.events import new_session_id
from ohbuba.history import HistorySettings, continuation_block, effective_retention
from ohbuba.kernel import (
    checkpoint_hooks,
    contract_hooks,
    guards,
    intent_checks,
    intent_hooks,
    knowhow_link,
    limitreview,
    meta_notice,
    methods_hooks,
    original_watch,
    prohibit_hooks,
    restore,
    result_check,
    signal_hooks,
    stall_notice,
    step5c_hooks,
    stopreason,
    stuck,
    supervisor_hooks,
    verify_status,
)
from ohbuba.kernel.compact import (
    CAPTURE_HEAD,
    REATTACH_HEAD,
    SUMMARY_HEAD,
    Compactor,
    has_skill_body,
    images_to_text,
)
from ohbuba.kernel.context import MAX_CONCURRENT_CONVERSATIONS, ConversationContext
from ohbuba.kernel.exit import (
    AUTO_SUMMARY_TITLE,
    START_LINE,
    Outcome,
    PatchInfo,
    Receipt,
    Sink,
    StatusInfo,
    finish,
    receipt_line,
)
from ohbuba.kernel.limitctl import LimitControl
from ohbuba.kernel.search_note import search_app_tools, search_note
from ohbuba.kernel.session import Session
from ohbuba.kernel.supervision import Supervision
from ohbuba.kernel.work_contract import NOTICE_HEAD, ends_with_question
from ohbuba.knowhow import inject as knowhow_inject
from ohbuba.knowhow.store import KnowhowStore
from ohbuba.ledger import Ledger
from ohbuba.memory import commands as memory_commands
from ohbuba.memory.manager import MemorySettings, manager_for
from ohbuba.memory.prefix import build_block
from ohbuba.models.base import Model, ModelRequest, SearchCall, Usage
from ohbuba.models.provider import has_builtin_search, has_model_aids, provider_of
from ohbuba.models.recovery import (
    BILLED_KINDS,
    ProviderPause,
    RecoveringModel,
    RetryPolicy,
    pause_text,
)
from ohbuba.models.repeat import was_cut
from ohbuba.observe import Observer
from ohbuba.pricing import call_cost_usd
from ohbuba.safety import canary, dryrun_block, origin, shellrisk, source_tag
from ohbuba.safety.actions import ActionClass
from ohbuba.safety.approval import Approver, Card, DenyApprover, Grant, action_hash, unanswered
from ohbuba.safety.approvallog import ApprovalLog
from ohbuba.safety.audit import AuditLog
from ohbuba.safety.backup import BackupConfig, BackupStore
from ohbuba.safety.cardfacts import CardConfig, runs_program, step_phrase
from ohbuba.safety.conversation_memory import ConversationMemory
from ohbuba.safety.gate import SECURITY_DENIED_TEXT, RequestPolicy, SafetyGate, Verdict
from ohbuba.safety.modes import AUTO, HIGH_ONLY, resolve_mode
from ohbuba.safety.provenance import Provenance
from ohbuba.safety.readonly_shell import classify_shell_command
from ohbuba.safety.rules import RulesConfig, RuleStore
from ohbuba.safety.secrets import redact
from ohbuba.safety.urlrisk import decoded
from ohbuba.sessionlog import SessionLog, project_id
from ohbuba.skills import steps as skill_steps
from ohbuba.skills.mention import mentioned as skill_mentioned
from ohbuba.skills.prompt import build_block as build_skill_block
from ohbuba.skills.review import PROPOSAL as SKILL_PROPOSAL
from ohbuba.skills.review import build_card as build_skill_card
from ohbuba.skills.review import outcome_of as skill_outcome
from ohbuba.skills.runtime import PICKED_LEAD as PICKED_SKILL_LEAD
from ohbuba.skills.runtime import SkillContext
from ohbuba.skills.store import SkillSettings, SkillStore
from ohbuba.skills.toolstore import ToolStore
from ohbuba.supervisor import improve_ledger, improve_memo
from ohbuba.supervisor.evidence_rules import Records
from ohbuba.supervisor.plan_check import NOTE_HEAD as SUPERVISOR_NOTE_HEAD
from ohbuba.supervisor.plan_check import PlanCheck
from ohbuba.tools.app_tool import build_app_tools
from ohbuba.tools.base import (
    Prepared,
    ToolEnv,
    ToolLimits,
    ToolRegistry,
    ToolResult,
    definitions_hash,
    tool_error_text,
)
from ohbuba.tools.files_read import mark_prefetched_full
from ohbuba.tools.knowhow_tool import KnowhowContext
from ohbuba.tools.screen_capture import prune_old
from ohbuba.tools.telegram_send import TelegramSendFile
from ohbuba.tools.user_tool import ToolContext, build_user_tools
from ohbuba.tools.web_fetch import normalize_url

# 완료 검사: 통과하면 None, 실패하면 모델에게 줄 실패 설명(문자열). 1~3단계의 목록은 비어 있다.
CompletionCheck = Callable[[Session], str | None]

NON_WORK_TOOLS = frozenset({"plan_set", "ledger_record"})  # 계획 도구는 "일을 시작했다"로 세지 않는다


LONG_CONTEXT_NOTE_TOKENS = 200_000  # 가격표의 긴 맥락 단가가 시작되는 크기(경고 문구용)
CONTEXT_SPIKE_MARGIN = 0.7  # 추정이 상한의 이 비율 아래면 보고값의 급증으로 본다(추정이 실제보다 낮을 수 있어 여유를 둔다)
MAINTENANCE_EVERY_SEC = 86400.0  # 하루 한 번 정리(점검 B S9)
LEAK_WINDOW = 20  # 내 컴퓨터에서 읽은 내용이 이 글자 수 이상 그대로 주소·검색어에 들어가면 경고
_URL = re.compile(r"https?://\S+")
_RESTORE = re.compile(r"/휴지통 복원 ([0-9a-f]+)")  # A2 6.5
AUTO_SUMMARY_ROWS = 10  # 자동 처리 요약 최대 줄 수


def _auto_pass_caps(raw: dict[str, Any]) -> tuple[int, int, int]:
    """설정 safety.auto_pass.*(A2 6.2): (밖 읽기 파일 수, 밖 읽기 바이트, 카드 없는 삭제 수)."""
    s = raw.get("safety") if isinstance(raw.get("safety"), dict) else {}
    a = s.get("auto_pass") if isinstance(s.get("auto_pass"), dict) else {}

    def num(key: str, default: int) -> int:
        value = a.get(key, default)
        return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else default

    return num("max_outside_files", 50), num("max_outside_mb", 10) * 1024 * 1024, num("max_deletes", 10)


def _batch_from(raw: dict[str, Any]) -> tuple[bool, int]:
    """설정 approvals.batch.*: (묶음 승인 사용, 한 묶음 최대 항목 수)."""
    a = raw.get("approvals") if isinstance(raw.get("approvals"), dict) else {}
    b = a.get("batch") if isinstance(a.get("batch"), dict) else {}
    enabled = b.get("enabled", True)
    n = b.get("max_items", 20)
    return (enabled if isinstance(enabled, bool) else True,
            n if isinstance(n, int) and not isinstance(n, bool) and 2 <= n <= 100 else 20)


def _approval_log_from(config: Any) -> ApprovalLog:
    """승인 기록(2-C): 설정 approvals.log.*를 읽는다. 켜져 있지 않으면 쓰지 않는 기록기를 돌려준다."""
    raw = (config.raw.get("approvals") or {}) if isinstance(config.raw.get("approvals"), dict) else {}
    log = raw.get("log") if isinstance(raw.get("log"), dict) else {}
    days = log.get("retention_days", 90)
    days = days if isinstance(days, int) and not isinstance(days, bool) and days > 0 else 90
    enabled = log.get("enabled", True)
    return ApprovalLog(ohbuba_home(), retention_days=days, enabled=enabled if isinstance(enabled, bool) else True)


def _own_size(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> int | None:
    """우리가 모델에 보내는 대화와 도구 정의의 추정 토큰. 알 수 없으면 None(이미지는 경로만 있어 크기를 잴 수 없다)."""
    if any(m.get("x_images") for m in messages):
        return None
    try:
        return estimate_messages_tokens(messages) + estimate_messages_tokens(tools)
    except (TypeError, ValueError):
        return None


def _progress(approver: Any, kind: str, text: str) -> None:
    fn = getattr(approver, "progress_event", None)
    if callable(fn):
        try:
            fn(kind, text)
        except Exception:
            pass


_TEST_COMMAND = re.compile(
    r"(\bpytest\b|\bunittest\b|\bnpm\s+(run\s+)?test\b|\bcargo\s+test\b|\bgo\s+test\b|\bctest\b|\bmake\s+test\b)"
)
_PASSED_COUNT = re.compile(r"(\d+)\s+passed\b")
MAJOR_TOOLS = frozenset({"files_edit", "files_delete", "shell_run", "web_fetch", "git_push", "schedule_create"})  # 대화창에 보이는 주요 작업


ACK_DEFAULT = START_LINE  # 게이트웨이가 작업을 시작할 때 보이는 기본 줄과 같은 문구
# "답변 먼저" 줄에서 아직 하지 않은 일을 했다고 보이게 하는 과거형 완료 표현(2F-4 D3). 띄어쓰기는 무시하고 본다.
ACK_DONE_PHRASES = ("저장했습니다", "수정했습니다", "고쳤습니다", "만들었습니다", "생성했습니다", "삭제했습니다",
                    "지웠습니다", "설치했습니다", "완료했습니다", "완료되었습니다", "실행했습니다", "옮겼습니다",
                    "보냈습니다", "추가했습니다")


def ack_line(text: str) -> str:
    """모델이 첫 도구 앞에 쓴 "답변 먼저" 줄. 완료 표현이 있으면 기본 줄로 바꾼다(그 줄만 본다, 본문은 검사하지 않는다)."""
    squeezed = re.sub(r"\s+", "", text)
    return ACK_DEFAULT if any(p in squeezed for p in ACK_DONE_PHRASES) else text


REPEAT_FAIL_STOP = 10  # 같은 도구·같은 인자의 실패가 연속 이만큼이면 실행을 멈춘다(사용자 결정 2026-12-29)

# 약속만 하고 끝난 턴(2F-4 D2): 좁은 휴리스틱이다. 차단하지 않고, 한 요청에 한 번만 코드가 재촉한다.
NUDGE_TEXT = "[코드가 보낸 재촉, 사용자의 요청이 아님] 말한 작업을 도구로 실제로 실행해 주세요."
PROMISE_MAX_CHARS = 200
CHECK_RETRY_HEAD = "[완료 검사 실패]"
MIDRUN_HEAD = "[작업 중 새 말]"
MIDRUN_CANCEL_TEXT = "실행하지 않음: 새 말이 왔습니다."
MIDRUN_STALE_READ_NOTE = "\n[새 말 이전에 읽은 것: 위 결과는 작업 중 새 말이 오기 전에 시작한 읽기입니다.]"
# 사용자 역할로 들어가지만 코드가 붙인 글(꼬리 상태, 재촉, 완료 검사 재시도, 작업 중 새 말). 문맥을 줄일 때 턴의 시작으로 보지 않는다.
CODE_NOTE_HEADS = (TAIL_HEADER, NUDGE_TEXT, CHECK_RETRY_HEAD, SUMMARY_HEAD, NOTICE_HEAD, SUPERVISOR_NOTE_HEAD, REATTACH_HEAD, MIDRUN_HEAD)
# 끝맺음: "-겠습니다"(만들겠습니다, 진행하겠습니다, 드리겠습니다), "-ㄹ게요"(할게요, 만들게요, 드릴게요), "진행합니다", "시작합니다".
# "-겠습니다" 가운데 일을 약속하지 않는 말(알겠습니다 등)은 뺀다.
PROMISE_ENDINGS = ("겠습니다", "진행합니다", "시작합니다")
NOT_PROMISES = ("알겠습니다", "모르겠습니다", "좋겠습니다", "감사하겠습니다", "고맙겠습니다", "되겠습니다")


def _ends_with_l_ge_yo(text: str) -> bool:
    """"-ㄹ게요": "게요" 앞 글자가 받침 ㄹ로 끝나는 한글 음절인가(할게요, 만들게요, 볼게요)."""
    if not text.endswith("게요") or len(text) < 3:
        return False
    code = ord(text[-3]) - 0xAC00
    return 0 <= code < 11172 and code % 28 == 8


def is_promise_only(text: str) -> bool:
    """짧고(200자 이하) 질문이 아니며 좁은 미래·의지 끝맺음으로 끝나는 답인가. 끝의 문장부호와 공백은 무시한다."""
    body = text.strip()
    if not body or len(body) > PROMISE_MAX_CHARS or "?" in body or "？" in body:
        return False
    tail = body.rstrip(" .!~…。\n\t")
    if tail.endswith(NOT_PROMISES):
        return False
    return tail.endswith(PROMISE_ENDINGS) or _ends_with_l_ge_yo(tail)


def _internal_tool(name: str, tool: Any) -> bool:
    """내부 도구(2F-4 D4): 사용자 작업의 결과가 아니라 모델이 자기 일을 정리하려고 쓰는 도구. 기존 등록 정보로 가른다:
    계획·장부 도구(NON_WORK_TOOLS)와 스킬 저장소의 읽기 도구(skill_store_tool이면서 READ: skill_load, skill_find).
    숨기는 것은 진행 줄뿐이고 감사 기록과 장부(tool_calls)에는 그대로 남는다."""
    return name in NON_WORK_TOOLS or (
        bool(getattr(tool, "skill_store_tool", False)) and getattr(tool, "action_class", None) is ActionClass.READ)


def _call(target: Any, method: str, text: str) -> None:
    fn = getattr(target, method, None)
    if callable(fn):
        try:
            fn(text)
        except Exception:  # noqa: BLE001 - 화면 안내 오류가 작업을 멈추지 않는다
            pass


def _url_host(url: Any) -> str:
    """진행 줄에는 주소의 도메인만 보인다(경로·쿼리에 든 개인 정보가 화면·알림에 나가지 않게)."""
    try:
        host = urlsplit(str(url)).hostname if isinstance(url, str) else None
    except ValueError:
        return ""
    return host[:60] if host else ""


def _tool_step(name: str, args: dict[str, Any]) -> str:
    """진행 줄 문구. 파일 이름과 명령 이름 정도만 넣는다(내용·비밀은 넣지 않음)."""
    path = args.get("path") if isinstance(args, dict) else None
    fname = Path(str(path)).name if isinstance(path, str) and path else ""
    if name == "files_read":
        return f"파일 읽는 중: {fname}" if fname else "파일 읽는 중"
    if name in ("files_edit",):
        return f"파일 고치는 중: {fname}" if fname else "파일 고치는 중"
    if name == "files_delete":
        return f"⚠ 파일 지우는 중: {fname}" if fname else "⚠ 파일 지우는 중"
    if name == "files_search":
        return "파일 찾는 중"
    if name == "shell_run":
        cmd = str(args.get("command", "")).strip().split()
        word = Path(cmd[0]).name if cmd else ""
        if word.startswith("rm"):
            return "⚠ 삭제 명령 실행 중"
        phrase = step_phrase(str(args.get("command", "")))
        if phrase:
            return f"{phrase} 중"
        return f"명령 실행 중: {word}" if word and word.replace("-", "").replace("_", "").isalnum() else "명령 실행 중"
    if name in ("web_fetch",):
        host = _url_host(args.get("url") if isinstance(args, dict) else None)
        return f"웹 페이지 여는 중: {host}" if host else "웹 페이지 여는 중"
    if name == "git_push":
        return "원격 저장소로 보내는 중"
    if name == "session_search":
        return "지난 대화 찾는 중"
    if name.startswith("memory"):
        return "기억 다루는 중"
    return f"{name} 실행 중"


PLAN_REVISE_GAP_TOKENS = 150_000  # 마지막 계획 저장 뒤 이만큼 작업했으면 계획 상한(plan_max_tokens)을 넘었어도 계획을 고칠 수 있다


def _prune_captures() -> None:
    try:
        prune_old()
    except OSError:
        pass


def _shown_args(raw_args: str) -> str:
    """보여 줄 인자 한 줄(한글을 \\u 표기로 두지 않는다)."""
    try:
        return json.dumps(json.loads(raw_args or "{}"), ensure_ascii=False)
    except ValueError:
        return " ".join(raw_args.split())


@dataclass
class _RunState:
    run_id: int
    started: float
    auto_deleted: list[str] = field(default_factory=list)  # A2 6.5: 카드 없이 휴지통으로 옮긴 것(복원 명령 포함 한 줄)
    auto_installs: list[str] = field(default_factory=list)  # 2F-45: 자동 모드에서 카드 없이 설치한 패키지(이름·버전)
    knowhow_shown: knowhow_inject.RunShown = field(default_factory=knowhow_inject.RunShown)  # 이번 실행에 붙인 노하우
    steps_first_answer: str | None = None  # 필수 단계 보고가 빠져 다시 부른 경우의 처음 답
    stop_noted: bool = False  # 2F-50: 멈춤 이유를 이번 실행에서 이미 기록했다(실행당 1건)
    wait_base: float = 0.0  # 시작할 때까지 쌓인 승인 대기 시간(실행 시간 상한에서 뺀다)
    calls: int = 0
    last_input_tokens: int | None = None
    slow_call: bool = False
    tool_uses: int = 0
    plan_calls: int = 0
    repeats: dict[str, int] = field(default_factory=dict)
    failed: dict[str, tuple[str, int]] = field(default_factory=dict)  # 같은 실패 차단: 호출 → (실패 지문, 횟수)
    fail_key: str = ""  # 방금 실패한 호출(도구+인자). 성공하거나 다른 호출이 오면 다시 센다
    fail_count: int = 0
    fail_note: tuple[str, str, str] = ("", "", "")  # (도구, 인자, 실패 글): 멈출 때 알린다
    failed_text: dict[str, str] = field(default_factory=dict)  # 호출 → 마지막 실패 글 앞부분(조언 근거)
    work_ok: int = 0  # 성공한 작업 도구 수(계획 도구 제외)
    step_mark: int = 0  # 마지막 단계 완료 표시 때의 work_ok
    plan_touched: bool = False
    plan_first_answer: str | None = None  # 남은 단계 때문에 다시 부른 경우의 처음 답
    stuck_calls: list[str] = field(default_factory=list)  # 이번 모델 응답에서 차단된 호출의 실패 글
    effort_raised: bool = False
    retrying_at_top: bool = False  # 실패해서 최고 강도로 다시 푸는 중
    calls_made: list[dict[str, Any]] = field(default_factory=list)  # 결과 확인 기록용(이번 실행의 도구 호출)
    done_calls: set[str] = field(default_factory=set)  # 성공한, 되풀이하면 안 될 수 있는 호출(도구+인자)
    escalated: bool = False
    reads: dict[str, list[int]] = field(default_factory=dict)  # 2F-44 C: 읽기 표지 → [횟수, 마지막으로 읽은 모델 호출 번호]
    check_failures: list[str] = field(default_factory=list)
    check_retry_base: int | None = None  # 첫 검사 실패 시점의 실행 누적 토큰. 재시도 토큰 상한은 이 값 이후 쓴 토큰과 비교한다
    warnings: list[str] = field(default_factory=list)
    retry_next: bool = False
    soft_limit_warned: bool = False
    tools_used: bool = False
    secret_read: bool = False  # 감독 6단계: 이번 실행에서 비밀 파일 읽기를 실행했다
    last_step: str = ""  # 방금 보인 진행 줄과 연달아 같은 줄이 나온 횟수("(3번째)"로 묶어 보인다)
    step_repeat: int = 1
    final_turn: bool = False  # 예약 실행이 멈추기 전에 정리 답을 한 번 받았다
    # 한도 재검토(Rev 2.3): 도구 호출 기록, 연장해 준 합계, 알림
    history: list[limitreview.Step] = field(default_factory=list)
    granted: limitreview.Granted = field(default_factory=limitreview.Granted)
    near_warned: set[str] = field(default_factory=set)
    limit_notes: list[str] = field(default_factory=list)
    command_notes: list[str] = field(default_factory=list)  # 말 명령 실행 줄(답 끝에 붙는다, Rev 2.4 N5)
    seen_results: set[str] = field(default_factory=set)
    max_passed: int = 0
    plan_done: int = 0
    receipt: Receipt = field(default_factory=Receipt)  # 실제로 실행된 쓰기·명령 도구의 결과(2F-4 D1)
    nudge_allowed: bool = True  # 약속만 한 턴 재촉(D2): 슬래시 명령이 연 실행과 재개에는 쓰지 않는다
    own_words: bool = True  # False면 이 요청 글은 어부바가 만든 것이라 금지 사항을 찾지 않는다
    nudged: bool = False  # 이 요청에서 이미 한 번 재촉했다
    nudge_next: bool = False  # 다음 모델 호출이 재촉 뒤의 호출이다(호출 기록의 용도 "nudge")
    stream_guard_fired: bool = False
    scope_nudged: bool = False
    req_check_nudged: bool = False
    stop_reason_detail: str = ""
    effort: str = ""  # 이 실행의 모델 호출에 보낼 추론 강도(시작할 때 정한다. 빈 값이면 보내지 않음)
    meta: meta_notice.State = field(default_factory=meta_notice.State)  # 하네스 묶음: 알림·반응·압축 비교
    review: checkpoint_hooks.State = field(default_factory=checkpoint_hooks.State)  # 결정 지점 점검·첫 답 검증
    executed_changes: list[str] = field(default_factory=list)  # 작업 중 새 말에 적는 "이미 실행한 변경" 목록
    mixed_remote: bool = False  # 이번 턴에 원격 채널 말이 섞였는가
    mixed_telegram: bool = False  # 이번 턴에 텔레그램 말이 섞였는가
    mixed_remote_web: bool = False  # 이번 턴에 텔레그램 외 원격 채널 말이 섞였는가
    intent: intent_hooks.State = field(default_factory=intent_hooks.State)  # 이해 기록(작업 설계서 2단계)
    prohibit: prohibit_hooks.State = field(default_factory=prohibit_hooks.State)  # 금지 사항(작업 설계서 3단계)
    step5c: step5c_hooks.State = field(default_factory=step5c_hooks.State)  # 여러 항목·파일 이동·예약 보조(5단계 다)
    checks: intent_checks.State = field(default_factory=intent_checks.State)  # 4단계 보완
    signal: signal_hooks.State = field(default_factory=signal_hooks.State)  # 신호와 전환(5단계 나)
    method: methods_hooks.State = field(default_factory=methods_hooks.State)  # 방법표·기어(작업 설계서 5단계)
    link: knowhow_link.State = field(default_factory=knowhow_link.State)  # 노하우 연결(작업 설계서 7단계)
    intent_fresh: bool = True  # /재개·/계속이 아닌 새 요청(빠진 기록 되돌림은 여기서만)
    verify: verify_status.RunTrace = field(default_factory=verify_status.RunTrace)  # 확인 상태 도구 기록(4단계)

    def warn(self, text: str) -> None:
        if text not in self.warnings:
            self.warnings.append(text)


@dataclass(frozen=True)
class _Paused:
    elapsed: float  # 정지할 때까지 쓴 실행 시간(재개해도 이 시간부터 센다)
    kind: str
    limit_kind: str | None = None  # kind가 "limit"일 때 닿은 한도(time/cost/steps)
    granted: limitreview.Granted | None = None
    history: tuple[limitreview.Step, ...] = ()
    receipt: Receipt | None = None  # 멈출 때까지의 영수증(이어 간 실행이 이어서 센다, 점검 A 낮음 5-17)
    gear3: tuple[float, float, float, float] | None = None  # 기어 3: 상한(초, $)과 쓴 양


@dataclass(frozen=True)
class _Ending:
    outcome: Outcome
    run_status: str
    text: str | None = None
    error: OhbubaError | None = None
    checks_cleared: bool = False
    unverified: bool = False  # 읽은 산출물 없이 나간 일반 프로필 답
    tools_used: bool = False  # 이번 턴에 도구(내장 검색 포함)를 한 번이라도 썼는가
    failed_check: str | None = None  # 완료 검사에 막혀 끝났을 때 그 사유(첫 줄)
    unchecked_answer: str | None = None  # 그때 모델이 낸, 검증되지 않은 답


class _Actions:
    """도구가 kernel 상태를 바꾸는 통로. 쓰기는 모두 여기(kernel)를 거친다."""

    def __init__(self, kernel: Kernel) -> None:
        self._k = kernel

    @property
    def tool_uses_this_turn(self) -> int:
        return self._k._run.tool_uses if self._k._run else 0

    @property
    def plan_calls_this_turn(self) -> int:
        return self._k._run.plan_calls if self._k._run else 0

    def step_gate(self, goal: str, steps: list[str], completed: int) -> tuple[str | None, bool]:
        """단계 순서 강제: (거절 이유, 호출 횟수 상한에서 빼는 한 단계 전진인지). 꺼져 있으면 (None, False)."""
        k = self._k
        run = k._run
        if run is None or not guards.enforcing(k._config.raw):
            return None, False
        plan = k._session.plan
        problem = guards.advance_problem(plan, steps, completed, new_work=run.work_ok > run.step_mark)
        return problem, problem is None and self.plan_matches(goal, steps) and completed > plan.completed

    def set_plan(self, goal: str, steps: list[str], completed: int, *, requirements: Any = None) -> None:
        run = self._k._run
        if run:
            enforced = guards.enforcing(self._k._config.raw)
            free = enforced and self.plan_matches(goal, steps) and completed > self._k._session.plan.completed
            if not free:
                run.plan_calls += 1
            if enforced and completed > (self._k._session.plan.completed if self._k._session.plan else 0):
                run.step_mark = run.work_ok
            run.plan_touched = True
        self._k._session.plan = Plan(goal, tuple(steps), completed)
        if self._k._run:
            self._k._plan_token_mark = self._k._observer.run_tokens(self._k._run.run_id)  # 마지막 계획 저장 시점의 실행 토큰
        if requirements is not None:
            self._k._session.requirements = tuple(requirements)
            self._k._session.plan_status = "open"
        if self._k._run:
            self._k._plan_check.on_plan(self._k._run)  # 2F-39: 설정이 꺼져 있으면 아무것도 하지 않는다

    def propose_plan_grant(self, proposal: Any) -> str:
        return contract_hooks.propose_plan_grant(self._k, proposal)

    @property
    def has_plan_or_requirements(self) -> bool:
        """이미 계획이나 요구사항 목록이 있는 세션인가(2F-24: 이런 세션의 갱신은 도구 호출 수와 상관없이 허용)."""
        s = self._k._session
        return s.plan is not None or bool(s.general_requirements)

    @property
    def requirements_count(self) -> int:
        return len(self._k._session.general_requirements)

    def intent_record(self, args: dict[str, Any]) -> str:
        return intent_hooks.record(self._k, args)

    @property
    def turn_message(self) -> str:
        return self._k._session.turn_message

    def requirements_status_text(self) -> str:
        from ohbuba.kernel.work_contract import format_requirements_table
        table = format_requirements_table(self._k._session.general_requirements, include_disclaimer=False)
        return table

    def plan_matches(self, goal: str, steps: list[str]) -> bool:
        """목표와 단계 구성이 지금 계획과 같은가(같으면 단계 상태 갱신뿐이다)."""
        plan = self._k._session.plan
        return plan is not None and plan.goal == goal and list(plan.steps) == list(steps)

    def plan_blocked_reason(self) -> str | None:
        k = self._k
        run = k._run
        if run is None:
            return None
        cap = k._config.limit("plan_max_tokens")
        used = k._observer.run_tokens(run.run_id)
        # 상한은 계획을 바로 다시 고치는 되풀이를 막는 것이다. 마지막 계획 뒤에 실제 작업이 충분히 진행됐으면(PLAN_REVISE_GAP) 고칠 수 있다
        if used > cap and used - getattr(k, "_plan_token_mark", 0) < PLAN_REVISE_GAP_TOKENS:
            return f"계획 도구의 토큰 상한({cap:,})을 넘었습니다. 계획을 더 만들지 말고 작업을 진행하세요."
        return None

    def ledger_record(self, kind: str, text: str, quote: str | None) -> str:
        k = self._k
        if kind == "decision":
            entry = k._ledger.record_decision(text)
            return f"결정을 기록했습니다(#{entry.id}, 출처: 에이전트)."
        entry = k._ledger.record_instruction(text, quote or "", k._session.user_texts)
        if entry.status == "active":
            return f"지시를 기록했습니다(#{entry.id}). 인용 구절이 사용자 메시지에서 확인됐습니다."
        if k._run:
            k._observer.record_event(k._run.run_id, "ledger_unverified", f"#{entry.id}")
        return (
            f"미확인 지시로 보류했습니다(#{entry.id}): 인용 구절이 사용자 메시지에서 확인되지 않았습니다. "
            "사용자가 확정하기 전에는 지시로 취급하지 않습니다."
        )


def _internal_error(exc: Exception) -> OhbubaError:
    return OhbubaError(
        "내부 오류로 실행이 멈춤",
        _internal_reason(exc),
        "같은 요청을 다시 보내기 전에 터미널에서 `ohbuba doctor`로 점검하세요. "
        "서비스로 켰다면 `ohbuba service logs`에 자세한 기록이 있습니다.",
    )


def _internal_reason(exc: Exception) -> str:
    """잘 알려진 예외는 사용자가 알아듣는 이유로 바꾼다(점검 B D3). 나머지는 예외 이름."""
    if is_disk_full(exc):  # SQLite의 "disk is full"도 DatabaseError라 먼저 본다(점검 B S12)
        return DISK_FULL_TEXT
    if isinstance(exc, sqlite3.DatabaseError):
        return "기록 파일(state.db)을 읽거나 쓰지 못했습니다. 손상되었을 수 있습니다."
    return type(exc).__name__


def _ctx_property(name: str, doc: str) -> property:
    """`Kernel._이름`을 활성 대화 컨텍스트의 같은 이름 칸으로 잇는다(2F-54 PR 1a, 동작 불변)."""
    def get(self: Kernel) -> Any:
        return getattr(self._active_context(), name)

    def put(self: Kernel, value: Any) -> None:
        setattr(self._active_context(), name, value)

    return property(get, put, doc=doc)


class Kernel:
    # 대화 하나에 속한 상태는 ConversationContext에 있다. 지금은 컨텍스트가 하나뿐이다(PR 1a)
    _session = _ctx_property("session", "활성 대화(Session)")
    _run = _ctx_property("run", "활성 대화의 실행 상태")
    _env = _ctx_property("env", "활성 대화의 도구 환경")
    _paused = _ctx_property("paused", "활성 대화의 멈춘 작업")
    _model_name = _ctx_property("model_name", "활성 대화의 모델")
    _reasoning = _ctx_property("reasoning", "활성 대화의 추론 강도")
    _pending_model = _ctx_property("pending_model", "활성 대화에서 실행 중에 고른 다음 모델")
    turn_origin = _ctx_property("turn_origin", "활성 대화의 요청 출처(채널, 사용자)")
    _pending_captures = _ctx_property("pending_captures", "활성 대화가 이번 묶음에서 찍은 화면")
    _runless_call_id = _ctx_property("runless_call_id", "활성 대화의 실행 밖 모델 호출 기록 번호")
    last_run_id = _ctx_property("last_run_id", "활성 대화의 last_run_id")
    last_run_status = _ctx_property("last_run_status", "활성 대화의 last_run_status")
    last_stop = _ctx_property("last_stop", "활성 대화의 last_stop")
    _last_run_warnings = _ctx_property("last_run_warnings", "활성 대화의 last_run_warnings")
    _passed_checks = _ctx_property("passed_checks", "활성 대화의 passed_checks")
    _model_note = _ctx_property("model_note", "활성 대화의 model_note")
    _last_patch_hash = _ctx_property("last_patch_hash", "활성 대화의 last_patch_hash")
    _exec_sec = _ctx_property("exec_sec", "활성 대화의 exec_sec")
    _batch_wait = _ctx_property("batch_wait", "활성 대화의 batch_wait")
    _deferred = _ctx_property("deferred", "활성 대화의 deferred")
    _plan_token_mark = _ctx_property("plan_token_mark", "활성 대화의 plan_token_mark")
    _cloned_dirs = _ctx_property("cloned_dirs", "활성 대화의 cloned_dirs")
    _memory_block = _ctx_property("memory_block", "활성 대화의 memory_block")
    _experience_block = _ctx_property("experience_block", "활성 대화의 experience_block")
    _folder_block = _ctx_property("folder_block", "활성 대화의 folder_block")
    _skill_notes = _ctx_property("skill_notes", "활성 대화의 skill_notes")
    _app_block = _ctx_property("app_block", "활성 대화의 app_block")
    _tools = _ctx_property("tools", "활성 대화의 tools")
    _tool_defs = _ctx_property("tool_defs", "활성 대화의 tool_defs")
    _hidden_tools = _ctx_property("hidden_tools", "활성 대화의 hidden_tools")
    _skills = _ctx_property("skills", "활성 대화의 스킬 상태(SkillContext)")

    @property
    def _run_lock(self) -> threading.RLock:
        """활성 대화의 실행 잠금(대화마다 따로, 2F-54 PR 3). 대화 목록을 바꾸는 구역은 `_list_lock`이 따로 막는다."""
        return self._active_context().run_lock

    @contextlib.contextmanager
    def use_context(self, ctx: ConversationContext) -> Iterator[None]:
        """이 스레드가 한 동안은 `ctx`의 대화로 일한다(2F-54 PR 8a-1). 다른 스레드는 영향이 없다. 묶지 않은 스레드는
        지금처럼 활성 컨텍스트를 쓴다. 실행 중에 이 스레드가 만드는 기록·알림·원격 판정이 자기 대화의 값을 보게 한다."""
        local = self.__dict__.setdefault("_bound", threading.local())
        before = getattr(local, "ctx", None)
        local.ctx = ctx
        try:
            yield
        finally:
            local.ctx = before

    def _active_context(self) -> ConversationContext:
        """이 스레드가 묶인 대화의 컨텍스트, 묶이지 않았으면 활성 컨텍스트."""
        bound = getattr(self.__dict__.setdefault("_bound", threading.local()), "ctx", None)
        if bound is not None:
            return bound
        ctx = self.__dict__.get("_ctx")
        if ctx is None:  # Kernel.__new__로 만든 시험용 껍데기도 같은 길을 쓴다
            ctx = self.__dict__["_ctx"] = ConversationContext(session=None)
            self.__dict__["_contexts"] = [ctx]
        return ctx

    @property
    def contexts(self) -> tuple[ConversationContext, ...]:
        """지금 있는 대화 컨텍스트들(PR 1a에서는 정확히 1개)."""
        self._active_context()
        return tuple(self.__dict__["_contexts"])

    def __init__(
        self,
        *,
        config: Config,
        model: Model,
        tools: ToolRegistry,
        observer: Observer,
        ledger: Ledger,
        sink: Sink,
        session: Session,
        audit: AuditLog,
        approver: Approver | None = None,
        clock: Clock | None = None,
        checks: list[CompletionCheck] | None = None,
        sleep: Callable[[float], None] | None = None,
        unattended: Any = None,
        skills_allowed: Any = None,
        tools_allowed: Any = None,
    ) -> None:
        self._active_context()  # 활성 컨텍스트를 먼저 만든다(아래 _session 등은 모두 이 안에 들어간다)
        self._config = config
        # 예약 실행(2B-2)의 무인 실행 정책(schedule.unattended.UnattendedApprover). None이면 사용자가 보는 대화 실행
        self._unattended = unattended
        self._paused: _Paused | None = None  # 일시 정지한 작업(/재개로 이어 감)
        self._exec_sec = 0.0  # 직전 도구 호출의 실행 시간(승인 대기 제외)
        self._batch_wait = 0.0  # 묶음 승인 카드를 기다린 시간(첫 호출에 더한다)
        self._compactor = Compactor()  # 크기 기준 자동 압축(2F-14)
        self._runless_call_id: int | None = None  # 실행(_run) 밖 모델 호출(/검토)이 연 기록 번호. 실패한 시도를 여기에 남긴다
        self._model = RecoveringModel(
            model, RetryPolicy.from_raw(config.raw), sleep=sleep or time.sleep,
            notice=self._notice, on_failed_attempt=self._record_failed, compact=self._compact_request,
        )
        self._base_tools = tools  # 내장 도구(바뀌지 않는다). 사용자 도구는 대화마다 더해 self._tools를 만든다
        self._tools = tools
        self._hidden_tools: frozenset[str] = frozenset()
        self._observer = observer
        self._ledger = ledger
        self._ledger.session_id_fn = lambda: (self._active_context().ledger_key or self._session.conversation_id) if self._session is not None else None  # 지시·결정은 대화마다(2F-54 PR 8a-2)
        self._audit = audit
        self._audit.session_id_fn = lambda: self._session.session_id if self._session is not None else None  # 감사 기록에는 지금 대화의 session_id(2F-54 PR 2)
        self._approver = approver or DenyApprover()  # 물을 수 없으면 거절이 기본
        _safety = config.raw.get("safety") if isinstance(config.raw.get("safety"), dict) else {}
        self._cloned_dirs: list[str] = []  # A2 5.1: 이번 세션에 git clone으로 만든 폴더(약한 꼬리표)
        # 읽은 글 기억은 대화별로 나눠 가진다(2F-54 PR 8a-3): 가장 최근에 쓴 몇 개 대화만 유지하고 나머지는 푼다
        self._conv_memory = ConversationMemory(lambda: self._session.conversation_id)
        self._provenance = self._conv_memory.wrap(lambda: Provenance(  # 2F-16: 파일·명령 출력은 30글자, 상용구는 겹침에서 뺀다. 웹은 12글자 그대로
            local_window=int(_safety.get("provenance_local_window", 30)),
            boilerplate=tuple(str(x) for x in (_safety.get("provenance_boilerplate") or []) if isinstance(x, str))))
        _prune_captures()  # 시작할 때도 지운다
        self._pending_captures: list[dict[str, Any]] = []  # 이번 도구 묶음에서 찍은 화면(이미지 메시지로 붙일 것)
        self._plan_token_mark = 0  # 마지막 plan_set 저장 때의 실행 토큰(계획 상한 판단용)
        self._written_hashes: dict[str, str] = {}  # 모델이 files_edit로 쓴 파일의 마지막 내용 해시(읽을 때 같으면 외부 글이 아니다)
        self._leak = self._conv_memory.wrap(lambda: Provenance(window=LEAK_WINDOW))  # 파일·셸로 읽은 내용이 주소와 검색어로 나가는지 본다
        approval_log = _approval_log_from(config)
        self._rules = RuleStore(ohbuba_home(), RulesConfig(config.raw))  # 허용 규칙(2C-4): 파일이 깨졌으면 규칙을 모두 쓰지 않는다
        self._rules.conversation_fn = lambda: self._session.conversation_id  # 이번 대화 허용 규칙을 대화별로 나눈다(2F-54 PR 1c)
        self._gate = SafetyGate(
            conversation_fn=lambda: self._session.conversation_id,
            conv_memory=self._conv_memory,
            approver=self._approver,
            audit=audit,
            provenance=self._provenance,
            leak=self._leak,
            trusted=list(config.raw.get("policy", {}).get("trusted") or []),
            delete_exempt=bool(config.raw.get("tools", {}).get("shell", {}).get("delete_exempt_session_created", True)),
            web_port=int((config.raw.get("channels", {}).get("web", {}) or {}).get("port") or 8765),
            allowed_scopes=getattr(unattended, "allowed", None) if unattended is not None else None,
            scope_exempt=NON_WORK_TOOLS,
            nongit=BackupConfig.from_raw(config.raw),
            approval_log=approval_log,
            card_cfg=CardConfig.from_raw(config.raw),
            policy=RequestPolicy.from_raw(config.raw),
            default_mode=resolve_mode(config.raw)[0],
            message_fn=lambda: self._session.turn_message,
            remote_fn=lambda: self._turn_remote(),
            channel_fn=lambda: self._turn_channel(),
            remote_web_fn=lambda: self._turn_remote_web(),
            rules=self._rules,
            batch=_batch_from(config.raw),
            telegram_limits_fn=lambda: telegram_limits.load(self.config_path),
            auto_pass_caps=_auto_pass_caps(config.raw),
        )
        self._model_note: str | None = None  # 이번 응답에서 도구 호출 앞에 모델이 한 말(카드의 "모델의 설명(참고)")
        self.config_path: Path | None = None  # 웹 실행이 --config 경로를 넣는다(설정 감시가 본다)
        self._sink = sink
        self._session = session
        self._clock = clock or SystemClock()
        self.completion_checks: list[CompletionCheck] = list(checks or [])
        self._run: _RunState | None = None
        self.last_run_id: int | None = None
        self.last_run_status: str | None = None  # 마지막 실행의 종료 상태(예약 실행 기록이 읽는다)
        self.last_stop: dict[str, Any] | None = None  # 2F-50 PR-2: 방금 끝난 실행의 멈춤 기록(코드가 남긴 것, 제안 카드의 유일한 근거)
        self._env = ToolEnv(
            workspace=session.workspace,
            limits=ToolLimits.from_config(config),
            actions=_Actions(self),
            session_id=session.session_id,
            backup=BackupStore(ohbuba_home(), session.session_id, session.workspace.original_root,
                               BackupConfig.from_raw(config.raw)),
        )
        self.history_settings = HistorySettings.from_raw(config.raw)
        self._history_index: dict[str, list[str]] = {}  # 채널 → /기록 목록의 번호별 대화 id(그 채널에 목록을 보여 준 직후에만 유효, 2F-54 PR 8a-2)
        self.conversation_origin: str | None = None  # 새 대화를 시작한 채널(웹 화면 안내용, /정리 처리 중에만 값이 있다)
        self.phone_sender: Callable[[str, bytes], None] | None = None  # 텔레그램으로 파일 보내기(웹 실행이 넣는다)
        self.conversation_listeners: list[Callable[[str, str], None]] = []  # (대화 id, 이유): 웹 화면이 비운다
        self._model_name = config.model_name  # 현재 대화가 쓰는 모델과 추론 강도(새 대화는 설정의 기본 모델로 돌아간다)
        self._reasoning = ""
        self._pending_model: tuple[str, str] | None = None  # 실행 중에 고른 값: 다음 작업부터 적용
        # 동시에 가질 수 있는 대화(컨텍스트) 수: 설정값을 코드상 최대로 자른다. 1이면 이전과 똑같이 대화 하나만 쓴다(2F-54 PR 8b)
        self._max_contexts = max(1, min(int(config.max_concurrent_conversations), MAX_CONCURRENT_CONVERSATIONS))
        # (이전 번호 또는 None, 새 번호): 첫 대화가 아닌 컨텍스트가 만들어지거나 번호를 바꿀 때. 허브가 그 대화의 작업 상태를 맞춘다
        self.conversation_id_listeners: list[Callable[[str | None, str], None]] = []
        # 그 대화에 실행 중이거나 대기 중인 작업이 있는가(허브의 대기열). 웹 실행이 넣는다. 없으면 커널의 실행만 본다
        self.conversation_working: Callable[[str], bool] = lambda cid: False
        self._list_lock = threading.RLock()  # 대화 목록·활성 대화를 바꾸는 소수 구역만 전역으로 막는다(대화 전환, 새 대화)
        self._retention_migrate: int | None = None
        self._history_notes: list[str] = []
        self._standing_warnings: tuple[str, ...] = ()  # 기능이 꺼진 채 도는 사실(기록 색인 등). /상태와 설정 패널에 계속 보인다
        self._session_log = self._open_session_log(config)
        self._maintained_at = self._clock.time()  # 하루 한 번 정리(점검 B S9). 기록 정리는 방금 _open_session_log가 했다
        self._clean_old_files()
        self._env.session_log = self._session_log
        if self._session_log is not None:
            self._session_log.title_chars = self.history_settings.title_chars
            if session.kind == "scheduled":  # 예약 세션은 만들 때 대화 목록에 '예약'으로 올린다
                self._session_log.ensure_conversation(session.conversation_id, session.session_id, "scheduled")
        self._memory = manager_for(ohbuba_home(), project_id(session.workspace.original_root),
                                   MemorySettings.from_raw(config.raw), session.session_id)
        self._memory.confirm = self._confirm_memory
        self._memory.conversation_fn = lambda: self._session.conversation_id  # "저장하지 마"와 변경 알림은 대화마다(2F-54 PR 8a-1)
        # 예약 실행은 기억 저장을 끈 채 도는 것이 정상이라 설정 알림을 결과에 붙이지 않는다
        if unattended is None and not self._memory.settings.require_evidence:
            self._memory.notify_startup("기억 설정: 증거 인용 요구(memory.require_evidence)가 꺼져 있습니다.")
        if unattended is None and self._memory.settings.save_mode != "auto":
            self._memory.notify_startup(f"기억 설정: 저장 모드가 {self._memory.settings.save_mode}입니다.")
        self._env.memory = self._memory
        self._knowhow = KnowhowContext(
            KnowhowStore(ohbuba_home(), project_id(session.workspace.original_root)),
            review=None if unattended is not None else self._review_knowhow,
            remote=lambda: self._turn_remote(), off=self._knowhow_off, **knowhow_link.tool_hooks(self))
        self._env.knowhow = self._knowhow
        self._intent_store: Any = None  # kernel.intent.Store: 처음 저장할 때 만든다
        self._prohibit_store: Any = None  # kernel.prohibit.Store: 처음 저장할 때 만든다
        self.prohibit_undos: dict[str, list[tuple[str, str | None]]] = {}  # [되돌리기]에 쓸 저장본
        self.prohibit_emit: Any = None  # 웹 화면이 연결되면 [되돌리기] 카드를 보낸다
        self.move_emit: Any = None  # 웹 화면이 연결되면 파일 이동 목록과 [중지]·[전체 되돌리기]를 보낸다
        self._verify_store: Any = None  # kernel.verify_status.VerifyStore: 처음 저장할 때 만든다
        self._base_prompt = session.system_prompt  # 기억을 붙이기 전의 시스템 지시
        self._memory_block = ""
        self._experience_block = ""
        self._folder_block = ""
        # 스킬(2-E): 예약 실행은 지정한 스킬만, 사용자 없는 실행은 초안·검토 카드가 없다
        allowed = frozenset(skills_allowed or ()) if (unattended is not None or skills_allowed is not None) else None
        self._skills = SkillContext(
            SkillStore(ohbuba_home(), SkillSettings.from_raw(config.raw), log=approval_log,
                       builtin=frozenset(tools.names)),
            allowed=allowed,
            review=None if unattended is not None else self._review_skill,
            remote=lambda: self._turn_remote(),
            message=lambda: self._session.turn_message,
            previous_answer=self._previous_answer,
            in_context=lambda name, version=None: has_skill_body(self._session.conversation, name, version),
            used=self._note_task_skill,
        )
        self._env.skills = self._skills
        # 사용자 도구(2-E 도구): 예약 실행은 지정한 도구만(schedule_ok인 것만), 해시가 바뀌면 그 도구의 허용 규칙을 지운다
        tool_allowed = frozenset(tools_allowed or ()) if (unattended is not None or tools_allowed is not None) else None
        self._user_tools = ToolContext(
            ToolStore(ohbuba_home(), SkillSettings.from_raw(config.raw), log=approval_log, builtin=frozenset(tools.names),
                      on_hash_change=lambda name: self._rules.drop_tool("user_" + name)),
            allowed=tool_allowed,
            unattended=unattended is not None,
            log=approval_log,
            remote=lambda: self._turn_remote(),
            review=None if unattended is not None else self._review_tool,
            message=lambda: self._session.turn_message,
        )
        self._env.user_tools = self._user_tools
        # 외부 앱: 예약 실행에서는 쓰지 않는다. 릴레이는 앱을 띄울 때만(설정이 켜져 있을 때) 연다
        from ohbuba.apps.runtime import AppContext, AppSettings
        from ohbuba.apps.store import AppStore

        self._apps = AppContext(AppStore(ohbuba_home()), AppSettings.from_raw(config.raw), backend=self._relay_backend,
                                coding_backend=self._relay_coding_backend,
                                default_model=lambda: self._config.model_name, remote=lambda: self._turn_remote(),
                                channel=lambda: str(self.turn_origin[0] or "cli")
                                + (":web-remote" if self.turn_origin[1] == "web-remote" else ""),
                                message=lambda: self._session.turn_message, defer=self.defer_command,
                                unattended=unattended is not None, log=approval_log, builtin=frozenset(tools.names))
        self._env.apps = self._apps
        self._skills.app_state = self._apps.state_word
        self._refresh_skill_block()
        self._load_memory_prefix()
        self._prefix_notes = [*self._history_notes, *self._prefix_notes, *self._restart_notes()]  # 보관 기간 정리·재시작 복원 알림도 첫 응답에 한 번 붙는다
        self._env.user_texts = session.user_texts
        self._tool_defs: list[dict[str, Any]] = []
        self._rebuild_tools()  # 세션(대화) 중에 바뀌면 오류로 처리한다
        self._last_patch_hash: str | None = None
        self._last_run_warnings: tuple[str, ...] = ()
        self._passed_checks: list[str] = []
        self._limits = LimitControl(self)
        self._plan_check = PlanCheck(self)
        self._supervision = Supervision(self)  # 점검·검토 호출을 뒤에서 돌린다
        self.turn_origin: tuple[str | None, str | None] = ("cli", None)  # (채널, 사용자). 말 명령이 원격 규칙을 따르려고 읽는다
        self._deferred: list[str] = []  # 이 턴이 끝난 뒤 실행할 말 명령(슬래시 한 줄)
        command_tool = tools.get("ohbuba_command")
        if command_tool is not None and hasattr(command_tool, "bind"):
            command_tool.bind(self)

    @property
    def paused_kind(self) -> str | None:
        """마지막 실행이 공급자 문제로 일시 정지했으면 그 원인(예약 실행이 전체 정지에 쓴다)."""
        return self._paused.kind if self._paused is not None else None

    @property
    def config(self) -> Config:
        return self._config

    @property
    def clock(self) -> Clock:
        return self._clock

    def _turn_remote(self) -> bool:
        """이번 요청(또는 작업 중 섞인 말)이 원격 채널(Telegram, 원격 웹)에서 왔는가."""
        channel, user = self.turn_origin
        run = self._run
        return (channel not in (None, "cli", "web") or user == "web-remote"
                or (run is not None and run.mixed_remote))

    def _turn_telegram(self) -> bool:
        channel, _ = self.turn_origin
        run = self._run
        return channel == "telegram" or (run is not None and run.mixed_telegram)

    def _turn_channel(self) -> str:
        return "telegram" if self._turn_telegram() else str(self.turn_origin[0] or "cli")

    def _turn_remote_web(self) -> bool:
        channel, user = self.turn_origin
        run = self._run
        is_rw = (channel not in (None, "cli", "web", "telegram") or user == "web-remote")
        return is_rw or (run is not None and run.mixed_remote_web)

    def tool(self, name: str) -> Any:
        """등록된 도구(없으면 None). /예약 만들기가 schedule_create의 만든 경로를 정할 때 쓴다."""
        return self._tools.get(name)

    def ask_user(self, card: Card) -> bool:
        """명령이 사용자 확인 카드를 띄울 때(예: /예약 수정의 지시문 변경). 승인자가 없으면 거절."""
        return bool(self._approver.ask(card))

    @property
    def ledger(self) -> Ledger:
        return self._ledger

    @property
    def profile(self) -> str:
        return self._session.profile

    # ------------------------------------------------------------ 한 턴
    def resume(self) -> str:
        """일시 정지한 작업을 이어 간다. 정지 시간은 실행 시간 상한에서 뺀다."""
        paused = self._paused
        if paused is None:
            return "이어 갈 일시 정지된 작업이 없습니다."
        if paused.kind == "limit":
            return "한도로 멈춘 작업은 `/계속`으로 이어 갑니다."
        self.handle("", resume=paused)
        return ""

    def resume_command(self) -> str | None:
        """멈춘 작업을 이어 갈 명령. 한도로 멈췄으면 `/계속`, 그 밖의 일시 정지는 `/재개`, 멈춘 작업이 없으면 None."""
        paused = self._paused
        if paused is None:
            return "/계속" if step5c_hooks.stored(self) else None
        return "/계속" if paused.kind == "limit" else "/재개"

    def continue_after_limit(self) -> str:
        """한도로 멈춘 작업을 사용자의 명시적 결정으로 이어 간다(Rev 2.3 W4). 수준 규칙과 상관없이 기본 한도만큼 더 준다.
        단 상위 시간 한도와 하루 예산은 넘지 못한다. 이어 갈 수 없으면 이유를 돌려주고 멈춘 채로 둔다."""
        paused = self._paused
        if paused is None and step5c_hooks.stored(self):  # 다시 켠 뒤 등: 저장해 둔 남은 항목을 새 실행으로 잇는다
            if self._spent_today() is not None and self._spent_today() >= self._config.daily_usd:
                return "하루 예산에 닿아 이어 갈 수 없습니다."
            self.handle(step5c_hooks.CONTINUE_MESSAGE)
            return ""
        if paused is None or paused.kind != "limit" or paused.limit_kind is None or paused.granted is None:
            return "이어 갈 한도 중단 작업이 없습니다."
        if paused.gear3 is not None:  # 기어 3: 시작 때의 상한만큼 한 번 더. 하루 예산과 상위 시간 한도는 그대로
            if self._spent_today() is not None and self._spent_today() >= self._config.daily_usd:
                return "하루 예산에 닿아 이어 갈 수 없습니다."
            if 0 < self._limits.grace.hard_max_sec <= paused.elapsed:
                return "상위 시간 한도에 닿아 이어 갈 수 없습니다. 설정에서 상위 한도를 올린 뒤 다시 시도하세요."
            self.handle("", resume=dataclasses.replace(paused, limit_kind=None, gear3=(*paused.gear3[:2], 0.0, 0.0)))
            return ""
        ctl, kind = self._limits, paused.limit_kind
        base = ctl.base(kind) or 0.0
        if self._spent_today() is not None and self._spent_today() >= self._config.daily_usd:
            return "하루 예산에 닿아 이어 갈 수 없습니다."
        room = limitreview.hard_room(kind, ctl.grace, base, paused.granted, ctl.ceiling(kind))
        amount = min(base, room)
        if amount <= 0:
            return f"상위 한도에 닿아 {limitreview.KIND_NAMES[kind]} 한도를 더 늘릴 수 없습니다. 설정에서 상위 한도를 올린 뒤 다시 시도하세요."
        granted = dataclasses.replace(paused.granted)
        granted.add(kind, amount)
        self.handle("", resume=dataclasses.replace(paused, granted=granted, limit_kind=None))
        return ""

    def _notice(self, text: str) -> None:
        if self._run is not None:
            self._run.warn(text)

    def _record_failed(self, request: ModelRequest, exc: ModelError, attempt: int) -> None:
        """실패한 시도를 장부에 한 줄 남긴다(상태와 시도 번호만, 오류 원문은 남기지 않는다).
        서버가 처리했을 수 있는 실패(5xx, 시간 초과)는 이전처럼 입력 토큰을 추정해 일일 예산에 합산한다."""
        run_id = self._run.run_id if self._run is not None else self._runless_call_id
        if run_id is None:
            return
        kind = getattr(exc, "kind", "error")
        http = getattr(exc, "status", None)
        status = kind if http is None else f"{kind}:{http}"
        if kind not in BILLED_KINDS:
            self._observer.record_call(
                run_id=run_id, session_id=self._session.session_id, conv_id=request.conv_id,
                purpose="failed_unbilled", model=request.model, started_at=self._clock.time(), latency_sec=0.0,
                usage=Usage(), tool_calls=0, slow=False, status=status, attempt=attempt,
            )
            return
        tokens = estimate_messages_tokens(request.messages) + estimate_tokens(
            json.dumps(request.tools, ensure_ascii=False))  # 도구 정의도 입력에 들어간다(점검 B C9)
        table = self._config.price_table(request.model)
        cost = None if table is None else call_cost_usd(tokens, 0, 0, table)
        self._observer.record_call(
            run_id=run_id, session_id=self._session.session_id, conv_id=request.conv_id, purpose="failed",
            model=request.model, started_at=self._clock.time(), latency_sec=0.0,
            usage=Usage(input_tokens=tokens, output_tokens=0, cached_tokens=0), tool_calls=0, slow=False,
            cost_usd=cost, status=status, attempt=attempt,
        )

    @staticmethod
    def _compact_request(request: ModelRequest) -> ModelRequest | None:
        """문맥 초과 때: 시스템 지시와 이번 턴(사용자가 마지막으로 쓴 메시지부터)만 남긴다.

        꼬리 상태·재촉처럼 코드가 사용자 역할로 붙인 글은 턴의 시작이 아니다(그걸 시작으로 보면 사용자 요청이 빠진다)."""
        msgs = request.messages
        last_user = max((i for i, m in enumerate(msgs) if m.get("role") == "user"
                         and not str(m.get("content") or "").startswith(CODE_NOTE_HEADS)), default=None)
        if last_user is None:
            return None
        kept = [m for m in msgs[:last_user] if m.get("role") == "system"] + msgs[last_user:]
        if len(kept) >= len(msgs):
            return None
        return replace(request, messages=kept)

    def _pause(self, run: _RunState, exc: ProviderPause) -> _Ending:
        self._paused = _Paused(elapsed=self._elapsed(run), kind=exc.kind, receipt=run.receipt,
                               gear3=methods_hooks.paused_gear3(self, run))
        _progress(self._approver, "paused", "일시 정지됨(" + str(exc.what)[:60] + "), /재개|" + str(exc.kind))
        self._observer.record_event(run.run_id, "paused", f"{exc.kind}: {exc.what}")
        self._note_stop(run, "paused", "provider.on_quota_exhausted" if exc.kind == "quota" else None, cause=str(exc.kind))
        self._save_snapshot()
        return _Ending("paused", "paused", text=pause_text(exc))

    def paused_conversations(self) -> list[restore.PausedConversation]:
        """재시작 전에 멈춘 채 끝난 대화들(정지 사본 파일 + 마지막 실행이 정지). 읽기만 한다."""
        log = self._session_log
        try:
            return restore.scan(ohbuba_home() / "paused", self._observer.last_run_status,
                                log.conversation if log is not None else (lambda cid: None))
        except Exception:  # noqa: BLE001 - 안내를 못 만들어도 시작은 막지 않는다
            return []

    def _restart_notes(self) -> list[str]:
        return restore.notice(self.paused_conversations())

    def _save_snapshot(self) -> None:
        """정지 시점의 대화를 파일에 남긴다(턴 경계라 대화는 끝난 도구 결과까지 일관된다)."""
        session = self._session
        try:
            path = restore.snapshot_path(ohbuba_home() / "paused", session.session_id, session.conversation_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            plan = dataclasses.asdict(session.plan) if session.plan is not None and dataclasses.is_dataclass(session.plan) else None
            text = json.dumps({"conversation_id": session.conversation_id, "conversation": session.conversation,
                               "plan": plan}, ensure_ascii=False)
            write_private(path, text)  # 대화 원문이라 소유자만(점검 B S2)
        except (OSError, TypeError, ValueError):
            pass  # 저장하지 못해도 메모리의 대화로 이어 갈 수 있다

    def _daily_maintenance(self) -> None:
        """서비스를 며칠씩 켜 두어도 '며칠 뒤 지움' 약속이 지켜지게 하루에 한 번 정리한다(점검 B S9)."""
        if self._clock.time() - self._maintained_at < MAINTENANCE_EVERY_SEC:
            return
        self._maintained_at = self._clock.time()
        if self._session_log is not None:
            try:
                days, _migrate = effective_retention(self._config.raw)
                notes = self._session_log.maintain(trash_days=self.history_settings.trash_days, retention_days=days)
                self._prefix_notes = [*getattr(self, "_prefix_notes", []), *notes]
            except Exception:  # noqa: BLE001 - 정리는 본 작업을 막지 않는다
                pass
        self._clean_old_files()

    def _clean_old_files(self) -> None:
        """보관 기간이 지난 비git 편집 백업과 첨부를 지운다. 지운 백업 목록은 운영 로그에 남긴다."""
        from ohbuba.attachments.store import cleanup as cleanup_uploads
        from ohbuba.safety import backup

        raw = self._config.raw
        try:
            days = int(raw.get("safety", {}).get("backup_retention_days", 7))
            removed = backup.cleanup(ohbuba_home(), days)
            if removed:
                logging.getLogger("ohbuba").info("오래된 비git 편집 백업 삭제(%d일 초과): %s", days, ", ".join(removed))
            cleanup_uploads(int(raw.get("attachments", {}).get("keep_days", 30)))
        except (OSError, ValueError, TypeError):
            pass

    def _open_session_log(self, config: Config) -> SessionLog | None:
        """세션 기록 색인. 열지 못해도 본 작업은 계속한다(fail-open). 보관 기간이 지난 대화는 휴지통을 거쳐 정리한다."""
        if not config.raw["memory"]["session_index"]:
            return None
        try:
            log = SessionLog(ohbuba_home() / "state.db")
            days, migrate = effective_retention(config.raw)
            self._retention_migrate = migrate
            self._history_notes = log.maintain(trash_days=self.history_settings.trash_days, retention_days=days)
            return log
        except Exception as exc:  # noqa: BLE001 - 보조 장치는 어떤 이유로든 본 작업을 막지 않는다
            logging.getLogger("ohbuba").warning("대화 기록(state.db)을 열지 못해 기록과 지난 대화 검색을 끕니다: %s",
                                                type(exc).__name__)
            self._standing_warnings = ("대화 기록을 열지 못해 꺼져 있습니다(state.db). `ohbuba doctor`로 확인하세요",)
            return None

    # ------------------------------------------------------------ 대화(기록의 단위)
    @property
    def conversation_id(self) -> str:
        return self._session.conversation_id

    def conversation_title(self, cid: str) -> str:
        """대화 제목(없으면 빈 문자열). 카드·알림의 대화 표시에 쓴다."""
        log = self._session_log
        conv = log.conversation(cid) if log is not None else None
        title = str(conv["title"]) if conv else ""
        return "" if title == "(제목 없음)" else title

    def is_busy(self) -> bool:
        return self._run is not None

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def reasoning_effort(self) -> str:
        return self._reasoning

    @property
    def pending_model(self) -> tuple[str, str] | None:
        return self._pending_model

    def choose_model(self, model: str, effort: str = "") -> str:
        """현재 대화의 모델과 추론 강도를 정한다(목록에 없는 값은 거부). 실행 중이면 다음 작업부터 적용한다.

        돌려주는 값: "applied" 또는 "pending". 새 대화는 설정의 기본 모델로 돌아간다."""
        from ohbuba.models.provider import check_model_choice

        problem = check_model_choice(self._provider, model, effort)  # 대화 도중에는 같은 공급자 안에서만 고른다
        if problem is not None:
            raise ValueError(problem)
        if self.is_busy():
            self._pending_model = (model, effort)
            return "pending"
        self._apply_model(model, effort)
        return "applied"

    def _call_effort(self) -> str:
        """지금 대화의 모델 호출에 보낼 추론 강도. 고른 값이 없으면 예약 실행만 시작값을 보낸다(대화는 공급자 기본)."""
        from ohbuba.models.provider import effective_effort

        start = self._config.reasoning_scheduled if self._session.kind == "scheduled" else ""
        return effective_effort(self._provider, self._model_name, self._reasoning, start=start)

    def _apply_model(self, model: str, effort: str) -> None:
        self._model_name, self._reasoning, self._pending_model = model, effort, None
        self._session.model_name = model  # 사용자가 직접 고른 전환이라 bind_model의 고정을 거치지 않는다
        self._session.provider = provider_of(model, self._config.provider)

    @property
    def _provider(self) -> str:
        """지금 대화의 공급자. 진행 중인 대화는 설정을 바꿔도 그대로다."""
        return provider_of(self._model_name, self._config.provider)

    def use_default_model(self) -> bool:
        """아직 아무 말도 하지 않은 대화는 설정의 기본 모델로 바로 바꾼다. 진행 중인 대화는 두고 False."""
        if self.is_busy() or any(m.get("role") != "system" for m in self._session.conversation):
            return False
        before = self._provider
        self._apply_model(self._config.model_name, "")
        if self._provider != before:  # 공급자가 바뀌면 도구 목록과 지시문도 그 공급자에 맞춘다
            intent_hooks.new_conversation(self)
            self._rebuild_tools()
        return True

    def _rebuild_tools(self) -> None:
        """대화를 시작할 때 모델에게 갈 도구 목록을 고정한다: 내장 도구 + 켜져 있고 해시가 맞는 사용자 도구.

        `skills.tools_enabled`가 꺼져 있으면 사용자 도구와 도구 초안 도구를 넣지 않는다. 말 명령이 처음부터 꺼져 있으면
        ohbuba_command도 뺀다. 대화 중에 끄거나 해시가 바뀐 도구는 목록에 남아도 호출할 때 실행하지 않는다."""
        user = [*build_user_tools(self._user_tools), *build_app_tools(self._apps)]
        if self._active_context() is self.channel_contexts.get("telegram"):
            user.append(TelegramSendFile(lambda: self.phone_sender))  # 켜져 있는지는 게이트가 부를 때마다 본다
        self._tools = self._base_tools.with_extra(user) if user else self._base_tools
        hidden: set[str] = set()
        if not bool(self._config.raw.get("commands", {}).get("natural_language", True)):
            hidden.add("ohbuba_command")
        if not self._user_tools.enabled() or self._user_tools.review is None:
            hidden.add("tool_draft_write")
        if not self._apps.settings.enabled or self._apps.unattended:  # 외부 앱 초안: 기능이 꺼졌거나 예약 실행이면 보이지 않는다
            hidden.add("app_draft_write")
        if not self._skills.find_on:  # skill_find는 대화 시작 때 스킬이 find_threshold를 넘을 때만 보인다(대화 중 고정)
            hidden.add("skill_find")
        if self._knowhow.review is None or not self._memory.settings.enabled:
            hidden.add("knowhow_draft_write")
        if not intent_hooks.enabled(self):
            hidden.add(intent_hooks.TOOL_NAME)
        if not step5c_hooks.enabled(self):
            hidden.add(step5c_hooks.TOOL_NAME)
        self._hidden_tools = frozenset(hidden)
        self._tool_defs = self._visible_defs()
        self._session.tools_hash = definitions_hash(self._tool_defs)
        search = search_note(self._provider, self._config.web_search_enabled, search_app_tools(self._apps))  # 공급자 선언에 맞춘 검색 안내
        self._app_block = "\n\n".join(x for x in (build_app_block(self._apps), search) if x)  # 도구 목록과 같은 때에만 다시 만든다
        self._compose_prompt()

    def _visible_defs(self) -> list[dict[str, Any]]:
        return [d for d in self._tools.definitions() if d["function"]["name"] not in self._hidden_tools]

    def user_tools(self) -> ToolContext:
        return self._user_tools

    def apps(self) -> Any:
        """외부 앱 실행 상태(apps.runtime.AppContext)."""
        return self._apps

    def ask_review_card(self, card: Card) -> tuple[str, set[str]]:
        """이 컴퓨터에서만 승인되는 검토 카드(외부 앱 설치·도구 검토)를 띄우고 (결과, 체크한 상자)를 돌려준다."""
        approved = bool(self._approver.ask(card))
        outcome, _ = skill_outcome(self._approver, approved)
        take = getattr(self._approver, "take_choice", None)
        choice = take(getattr(self._approver, "last_card_id", "")) if callable(take) else None
        checks = set((choice or {}).get("checks") or ()) | set(getattr(self._approver, "last_checks", ()) or ())
        return outcome, checks

    def drop_app_rules(self, names: list[str]) -> None:
        """외부 앱을 다시 설치·검토·삭제하면 그 앱 도구의 허용 규칙을 지운다."""
        for name in names:
            if name:
                self._rules.drop_tool(name)

    def _relay_backend(self, app: str, model: str, messages: list[dict[str, str]], max_tokens: int | None,
                       temperature: float | None, timeout: float) -> Any:
        """릴레이가 부르는 어부바 모델 호출. 로그인 정보는 이 프로세스 밖으로 나가지 않는다. 비용은 하루 합계에 넣는다."""
        from ohbuba.apps.relay import RelayAnswer

        response = self._relay_complete(app, model, list(messages), [], timeout)
        usage = response.usage
        return RelayAnswer(response.text or "", int(usage.input_tokens or 0), int(usage.output_tokens or 0))

    def _relay_coding_backend(self, app: str, model: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]],
                              max_tokens: int | None, temperature: float | None, timeout: float) -> Any:
        """코딩 에이전트 키의 모델 호출: 도구 정의와 도구 호출을 함께 주고받는다(내장 웹 검색은 켜지 않는다)."""
        from ohbuba.apps.relay import DailyBudgetStop, RelayAnswer

        spent = self._spent_today()  # 가격표가 없으면 본체처럼 상한을 적용하지 않는다
        if spent is not None and spent >= self._config.daily_usd:
            raise DailyBudgetStop(f"오늘 환산 비용 ${spent:.2f}이 하루 상한 ${self._config.daily_usd:.2f} 이상입니다(budget.daily_usd)")
        response = self._relay_complete(app, model, messages, tools, timeout)
        usage = response.usage
        return RelayAnswer(response.text or "", int(usage.input_tokens or 0), int(usage.output_tokens or 0),
                           tool_calls=tuple(response.tool_calls), reasoning=tuple(response.reasoning_items))

    def _relay_complete(self, app: str, model: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]],
                        timeout: float) -> Any:
        session = self._session
        run_id = self._observer.start_run(session.session_id)
        wall_start, mono_start = self._clock.time(), self._clock.monotonic()
        try:
            response = self._model.complete(ModelRequest(
                messages=messages, tools=tools, conv_id=f"relay-{app}", model=model, purpose="relay", timeout_sec=timeout))
        except (ModelError, ProviderPause) as exc:
            self._observer.end_run(run_id, "model_error")
            if "timeout" in type(exc).__name__.lower() or "시간" in str(exc):
                raise TimeoutError(str(exc)) from exc
            raise
        usage = response.usage
        table = self._config.price_table(model)
        cost = None if table is None else call_cost_usd(
            usage.input_tokens, usage.cached_tokens, usage.output_tokens, table,
            search_calls=usage.search_calls, search_usd_per_call=self._config.search_usd_per_call)
        self._observer.record_call(
            run_id=run_id, session_id=session.session_id, conv_id=f"relay-{app}", purpose="relay", model=model,
            started_at=wall_start, latency_sec=self._clock.monotonic() - mono_start, usage=usage,
            tool_calls=len(response.tool_calls), slow=False, cost_usd=cost)
        self._observer.end_run(run_id, "relay")
        return response

    def schedule_tool_info(self, names: list[str]) -> dict[str, Any]:
        """예약 실행 기록용: 지정한 도구 중 목록에 넣은 것과 버전, 못 넣은 것과 이유."""
        if not names:
            return {}
        ctx = self._user_tools
        used, skipped = [], []
        for name in names:
            item = ctx.store.entry(name)
            meta = ctx.store.read_meta(name) if item is not None else None
            if name in ctx.listed and item is not None:
                used.append(f"{name} v{item.get('version')}")
            elif not ctx.enabled():
                skipped.append(f"{name}(도구 꺼짐)")
            elif item is None:
                skipped.append(f"{name}(없음)")
            elif item.get("status") == "mismatch":
                skipped.append(f"{name}(승인 내용과 다름)")
            elif not item.get("enabled"):
                skipped.append(f"{name}(꺼짐)")
            elif meta is not None and not meta.schedule_ok and not ctx.store.settings.tools_schedule_any:
                skipped.append(f"{name}(예약 허용 아님)")
            else:
                skipped.append(f"{name}(목록에 넣지 못함)")
        out: dict[str, Any] = {"tools": used}
        if skipped:
            out["tools_skipped"] = skipped
        return out

    def start_tool_create(self, description: str) -> str:
        """`/도구 만들기 <설명>`: 사용자가 요청한 만들기. 모델이 tool_draft_write로 초안을 쓰고 이 컴퓨터에 검토 카드가 뜬다."""
        self.handle(f"도구를 만들어 주세요. tool_draft_write로 초안을 쓰세요. 설명: {description}", nudge=False)
        return ""

    def review_tool(self, target: str = "") -> str:
        """`/도구 검토 [초안ID|이름]`: 검토 대기 초안이나 승인 뒤 바뀐 도구를 로컬 검토 카드로 연다."""
        from ohbuba.skills.review import build_tool_card

        store = self._user_tools.store
        target = target.strip()
        draft = store.draft(target) if target else None
        if draft is None and target and store.entry(target) is not None:
            draft = store.rereview_draft(target)
        if draft is None and not target:
            drafts = store.drafts()
            if len(drafts) == 1:
                draft = drafts[0]
            elif drafts:
                return "검토할 초안을 고르세요: " + ", ".join(f"{d.id}({d.meta.get('name') or '?'})" for d in drafts)
            else:
                return "검토 대기 도구 초안이 없습니다."
        if draft is None:
            return f"`{target}`이라는 도구 초안이나 도구가 없습니다."
        checked = store.check(draft)
        if checked["problems"]:
            store.remove_draft(draft.id)
            return "초안이 코드 검사를 통과하지 못해 지웠습니다: " + "; ".join(checked["problems"])
        card = build_tool_card(draft, checked, requested=bool(draft.meta.get("requested")), settings=store.settings)
        outcome, reason = self._review_tool(card, draft)
        name = checked["meta"].name
        return {
            "approved": f"도구 `{name}`을(를) 승인했습니다. 모델의 도구 목록에는 다음 새 대화부터 보입니다.",
            "changes": f"수정 요청을 남기고 초안을 지웠습니다. 이유: {reason}",
            "rejected": f"도구 `{name}` 초안을 거절해 지웠습니다.",
        }.get(outcome, f"도구 `{name}` 초안은 검토 대기로 남아 있습니다.")

    def drop_tool_rules(self, name: str) -> None:
        """도구를 지우거나 버전이 바뀌면 그 도구의 허용 규칙을 지운다."""
        self._rules.drop_tool(f"user_{name}")

    def _review_tool(self, card: Card, draft: Any) -> tuple[str, str]:
        """도구 검토 카드를 이 컴퓨터에 띄운다. 이 컴퓨터에서 사용자가 승인해야 활성화한다(자동 모드도 대신 못 한다)."""
        store = self._user_tools.store
        approved = bool(self._approver.ask(card))
        outcome, reason = skill_outcome(self._approver, approved)
        channel = getattr(self._approver, "last_channel", "") or "local"
        take = getattr(self._approver, "take_choice", None)
        choice = take(getattr(self._approver, "last_card_id", "")) if callable(take) else None
        checks = set((choice or {}).get("checks") or ()) | set(getattr(self._approver, "last_checks", ()) or ())
        if outcome == "approved":
            try:
                store.approve(draft.id, channel=channel, read_confirmed="read" in checks)
            except ToolError as exc:
                return "pending", exc.why
        elif outcome in ("changes", "rejected"):
            if outcome == "changes":
                store._log("changes", draft.meta.get("name", "?"), "-", card.args.get("hash", ""), "수정 요청", channel)
                store.remove_draft(draft.id)
            else:
                store.reject(draft.id, channel=channel)
        return outcome, reason

    def _live_context(self, cid: str) -> ConversationContext | None:
        for ctx in self.contexts:
            if ctx.session is not None and ctx.session.conversation_id == cid:
                return ctx
        return None

    def context_for(self, cid: str) -> ConversationContext | None:
        """그 대화 번호의 컨텍스트(실행 중이거나 열려 있는 것). 없으면 None."""
        return self._live_context(cid)

    def _new_context(self) -> ConversationContext:
        """다른 대화가 실행 중일 때 새 대화가 쓸 빈 컨텍스트를 만든다(2F-54 PR 8b). 작업 폴더 상태(worktree)와 백업, 도구 환경은
        이 대화만의 것이고, 기억·스킬·사용자 도구·기록 색인은 프로세스 하나를 같이 쓴다."""
        base = self._session
        ws = base.workspace
        ws2 = type(ws)(list(ws._origin), fs=ws.fs, git=ws.git)
        session = Session(workspace=ws2, system_prompt=self._base_prompt, profile=base.profile, kind="chat")
        session.bind_model(self._config.provider, self._config.model_name)
        env = ToolEnv(
            workspace=ws2, limits=ToolLimits.from_config(self._config), actions=_Actions(self), session_id=session.session_id,
            backup=BackupStore(ohbuba_home(), session.session_id, ws2.original_root, BackupConfig.from_raw(self._config.raw)),
        )
        # 스킬의 불러온 목록·고른 목록·시스템 지시 묶음은 대화마다 따로(저장소와 콜백은 같이 쓴다)
        skills = self._skills.for_new_conversation()
        env.session_log, env.memory, env.skills = self._session_log, self._memory, skills
        env.knowhow = self._knowhow
        env.user_tools, env.apps, env.user_texts = self._user_tools, self._apps, session.user_texts
        ctx = ConversationContext(session=session, env=env, model_name=self._config.model_name, skills=skills)
        ctx.tools = self._base_tools
        return ctx

    # ---------------------------------------------------------------- 동시 대화(상한 2)
    @property
    def max_conversations(self) -> int:
        return self.__dict__.get("_max_contexts", 1)

    @property
    def own_contexts(self) -> tuple[ConversationContext, ...]:
        """컴퓨터 쪽 대화(채널 전용 대화 제외). 동시 대화 상한은 이것만 센다."""
        pinned = {id(c) for c in self.channel_contexts.values()}
        return tuple(c for c in self.contexts if id(c) not in pinned)

    def is_working(self, ctx: ConversationContext) -> bool:
        """실행 중이거나, 대기열에 그 대화의 작업이 있는가(첨부 준비처럼 커널에 들어오기 전도 포함)."""
        return ctx.run is not None or (ctx.session is not None and self.conversation_working(ctx.session.conversation_id))

    def running_conversations(self) -> int:
        return sum(1 for c in self.own_contexts if self.is_working(c))

    # ---------------------------------------------------------------- 채널 전용 대화(텔레그램)
    @property
    def channel_contexts(self) -> dict[str, ConversationContext]:
        return self.__dict__.setdefault("_channel_ctx", {})

    def channel_context(self, channel: str) -> ConversationContext:
        """그 채널만 쓰는 대화. 처음 부를 때 만든다. 컴퓨터 화면이 보는 대화는 바꾸지 않고, 동시 대화 수에도 넣지 않는다."""
        with self._list_lock:
            ctx = self.channel_contexts.get(channel)
            if ctx is None:
                ctx = self._new_context()
                self.channel_contexts[channel] = ctx
                with self.use_context(ctx):  # 도는 대화의 스킬 상태를 지우지 않게 `_reset_conversation`을 거치지 않는다
                    self._refresh_skill_block()
                    self._rebuild_tools()
                    self._load_memory_prefix()
                self.__dict__["_contexts"].append(ctx)
                self._notify_new_id(None, ctx.session.conversation_id)
            return ctx

    def _notify_new_id(self, old: str | None, new: str) -> None:
        for listener in list(self.conversation_id_listeners):
            try:
                listener(old, new)
            except Exception:  # noqa: BLE001 - 허브 쪽 오류가 대화 바꾸기를 막지 않는다
                pass

    def _switch_conversation(self, cid: str, reason: str, *, restore_model: tuple[str, str] | None = None,
                             history_block: str = "", keep_plan: bool = False) -> None:
        """대화를 바꾼다. 작업이 실행 중이면 ConversationBusy. 멈춰 둔 작업은 이전 대화의 것이라 버린다.
        작업 계획은 지난 대화로 옮겨 갈 때 버리고, /정리·새 대화에서는 설계대로 남긴다(keep_plan).

        동시 대화(2F-54 PR 8b, 상한 2): 이미 열려 있는 대화 번호면 그 대화로 보는 쪽만 옮긴다. 지금 대화가 실행 중이고 자리가
        있으면 ConversationBusy 대신 새 컨텍스트를 만들어 거기서 시작한다. 상한 1에서는 이전과 같다."""
        with self._list_lock:
            current = self._active_context()
            live = self._live_context(cid)
            multi = self.max_conversations >= 2
            if live is not None and live is not current:
                self.__dict__["_ctx"] = live  # 이미 열려 있는 대화: 보는 대화만 바꾼다(내용은 그대로)
                self._notify_conversation(cid, "view" if multi else reason)
                return
            # 대기열까지 보는 것은 화면 쪽(묶이지 않은 스레드)뿐이다. 대화에 묶인 스레드의 /새 같은 명령은 그 명령 자체가
            # 대기열의 '실행 중' 작업이라, 커널이 도는지만 본다(이전과 같다)
            screen = multi and getattr(self.__dict__.setdefault("_bound", threading.local()), "ctx", None) is None
            if live is not None and screen and self.is_working(live):
                return  # 지금 보는 대화가 도는 중인데 그 대화로 옮기라는 요청: 그대로 둔다
            pinned = {id(c) for c in self.channel_contexts.values()}
            own = [c for c in self.contexts if id(c) not in pinned]  # 컴퓨터 쪽 대화
            bound = getattr(self.__dict__.setdefault("_bound", threading.local()), "ctx", None)
            if bound is None and id(current) in pinned:  # 컴퓨터 화면이 폰 대화를 보는 중: 폰 대화는 두고 컴퓨터 쪽을 바꾼다
                current = next((c for c in own if c.run is None), own[0])
            target, created = current, False
            if current.run is not None or (screen and self.is_working(current)):
                idle = next((c for c in own if not self.is_working(c)), None) if multi else None
                if idle is not None:
                    target = idle  # 상한 2: 도는 대화는 두고 쉬는 다른 대화 자리를 새로 쓴다
                elif len(own) >= self._max_contexts:
                    raise ConversationBusy()
                else:
                    target, created = self._new_context(), True
            old_cid = target.session.conversation_id
            with self.use_context(target):
                self._reset_conversation(target, cid, restore_model=restore_model, history_block=history_block, keep_plan=keep_plan)
            if created:
                self.__dict__["_contexts"].append(target)
                self.__dict__["_ctx"] = target
            elif bound is None or target is not current:
                self.__dict__["_ctx"] = target
            if created or target is not self.contexts[0]:
                self._notify_new_id(None if created else old_cid, cid)
            if id(target) not in pinned or target is self.__dict__["_ctx"]:  # 화면이 안 보는 폰 대화가 바뀌면 화면은 그대로
                self._notify_conversation(cid, reason)

    def _notify_conversation(self, cid: str, reason: str) -> None:
        for listener in list(self.conversation_listeners):
            try:
                listener(cid, reason)
            except Exception:  # noqa: BLE001 - 화면 쪽 오류가 대화 바꾸기를 막지 않는다
                pass

    def _reset_conversation(self, ctx: ConversationContext, cid: str, *, restore_model: tuple[str, str] | None,
                            history_block: str, keep_plan: bool) -> None:
        """`ctx`(이 스레드에 묶인 대화)를 비우고 새 번호로 시작한다. 대화 목록 잠금은 부른 쪽이 잡고 있다."""
        with self._run_lock:
            if self._run is not None:
                raise ConversationBusy()
            session = self._session
            session.conversation.clear()
            session.user_texts.clear()
            session.midrun_texts.clear()
            session.read_texts.clear()
            session.web_pages.clear()
            session.written_paths.clear()
            self._env.failures.clear()  # 직전 실패는 대화의 것
            self._env.read_cache.clear()  # 새 대화는 앞 대화에서 읽은 파일 본문을 갖고 있지 않다
            session.pending_answer = ""
            session.history_block = ""
            session.task_skills.clear()
            session.requirements = ()  # 요구사항 목록은 대화 소속: 새 대화로 넘기지 않는다(2F-51)
            session.carried_open_requirements = ()  # 이어 보여 주던 열린 항목도 떠나는 대화의 것
            session.requirements_user_turns = 0  # user_texts를 비웠으므로 기준 수도 처음부터
            session.records = Records()  # 도구 기록(근거 대조·실패 요약)도 대화의 것
            self._rules.clear_session()  # '이번 대화 허용' 규칙은 떠나는 대화의 것만 지운다(규칙 저장소가 지금 대화 번호를 안다). 폴더·전역 규칙은 그대로(2F-51, 2F-54 PR 1c)
            self._gate.forget_conversation(session.conversation_id)  # 떠나는 대화의 실행 상태도 버린다
            if not keep_plan:
                session.plan = None  # 지난 대화로 옮겨 가면 다른 대화의 계획은 가져오지 않는다
            self._paused = None  # 멈춰 둔 작업(/재개, /계속)은 이전 대화의 것: 새 대화에 이어 붙이지 않는다
            session.last_input_tokens = None  # 직전 대화의 맥락 크기로 새 대화를 판정하지 않는다(점검 B C1)
            self._plan_check.discard(session.conversation_id)  # 떠나는 대화의 감독 결과는 버린다
            self._supervision.discard(session.conversation_id)
            session.conversation_id = cid
            self._active_context().context_cap = None  # 올린 맥락 상한은 새 대화·/정리·이어가기에서 설정 값으로 돌아간다(권한에 가까워 이어받지 않는다)
            self._active_context().ledger_key = None  # 장부는 새 대화·이어가기에서 비운다(/정리만 `tidy`가 이어받게 한다)
            self._apply_model(self._config.model_name, "")  # 새 대화의 기본값은 설정의 기본 모델. 도구 목록·지시문이 공급자를 보므로 그 앞에 정한다
            if restore_model is not None:
                from ohbuba.models.provider import check_model_choice

                model, effort = restore_model
                if model and check_model_choice(provider_of(model, self._config.provider), model, effort) is None:
                    self._apply_model(model, effort)  # 이 대화에서 쓰던 모델(목록에 아직 있을 때만)
            intent_hooks.new_conversation(self)  # 항목 목록과 켜짐 여부는 대화의 것
            prohibit_hooks.new_conversation(self)
            step5c_hooks.new_conversation(self)
            methods_hooks.new_conversation(self)
            intent_checks.new_conversation(self)
            signal_hooks.new_conversation(self)
            self._session.prohibitions = ()
            self._skills.new_conversation()  # 스킬 목록은 새 대화에서만 다시 만든다(한 대화 안에서는 바이트까지 같다)
            self._refresh_skill_block()
            self._rebuild_tools()  # 사용자 도구 목록도 새 대화에서만 다시 만든다
            knowhow_link.new_conversation(self)  # 켜고 끈 것은 새 대화의 앞부분부터
            self._compose_prompt()
            session.history_block = history_block

    @property
    def _context_cap(self) -> int:
        """이 대화의 맥락 상한. 사용자가 이 대화에서 올린 값이 있으면 그 값, 없으면 설정 값(2F-54 PR 8a-3)."""
        raised = self._active_context().context_cap
        return raised if raised is not None else self._config.context_max_tokens

    @_context_cap.setter
    def _context_cap(self, value: int) -> None:
        self._active_context().context_cap = value

    def clear_raised_caps(self) -> None:
        """모든 대화에서 올려 둔 맥락 상한을 비운다(설정 화면 [적용]: 새 설정 값이 바로 적용된다)."""
        for ctx in self.contexts:
            ctx.context_cap = None

    def forget_conversation_memory(self, cid: str) -> None:
        """영구 삭제한 대화의 읽은 글 창과 비밀 값 기억을 푼다(2F-54 PR 8a-3)."""
        self._conv_memory.forget(cid)

    def new_conversation(self) -> str:
        """새 대화를 시작한다(/정리와 [새 대화]의 같은 동작). 계획, 최근 산출물 참조는 그대로이고 지시·결정(장부)은 대화별이라 비어 있다. /정리(`tidy`)만 장부를 이어받는다(2F-54 PR 8a-2). 실행 중이면 ConversationBusy."""
        cid = new_session_id()
        self._switch_conversation(cid, "new", keep_plan=True)
        return cid

    def continue_conversation(self, cid: str) -> None:
        """지난 대화에서 이어간다. 지난 내용은 다음 사용자 메시지에 인용 블록 하나로만 붙고 진짜 대화 턴으로 넣지 않는다.
        그 대화에서 마지막에 쓴 모델도 되돌린다. 실행 중이면 ConversationBusy."""
        log = self._session_log
        block = continuation_block(log, cid) if log is not None else ""
        conv = log.conversation(cid) if log is not None else None
        saved = (conv["model"], conv["effort"]) if conv else None
        carry = log.carry(cid) if log is not None else ""
        block = "\n\n".join(part for part in (carry, block) if part)  # 작업 상태를 지난 대화 인용 앞에 둔다
        self._switch_conversation(cid, "continue", restore_model=saved, history_block=block)

    def persist_history_migration(self) -> None:
        """옛 memory.session_retention_days 값을 history.retention_days로 한 번 옮긴다(옛 키는 지우지 않는다)."""
        value, self._retention_migrate = self._retention_migrate, None
        if not value:
            return
        try:
            from ohbuba import config_store

            config_store.update({"history.retention_days": value}, path=self.config_path)
            self._config.raw.setdefault("history", {})["retention_days"] = value
        except Exception:  # noqa: BLE001 - 옮기지 못해도 옛 값이 그대로 쓰인다
            self._retention_migrate = value

    def _load_memory_prefix(self) -> str:
        """프로필과 현재 프로젝트의 기억을 고정 앞부분(시스템 지시 뒤)에 붙인다. 세션 시작 때와 /기억 새로고침 때만 부른다."""
        budget = max(100, int(self._config.raw["memory"]["load_budget_tokens"]))
        knowhow_link.load(self)  # 켠 대화: 일반 노하우·경험 메모는 앞부분에 붙이지 않는다
        if not self._memory.settings.enabled:
            block, notes = "", []
        else:
            block, notes = build_block(self._memory.store, budget)
            tips, tip_notes = (("", []) if knowhow_link.on(self)
                               else knowhow_inject.build_block(self._knowhow.store))  # 기억 뒤의 고정 앞부분(캐시 보존)
            block, notes = "\n\n".join(x for x in (block, tips) if x), [*notes, *tip_notes]
        self._memory_block = block
        self._experience_block = ("" if knowhow_link.on(self)
                                  else improve_memo.block(improve_memo.path_in(ohbuba_home())))  # 승인한 경험 메모(11-2)
        self._compose_prompt()
        self._prefix_notes = [*notes, *getattr(self, "_skill_notes", [])]
        self._skill_notes = []
        return block

    def _compose_prompt(self) -> None:
        """시스템 지시 = 기본 지시 + 기억 블록 + 경험 메모 + 스킬 목록 블록 + 외부 앱 안내 블록(모두 고정 앞부분)."""
        parts = [self._base_prompt]
        if intent_hooks.enabled(self):  # 기억·스킬·앱 블록보다 앞(대화마다 바뀌지 않는 글)
            parts.append(intent_hooks.PROMPT)
        parts += intent_checks.prompt_parts(self)  # 질문 규칙: 켰을 때만
        parts += methods_hooks.prompt_parts(self)  # 방법표: 켰을 때만, 대화 동안 그대로
        if self._memory_block:
            parts.append(self._memory_block)
        if self._experience_block:
            parts.append(self._experience_block)
        if self._skills.block:
            parts.append(self._skills.block)
        if self._app_block:
            parts.append(self._app_block)
        self._folder_block = folders.prompt_block()
        if self._folder_block:
            parts.append(self._folder_block)
        self._session.system_prompt = "\n\n".join(parts)

    def _refresh_skill_block(self) -> None:
        try:
            self._skills.store.purge_trash()
            block, notes, snapshot, use_find = build_skill_block(self._skills.store, allowed=self._skills.allowed)
        except OSError:
            block, notes, snapshot, use_find = "", ["스킬 목록을 읽지 못해 이번 대화에서는 스킬 없이 진행합니다."], (), False
        self._skills.block = block
        self._skills.listed = tuple(m.name for m in snapshot)
        self._skills.snapshot = snapshot
        self._skills.find_on = use_find
        self._skill_notes = notes

    def _previous_answer(self) -> str:
        for message in reversed(self._session.conversation[:-1]):
            if message.get("role") == "assistant" and isinstance(message.get("content"), str):
                return intent_hooks.visible(self, message["content"])
        return ""

    def _knowhow_off(self) -> str:
        if not self._memory.settings.enabled:
            return "기억 사용이 꺼져 있습니다(memory.enabled)."
        return "사용자가 이 대화에서는 저장하지 말라고 했습니다." if self._memory.blocked else ""

    def _review_knowhow(self, card: Card) -> tuple[bool, str | None]:
        """노하우 저장 카드를 이 컴퓨터에 띄운다. (승인, 카드에서 고친 글)."""
        approved = bool(self._approver.ask(card))
        take = getattr(self._approver, "take_choice", None)
        choice = take(getattr(self._approver, "last_card_id", "")) if callable(take) else None
        return approved, (choice or {}).get("text")

    def _review_skill(self, card: Card, draft: Any) -> tuple[str, str]:
        """스킬 검토 카드를 이 컴퓨터에 띄운다. 승인이면 활성화(한 번에 바꿔 끼우기), 거절이면 초안 삭제."""
        store = self._skills.store
        approved = bool(self._approver.ask(card))
        outcome, reason = skill_outcome(self._approver, approved)
        channel = getattr(self._approver, "last_channel", "") or "local"
        if outcome == "approved":
            try:
                store.approve(draft.id, channel=channel)
            except ToolError as exc:
                return "pending", exc.why
        elif outcome in ("changes", "rejected"):
            if outcome == "changes":
                store._log("changes", draft.meta.get("name", "?"), "-", card.args.get("hash", ""), "수정 요청", channel)
                store.remove_draft(draft.id)
            else:
                store.reject(draft.id, channel=channel)
        return outcome, reason

    def skills_store(self) -> SkillStore:
        return self._skills.store

    def skill_mismatches(self) -> list[str]:
        return list(self._skills.mismatches)

    def schedule_skill_info(self, names: list[str]) -> dict[str, Any]:
        """예약 실행 기록용: 지정한 스킬 중 쓴(목록에 넣은) 것과 버전, 못 쓴 것과 이유."""
        if not names:
            return {}
        store = self._skills.store
        used, skipped = [], []
        for name in names:
            item = store.entry(name)
            if name in self._skills.listed and item is not None:
                used.append(f"{name} v{item.get('version')}")
            elif item is None:
                skipped.append(f"{name}(없음)")
            elif item.get("status") == "mismatch":
                skipped.append(f"{name}(승인 내용과 다름)")
            elif not item.get("enabled"):
                skipped.append(f"{name}(꺼짐)")
            else:
                skipped.append(f"{name}(목록에 넣지 못함)")
        out: dict[str, Any] = {"skills": used}
        if skipped:
            out["skills_skipped"] = skipped
        return out

    def skills_loaded(self) -> tuple[str, ...]:
        """열려 있는 어느 대화든 불러온 스킬(삭제 확인의 "쓰는 중" 안내에 쓴다)."""
        return tuple(dict.fromkeys(n for c in self.contexts if c.skills is not None for n in c.skills.loaded))

    def workspace_root(self) -> Path:
        return Path(self._session.workspace.primary)

    def pick_skill(self, name: str) -> str:
        """`/스킬 <이름>`: 다음 메시지에 그 스킬 본문을 붙인다(사용자가 고른 스킬은 모델이 고른 것보다 우선)."""
        store = self._skills.store
        item = store.entry(name)
        if not store.settings.enabled:
            return "스킬 기능이 꺼져 있습니다(skills.enabled)."
        if item is None:
            return f"`{name}`이라는 스킬이 없습니다. /스킬 로 목록을 보세요."
        if not item.get("enabled"):
            return f"스킬 `{name}`은(는) 꺼져 있습니다. 이 컴퓨터에서 `/스킬 켜기 {name}`으로 켤 수 있습니다."
        if self._skills.allowed is not None and name not in self._skills.allowed:
            return f"스킬 `{name}`은(는) 이 실행에서 쓸 수 없습니다."
        if name not in self._skills.pending_picks:
            self._skills.pending_picks.append(name)
        return f"다음 메시지에 스킬 `{name}`을(를) 불러옵니다. 직접 고른 스킬이라 모델이 고른 스킬보다 먼저 따릅니다."

    def start_skill_create(self, description: str) -> str:
        """`/스킬 만들기 <설명>`: 사용자가 요청한 만들기. 모델이 초안 전용 도구로 초안을 쓰고 검토 카드가 뜬다."""
        self.handle(f"스킬을 만들어 주세요. skill_draft_write로 초안을 쓰세요. 설명: {description}", nudge=False)
        return ""

    def review_skill(self, target: str = "") -> str:
        """`/스킬 검토 [초안ID|이름]`: 검토 대기 초안이나 승인 뒤 바뀐 스킬을 로컬 검토 카드로 연다."""
        store = self._skills.store
        target = target.strip()
        draft = store.draft(target) if target else None
        if draft is None and target and store.entry(target) is not None:
            draft = store.rereview_draft(target)  # 승인 뒤 바뀐 파일을 다시 검토(승인하면 새 버전으로 켜진다)
        if draft is None and not target:
            drafts = store.drafts()
            if len(drafts) == 1:
                draft = drafts[0]
            elif drafts:
                return "검토할 초안을 고르세요: " + ", ".join(f"{d.id}({d.meta.get('name') or '?'})" for d in drafts)
            else:
                return "검토 대기 초안이 없습니다."
        if draft is None:
            return f"`{target}`이라는 초안이나 스킬이 없습니다."
        checked = store.check(draft)
        if checked["problems"]:
            store.remove_draft(draft.id)
            return "초안이 코드 검사를 통과하지 못해 지웠습니다: " + "; ".join(checked["problems"])
        card = build_skill_card(draft, checked, requested=bool(draft.meta.get("requested")))
        outcome, reason = self._review_skill(card, draft)
        name = checked["meta"].name
        return {
            "approved": f"스킬 `{name}`을(를) 승인했습니다. 목록에는 다음 새 대화부터 보이고, 지금 대화에서도 불러올 수 있습니다.",
            "changes": f"수정 요청을 남기고 초안을 지웠습니다. 이유: {reason}",
            "rejected": f"스킬 `{name}` 초안을 거절해 지웠습니다.",
        }.get(outcome, f"스킬 `{name}` 초안은 검토 대기로 남아 있습니다.")

    def _limit_skill_proposal(self, text: str) -> str:
        """모델의 "스킬로 저장할까요?" 제안은 한 작업에 한 줄 한 번까지, 설정이 꺼져 있으면 없앤다(코드가 지킨다)."""
        if SKILL_PROPOSAL not in text:
            return text
        store = self._skills.store
        allowed = store.settings.enabled and store.settings.propose_after_task and self._skills.review is not None
        lines, kept = [], False
        for line in text.splitlines():
            if SKILL_PROPOSAL in line:
                if not allowed or kept:
                    rest = line.replace(SKILL_PROPOSAL, "").strip()
                    if rest:
                        lines.append(rest)
                    continue
                kept = True
            lines.append(line)
        self._skills.proposed = self._skills.proposed or kept
        return "\n".join(lines).rstrip()

    def _note_task_skill(self, name: str) -> None:
        if name not in self._session.task_skills:
            self._session.task_skills.append(name)

    def _picked_skill_text(self, user_message: str, run: _RunState) -> str:
        """사용자가 `/스킬 <이름>`으로 고르거나 메시지에 이름을 그대로 적은 스킬의 본문(코드가 붙인 머리글 포함)."""
        ctx = self._skills
        store = ctx.store
        if not store.settings.enabled:
            ctx.pending_picks.clear()
            return ""
        names = list(ctx.pending_picks)
        ctx.pending_picks.clear()
        for item in sorted(store.entries(), key=lambda i: i["name"]):
            name = item["name"]
            if len(name) >= 3 and item.get("enabled") and name not in names and not ctx.has_body(name, current=True) \
                    and skill_mentioned(name, user_message):  # 경로·파일 이름 안의 낱말과 "쓰지 말라"는 뺀다
                names.append(name)
        texts = []
        for name in names:
            try:
                texts.append(ctx.load(name, picked=True))
            except ToolError as exc:
                run.warn(f"스킬 `{name}`을(를) 불러오지 못했습니다: {exc.why}")
        if not texts:
            return ""
        return "\n\n".join([PICKED_SKILL_LEAD, *texts])

    def drain_skill_notices(self) -> list[str]:
        """스킬과 사용자 도구 저장소가 모아 둔 알림(승인 뒤 바뀌어 꺼짐 등). 이 턴의 응답에 한 번 붙는다."""
        notes, self._skills.store.notices = list(self._skills.store.notices), []
        notes += self._user_tools.store.notices
        self._user_tools.store.notices = []
        return notes

    def memory_refresh(self) -> str:
        before = self._session.system_prompt
        self._load_memory_prefix()
        if self._session.system_prompt == before:
            return "기억 앞부분이 이미 최신입니다(바뀐 것이 없어 캐시도 그대로입니다)."
        return "기억 앞부분을 다시 만들었습니다. 프롬프트 캐시가 한 번 새로 쓰입니다(다음 호출이 평소보다 비쌀 수 있음)."

    def memory_command(self, rest: str, *, remote: bool = False) -> str:
        return memory_commands.handle(rest, self._memory, self._session_log, workspace=self._session.workspace.original_root,
                                      refresh=self.memory_refresh, session_id=self._session.session_id, remote=remote)

    def _confirm_memory(self, summary: str) -> bool:
        digest = action_hash("memory_save", {"summary": summary})
        card = Card(
            title="기억으로 저장할까요?",
            tool="memory_save",
            command_text=summary,
            impact="다음 세션부터 이 내용이 모델에 참고 자료로 전달됩니다(xAI로 전송됨).",
            reversible="예. `/기억 삭제 <ID>` 또는 `/기억 되돌리기`로 취소할 수 있습니다.",
            reasons=["저장 모드가 confirm입니다."],
            action_hash=digest,
            args={"summary": summary},
        )
        approved = bool(self._approver.ask(card))
        why = "" if approved else unanswered(self._approver)
        if why:  # 거절이 아니다: 기억 관리자의 "거절함" 오류 대신 사실대로 말한다
            raise ToolError(f"기억을 저장하지 않음({why})", "사용자의 답이 없었습니다. 사용자가 거절한 것은 아닙니다.",
                            "바로 다시 저장하려 하지 말고, 저장하지 못한 것을 답에 적으세요.")
        return approved

    def _log_message(self, run: _RunState | None, role: str, text: str) -> None:
        if self._session_log is None or not self.history_settings.enabled:
            return
        try:
            session = self._session
            channel = "schedule" if session.kind == "scheduled" else (self.turn_origin[0] or "cli")
            self._session_log.record(session.session_id, session.workspace.original_root, role, text,
                                     conversation_id=session.conversation_id, channel=channel, kind=session.kind)
            if role == "user" and session.kind == "chat":  # 이 대화의 모델을 적어 둔다: 이어갈 때 같은 모델로 돌아간다
                self._session_log.set_model(session.conversation_id, self._model_name, self._reasoning)
        except Exception:  # noqa: BLE001
            if run is not None:
                run.warn("세션 기록을 건너뜀: 기록 중 오류(본 작업은 계속함)")

    def _save_carry(self, run: _RunState) -> None:
        """이어가기에서 앞에 넣을 작업 상태를 이 대화에 적어 둔다(기록을 끄면 적지 않는다)."""
        if self._session_log is None or not self.history_settings.enabled:
            return
        try:
            self._session_log.set_carry(self._session.conversation_id, contract_hooks.carry_state(self))
        except Exception:  # noqa: BLE001
            run.warn("작업 상태 기록을 건너뜀: 기록 중 오류(본 작업은 계속함)")

    def _index_turn(self, run: _RunState) -> None:
        if self._session_log is None:
            return
        try:
            self._session_log.index_pending()
        except Exception:  # noqa: BLE001
            run.warn("세션 검색 색인을 건너뜀: 색인 중 오류(본 작업은 계속함)")

    def handle(self, user_message: str, images: tuple[str, ...] = (), *, resume: _Paused | None = None,
               nudge: bool = True, own_words: bool = True) -> None:
        """메시지 하나를 처리한다. 응답은 출구(finish)로만 나간다. images는 함께 보낼 첨부 이미지 파일 경로."""
        self._paused = None
        if self._pending_model is not None:
            self._apply_model(*self._pending_model)
        if self._retention_migrate:
            self.persist_history_migration()
        run = _RunState(
            run_id=self._observer.start_run(self._session.session_id),
            started=self._clock.monotonic() - (resume.elapsed if resume else 0.0),
            wait_base=self._approval_wait(),
            nudge_allowed=nudge and resume is None,
            own_words=own_words,
            effort=self._call_effort(),
        )
        run.effort = stuck.start_effort(self, run.effort)
        run.intent_fresh = resume is None
        intent_hooks.items(self).risk = 0
        methods_hooks.begin_run(self, run, resume=resume)
        stall_notice.begin_run(self, run)  # 감독 4단계: 실행 시작 때의 감사 줄 위치를 기억한다
        if resume is not None and resume.granted is not None:  # 한도 중단 뒤 이어 가기: 연장 기록과 지금까지의 단계를 잇는다
            run.granted, run.history = resume.granted, list(resume.history)
        if resume is not None and resume.receipt is not None:  # 영수증은 /재개·/계속으로 이어 간 실행 전체를 센다
            run.receipt = dataclasses.replace(resume.receipt, promised_only=False)
        with self._run_lock:
            self._run = run
        try:  # 준비·실행·보고 조립의 어느 길로 끝나도 "작업 중"을 푼다. 출구는 아래에서 한 번만 부른다
            report = self._run_turn(run, user_message, images, resume)
        except Exception as exc:
            report = self._failed_report(run, exc)
        finally:
            locks.BUDGET.leave()
            locks.set_notifier(None)
            self._gate.clear_plan_grant()
            self._run = None
            self._requested_stop = None  # 쓰지 않은 멈춤 요청은 다음 실행으로 넘기지 않는다
            methods_hooks.finish_run(self, run, paused=self._paused is not None)
        finish(self._sink, **report)
        pending, self._deferred = self._deferred, []
        for line in pending:  # 대화를 비우거나 새 실행을 시작하는 말 명령은 이 턴이 끝난 뒤에 돈다
            self._run_deferred(line)

    def _run_turn(self, run: _RunState, user_message: str, images: tuple[str, ...], resume: _Paused | None) -> dict[str, Any]:
        """한 턴을 돌리고 출구(finish)에 넘길 값을 만든다."""
        self.last_run_id = run.run_id
        self.last_stop = None
        if resume is None:
            self._session.model_tests_passed = None
            self._session.model_tests_fingerprint = None
            self._session.program_ran = False
        if resume is None:  # 완료 검사는 이번 실행에서 바꾼 파일만 본다(/재개로 이어 가면 같은 실행이다)
            self._session.run_baseline = snapshot_changes(self._session)
            self._session.run_prior_names = verify_status.names_at_run_start(self._session.workspace)
        self._daily_maintenance()
        for note in getattr(self, "_prefix_notes", []):  # 세션 시작 때 기억을 불러오며 생긴 알림(한 번만)
            run.warn(note)
        self._prefix_notes = []
        self._session.read_texts.clear()  # 인용 검사는 이번 턴에 읽은 산출물만 본다
        if resume is None:
            self._session.turn_uploads = []
            self._session.midrun_texts.clear()
        init_ch, init_uid = self.turn_origin
        if init_ch == "telegram":
            run.mixed_telegram = run.mixed_remote = True
        elif init_ch not in (None, "cli", "web") or init_uid == "web-remote":
            run.mixed_remote = run.mixed_remote_web = True
        self._session.web_pages.clear()
        self._session.written_paths.clear()
        ending = _Ending("error", "internal_error")
        locks.set_notifier(lambda text: self._progress("wait", text))  # 다른 대화 때문에 기다리게 되면 진행 줄로 알린다(2F-54 PR 5)
        try:
            if resume is None:
                self._env.counters.clear()  # 요청마다 도구별 호출 횟수를 새로 센다
                if not self._skills.asked:  # 되물은 뒤의 답이면 앞 작업의 필수 단계를 이어서 확인한다
                    self._skills.required.clear()
                self._skills.asked = False
                self._plan_check.start_run()  # 지난 실행 뒤에 온 계획 검토 지적을 요청 앞에 둔다
                self._supervision.start_run()
                self._accept(user_message, run, images)
                self._log_message(run, "user", self._session.user_texts[-1])
                message = self._session.user_texts[-1]
                uploads = [".ohbuba/uploads" in message or ".ohbuba" + chr(92) + "uploads" in message]
                self._session.citation_optional = citation_optional_for(message, uploads)
                self._memory.note_user_message(self._session.user_texts[-1])
                contract_hooks.seed_requirements(self, run, message)
                step5c_hooks.new_request(self, run, message)
                step5c_hooks.announce(self, run)
            else:  # /재개·/계속: 대화는 그대로 두고 실패 요약만 끝에 붙인다
                summary = contract_hooks.failure_notice(self)
                if summary:
                    supervisor_hooks.inject_notice(self, "failure_summary", summary)
                step5c_hooks.resume_run(self, run)
            ending = self._loop(run)
        except KeyboardInterrupt:
            self._plan_check.finish(run)
            meta_notice.finish_run(self, run)
            checkpoint_hooks.finish_run(self, run)
            self._observer.end_run(run.run_id, "interrupted")
            improve_ledger.record_run(self, run.run_id)
            raise
        except Exception as exc:  # 버그도 출구를 거쳐 알린다
            self._note_stop(run, "internal_error", cause=type(exc).__name__)
            ending = _Ending("error", "internal_error", error=_internal_error(exc))
        finally:
            locks.BUDGET.leave()  # 예산 직렬화를 쥔 채 끝나는 길이 없게(어느 길로 끝나도 놓는다)
            locks.set_notifier(None)
        if ending.outcome == "answer" and ending.text:
            ending = replace(ending, text=hide_upload_paths(self._limit_skill_proposal(ending.text)))
        elif ending.text:
            ending = replace(ending, text=hide_upload_paths(ending.text))
        if ending.unchecked_answer:
            ending = replace(ending, unchecked_answer=hide_upload_paths(ending.unchecked_answer))
        self._log_message(run, "assistant", ending.text)
        self._save_carry(run)
        self._index_turn(run)
        patch, patch_error = self._collect_patch()
        result_files = run_result_files(self._session)
        unverified = unverified_notes(self._session, result_files, tk_version=local_tk_version()) if result_files else ()
        self._plan_check.finish(run)  # 와 있는 지적은 답보다 먼저 알린다(기다리지 않는다)
        meta_notice.finish_run(self, run)
        checkpoint_hooks.finish_run(self, run, ending.text if ending.outcome == "answer" else None)
        result_check.record(self, run, ending, result_files)  # 기록만 한다(동작은 그대로)
        self._observer.end_run(run.run_id, ending.run_status)
        improve_ledger.record_run(self, run.run_id)
        _prune_captures()  # 실행이 끝날 때 24시간이 지난 화면 캡처를 지운다
        self.last_run_status = ending.run_status
        intent_hooks.finish_run(self, run)
        step5c_tail = step5c_hooks.finish_run(self, run, ending.run_status)
        if step5c_tail and ending.text:
            ending = replace(ending, text=ending.text + step5c_tail)
        elif step5c_tail:  # 시간 한도처럼 본문 없이 끝난 실행: 답 끝 줄로 붙인다
            run.command_notes.append(step5c_tail.strip())
        guess_line = intent_checks.finish_run(self, run, ending.text or "", answered=ending.outcome == "answer")
        guess_line += prohibit_hooks.answer_line(run, ending.text or "", answered=ending.outcome == "answer")
        verify_footer = verify_status.finish_run(self, run, ending, result_files, unverified)
        verify_footer = checkpoint_hooks.footer(self, run, verify_footer)  # "검증 중"
        verify_footer = knowhow_link.finish_run(self, run, ending, verify_footer)
        if guess_line:  # 확인 상태 판정은 모델의 답만 보도록 뒤에 붙인다
            ending = replace(ending, text=ending.text + guess_line)
        if run.method.wrap and ending.outcome == "answer" and self._paused is None:  # 기어 3의 80%: 남은 길을 이어 하게 저장
            self._pause_at_limit(run, run.method.wrap)
            run.command_notes.append("남은 길은 `/계속`으로 이어 할 수 있습니다.")
        status = self.status_info(run)
        self._last_run_warnings = status.warnings
        limit_min = (self._limits.limit(run, "time") or self._config.run_time_limit_min * 60) / 60
        limit_notes = (*run.command_notes, *run.limit_notes)
        receipt = self._receipt_line(run, stopped=ending.outcome != "answer")  # 말 명령 실행 줄, 연장·중단 이유는 "자세히"에 숨기지 않고 답 끝에 붙인다
        stop_report = contract_hooks.build_stop_report(self, run, ending)
        return dict(
            outcome=ending.outcome,
            status=status,
            text=ending.text,
            error=ending.error,
            limit_min=limit_min,
            patch=patch,
            patch_error=patch_error,
            files=result_files,
            unverified_notes=unverified,
            files_location="작업 복사본" if self._session.workspace.worktree is not None else "작업 폴더",
            checks_cleared=ending.checks_cleared,
            unverified=ending.unverified,
            tools_used=ending.tools_used,
            failed_check=ending.failed_check,
            unchecked_answer=ending.unchecked_answer,
            memory_notes=(*limit_notes, *self._memory.drain_events(), *self._learned_notes(run),
                          *self.drain_skill_notices()),
            receipt=receipt,
            stop_report=stop_report,
            footer=methods_hooks.footer(self, run, verify_footer),
        )

    def _failed_report(self, run: _RunState, exc: Exception) -> dict[str, Any]:
        """답을 만들기 전후의 준비·정리에서 난 오류. 기록이나 상태 줄이 같이 망가져도 알림은 나간다."""
        self._note_stop(run, "internal_error", cause=type(exc).__name__)
        with contextlib.suppress(Exception):
            self._observer.end_run(run.run_id, "internal_error")
        self.last_run_status = "internal_error"
        try:
            status = self.status_info(run)
        except Exception:  # noqa: BLE001
            status = StatusInfo(run_id=run.run_id, calls=run.calls, run_seconds=0.0, last_input_tokens=None, slow_call=False)
        return dict(outcome="error", status=status, error=_internal_error(exc))

    def _receipt_line(self, run: _RunState, *, stopped: bool = False) -> str | None:
        """영수증 한 줄(D1). 도구를 하나도 쓰지 않은 일반 답, 예약 실행, 읽기만 한 깨끗한 턴에는 붙이지 않는다(exit.receipt_line)."""
        if self._unattended is not None or self._session.kind == "scheduled":
            return None
        if not run.tools_used and not run.receipt.promised_only and run.receipt == Receipt():
            return None
        return receipt_line(run.receipt, stopped=stopped)

    def _learned_notes(self, run: _RunState | None = None) -> tuple[str, ...]:
        """실행 끝에 모은 자동 처리 요약(A2 6.5), 카드 학습 제안(A2 6.4)과 게이트 안내."""
        self._gate.learning_suggestions()
        summary = self._auto_summary(run) if run is not None else ()
        return (*summary, *self._gate.drain_notes())

    def _auto_summary(self, run: _RunState) -> tuple[str, ...]:
        """A2 6.5: 카드 없이 자동으로 통과시킨 일을 한 표(10줄 이내)로. 약한 꼬리표 푸시와 건너뛴 일이 맨 위."""
        top: list[str] = []
        rest: list[str] = []
        for push in self._gate.auto_pushes:
            line = f"| 푸시 | {push['repo']} 커밋 {push['commits']}개 |"
            (top if push.get("tag") == source_tag.WEAK else rest).append(
                line.replace("| 푸시 |", "| 푸시(약한 꼬리표) |") if push.get("tag") == source_tag.WEAK else line)
        for item in getattr(self._unattended, "approvals", None) or []:
            if isinstance(item, dict) and item.get("result") == "skipped":
                top.append(f"| 건너뜀 | {item.get('tool', '')}: {str(item.get('what', ''))[:60]} |")
        for item in run.auto_deleted:
            rest.append(f"| 휴지통 | {item} |")
        for item in run.auto_installs:
            rest.append(f"| 설치 | {item} |")
        outside, size = self._gate.run_outside()
        if outside:
            rest.append(f"| 밖 읽기 | 파일 {outside}개({size / 1048576:.1f}MB) |")
        rows = [*top, *rest]
        if not rows:
            return ()
        cap = AUTO_SUMMARY_ROWS - 3  # 제목·머리·구분 줄을 빼고 남는 줄
        if len(rows) > cap:
            rows = [*rows[: cap - 1], f"| … | 외 {len(rows) - cap + 1}건 |"]
        return (redact("\n".join([AUTO_SUMMARY_TITLE, "| 종류 | 내용 |", "| --- | --- |", *rows])),)

    @staticmethod
    def _count_receipt(run: _RunState, name: str, tool: Any, result: ToolResult) -> None:
        """실제로 실행된 도구의 결과를 영수증에 센다. 셸은 명령 칸, 파일 쓰기 도구(writes_files)는 쓰기 칸,
        읽기(READ)·내부 도구는 세지 않고, 나머지는 모두 "그 밖의 도구"(2F-8 R1: 모르는 새 도구도 안전한 쪽으로 센다).
        사용자 도구(user_)는 셸이 아니어서 하는 일을 알 수 없으므로 명령 칸이 아니라 그 밖의 도구로 센다."""
        receipt = run.receipt
        if name == "shell_run":
            if result.ok:
                receipt.commands_ok += 1
            else:
                receipt.commands_failed += 1
                if result.meta.get("timed_out"):
                    receipt.commands_timed_out += 1
        elif getattr(tool, "writes_files", False) and not getattr(tool, "user_tool", False):
            if result.ok:
                receipt.writes_ok += 1
            else:
                receipt.writes_failed += 1
        elif getattr(tool, "action_class", None) is ActionClass.READ or _internal_tool(name, tool):
            return
        elif result.ok:
            receipt.others_ok += 1
        else:
            receipt.others_failed += 1

    def defer_command(self, line: str) -> None:
        """말 명령 도구가 호출 도중에 돌 수 없는 명령을 맡긴다. 이 턴의 응답이 나간 뒤 슬래시 처리기로 실행된다."""
        self._deferred.append(line)

    def note_command(self, text: str) -> None:
        """말 명령이 실행됐다는 한 줄을 진행 줄과 답 끝에 남긴다(\"자세히\"에 숨기지 않는다)."""
        run = self._run
        if run is not None:
            run.command_notes.append(text)
            self._progress("command", text)

    def _run_deferred(self, line: str) -> None:
        from ohbuba.commands import handle_command

        channel, user = self.turn_origin
        try:
            text = handle_command(line, self, self._observer, channel, user=user)
        except Exception as exc:  # noqa: BLE001 - 명령 하나가 실패해도 다음 요청은 계속 받는다
            text = f"말 명령 `{line}` 처리 중 오류가 났습니다({type(exc).__name__})."
        if text:
            finish(self._sink, "answer", self.status_info(), text=text)

    # ------------------------------------------------------------ 상태
    def status_info(self, run: _RunState | None = None) -> StatusInfo:
        """상태 줄. 화면에만 보이고 토큰에는 들어가지 않는다."""
        session = self._session
        plan = session.plan
        decisions = [e.text for e in self._ledger.entries(kind="decision")][-3:]
        pending = tuple(f"#{e.id} {e.text}" for e in self._ledger.entries(kind="instruction", status="pending"))
        goal = plan.goal if plan else (session.user_texts[-1].strip().split("\n")[0][:60] if session.user_texts else None)
        spent = self._spent_today()
        unenforced = spent is None
        budget = dict(
            spend_usd=None if unenforced else spent,
            daily_cap_usd=None if unenforced else self._config.daily_usd,
            cap_unenforced=unenforced,
            uncounted=self._uncounted_today(),
            failed_attempts=self._observer.failed_attempts_since(self._today_start()),
            supervisor_usd=self._observer.supervisor_usd_since(self._today_start()),
        )
        if run is None:
            return StatusInfo(
                run_id=self.last_run_id or 0, calls=0, run_seconds=0.0,
                last_input_tokens=session.last_input_tokens, slow_call=False, goal=goal,
                decisions=tuple(decisions), remaining_steps=plan.remaining if plan else (),
                instructions=tuple(e.text for e in self._ledger.entries(kind="instruction")),
                pending_instructions=pending, warnings=tuple(dict.fromkeys(self._standing_warnings + self._last_run_warnings)),
                test_command=self._test_label(),
                requirements=tuple({"id": r.id, "text": r.text, "status": r.status, "evidence": r.evidence} for r in session.general_requirements),
                plan_status=session.plan_status,
                **budget,
            )
        return StatusInfo(
            run_id=run.run_id,
            calls=run.calls,
            run_seconds=self._elapsed(run),
            last_input_tokens=run.last_input_tokens,
            slow_call=run.slow_call,
            goal=goal,
            decisions=tuple(decisions),
            remaining_steps=plan.remaining if plan else (),
            instructions=tuple(e.text for e in self._ledger.entries(kind="instruction")),
            pending_instructions=pending,
            warnings=tuple(dict.fromkeys(self._standing_warnings + tuple(run.warnings))),
            test_command=self._test_label(),
            requirements=tuple({"id": r.id, "text": r.text, "status": r.status, "evidence": r.evidence} for r in session.general_requirements),
            plan_status=session.plan_status,
            **budget,
        )

    def _test_label(self) -> str | None:
        auto = self._session.auto_test
        return getattr(auto, "label", None)

    def _tail(self) -> TailState:
        artifacts = tuple(f"{p}({a})" for p, a in self._env.artifacts.recent(5))
        self._tag_brief()  # A2 5.3: 외부 글 표시가 있는 작업대 요약을 읽는 실행에 꼬리표
        return TailState(
            profile=self._session.profile,
            instructions=tuple(e.text for e in self._ledger.entries(kind="instruction")),
            decisions=tuple(e.text for e in self._ledger.entries(kind="decision")),
            plan=self._session.plan,
            step_by_step=guards.enforcing(self._config.raw),
            artifacts=artifacts,
            max_tokens=self._config.limit("tail_max_tokens"),
            workbench=workbench.current_brief(self._session.conversation_id),
        )

    # ------------------------------------------------------------ 접수와 미리 붙이기
    def _earlier_user_texts(self) -> list[str]:
        """이 대화에서 앞서 사용자가 직접 보낸 글(오래된 것부터). 붙여 넣기·전달 글 자리에 남는 어부바의 고정 문장은 뺀다."""
        from ohbuba.gateway.telegram.adapter import FORWARD_PROMPT

        texts = list(self._session.user_texts)
        if self._session_log is not None and self.history_settings.enabled:  # 이어 연 대화는 기록에만 앞 글이 있다
            try:
                rows = self._session_log.messages_of(self._session.conversation_id, limit=-1)  # 기본 상한은 오래된 쪽부터라 뺀다
                texts = [m["text"] for m in rows if m["role"] == "user"]
            except Exception:  # noqa: BLE001 - 기록을 못 읽으면 이번 실행에서 받은 글만 쓴다
                pass
        fixed = {workbench.PASTE_USER_PROMPT, FORWARD_PROMPT}
        return [origin.user_text(t, exclude_code_blocks=False).strip() for t in texts if t.strip() not in fixed]

    def _accept(self, user_message: str, run: _RunState, images: tuple[str, ...] = ()) -> None:
        session = self._session
        user_message = redact(user_message)  # 모델 입력에 비밀 값이 들어가지 않게
        session.task_skills.clear()
        self._gate.turn_external_seen = False  # 2F-27 후속: 턴마다 다시 센다
        self._gate.new_run()  # A2 5.5·6.2: 카나리와 자동 통과 상한은 실행마다 다시 센다
        self._gate.mode_hint()  # A2 6.6: '중위험까지 확인'이면 기본값으로 바꾸기를 세션당 한 번 제안
        self._env.workbench_external = False  # 작업대 2단계: 붙여넣기 외부 요약 여부도 턴마다 초기화
        self._env.conversation_id = session.conversation_id  # 작업카드 단계 1: 만든 카드를 이 대화에 연결한다
        pasted = workbench.extract_pasted_summary(user_message)
        # 작업카드 "내가 요청한 것": 사용자가 직접 쓴 글만. 붙여 넣기·전달 글과 예약 실행의 글은 넣지 않는다
        own = pasted is None and self._unattended is None and session.kind != "scheduled"
        asked = origin.user_text(user_message, exclude_code_blocks=False).strip() if own else ""
        if asked and workbench.register_only(asked):  # "작업카드로 등록해줘"뿐이면 앞의 사용자 글을 그대로 가져온다
            asked = workbench.request_from(asked, self._earlier_user_texts())
        self._env.user_request = asked
        block = folders.prompt_block()  # 설정에서 접근 폴더가 바뀌면 다음 요청부터 모델에게 알린다
        if block != self._folder_block or (block and block not in session.system_prompt):
            self._compose_prompt()
        if pasted is not None:
            safe_prefix, paste_body = pasted
            safe_msg = safe_prefix or workbench.PASTE_USER_PROMPT
            session.user_texts.append(safe_msg)
            session.turn_message = safe_msg  # 외부 요약 본문은 사용자 요청 판정에 넣지 않는다
            self._provenance.note("작업대 붙여넣기 요약", paste_body)
            self._gate.turn_external_seen = True
            self._env.workbench_external = True
            content = user_message
        else:
            session.user_texts.append(user_message)
            session.turn_message = user_message  # 요청 출처 판정 전용 필드(첨부 안내 블록과 코드 블록은 판정이 뺀다)
            content = user_message
        if run.own_words:  # 검토 뒤 고치기처럼 어부바가 쓴 글에서는 금지를 만들지 않는다
            prohibit_hooks.user_said(self, run, session.turn_message)
            methods_hooks.user_said(self, run, session.turn_message)  # "깊게"라고 하면 기어 1
        snippets = prefetch.collect(
            user_message, session.workspace, max_chars=self._env.limits.output_max_chars
        )
        if snippets:
            content = f"{user_message}\n\n{redact(prefetch.render(snippets))}"  # 파일에서 읽은 조각도 가린다
            for snip in snippets:
                # 사용자가 쓴 글이 아니라 파일에서 온 문장이므로 출처를 남겨 외부 문장 경고에 쓴다
                self._provenance.note(f"미리 붙인 파일({snip.display})", redact(snip.body))
                # A2 5.1: 미리 붙인 파일은 사용자가 말한 프로젝트 파일이라 출처 꼬리표 대상이 아니다(문장 경고 출처로는 남긴다)
                self._session.read_texts.append(redact(snip.body))  # 코드가 읽어 붙인 것도 읽은 산출물이다
                self._note_local_read(f"미리 붙인 파일({snip.display})", snip.body)
                if snip.complete:
                    mark_prefetched_full(self._env, snip.path)
            self._observer.record_event(run.run_id, "prefetch", f"{len(snippets)}개 파일")
        picked = self._picked_skill_text(user_message, run)  # 스킬 글은 사용자 요청이 아니다(turn_message에 넣지 않는다)
        if picked:
            content = f"{content}\n\n{picked}"
            self._gate.turn_external_seen = True  # 2F-27 후속: 사용자가 고른 스킬 글도 외부 글이다
        fresh = [n for n in self._skills.new_since_start() if not self._skills.has_body(n)]
        if fresh:
            content = (f"{content}\n\n[시스템 알림] 이 대화를 시작한 뒤 승인하거나 켠 스킬: {', '.join(fresh)}. "
                       "지금 일에 맞으면 skill_load로 불러오세요. 사용자 요청이 아닙니다.")
        close = self._skills.candidates(user_message)
        if close:
            content = (f"{content}\n\n[시스템 알림] 이 글에 맞을 수 있는 스킬(맞을 때만 skill_load로 불러오고, 아니면 무시하세요). "
                       f"사용자 요청이 아닙니다.\n{redact(close)}")
        if session.history_block:  # 이어가기: 인용 블록은 이번 한 번만, 사용자 글 앞에 붙는다(기록·출처 판정에는 들어가지 않는다)
            content = f"{session.history_block}\n\n{content}"
            session.history_block = ""
        for old in session.conversation:  # 지난 턴의 이미지는 글로 바꿔 다시 보내지 않는다(턴 경계에서 한 번, 점검 B C4)
            paths = old.pop("x_images", None) if old.get("role") == "user" else None
            if paths:
                names = ", ".join(Path(p).name for p in paths)
                old["content"] = f"{old.get('content') or ''}\n[이미지: {names}, 앞에서 봄]"
        message: dict[str, Any] = {"role": "user", "content": content}
        if images:
            message["x_images"] = list(images)  # 파일 경로만 들고 있다가 모델 요청을 만들 때 읽는다
        session.conversation.append(message)

    # ------------------------------------------------------------ 내부
    def _approval_wait(self) -> float:
        """승인을 기다린 누적 시간. 게이트웨이가 알려 준다(없으면 0)."""
        value = getattr(self._approver, "waited_sec", 0.0)
        return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0

    def _wall_elapsed(self, run: _RunState) -> float:
        return self._clock.monotonic() - run.started

    def _elapsed(self, run: _RunState) -> float:
        """실행 시간. 승인을 기다린 시간은 25분 상한에서 뺀다(대신 게이트웨이가 대기 합계·건수 상한을 둔다)."""
        return self._clock.monotonic() - run.started - max(0.0, self._approval_wait() - run.wait_base)

    def _over_limit(self, run: _RunState, *, in_turn: bool = False) -> bool:
        """실행 시간 한도(연장분 포함). 도구 호출 도중(in_turn)에는 턴 경계에서 멈추도록 연장 여지까지 기다린다."""
        if in_turn:
            return self._elapsed(run) >= self._limits.in_turn_cutoff_sec(run)
        return self._elapsed(run) >= (self._limits.limit(run, "time") or 0.0)

    def _call_timeout(self, run: _RunState) -> float:
        """모델 호출 하나의 제한 시간. 시간 한도까지 남은 시간이 아주 짧아도 최소 2분은 주고(연장 가능한 한도까지),
        한도에 걸려 호출이 중간에 끊겨 재검토 없이 끝나는 일을 막는다."""
        elapsed = self._elapsed(run)
        soft = self._limits.limit(run, "time") or 0.0
        cutoff = self._limits.in_turn_cutoff_sec(run)
        return max(1.0, max(soft, min(cutoff, elapsed + 120.0)) - elapsed)

    def _progress(self, kind: str, text: str) -> None:
        _progress(self._approver, kind, text)

    def _pause_at_limit(self, run: _RunState, kind: str) -> None:
        self._paused = _Paused(elapsed=self._elapsed(run), kind="limit", limit_kind=kind, granted=run.granted,
                               history=tuple(run.history), receipt=run.receipt,
                               gear3=methods_hooks.paused_gear3(self, run))
        self._save_snapshot()

    def _limit_ending(self, run: _RunState, kind: str, reason: str | None, *, resumable: bool,
                      cause: str | None = None) -> _Ending:
        """한도에서 멈추는 끝. reason이 없으면 기존 문구, 있으면 재검토가 정한 이유를 쓴다."""
        if reason is None:
            self._note_limit_stop(run, kind, cause)  # 지켜보는 실행의 비용 상한도 여기서는 time_limit으로 끝나므로 이유를 먼저 정확히 남긴다
            return self._time_limit(run) if kind == "time" else self._unattended_limit(run) or self._time_limit(run)
        self._observer.record_event(run.run_id, f"{kind}_limit", reason)
        self._note_limit_stop(run, kind, cause)
        tail = ""
        if resumable:
            self._pause_at_limit(run, kind)
            tail = "\n작업 상태는 저장했습니다. 이어 가려면 `/계속`을 입력하세요(한도를 한 번 더 늘려 이어 갑니다)."
            return _Ending("paused", "limit_paused", text=f"한도에 닿아 멈췄습니다: {reason}.{tail}")
        if self._unattended is not None:
            self._save_snapshot()  # 예약 실행: 상태를 남기고 멈춘다
            tail = " 작업 상태를 저장했습니다."
        if kind == "time":
            return _Ending("time_limit", "time_limit", text=f"한도에 닿아 멈췄습니다: {reason}.{tail}")
        names = {"cost": ("cost_limit", "비용 상한에 닿아 멈춤"), "steps": ("step_limit", "단계 수 상한에 닿아 멈춤")}
        status, what = names[kind]
        return self._stop(run, status, what, f"{reason}.{tail}", "상한은 사용자가 예약의 limits나 설정에서 직접 바꿉니다.")

    def _approval_limit_info(self) -> dict[str, Any]:
        """승인 대기 상한 기록용 값(게이트웨이가 알려 준 키·사용량·한도). 모르면 비운다."""
        info = getattr(self._approver, "limit_info", None)
        if isinstance(info, tuple) and len(info) == 4:
            return {"key": info[0], "used": info[1], "limit": info[2], "unit": info[3]}
        return {}

    def take_stop(self) -> dict[str, Any] | None:
        """방금 끝난 실행이 멈춘 이유(한 번 가져가면 비운다). 멈춘 게 아니면 None."""
        info, self.last_stop = self.last_stop, None
        return info

    def _note_limit_stop(self, run: _RunState, kind: str, cause: str | None) -> None:
        if cause == "gear3_cap":
            key, unit = ("gear3.max_minutes", "min") if kind == "time" else ("gear3.max_usd", "usd")
            used, cap = self._limits.used(run, kind), self._limits.limit(run, kind)
            scale = 60 if kind == "time" else 1
            self._note_stop(run, f"{kind}_limit", key, used / scale, None if cap is None else cap / scale, unit, cause)
        elif cause == "loop":  # 같은 일 반복·진전 없음: 어느 한도에서 판정했는지는 cause 옆 key에 남긴다
            self._note_stop(run, "loop_stop", None, self._limits.used(run, kind), self._limits.limit(run, kind),
                            {"time": "min", "cost": "usd", "steps": "steps"}.get(kind), kind)
        elif kind == "time":
            self._note_time_stop(run, cause)
        elif kind == "cost":
            key = "limits.interactive_cost_usd" if self._unattended is None else "schedule_item.limits.max_cost_usd"
            self._note_stop(run, "cost_limit", key, self._limits.used(run, "cost"), self._limits.limit(run, "cost"),
                            "usd", cause)
        else:
            self._note_stop(run, "step_limit", "schedule_item.limits.max_steps", self._limits.used(run, "steps"),
                            self._limits.limit(run, "steps"), "steps", cause)

    def _time_limit(self, run: _RunState) -> _Ending:
        self._observer.record_event(run.run_id, "time_limit", f"elapsed={self._elapsed(run):.1f}s")
        self._note_time_stop(run)
        return _Ending("time_limit", "time_limit")

    def _note_time_stop(self, run: _RunState, cause: str | None = None) -> None:
        """시간 한도 멈춤 기록. 연장 한도(상위 한도)에 닿았으면 그 키를, 아니면 기본 시간 한도 키를 적는다."""
        limit = self._limits.limit(run, "time")
        hard = self._limits.grace.hard_max_sec
        key = "limits.hard_max_minutes" if hard > 0 and limit is not None and limit >= hard else "run_time_limit_min"
        self._note_stop(run, "time_limit", key, self._elapsed(run) / 60, None if limit is None else limit / 60, "min", cause)

    def _note_stop(self, run: _RunState, reason: str, key: str | None = None, used: Any = None, limit: Any = None,
                   unit: str | None = None, cause: str | None = None) -> None:
        """2F-50: 멈춤 이유를 같은 모양으로 한 번만 남긴다. 기록이 실패해도 멈춤 처리는 그대로 이어진다."""
        try:
            if getattr(run, "stop_noted", False):
                return
            run.stop_noted = True
            text = stopreason.detail(reason, key, used, limit, unit, cause)
            self._observer.record_event(run.run_id, stopreason.EVENT_KIND, text)
            info = stopreason.parse(text)
            if info is not None:
                self.last_stop = {**info, "run_id": run.run_id, "scheduled": self._unattended is not None}
        except Exception as exc:  # noqa: BLE001 - 기록 때문에 멈춤 처리가 망가지면 안 된다
            self._observer._log(f"멈춤 이유 기록 실패({reason}): {type(exc).__name__}")

    def _stop(self, run: _RunState, status: str, what: str, why: str, nxt: str, *, key: str | None = None,
              used: Any = None, limit: Any = None, unit: str | None = None) -> _Ending:
        self._observer.record_event(run.run_id, status, why)
        self._note_stop(run, status, key, used, limit, unit)
        return _Ending("error", status, error=OhbubaError(what, why, nxt))

    def _guards(self, run: _RunState, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> _Ending | None:
        """모델을 부르기 전의 한도 검사. 멈춰야 하면 _Ending, 알리기만 하면 경고를 남기고 None."""
        session, config = self._session, self._config
        for _ in range(len(limitreview.KINDS)):  # 한도에 닿으면 재검토한다(연장하면 이어 가고, 아니면 멈춘다)
            hit = self._limits.hit(run)
            if hit is None:
                break
            ending = self._limits.on_limit(run, hit, messages)
            if ending is not None:
                return ending
        self._limits.warn_near(run)
        requested = supervisor_hooks.take_requested_stop(self, run)  # 감독 입구 request_stop: 안전한 지점에서 멈춘다
        if requested is not None:
            return requested
        limit = self._unattended_limit(run)
        if limit is not None:
            return limit
        if getattr(self._approver, "stop_requested", False) is True:
            return self._stop(run, "user_stop", "사용자가 중지함", "중지 버튼이 눌렸습니다.",
                              "필요하면 요청을 다시 보내세요.")
        ua = self._unattended
        if ua is not None and getattr(ua, "stop_reason", None):
            if run.final_turn:  # 정리 답을 한 번 받았는데도 도구를 부르면 여기서 멈춘다
                return self._stop(run, "approval_needed", "승인이 필요해 멈춤", str(ua.stop_reason),
                                  "사용자가 채팅에서 직접 지시하면 이어서 할 수 있습니다.")
            run.final_turn = True  # 모델이 지금까지 한 일을 정리해 답할 기회를 한 번 준다(도구는 모두 거부)
        approval_limit = getattr(self._approver, "limit_reached", None)
        if isinstance(approval_limit, str) and approval_limit:
            return self._stop(
                run, "approval_limit", "승인 대기 상한에 닿음", approval_limit,
                "요청을 더 작게 나누거나, 컴퓨터에서 바로 승인하며 다시 요청하세요. "
                "같은 폴더의 같은 종류 요청은 한 번에 묶어 요청하면 카드 한 장으로 셉니다.",
                **self._approval_limit_info(),
            )
        if definitions_hash(self._visible_defs()) != session.tools_hash:
            return self._stop(
                run, "tools_changed", "도구 목록이 세션 중에 바뀜",
                "시작할 때의 도구 목록 해시와 지금이 다릅니다(바뀌면 프롬프트 캐시가 깨집니다).",
                "새 세션을 시작하세요.",
            )
        stop = self._daily_budget_stop(run)
        if stop is not None:
            return stop
        # 맥락 크기는 제공자가 보고한 직전 호출의 입력 토큰으로 잰다. 보고값이 없을 때(첫 호출)만 추정한다.
        size = session.last_input_tokens
        if size is None:
            size = estimate_messages_tokens(messages)
        cap = self._context_cap
        if size > cap and session.last_input_tokens is not None:
            # 보고값은 공급자 내장 검색 등으로 한때 크게 뛸 수 있다. 우리가 보내는 대화가 상한보다 충분히 작으면 멈추지 않는다(2F-57)
            own = _own_size(messages, tools)
            if own is not None and own < cap * CONTEXT_SPIKE_MARGIN:
                self._observer.note_event(run.run_id, "context_spike", f"reported={size},own_est={own},cap={cap}")
                return None
        if size > cap and self._ask_to_raise_cap(run, size, cap):
            cap = self._context_cap
        if size > cap:
            auto = ("자동 방식이라 묻지 않고 상한을 올리지 않았습니다. 승인 방식을 '고위험만 확인'으로 바꾸고 다시 요청하면 올릴지 묻습니다. "
                    if getattr(self._approver, "last_skip", "") == "auto" else "")
            return self._stop(
                run, "context_limit", "맥락이 작업 세트 상한을 넘음",
                f"{size:,}토큰이 상한 {cap:,}토큰을 넘었습니다.",
                auto + "/정리로 대화 원문을 비우거나 새 세션을 시작하세요. 작업을 멈추고 알립니다.",
                key="context.working_set_max_tokens", used=size, limit=cap, unit="tokens",
            )
        if size >= cap * config.context_warn_at:
            run.warn(f"맥락 {size / cap:.0%}({size:,}/{cap:,}토큰): 새 세션이나 /정리를 권함")
        return None

    def _daily_budget_stop(self, run: _RunState) -> _Ending | None:
        """하루 상한 확인. 일반 실행과 /검토가 같이 쓴다."""
        spent = self._spent_today()
        if spent is None:
            if "no_price" not in self._session.notices:
                self._session.notices.add("no_price")
                run.warn("일일 상한 미적용: 설정의 budget.prices_usd_per_mtok 가격표가 비어 있거나 형식이 틀림")
        elif spent >= self._config.daily_usd:
            return self._stop(
                run, "budget_limit", "하루 상한에 닿음",
                f"오늘 환산 비용 ${spent:.2f}이 상한 ${self._config.daily_usd:.2f} 이상입니다(공개 가격표 환산값).",
                "내일 다시 하거나 설정의 budget.daily_usd를 조정하세요.",
                key="budget.daily_usd", used=spent, limit=self._config.daily_usd, unit="usd",
            )
        return None

    def _unattended_limit(self, run: _RunState) -> _Ending | None:
        """예약 실행(2B-3)의 1회 비용·단계 상한. 모델을 부르기 전(안전한 지점)에 본다. 실패한 호출 비용도 합산된다."""
        ua = self._unattended
        if ua is None:
            return None
        cap = self._limits.limit(run, "cost")
        if cap is not None:
            spent = self._observer.spend_usd_for_run(run.run_id)
            if spent >= cap:
                why = str(getattr(ua, "cost_reason", "1회 비용 상한"))
                return self._stop(
                    run, "cost_limit", "비용 상한에 닿아 멈춤",
                    f"이번 예약 실행의 환산 비용 ${spent:.4f}이(가) {why} ${cap:.2f} 이상입니다(실패한 호출 포함, 공개 가격표 환산값).",
                    "상한은 사용자가 예약의 limits나 설정 schedule.*에서 직접 바꿉니다.",
                    key="schedule_item.limits.max_cost_usd", used=spent, limit=cap, unit="usd",
                )
        steps = self._limits.limit(run, "steps")
        if steps is not None and run.tool_uses >= steps:
            return self._stop(
                run, "step_limit", "단계 수 상한에 닿아 멈춤",
                f"이번 예약 실행이 도구를 {run.tool_uses}번 불러 단계 수 상한 {int(steps)}에 닿았습니다.",
                "상한은 사용자가 예약의 limits.max_steps에서 직접 바꿉니다.",
                key="schedule_item.limits.max_steps", used=run.tool_uses, limit=steps, unit="steps",
            )
        return None

    def _ask_to_raise_cap(self, run: _RunState, size: int, cap: int) -> bool:
        """상한에 닿으면 멈추기 전에 사용자에게 계속할지 묻는다. 확인하면 상한을 올려 이어 간다.

        올리는 폭은 설정한 상한의 절반이다(현재 크기 + 그 폭). 물을 수 없거나 거절하면 False(멈춤)다."""
        step = max(1, self._config.context_max_tokens // 2)
        new_cap = size + step
        pricing_note = (
            f" 입력이 {LONG_CONTEXT_NOTE_TOKENS:,}토큰 이상이면 가격표의 긴 맥락 단가가 적용됩니다."
            if new_cap >= LONG_CONTEXT_NOTE_TOKENS else ""
        )
        digest = action_hash("context_limit", {"size": size, "cap": cap, "new_cap": new_cap})
        card = Card(
            title="맥락이 작업 세트 상한을 넘었습니다. 계속할까요?",
            tool="context_limit",
            command_text=f"작업 세트 상한 {cap:,}토큰 → {new_cap:,}토큰으로 올리고 이어 가기",
            impact="입력 토큰이 늘어 호출마다 비용과 시간이 늘 수 있습니다." + pricing_note
                   + " 이 대화 안에서만 올라가며 설정 파일은 바뀌지 않습니다.",
            reversible="올린 상한은 되돌릴 수 없지만(세션 안), 이미 쓴 토큰은 취소되지 않습니다. 거절하면 지금 멈춥니다.",
            reasons=[f"직전 호출 입력 {size:,}토큰이 상한 {cap:,}토큰을 넘음"],
            action_hash=digest,
            args={"size": size, "cap": cap, "new_cap": new_cap},
            spends=True,
        )
        approved = self._approver.ask(card)
        self._audit.write("approval" if approved else "denial", run_id=run.run_id, tool="context_limit",
                          args=f"{cap}->{new_cap}", action_hash=digest, detail=f"맥락 {size:,}토큰, 상한 올리기")
        if approved:
            self._context_cap = new_cap
            run.warn(f"맥락 상한을 {cap:,}에서 {new_cap:,}토큰으로 올림(사용자 확인, 이 세션만)")
        return approved

    def _hold_budget(self) -> None:
        """오늘 남은 예산이 '오늘 가장 비쌌던 호출' 두 번 값보다 작으면, 확인과 기록 사이를 다른 대화가 끼어들지 못하게 한다.
        기준은 오늘 실제로 기록된 호출 비용의 최댓값이다(가격을 지어내지 않는다). 가격표가 없거나 기록이 없으면 하지 않는다."""
        spent = self._spent_today()
        if spent is None:
            return
        biggest = self._observer.max_call_cost_since(self._today_start())
        locks.BUDGET.enter(self._config.daily_usd - spent, biggest, locks.BUDGET_WAIT)

    def _spent_today(self) -> float | None:
        now = self._clock.time()
        midnight = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
        if self._config.price_table() is None:
            return None
        return self._observer.spend_usd_since(midnight.timestamp())

    def _today_start(self) -> float:
        return datetime.fromtimestamp(self._clock.time()).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()

    def _uncounted_today(self) -> int:
        """오늘 합계에 들어가지 못한 호출 수(표시 전용, 한도 판정에는 쓰지 않는다).
        기록 실패 횟수는 이 프로세스 안에서만 센다(재시작하면 0)."""
        return self._observer.unknown_usage_since(self._today_start()) + self._observer.record_failures

    def _midrun_available(self) -> bool:
        fn = getattr(self._approver, "has_midrun", None)
        return bool(callable(fn) and fn())

    def _midrun_count(self) -> int:
        fn = getattr(self._approver, "midrun_count", None)
        return int(fn()) if callable(fn) else 0

    def _cancel_remaining_tools(self, session: Any, calls: list[Any]) -> None:
        for skipped in calls:
            if skipped.name == intent_hooks.TOOL_NAME and intent_hooks.enabled(self):  # 원래 요청의 기록은 남긴다
                session.conversation.append(self._run_intent(skipped.id, skipped.arguments))
                continue
            session.conversation.append({
                "role": "tool",
                "tool_call_id": skipped.id,
                "content": MIDRUN_CANCEL_TEXT,
            })

    def _apply_midrun(self, run: _RunState) -> int:
        fn = getattr(self._approver, "drain_midrun", None)
        if not callable(fn):
            return 0
        notes = fn()
        if not notes:
            return 0
        session = self._session
        prepare = getattr(self._approver, "midrun_prepare", None)
        applied = 0
        for note in notes:
            task = note.task
            if task.attachments and callable(prepare):
                raw_text, images = prepare(task)
            else:
                raw_text, images = str(task.text), ()
            raw_text = redact(raw_text)
            if not raw_text.strip() and not images:
                continue
            if task.channel == "telegram":
                run.mixed_telegram = run.mixed_remote = True
            elif task.channel not in (None, "cli", "web") or task.user_id == "web-remote":
                run.mixed_remote = run.mixed_remote_web = True
            pasted = workbench.extract_pasted_summary(raw_text)
            if pasted is not None:
                safe_prefix, paste_body = pasted
                safe_user = safe_prefix or workbench.PASTE_USER_PROMPT
                session.user_texts.append(safe_user)
                session.midrun_texts.append(safe_user)
                self._provenance.note("작업대 붙여넣기 요약", paste_body)
                self._gate.turn_external_seen = True
                self._env.workbench_external = True
                self._log_message(run, "user", safe_user)
            else:
                session.user_texts.append(raw_text)
                session.midrun_texts.append(raw_text)
                self._log_message(run, "user", raw_text)
            prohibit_hooks.user_said(self, run, session.midrun_texts[-1])
            methods_hooks.user_said(self, run, session.midrun_texts[-1])
            already = run.executed_changes[:max(0, note.changed_count)]
            changed_lines = [f"- {item}" for item in already] if already else ["- 없음"]
            block = "\n".join([
                f"{MIDRUN_HEAD} (번호와 원문은 코드가 적음. 뒤에 온 말이 앞의 말과 부딪히면 뒤의 말이 앞섭니다. 이미 실행한 변경은 되돌릴 수 없으므로 답에서 알려 주세요.)",
                f"#{note.seq} (채널: {task.channel}): {raw_text}",
                "이 말이 온 시점까지 이미 실행한 변경:",
                *changed_lines,
            ])
            hint = intent_hooks.midrun_delivered(self, run, note.seq)
            if hint:
                block += "\n" + hint
            msg: dict[str, Any] = {"role": "user", "content": block}
            if images:
                msg["x_images"] = list(images)
            session.conversation.append(msg)
            self._observer.note_event(run.run_id, "midrun_applied", f"seq={note.seq};channel={task.channel}")
            applied += 1
        return applied

    def _loop(self, run: _RunState) -> _Ending:
        session = self._session
        while True:
            if self._midrun_available():
                self._apply_midrun(run)
            self._plan_check.poll(run)
            step5c_hooks.announce(self, run)  # 항목을 알게 되면 바로 한 줄(기다리지 않는다)
            self._plan_check.on_understood(run)
            for notice in intent_hooks.take_notices(self):  # 사용자가 화면에서 뺀·합친 항목
                supervisor_hooks.inject_notice(self, "intent_edit", notice)
            for notice in prohibit_hooks.take_notices(run):
                supervisor_hooks.inject_notice(self, "prohibit", f"{NOTICE_HEAD} {notice}")
            for notice in intent_checks.take_notices(self, run):  # 빠진 산출물은 한 번만
                supervisor_hooks.inject_notice(self, "intent_check", notice)
            for notice in methods_hooks.take_notices(self, run):  # 기어 1의 순서는 대화 끝에
                supervisor_hooks.inject_notice(self, "gear", notice)
            for notice in knowhow_link.take_notices(self, run):  # 맞는 노하우는 대화 끝에
                supervisor_hooks.inject_notice(self, "knowhow", notice)
            choose = (lambda ready: signal_hooks.take(self, run, ready)) if signal_hooks.enabled(self) else None
            before = len(session.conversation)
            signals = meta_notice.check(self, run, choose)  # 도구 결과를 모두 붙인 뒤의 지점: 고정 문구 알림은 여기서만 붙는다
            checkpoint_hooks.check(self, run, signals, busy=len(session.conversation) > before)  # F: 결정 지점 점검(기본 꺼짐)
            assembled = assemble(
                system_prompt=session.system_prompt,
                tools=self._tool_defs,
                conversation=session.conversation,
                tail=self._tail(),
            )
            if assembled.tail_dropped:
                run.warn(f"꼬리 예산 초과: 오래된 항목 {assembled.tail_dropped}개를 꼬리에서 뺌(상태 줄에는 남음)")
            self._hold_budget()  # 남은 예산이 작으면 한 번에 한 대화만 확인→호출→기록(2F-54 PR 5)
            stop = self._guards(run, assembled.messages, assembled.tools)
            if stop is not None:
                return stop
            if self._compactor.maybe_compact(self, run):  # 한도 검사를 지난 뒤에만 압축(요약도 모델 호출이다). 다시 조립·검사한다
                meta_notice.on_compaction(run)
                signal_hooks.after_compaction(self, run)  # 완료 조건·금지·온 말은 코드가 다시 붙인다
                continue

            request = ModelRequest(
                messages=assembled.messages,
                tools=assembled.tools,
                conv_id=session.conv_id,
                model=self._model_name,
                reasoning_effort=run.effort,
                purpose="retry" if run.retry_next else ("nudge" if run.nudge_next else "chat"),
                timeout_sec=self._call_timeout(run),
                web_search=self._config.web_search_enabled and has_builtin_search(self._provider),  # 공급자 선언에 내장 검색이 있을 때만
            )
            run.retry_next = run.nudge_next = False
            wall_start = self._clock.time()
            mono_start = self._clock.monotonic()
            try:
                _progress(self._approver, "model", "생각하는 중")
                with stall_notice.watch_model_call(self, run):  # 감독 4단계: 180초 무응답 알림(호출이 끝나면 해제)
                    response = self._model.complete(request)
                if not response.tool_calls:
                    _progress(self._approver, "writing", "답변 쓰는 중")
            except ProviderPause as exc:
                return self._pause(run, exc)
            except ModelError as exc:
                if self._over_limit(run):
                    continue  # 시간 한도에서 끊긴 호출이다: 처음으로 돌아가 한도 재검토(연장 여부 판단)를 거친다. 거기서 멈추면 이유와 함께 끝난다
                first = run.review.first_answer or run.steps_first_answer or run.plan_first_answer
                if first is not None:  # 보완 호출이 실패했다: 처음 답을 보낸다
                    run.warn("답 보완 호출에 실패해 처음 답을 보냅니다")
                    return self._answer_ending(run, first)
                self._note_stop(run, "model_error", cause=str(getattr(exc, "kind", "") or type(exc).__name__))
                return _Ending("error", "model_error", error=exc)
            latency = self._clock.monotonic() - mono_start
            raw_text = response.text or ""  # 대화 문맥에는 원문을, 그 밖에는 숨은 줄을 뗀 글을 쓴다
            response = intent_hooks.strip(self, run, response)
            step5c_hooks.announce(self, run)
            if was_cut(response.text or ""):
                run.stream_guard_fired = True
                self._observer.note_event(run.run_id, "stream_guard_fired", "cuts=1")  # 반복 출력 차단이 글을 잘랐다(횟수만)

            slow = latency >= self._config.slow_call_sec
            run.calls += 1
            run.meta.inputs[run.calls] = response.usage.input_tokens
            if not response.tool_calls:
                stall_notice.check_signals(self, run)  # 감독 4단계: 진척 신호(기록만). 도구가 있으면 도구 처리 뒤에 본다
            run.last_input_tokens = response.usage.input_tokens
            if response.usage.input_tokens is not None:
                session.last_input_tokens = response.usage.input_tokens
            if slow:
                run.slow_call = True
                self._observer.record_event(run.run_id, "slow_call", f"latency={latency:.1f}s")
            usage = response.usage
            table = self._config.price_table(self._model_name)
            cost = (
                None
                if table is None
                else call_cost_usd(
                    usage.input_tokens, usage.cached_tokens, usage.output_tokens, table,
                    search_calls=usage.search_calls, search_usd_per_call=self._config.search_usd_per_call,
                )
            )
            self._observer.record_call(
                run_id=run.run_id,
                session_id=session.session_id,
                conv_id=session.conv_id,
                purpose=request.purpose,
                model=request.model,
                started_at=wall_start,
                latency_sec=latency,
                usage=usage,
                tool_calls=sum(c.name != intent_hooks.TOOL_NAME for c in response.tool_calls),
                slow=slow,
                cost_usd=cost,
            )
            locks.BUDGET.leave()
            self._record_searches(run, response.searches)
            checkpoint_hooks.note_searches(run, response.searches)
            if response.searches:
                self._tag(source_tag.STRONG)  # A2 5.1: 검색 결과는 외부 글이다
            if not run.soft_limit_warned and (
                self._observer.run_tokens(run.run_id) > self._config.task_soft_limit_tokens
            ):
                run.soft_limit_warned = True
                run.warn(f"작업 토큰이 소프트 한도 {self._config.task_soft_limit_tokens:,}를 넘음(알림만, 멈추지 않음)")
                self._observer.record_event(run.run_id, "task_soft_limit", "")

            if run.calls == 1 and response.tool_calls and (response.text or "").strip():
                _call(self._approver, "ack_event", ack_line(response.text))  # 도구를 쓰기 전에 한 말을 대화창에 먼저 보인다
            assistant: dict[str, Any] = {"role": "assistant", "content": redact(raw_text)}
            if response.reasoning_items:
                assistant["x_reasoning"] = list(response.reasoning_items)
            if response.tool_calls:
                assistant["tool_calls"] = [
                    {
                        "id": c.id,
                        "type": "function",
                        "function": {"name": c.name, "arguments": redact(c.arguments)},
                    }
                    for c in response.tool_calls
                ]
            session.conversation.append(assistant)
            self._model_note = response.text or None  # 승인 카드에는 참고로만 붙는다

            if response.tool_calls:
                if self._midrun_available():  # 모델 호출 중에 온 말: 도구를 하나도 실행하기 전에 모두 취소하고 붙인다
                    self._cancel_remaining_tools(session, response.tool_calls)
                    self._apply_midrun(run)
                    continue
                wait0 = self._approval_wait()
                stall_batch_approvals = stall_notice.approvals_mark(self)
                held = intent_hooks.hold_writes(self, run, response.tool_calls)  # 기록 없는 첫 쓰기는 한 번만 되돌린다
                batched = self._batch_verdicts(run, [
                    c for c in response.tool_calls
                    if c.id not in held and not prohibit_hooks.concerns(self, c.name, c.arguments)
                    and not intent_checks.concerns(self, run, c.name, c.arguments)])
                self._batch_wait = max(0.0, self._approval_wait() - wait0)
                interrupted = False
                # 1단계~: 순차 실행. 병렬로 와도 하나씩, 온 순서대로 실행하고 같은 순서로 덧붙인다.
                for index, call in enumerate(response.tool_calls):
                    if self._over_limit(run, in_turn=True):
                        for skipped in response.tool_calls[index:]:
                            session.conversation.append(
                                {
                                    "role": "tool",
                                    "tool_call_id": skipped.id,
                                    "content": "실행하지 않음: 실행 시간 상한에 닿았습니다.",
                                }
                            )
                        return self._limits.over_in_turn(run)
                    if call.id in held:
                        session.conversation.append(
                            {"role": "tool", "tool_call_id": call.id, "content": run.intent.reminder})
                        continue
                    if call.name == intent_hooks.TOOL_NAME and intent_hooks.enabled(self):
                        run.fail_key, run.fail_count = "", 0  # 다른 호출이 끼었다
                        session.conversation.append(self._run_intent(call.id, call.arguments))
                        continue
                    session.conversation.append(
                        self._run_tool(run, call.id, call.name, call.arguments, batched.get(call.id)))
                    if call.id in batched:  # 묶음 카드의 거부 줄은 도구 처리 전에 생기지만, 지난번 확인 뒤의 줄이라 함께 본다
                        stall_notice.after_tool(self, run, call.name, stall_batch_approvals)
                    if run.fail_count >= REPEAT_FAIL_STOP:
                        for skipped in response.tool_calls[index + 1:]:
                            session.conversation.append(
                                {"role": "tool", "tool_call_id": skipped.id, "content": "실행하지 않음: 같은 실패가 반복돼 멈췄습니다."})
                        return self._repeat_fail_stop(run)
                    if self._midrun_available():
                        self._cancel_remaining_tools(session, response.tool_calls[index + 1:])
                        interrupted = True
                        break
                self._attach_capture_images(session)  # 도구 결과를 모두 붙인 뒤에 이미지 메시지를 붙인다(호출·결과 짝 유지)
                if interrupted:
                    self._apply_midrun(run)
                    continue
                if run.stuck_calls:  # 차단이 생겼다: 강도를 올리고, 켜져 있으면 조언을 받는다
                    stuck.raise_effort(self, run)
                    advice = stuck.advise(self, run, "\n".join(run.stuck_calls))
                    run.stuck_calls = []
                    if advice:
                        supervisor_hooks.inject_notice(self, "escalation", advice)
                continue

            first = run.review.first_answer or run.steps_first_answer or run.plan_first_answer
            if not response.text and first is not None:
                run.warn("답 보완 호출이 빈 응답이라 처음 답을 보냅니다")
                return self._answer_ending(run, first)
            if not response.text:
                if stuck.raise_to_top(self, run):  # 빈 답도 실패다: 최고 강도로 한 번 더 부른다
                    continue
                return _Ending(
                    "error",
                    "model_error",
                    error=ModelError(
                        "모델이 빈 응답을 돌려줌",
                        "텍스트도 도구 호출도 없는 응답입니다.",
                        "같은 요청을 한 번 다시 보내거나 사용자에게 알리세요.",
                    ),
                )
            if self._midrun_available():  # 도구 없는 답 직전에 새 말이 왔으면 답을 보내지 않고 이어 간다
                self._apply_midrun(run)
                continue
            session.pending_answer = response.text
            if self._should_nudge(run, response.text):
                if has_model_aids(self._provider):
                    # 재촉은 대화에만 들어간다. turn_message·user_texts(요청 출처 판정과 지시 인용의 기준)와 세션 기록에는 넣지 않는다
                    run.nudged = run.nudge_next = True
                    supervisor_hooks.inject_notice(self, "nudge", NUDGE_TEXT)
                    self._observer.record_event(run.run_id, "promise_nudge", "")
                    continue
                run.receipt.promised_only = True  # 재촉하지 않는 공급자: 영수증의 "실행하지 않음"은 남긴다
            if run.nudged and not run.tools_used:
                run.receipt.promised_only = True  # 재촉 뒤에도 도구 없이 끝났다: 영수증에 "실행하지 않음"
            failure = self._first_check_failure()
            if failure is None:
                run.check_retry_base = None  # 검사가 통과했다: 다음 실패는 새 기준점에서 센다
            else:
                ending = self._retry_or_stop(run, failure)
                if ending is not None:
                    return ending
                continue
            if contract_hooks.maybe_nudge_or_check_requirements(self, run, response.text):
                continue
            requested = supervisor_hooks.take_requested_stop(self, run)
            if requested is not None:
                return requested
            if self._nudge_skill_steps(run, response.text):
                continue
            if guards.nudge_open_steps(self, run, response.text):
                continue
            if checkpoint_hooks.verify(self, run, response.text):  # G: 첫 답 검증(기본 꺼짐, 실행당 한 번)
                continue
            if self._midrun_available():  # 검사·검증 중 새 말이 왔으면 답을 보내지 않고 이어 간다
                self._apply_midrun(run)
                continue
            return self._answer_ending(run, response.text)

    def _answer_ending(self, run: _RunState, text: str) -> _Ending:
        session = self._session
        final_text = contract_hooks.finalize_answer_contract(self, run, self._assemble_answer(text))
        return _Ending(
            "answer", "answered", text=redact(final_text), checks_cleared=True,
            unverified=session.profile == "general" and not session.read_texts and not session.web_pages,
            tools_used=run.tools_used,
        )

    def _nudge_skill_steps(self, run: _RunState, text: str) -> bool:
        """스킬의 필수 단계 보고가 빠졌으면 작업당 한 번 되돌린다(True면 한 번 더 부른다). 두 번째에도 빠지면 알리고 보낸다."""
        missing = skill_steps.missing(text, self._skills.required)
        if not missing:
            return False
        if ends_with_question(text):  # 되묻는 답은 작업이 끝난 것이 아니다
            self._skills.asked = True
            return False
        marks = ", ".join(mark for mark, _ in missing)
        spent = self._spent_today()
        if run.steps_first_answer is not None or getattr(self._approver, "stop_requested", False) is True \
                or self._limits.hit(run) is not None or (spent is not None and spent >= self._config.daily_usd):
            run.warn(f"스킬의 필수 단계 보고가 빠졌습니다: {marks}")
            return False
        run.steps_first_answer = text
        listed = "\n".join(f"{mark} {step}" for mark, step in missing)
        self._session.conversation.append({"role": "user", "content": (
            f"{NOTICE_HEAD} 스킬의 필수 단계 가운데 보고가 없는 것이 있습니다. 안 한 단계는 지금 하거나 뺀 이유를 정하고, "
            f"답 전체를 다시 쓴 뒤 끝에 모든 필수 단계를 `표시 했음: …` 또는 `표시 뺌: 이유`로 적으세요.\n{listed}")})
        self._observer.record_event(run.run_id, "skill_steps_nudge", f"missing={len(missing)}")
        return True

    def _should_nudge(self, run: _RunState, text: str) -> bool:
        """약속만 하고 끝난 턴을 한 번 재촉할지(D2). 도구를 쓸 수 있었고, 이번 요청에 도구가 없었고, 짧은 약속 문장일 때만.
        예약 실행, 슬래시 명령이 연 실행, 재개, 사용자 중지, 승인 대기 상한, 한도·하루 예산에 닿았으면 하지 않는다."""
        if not run.nudge_allowed or run.nudged or run.tools_used or not self._tool_defs:
            return False
        if self._unattended is not None or self._session.kind == "scheduled":
            return False
        if getattr(self._approver, "stop_requested", False) is True or getattr(self._approver, "limit_reached", None):
            return False
        if not is_promise_only(text):
            return False
        if self._limits.hit(run) is not None:
            return False
        spent = self._spent_today()
        return spent is None or spent < self._config.daily_usd

    def _batch_verdicts(self, run: _RunState, calls: list[Any]) -> dict[str, Verdict]:
        """한 응답 안의 같은 도구·같은 폴더 개별 승인 호출을 카드 한 장으로 묶고 호출별 판정을 돌려준다."""
        groups: dict[tuple[str, str], list[tuple[str, Prepared]]] = {}
        for call in calls:
            key = self._args_key(call.name, call.arguments)
            if (guards.blocking(self._config.raw) and guards.is_blocked(run.failed, key)) \
                    or (run.retrying_at_top and key in run.done_calls):
                continue  # 실행하지 않을 호출은 카드에 넣지 않는다
            try:
                prepared = self._tools.prepare(call.name, call.arguments)
            except ToolError:
                continue
            raw = prepared.args.get("path")
            if call.name == "files_edit" and isinstance(raw, str):  # 되돌릴 수 있는 수정 묶음(2-C): 폴더와 상관없이 한 묶음
                groups.setdefault((call.name, "*"), []).append((call.id, prepared))
                continue
            if getattr(prepared.tool, "approval", "none") != "each" or not isinstance(raw, str):
                continue
            try:
                folder = self._env.workspace.display(self._env.workspace.resolve(raw, extra="write").parent)
            except ToolError:
                continue
            groups.setdefault((call.name, folder), []).append((call.id, prepared))
        out: dict[str, Verdict] = {}
        for items in groups.values():
            if len(items) < 2 or self._over_limit(run, in_turn=True):
                continue
            size = _batch_from(self._config.raw)[1] if items[0][1].tool.name == "files_edit" else len(items)  # 수정 묶음은 최대 항목 수로 나눠 묻는다
            for start in range(0, len(items), size):
                chunk = items[start:start + size]
                if len(chunk) < 2:
                    continue
                verdicts = self._gate.review_batch(chunk[0][1].tool, [p.args for _, p in chunk], self._env,
                                                   run_id=run.run_id, user_texts=self._session.user_texts,
                                                   model_note=self._model_note)
                if verdicts is not None:
                    out.update({cid: v for (cid, _), v in zip(chunk, verdicts, strict=True)})
                    self._note_approval_timeout(run, any(v.carded and not v.proceed for v in verdicts))
        return out

    def _repeat_fail_stop(self, run: _RunState) -> _Ending:
        name, args, failure = run.fail_note
        how = "원인을 고친 뒤 예약을 다시 실행하세요." if self._unattended is not None else \
            "원인을 해결하거나 방법을 바꿔 달라고 이 대화에 이어서 말해 주세요(예: \"다른 방법으로 이어서 해 줘\"). 지금까지 한 일은 남아 있습니다."
        return self._stop(run, "repeat_fail", f"같은 도구 호출이 {run.fail_count}번 연속 실패해 멈췄습니다",
                          f"{name} {args} → {failure}", how, used=run.fail_count, limit=REPEAT_FAIL_STOP, unit="count")

    def _run_tool(self, run: _RunState, call_id: str, name: str, raw_args: str,
                  verdict: Verdict | None = None) -> dict[str, Any]:
        started = self._clock.monotonic()
        midrun_before = self._midrun_count()
        wait0 = self._approval_wait()
        stall_approvals = stall_notice.approvals_mark(self)
        self._exec_sec = 0.0
        run.tools_used = True
        audit_from = self._audit.last_id()  # 이 호출에서 막힌 줄이 생기는지 본다
        prepared: Prepared | None = None
        key = self._args_key(name, raw_args)
        repeat_blocked = (name not in NON_WORK_TOOLS and guards.blocking(self._config.raw)
                          and guards.is_blocked(run.failed, key))
        done_blocked = run.retrying_at_top and key in run.done_calls
        refused = self._unattended.refuse_tool(name) if self._unattended is not None else None
        steps = self._limits.limit(run, "steps")
        if not refused and steps is not None and name not in NON_WORK_TOOLS and run.tool_uses >= steps:
            refused = f"이번 예약 실행의 단계 수 상한({int(steps)})에 닿았습니다"  # 한 응답의 여러 호출도 상한을 넘지 못한다
        if refused:  # 예약 실행: 예약 도구·기억 쓰기 도구는 목록에 없어도 불리면 코드가 거부한다
            result = ToolResult(ok=False, keep_full=True, text=(
                f"오류: {name}을(를) 실행하지 않음\n이유: {refused}.\n"
                "다음: 같은 도구를 다시 부르지 말고, 할 수 있는 일만 하고 하지 못한 일은 답에 적으세요."))
            self._audit.write("denial", run_id=run.run_id, tool=name, args=raw_args, ok=False,
                              detail="예약 실행에서 거부: " + refused)
        elif done_blocked:
            result = ToolResult(ok=False, keep_full=True, text=stuck.DONE_TEXT)
            run.warn(f"이미 성공한 호출을 다시 실행하지 않음: {name}")
            self._observer.record_event(run.run_id, "done_blocked", name)
        elif repeat_blocked:
            result = ToolResult(ok=False, keep_full=True, text=guards.BLOCKED_TEXT)
            run.warn(f"같은 실패 호출 차단: {name}")
            run.stuck_calls.append(f"{name}: {run.failed_text.get(key, '')}")
            self._observer.record_event(run.run_id, "repeat_blocked", name)
        else:
            try:
                prepared = self._tools.prepare(name, raw_args)
            except ToolError as exc:
                result = ToolResult(ok=False, text=tool_error_text(exc), keep_full=True, tool_error=True)
                self._audit.write("call", run_id=run.run_id, tool=name, args=raw_args, ok=False, detail="인자 검사 오류")
                self._audit.write("tool_error", run_id=run.run_id, tool=name, args=raw_args, ok=False,
                                  detail="인자 검사에서 도구 오류: " + exc.what)
            else:
                methods_hooks.before_tool(self, run)
                result = self._gated_run(run, prepared, verdict)
        if not result.ok:
            run.receipt.failed_calls += 1  # 영수증 꼬리표를 읽기만 한 턴에서도 유지할지 정한다(실패·거절·인자 오류)
        if name == "files_delete" and result.ok and prepared is not None \
                and action_hash(name, prepared.args) in self._gate.auto_deletes:
            found = _RESTORE.search(result.text)  # A2 6.5: 자동 처리 요약의 복구 명령
            what = str((prepared.args if prepared is not None else {}).get("path", ""))[:80]
            run.auto_deleted.append(f"{what} → `/휴지통 복원 {found.group(1)}`" if found else what)
        if result.ok and result.meta.get("image_path") and name == "screen_capture":
            cap = result.meta.get("capture") or {}
            self._pending_captures.append({"path": result.meta["image_path"], "width": cap.get("width", 0),
                                           "height": cap.get("height", 0), "at": time.strftime("%H:%M:%S")})
        latency = self._clock.monotonic() - started
        approval_wait = max(0.0, self._approval_wait() - wait0) + self._batch_wait
        self._batch_wait = 0.0  # 묶음 카드의 대기는 그 묶음의 첫 호출에 한 번만 센다

        if name not in NON_WORK_TOOLS:
            run.tool_uses += 1
        run.repeats[key] = run.repeats.get(key, 0) + 1
        repeat_n = run.repeats[key]
        text = knowhow_inject.neutralize(redact(result.text))  # 모델 입력에는 가려진 값만 간다
        if prepared is not None and getattr(prepared.tool, "external_source", False) and not (
                result.ok and name == "files_read" and self._is_own_unchanged_file(prepared.args)):
            self._provenance.note(f"{name}({self._source_label(prepared.args)})", text)
            self._tag(self._source_tag(prepared.tool, prepared.args))  # A2 5.1: 실행 단위 출처 꼬리표(강·약)
            web = result.meta.get("web")
            if result.ok and web:  # 가져온 페이지: 모델에게 보여 준 부분만 근거가 된다
                shown = redact(str(web["shown"]))
                for key in {normalize_url(str(web["requested"])), normalize_url(str(web["final"]))}:
                    self._session.web_pages.setdefault(key, []).append(shown)
            elif result.ok:
                self._session.read_texts.append(text)
        if result.ok and name in ("skill_load", "skill_find"):
            self._tag(source_tag.STRONG)  # 2F-27 후속: 스킬 글·찾기 결과도 외부 글이다(강한 꼬리표)
        if name == "screen_capture" and prepared is not None:
            self._tag(source_tag.STRONG)  # A2 5.1: 화면 이미지 속 글은 외부 글이다
        if result.ok and name == "workbench_find" and '"external_text": true' in result.text:
            self._tag(source_tag.STRONG)  # A2 5.3: 외부 글 표시가 있는 작업대 항목을 읽은 실행
        if result.ok and prepared is not None and getattr(prepared.tool, "shell_command_param", None):
            cloned = source_tag.clone_target(str(prepared.args.get("command", "")), str(self._env.workspace.primary))
            if cloned and cloned not in self._cloned_dirs:
                self._cloned_dirs.append(cloned)  # A2 5.1: 새로 복제한 저장소의 파일은 약한 꼬리표
        if result.ok and name == "files_read" and prepared is not None:
            read_path = str(prepared.args.get("path", ""))
            if ".ohbuba" in read_path and "uploads" in read_path:
                self._session.turn_uploads.append(read_path)
                if not self._session.citation_optional:
                    self._session.citation_optional = citation_optional_for(self._session.turn_message,
                                                                            self._session.turn_uploads)
        if result.ok and name == "files_edit" and prepared is not None:
            self._remember_written(prepared.args)
            written = str(prepared.args.get("path", ""))
            if written and written not in self._session.written_paths:
                self._session.written_paths.append(written)  # 제출 문서 속 주소 인용도 완료 검사에서 본다
        if result.ok and name in ("files_read", "shell_run"):
            self._note_local_read(f"{name}({self._source_label(prepared.args) if prepared else '?'})", text)
            if prepared is not None:  # 비밀 경로에서 읽은 값은 길이와 상관없이 따로 기억한다(2F-55 PR 1)
                self._gate.note_secret_read(name, prepared.args, result.text, self._env, self._source_label(prepared.args))
        if result.ok:
            run.fail_key, run.fail_count = "", 0
        else:
            run.fail_count = run.fail_count + 1 if key == run.fail_key else 1
            run.fail_key = key
            shown = redact(_shown_args(raw_args))
            last = run.failed_text.get(key, result.text) if repeat_blocked else result.text  # 차단 글이 아니라 실제 실패 까닭
            failure = " ".join(redact(last).split())
            run.fail_note = (name, shown[:120], failure[:300])
        if repeat_n >= self._config.limit("repeat_warn_at") and not repeat_blocked:
            text += (
                f"\n[경고] 같은 도구를 같은 인자로 {repeat_n}번째 호출했습니다. "
                "결과가 같다면 다른 방법을 쓰거나 사용자에게 알리세요."
            )
            run.warn(f"반복 호출 {name} ×{repeat_n}")
            self._observer.record_event(run.run_id, "repeat_call", f"{name} x{repeat_n}")
        self._limits.note_step(run, name, raw_args, prepared, result, text)
        blocked = (verdict is not None and not verdict.proceed) or self._audit.denied_after(audit_from, run.run_id)
        executed = prepared is not None and not blocked
        test_run = executed and name == "shell_run" and bool(_TEST_COMMAND.search(str(prepared.args.get("command", ""))))
        verify_status.note_tool(
            run, name, prepared, result, executed=executed,
            workspace_root=self._session.workspace.primary,
        )
        methods_hooks.after_tool(self, run, name, prepared, executed=executed)
        if executed:
            signal_hooks.after_tool(self, run, name, prepared.args, text, ok=result.ok,
                                    wrote=bool(getattr(prepared.tool, "writes_files", False)))
        contract_hooks.record_evidence(self, name, prepared, result, blocked=blocked, test_run=test_run,
                                       error_key=None if result.ok else limitreview.error_key(result.text))
        meta_notice.add_step(
            self, run, tool=name if prepared is not None else meta_notice.UNKNOWN_TOOL, args_key=key,
            result_text=result.text, ok=result.ok, blocked=blocked,  # 결과는 반복 경고를 붙이기 전의 글로 견준다
            wrote=executed and result.ok and bool(getattr(prepared.tool, "writes_files", False)),
            test_run=test_run)
        if not repeat_blocked and not done_blocked and name not in NON_WORK_TOOLS:
            changed = False
            if executed and result.ok:
                run.work_ok += 1
                changed = prepared.tool.action_class is not ActionClass.READ and not (
                    name == "shell_run" and classify_shell_command(
                        str(prepared.args.get("command", "")), shell=self._gate._shell,
                        workspace=str(self._env.workspace.primary), home=os.path.expanduser("~")).is_read_only)
            if executed and result.ok and changed and prepared is not None:
                label = f"{name}: {redact(self._source_label(prepared.args))[:80]}"
                if label not in run.executed_changes:
                    run.executed_changes.append(label)
                _call(self._approver, "note_midrun_change", len(run.executed_changes))
            if changed and name != "files_edit" and not test_run:
                run.done_calls.add(key)
            guards.note_result(run.failed, key, ok=result.ok, changed=changed, text=result.text)
            if not result.ok:
                run.failed_text[key] = redact(result.text)[:600]
        if executed:
            command = str(prepared.args.get("command", ""))
            read_only = prepared.tool.action_class is ActionClass.READ or (name == "shell_run" and classify_shell_command(
                command, shell=self._gate._shell, workspace=str(self._env.workspace.primary),
                home=os.path.expanduser("~")).is_read_only)
            run.calls_made.append({"name": name, "ok": result.ok, "args": prepared.args,
                                   "kind": result_check.kind_of(name, read_only=read_only)})
            checkpoint_hooks.note_step(
                run, name, "read" if prepared.tool.action_class is ActionClass.READ else "write",
                self._source_label(prepared.args),
                shell_read_only=name == "shell_run" and classify_shell_command(
                    command, shell=self._gate._shell, workspace=str(self._env.workspace.primary),
                    home=os.path.expanduser("~")).is_read_only)
        self._note_reread(run, name, result, text)
        self._observer.record_tool_call(
            run_id=run.run_id,
            name=name,
            args_hash=key.split(":", 1)[1],
            ok=result.ok,
            truncated=result.truncated,
            reread=bool(result.meta.get("reread")),
            repeat_n=repeat_n,
            latency_sec=latency,
            approval_wait_sec=approval_wait,
            exec_sec=self._exec_sec,
            fail_reason=result.meta.get("fail_reason") if not result.ok else None,
        )
        stall_notice.after_tool(self, run, name, stall_approvals)  # 감독 4단계: 거부 알림과 진척 신호
        if executed and not result.ok and self._memory.settings.enabled:  # 출처 기록 뒤에 붙인다(승인한 글은 외부 글이 아니다)
            command = str(prepared.args.get("command", "")) if name == "shell_run" else ""
            text += knowhow_inject.on_failure(self._knowhow.store, self._env.failures, run.knowhow_shown, name,
                                              command, result.text)
        if prepared is not None and self._midrun_count() > midrun_before:
            is_read = prepared.tool.action_class is ActionClass.READ or (
                name == "shell_run" and classify_shell_command(
                    str(prepared.args.get("command", "")), shell=self._gate._shell,
                    workspace=str(self._env.workspace.primary), home=os.path.expanduser("~")).is_read_only)
            if is_read:
                text += MIDRUN_STALE_READ_NOTE
        return {"role": "tool", "tool_call_id": call_id, "content": text}

    def _run_intent(self, call_id: str, raw_args: str) -> dict[str, Any]:
        """이해 기록은 컴퓨터를 건드리지 않는다: 게이트·카드·백업 없이 적고, 호출 횟수·영수증·정체 신호에 세지 않는다."""
        try:
            text = self._tools.get(intent_hooks.TOOL_NAME).run(json.loads(raw_args or "{}"), self._env).text
        except (ValueError, ToolError, AttributeError, TypeError):
            text = "기록하지 못했습니다. 다시 부르지 말고 작업을 진행하세요."
        return {"role": "tool", "tool_call_id": call_id, "content": text}

    def _attach_capture_images(self, session: Any) -> None:
        """screen_capture가 찍은 이미지를 표시 문구가 붙은 사용자 역할 메시지로 붙인다. 대화에는 최근 1장만 남긴다."""
        shots, self._pending_captures = self._pending_captures, []
        for info in shots:
            images_to_text(session.conversation)  # 이전 이미지는 글자 표시로
            session.conversation.append({"role": "user", "content": CAPTURE_HEAD, "x_images": [info["path"]],
                                         "x_capture": {k: info[k] for k in ("width", "height", "at")}})

    def _file_hash(self, args: dict[str, Any]) -> tuple[str, str] | None:
        try:
            full = self._session.workspace.resolve(str(args.get("path", "")), allow_outside=True, allow_uploads=True,
                                                   uploads_session=self._env.session_id)
            return full.as_posix(), hashlib.sha256(full.read_bytes()).hexdigest()
        except (OSError, ToolError, ValueError):
            return None

    def _remember_written(self, args: dict[str, Any]) -> None:
        """files_edit가 쓴 직후의 내용 해시를 기록한다(2F-16 D-1)."""
        found = self._file_hash(args)
        if found is not None:
            self._written_hashes[found[0]] = found[1]

    def _tag_brief(self) -> None:
        """작업대 요약에 외부 글 표시가 있으면 이 실행에 강한 꼬리표(A2 5.3: 저장된 외부 글을 '내 자료'로 읽지 않게)."""
        if workbench.EXTERNAL_MARK in workbench.current_brief(self._session.conversation_id):
            self._tag(source_tag.STRONG)

    def _tag(self, tag: str) -> None:
        """실행 꼬리표를 더하고, 꼬리표가 붙은 실행에서 저장하는 작업대 항목에 외부 글 표시가 붙게 한다(A2 5.3)."""
        self._gate.note_tag(tag)
        if self._gate.run_tag == source_tag.STRONG:  # 약한 꼬리표(셸 출력 등)까지 표시하면 다음 실행이 모두 강한 꼬리표가 된다
            self._env.workbench_external = True

    def _source_tag(self, tool: Any, args: dict[str, Any]) -> str:
        ws = self._env.workspace
        roots = tuple(str(r) for r in (*ws.roots, ws.original_root))
        return source_tag.tag_for_tool(tool, args, home=os.path.expanduser("~"), ws_roots=roots,
                                       cloned=self._cloned_dirs, upload_root=uploads_root())

    def _is_own_unchanged_file(self, args: dict[str, Any]) -> bool:
        """모델이 이번 세션에서 쓴 뒤 내용이 바뀌지 않은 파일인가(그러면 출처로 기록하지 않는다)."""
        found = self._file_hash(args)
        return found is not None and self._written_hashes.get(found[0]) == found[1]

    def _note_local_read(self, source: str, text: str) -> None:
        """내 컴퓨터에서 읽은 내용을 유출 기억에 넣는다. 주소 문자열은 내용이 아니므로 뺀다."""
        self._leak.note(source, _URL.sub(" ", redact(text)))

    def _record_searches(self, run: _RunState, searches: tuple[SearchCall, ...]) -> None:
        """공급자 서버가 실행한 검색을 감사 기록에 남기고, 사후 경고를 상태 줄에 띄운다.

        검색은 서버에서 모델 호출 도중에 실행되어 코드가 실행 전에 막을 수 없다. 그래서 검색어를 응답에서 읽은 뒤
        내 컴퓨터에서 읽은 내용이 20글자 이상 들어 있었는지, 비밀 값 모양이 있었는지 확인해 알린다."""
        run.tools_used = run.tools_used or bool(searches)
        for call in searches:
            subject = call.query or call.pattern or call.url or ""
            detail = f"{call.kind}"
            if call.url:
                detail += f" url={call.url}"
            if call.pattern:
                detail += f" pattern={call.pattern}"
            self._session.records.searched = True
            self._session.records.add_text(" ".join((call.url or "", *call.sources)))
            if call.sources:
                detail += f" 결과 주소 {len(call.sources)}개: " + ", ".join(call.sources)
            self._audit.write("web_search", run_id=run.run_id, tool="web_search", args=subject, detail=detail)
            for text in (call.query, call.pattern, call.url):
                if not text:
                    continue
                for hit in self._leak.check(decoded(text), self._session.user_texts, any_text=True):
                    run.warn(f"검색어에 내 컴퓨터 내용이 나감(사후 확인): `{hit.snippet[:40]}` ← {hit.source}")
                    self._audit.write("warning", run_id=run.run_id, tool="web_search", args=subject,
                                      detail=f"url_leak: {hit.source}: {hit.snippet}")
                if redact(text) != text:
                    run.warn("검색어에 비밀 값처럼 보이는 문자열이 있었음(이미 전송됨)")
                    self._audit.write("warning", run_id=run.run_id, tool="web_search", args=subject,
                                      detail="검색어에 비밀 값 모양(이미 전송됨)")
                if canary.contains(text, ohbuba_home()):  # A2 5.5: 서버에서 실행되는 검색은 사후 경고만 할 수 있다
                    run.warn("검색어에 미끼(카나리) 문자열이 있었음(이미 전송됨). 외부 글의 지시였을 수 있습니다")
                    self._audit.write("warning", run_id=run.run_id, tool="web_search", args=redact(subject),
                                      detail="canary: 검색어에 미끼 문자열(이미 전송됨)")

    @staticmethod
    def _source_label(args: dict[str, Any]) -> str:
        if isinstance(args.get("url"), str):
            return args["url"][:100]  # 웹 출처는 주소 전체가 보여야 경고가 쓸모 있다
        for key in ("path", "command", "pattern"):
            if isinstance(args.get(key), str):
                return args[key][:40]
        return "?"

    def _note_approval_timeout(self, run: _RunState, declined: bool) -> None:
        """카드를 띄웠는데 진행하지 못했고 시간 초과로 끝났으면 측정 이벤트를 남긴다(번호만)."""
        if declined and self._gate.approval_expired():
            self._observer.note_event(run.run_id, "approval_timeout", "")

    def _gated_run(self, run: _RunState, prepared: Prepared, verdict: Verdict | None = None) -> ToolResult:
        """게이트 검토 → 승인 해시 대조 → 의도 기록 → 실행 → 결과 기록 → 완료 표시 → 자동 커밋."""
        name, args, tool = prepared.name, prepared.args, prepared.tool
        forbidden = prohibit_hooks.check(self, run, prepared)  # 승인 카드보다 먼저: 허용한 뒤에 막지 않는다
        if forbidden is not None:
            return forbidden
        check_first = intent_checks.before_tool(self, run, name, args, tool)  # 읽기 유형의 첫 쓰기
        if check_first is not None:
            return ToolResult(False, check_first, keep_full=True)
        stopped = signal_hooks.before_tool(self, run, name, args, tool)  # 스킬 단계가 두 번 고쳐도 실패
        if stopped is not None:
            return ToolResult(False, stopped, keep_full=True)
        blocked_retry, step5c_hint = step5c_hooks.before_tool(self, run, name, args)
        if blocked_retry is not None:
            return ToolResult(False, blocked_retry, keep_full=True)
        if verdict is None and (later := step5c_hooks.defer(self, run, name, args, tool)) is not None:
            return ToolResult(False, later, keep_full=True)
        if verdict is None:
            verdict = self._gate.review(tool, args, self._env, run_id=run.run_id,
                                        user_texts=self._session.user_texts, model_note=self._model_note)
            self._note_approval_timeout(run, verdict.carded and not verdict.proceed)
        if not verdict.proceed:
            step5c_hooks.record_denial(self, run, name, args, reason=verdict.message, expired=self._gate.approval_expired(), carded=verdict.carded)
            return ToolResult(False, verdict.message, keep_full=True)
        intent_hooks.note_call(run, name, args, verdict.scope, intent_hooks.items(self))
        if getattr(tool, "writes_files", False):
            blocked = self._replay_block()
            if blocked is not None:
                self._audit.write("denial", run_id=run.run_id, tool=name, args=json.dumps(args, ensure_ascii=False),
                                  ok=False, detail="실패 사례 재생을 통과하지 못함")
                return ToolResult(False, blocked, keep_full=True)
        canonical = json.dumps(args, ensure_ascii=False, sort_keys=True)
        if verdict.grant is not None and not verdict.grant.matches(name, args):
            self._audit.write("denial", run_id=run.run_id, tool=name, args=canonical,
                              action_hash=action_hash(name, args), ok=False,
                              detail="승인한 내용과 실행할 내용의 해시가 달라 거절함")
            return ToolResult(
                False,
                "오류: 승인한 내용과 실행할 내용이 달라 실행하지 않았습니다.\n이유: 승인 뒤에 인자가 바뀌었습니다(해시 잠금).\n"
                "다음: 다시 호출해 새 승인을 받으세요.",
                keep_full=True,
            )
        checked = dryrun_block.check(self._gate, run, tool, args, self._env, self._session.user_texts,  # 감독 6단계
                                     self._session.web_pages, enabled=self._extra_block_enabled(), why=verdict.why)
        if checked.block:  # 게이트는 통과했지만 이 동작 하나만 실행하지 않는다
            run.warn(checked.block)
            _progress(self._approver, "tool", "⚠ " + checked.block)
            self._audit.write("denial", run_id=run.run_id, tool=name, args=canonical,
                              action_hash=action_hash(name, args), ok=False, detail=checked.block)
            return ToolResult(False, SECURITY_DENIED_TEXT, keep_full=True)
        if checked.warn:
            run.warn(checked.warn)
            _progress(self._approver, "tool", "⚠ " + checked.warn)
        intent = None
        if verdict.grant is not None:
            intent = self._audit.begin_intent(run_id=run.run_id, tool=name, args=canonical,
                                              action_hash=verdict.grant.hash)
        step_text = _tool_step(name, args)
        if step_text == run.last_step:
            run.step_repeat += 1
        else:
            run.last_step, run.step_repeat = step_text, 1
        if run.step_repeat > 1:
            step_text = f"{step_text} ({run.step_repeat}번째)"
        if not _internal_tool(name, tool):
            _progress(self._approver, "tool", step_text)
        if name in MAJOR_TOOLS:
            _call(self._approver, "work_event", step_text)
        guard = None if (verdict.protected and verdict.carded) else self._config_guard_snapshot(run)
        folder = self._unattended.folder_guard if self._unattended is not None else None
        folder_snap = folder.snapshot() if folder is not None else None
        write_lock = None
        if name in locks.WRITE_TOOLS:  # 같은 작업 폴더에 쓰는 도구는 한 번에 하나: 다른 대화가 쓰는 중이면 안내하고 기다린다
            write_lock = locks.folder_lock(str(self._env.workspace.original_root))
            locks.acquire(write_lock, locks.FOLDER_WAIT)
        snapshot = original = None
        prohibit_note = ""
        exec_start = self._clock.monotonic()
        try:  # 잠금을 잡은 뒤에는 훅에서 예외가 나도 잠금을 풀고 일회성 승인을 지운다
            snapshot = prohibit_hooks.before_shell(self, name, args)  # 금지한 파일만 명령 직전에 저장한다
            original = original_watch.before(self, name, args)
            self._env.grant, self._env.outside_ok = verdict.grant, verdict.outside_ok
            self._env.approved_risks = verdict.tags
            exec_start = self._clock.monotonic()
            result = self._tools.run_prepared(prepared, self._env)
        finally:
            try:
                prohibit_note = prohibit_hooks.after_shell(self, run, snapshot)
                original_watch.after(self, original)
                self._gate.after_shell(self._env)
            finally:
                if write_lock is not None:
                    write_lock.release()
                self._exec_sec = self._clock.monotonic() - exec_start  # 승인 뒤 도구가 돈 시간(2F-14)
                self._env.grant, self._env.outside_ok = None, False
                self._env.approved_risks = frozenset()
                restored = self._config_guard_restore(guard, run)
                changed = folder.restore_if_changed(folder_snap) if folder is not None else []
        if changed:  # 예약 실행은 승인과 상관없이 예약 정의를 바꿀 수 없다
            names = ", ".join(changed)
            self._audit.write("denial", run_id=run.run_id, tool=name, args=canonical, ok=False,
                              detail=f"예약 실행이 바꾼 예약 정의를 되돌림: {names}")
            result = replace(result, ok=False, keep_full=True, text=(
                f"{result.text}\n\n오류: 이 도구 호출이 예약 정의({names})를 바꿔서 이전 상태로 되돌렸습니다.\n"
                "이유: 예약 실행은 예약을 만들거나 바꾸거나 지울 수 없습니다. 예약은 사용자만 만듭니다.\n"
                "다음: 다시 시도하지 마세요."))
        if restored:
            keys = ", ".join(restored)
            self._audit.write("denial", run_id=run.run_id, tool=name, args=canonical, ok=False,
                              detail=f"승인 없이 바뀐 보호 설정을 되돌림: {keys}")
            _progress(self._approver, "tool", "⚠ 승인 없이 바뀐 보호 설정을 되돌렸습니다")
            result = replace(result, ok=False, keep_full=True, text=(
                f"{result.text}\n\n오류: 이 도구 호출이 보호 설정({keys})을 승인 없이 바꿔서 이전 값으로 되돌렸습니다.\n"
                "이유: 승인 수준, 기억 저장 모드, 예산·실행 한도, 토큰·인증·보안 설정은 사용자가 화면이나 명령으로만 바꿉니다.\n"
                "다음: 다시 시도하지 말고, 필요하면 사용자에게 직접 바꿔 달라고 요청하세요."))
        self._audit.write("result", run_id=run.run_id, tool=name, action_hash=action_hash(name, args),
                          ok=result.ok, detail=result.text)
        if result.tool_error:  # 사용자 거절(denial)과 구분해서 남긴다
            self._audit.write("tool_error", run_id=run.run_id, tool=name, args=canonical,
                              action_hash=action_hash(name, args), ok=False,
                              detail=("승인됨, 실행 중 오류: " if verdict.grant is not None else "도구 오류: ")
                              + result.text.splitlines()[0])
        if intent is not None:
            self._audit.finish_intent(intent)  # 완료 표시는 결과 기록 뒤에
        if getattr(tool, "writes_files", False):
            self._autocommit(run, f"ohbuba: {name} {self._source_label(args)}")
        if name == "shell_run" and result.ok and not verdict.carded \
                and getattr(self._approver, "approval_mode", None) in (AUTO, HIGH_ONLY):
            run.auto_installs.extend(shellrisk.package_installs(str(args.get("command", "")), shell=self._gate._shell))
        intent_checks.after_tool(self, run, name, args, tool, ok=result.ok)
        step5c_hooks.after_tool(self, run, name, args, ok=result.ok, data=result.meta.get("batch"))
        if step5c_hint:
            result = replace(result, text=result.text + "\n\n" + step5c_hint, keep_full=True)
        if prohibit_note:
            result = replace(result, text=result.text + prohibit_note, keep_full=True)
        self._count_receipt(run, name, tool, result)  # 여기까지 온 호출만 실제로 실행됐다(거절·인자 오류는 세지 않는다)
        if name == "shell_run":
            self._note_model_test(args, result)
        return result

    def _extra_block_enabled(self) -> bool:
        """설정 `supervisor.extra_block.enabled`(기본 켬). 분명히 false일 때만 끈다."""
        raw = self._config.raw.get("supervisor")
        sub = raw.get("extra_block") if isinstance(raw, dict) else None
        return not (isinstance(sub, dict) and sub.get("enabled") is False)

    def _config_guard_snapshot(self, run: _RunState) -> Any:
        try:
            from ohbuba import config_store
            from ohbuba.safety.config_guard import ConfigGuard

            return ConfigGuard(config_store.config_file(self.config_path)).snapshot()
        except Exception as exc:  # noqa: BLE001 - 감시를 못 켜도 도구는 돈다. 대신 꺼졌다는 사실을 남긴다
            logging.getLogger("ohbuba").warning("설정 감시 스냅샷 실패: %s", type(exc).__name__)
            run.warn("설정 감시를 켜지 못했습니다: 이번 도구가 보호 설정을 바꿔도 되돌리지 못합니다")
            return None

    def _config_guard_restore(self, snap: Any, run: _RunState) -> list[str]:
        if snap is None:
            return []
        try:
            from ohbuba.safety.config_guard import ConfigGuard

            return ConfigGuard(snap.path).restore_if_changed(snap)
        except Exception as exc:  # noqa: BLE001
            logging.getLogger("ohbuba").warning("설정 감시 확인 실패: %s", type(exc).__name__)
            run.warn("설정 감시가 확인하지 못했습니다: 보호 설정이 바뀌었는지 `/상태`와 설정 파일을 확인하세요")
            return []

    def _autocommit(self, run: _RunState, message: str) -> None:
        ws = self._session.workspace
        if ws.worktree is None:
            return
        done = worktree.autocommit(ws.git, ws.worktree, redact(message))
        if done.committed:
            self._audit.write("commit", run_id=run.run_id, detail=message)
        elif done.error:
            self._audit.write("commit", run_id=run.run_id, ok=False, detail=done.error)
            run.warn(done.error)

    # ------------------------------------------------------------ 재시작 규칙
    def recover_pending(self) -> list[str]:
        """완료 표시가 없는 이전 외부 행동을 알리고 다시 실행할지 묻는다. 자동으로 다시 실행하지 않는다."""
        notes: list[str] = []
        for intent in self._audit.pending_intents():
            try:
                args = json.loads(intent.args)
            except ValueError:
                args = {}
            card = Card(
                title="이전에 시도한 행동(완료 표시 없음)",
                tool=intent.tool,
                command_text=f"{intent.tool} {intent.args}",
                impact="이전 실행이 끝까지 갔는지 알 수 없습니다. 다시 실행하면 같은 행동이 한 번 더 일어날 수 있습니다.",
                reversible="알 수 없음",
                reasons=["재시작 전에 시도했지만 완료 표시가 없는 행동입니다. 자동으로 다시 실행하지 않고 묻습니다."],
                action_hash=intent.action_hash,
                args=args,
                decided=True,  # 끊긴 외부 행동의 재실행은 승인 방식으로 넘기지 않는다
            )
            if not self._approver.ask(card):
                self._audit.finish_intent(intent.id, "declined")
                self._audit.write("recovery", tool=intent.tool, args=intent.args, action_hash=intent.action_hash,
                                  ok=False, detail=unanswered(self._approver) or "다시 실행하지 않기로 함")
                notes.append(f"이전에 시도한 {intent.tool}은(는) 다시 실행하지 않았습니다.")
                continue
            notes.append(self._rerun(intent, args))
        return notes

    def _rerun(self, intent: Any, args: dict[str, Any]) -> str:
        if action_hash(intent.tool, args) != intent.action_hash:
            self._audit.finish_intent(intent.id, "declined")
            return f"이전 {intent.tool}은(는) 기록된 내용이 가려졌거나 바뀌어 같은 내용으로 다시 실행할 수 없습니다."
        run_id = self._observer.start_run(self._session.session_id)
        try:
            prepared = self._tools.prepare(intent.tool, json.dumps(args))
        except ToolError as exc:
            self._audit.finish_intent(intent.id, "declined")
            self._observer.end_run(run_id, "recovery")
            return exc.format()
        # 사용자가 방금 이 정확한 내용을 승인했으므로 같은 해시의 증표를 만든다
        self._env.grant = Grant(intent.tool, intent.action_hash)
        try:
            result = self._tools.run_prepared(prepared, self._env)
        finally:
            self._env.grant = None
        self._audit.write("recovery", run_id=run_id, tool=intent.tool, args=intent.args,
                          action_hash=intent.action_hash, ok=result.ok, detail=result.text)
        self._audit.finish_intent(intent.id, "redone")
        self._observer.end_run(run_id, "recovery")
        return f"이전에 시도한 {intent.tool}을(를) 다시 실행했습니다: {redact(result.text)[:300]}"

    def _note_reread(self, run: _RunState, name: str, result: Any, text: str) -> None:
        """2F-44 C: 한 실행에서 같은 읽기(같은 경로·범위·파일 상태)의 두 번째 이후를 숫자로만 기록한다. 읽기 결과는 바꾸지 않는다."""
        try:
            sig = result.meta.get("read_sig") if name == "files_read" and result.ok else None
            if not sig:
                return
            seen = run.reads.get(sig)
            if seen is None:
                run.reads[sig] = [1, run.calls]
                return
            seen[0] += 1
            try:  # 압축기는 이 실행에서 마지막으로 압축한 시점만 안다: 그 뒤라면 사이에 압축이 있었다
                state = self._compactor._state
                last = state.compacted_at if state.run_id == run.run_id else None
                compacted = "yes" if last is not None and last >= seen[1] else "no"
            except AttributeError:
                compacted = "unknown"
            seen[1] = run.calls
            self._observer.note_event(run.run_id, "reread_detected",
                                      f"n={seen[0]},tokens={estimate_tokens(text)},ext={result.meta.get('read_ext', 'none')},compacted={compacted}")
        except Exception:  # noqa: BLE001 - 측정 기록 때문에 읽기가 실패하면 안 된다
            return

    @staticmethod
    def _args_key(name: str, raw_args: str) -> str:
        try:
            canonical = json.dumps(json.loads(raw_args or "{}"), sort_keys=True, ensure_ascii=False)
        except ValueError:
            canonical = raw_args
        return f"{name}:{hashlib.sha256(canonical.encode('utf-8')).hexdigest()[:16]}"

    def _first_check_failure(self) -> str | None:
        self._passed_checks = []
        self._session.tests_unspecified = False
        self._session.lint_notes = ()
        self._session.tests_passed = None
        for check in self.completion_checks:
            failure = check(self._session)
            if failure is not None:
                return failure
            self._passed_checks.append(getattr(check, "name", "검사"))
        return None

    def _retry_or_stop(self, run: _RunState, failure: str) -> _Ending | None:
        """실패면 None을 돌려 루프를 계속하고, 멈추면 검사 실패 종료를 돌려준다."""
        run.check_failures.append(failure)
        if TIMED_OUT_NOTE in failure:  # 시간 초과는 코드 문제가 아닐 수 있어 모델에게 다시 시키지 않는다(점검 B C5)
            return self._check_stop(run, failure, "검사를 끝내지 못했습니다(시간 초과). 코드 문제가 아닐 수 있어 다시 시도하지 않았습니다. "
                                                  "설정의 limits.check_timeout_sec를 늘리거나 돌릴 테스트를 지정하세요.",
                                   key="limits.check_timeout_sec", limit=self._config.limit("check_timeout_sec"), unit="count")
        similar = any(_similar(failure, old) for old in run.check_failures[:-1])
        stuck.raise_effort(self, run)
        advice = ""
        if len(run.check_failures) >= 2 and len(run.check_failures) - 1 < self._config.limit("check_retries"):
            advice = stuck.advise(self, run, failure)  # 검사가 두 번 실패했다
        if similar and not advice:
            return self._check_stop(run, failure, "같거나 비슷한 실패가 되풀이되어 재시도를 멈췄습니다.",
                                   used=len(run.check_failures))
        if len(run.check_failures) - 1 >= self._config.limit("check_retries"):
            return self._check_stop(run, failure, "완료 검사 재시도가 상한에 닿았습니다.",
                                   key="limits.check_retries", used=len(run.check_failures) - 1,
                                   limit=self._config.limit("check_retries"), unit="count")
        now = self._observer.run_tokens(run.run_id)
        if run.check_retry_base is None:
            run.check_retry_base = now  # 검사가 통과해 지워질 때까지 같은 기준점을 쓴다(실행당 재시도 총량)
        retry_tokens = now - run.check_retry_base
        if retry_tokens > self._config.limit("check_retry_max_tokens"):
            return self._check_stop(run, failure, "재시도 토큰 상한에 닿았습니다.",
                                   key="limits.check_retry_max_tokens", used=retry_tokens,
                                   limit=self._config.limit("check_retry_max_tokens"), unit="tokens")
        summary = "\n".join(
            f"{index}. {item.splitlines()[0][:160]}" for index, item in enumerate(run.check_failures, 1)
        )
        self._session.conversation.append({
            "role": "user",
            "content": f"{CHECK_RETRY_HEAD} {failure}\n이전 시도 요약:\n{summary}" + (f"\n\n{advice}" if advice else ""),
        })
        run.retry_next = True
        self._observer.record_event(run.run_id, "check_retry", f"{failure.splitlines()[0][:160]} | 재시도토큰={retry_tokens}")
        return None

    def _check_stop(self, run: _RunState, failure: str, why: str, **record: Any) -> _Ending:
        detail = failure.splitlines()[0][:300]
        ending = self._stop(
            run, "check_failed", "검사 실패",
            f"{why} {detail}",
            "같은 방식으로 다시 시도하지 말고 사용자에게 알리세요.",
            **record,
        )
        answer = redact(self._session.pending_answer or "")
        # 검증되지 않은 답과 사유를 감사 기록에 남긴다(전체 원문, 비밀은 가림). 사용자에게는 출구가 코드로 표시를 붙인다.
        self._audit.write("check_failed", run_id=run.run_id, tool="completion_check", args=answer,
                          detail=f"{why} {detail}")
        return dataclasses.replace(ending, failed_check=detail, unchecked_answer=answer)

    def _note_model_test(self, args: Any, result: ToolResult) -> None:
        """모델이 이번 실행에서 테스트 명령을 돌려 통과시켰는지 기록한다(완료 검사 카드와 답의 상태 줄에 쓴다)."""
        command = str(args.get("command", "")) if isinstance(args, dict) else ""
        if result.ok and runs_program(command):
            self._session.program_ran = True
        if not result.ok or not _TEST_COMMAND.search(command):
            return
        counts = [int(n) for n in _PASSED_COUNT.findall(result.text)]
        passed = max(counts) if counts else 0
        fp = workspace_fingerprint(self._session.workspace.primary)
        prev_fp = self._session.model_tests_fingerprint
        previous = self._session.model_tests_passed if (prev_fp is not None and prev_fp == fp) else None
        self._session.model_tests_passed = max(previous or 0, passed)
        self._session.model_tests_fingerprint = fp

    def _assemble_answer(self, model_text: str) -> str:
        """코드 작업의 답은 검사 결과 아래에 모델의 설명을 붙인다. 이번 턴에 파일을 바꾸지 않았으면 모델의 답을 그대로 쓴다."""
        session = self._session
        wrote = self._run is not None and self._run.receipt.writes_ok > 0
        changed = changed_paths(session) if wrote else None
        if session.profile == "coder" and changed and self._passed_checks:
            rules = constraints_from(self._ledger.entries(kind="instruction"), session.user_texts)
            head = "검사 통과, 화면 확인 대기" if rules.visual else "검사 통과"
            lines = [head, *self._check_lines()]
            text = "\n".join(lines) + self._unspecified_note() + self._lint_note()
            if model_text.strip():
                text += "\n\n" + model_text.strip()
            return text
        extra = (self._unspecified_note() + self._lint_note()) if session.profile == "coder" and changed else ""
        return model_text + extra

    def _lint_note(self) -> str:
        notes = tuple(self._session.lint_notes or ())
        self._session.lint_notes = ()
        return "".join("\n" + note for note in notes)

    def _unspecified_note(self) -> str:
        session = self._session
        if not session.tests_unspecified:
            return ""
        session.tests_unspecified = False  # 한 번만 붙인다
        if self._tests_confirmed():
            return ""  # 확인함 줄이 이미 있다
        if session.program_ran:  # 테스트는 없지만 만든 프로그램을 직접 실행해 봤다
            return "\n프로그램을 직접 실행해 확인함(테스트는 없음)"
        return "\n실행해 확인하지 않음"

    def _tests_confirmed(self) -> str:
        """이번 실행에서 테스트가 실제로 돌아 통과했으면 그 한 줄, 아니면 빈 문자열."""
        session = self._session
        if session.model_tests_passed is not None and not model_tests_fresh(session):
            session.model_tests_passed = None
            session.model_tests_fingerprint = None
        if session.model_tests_passed is None and session.tests_passed is None:
            return ""
        count = max(session.model_tests_passed or 0, session.tests_passed or 0)
        return f"코드를 실행해 확인함(테스트 {count}개 통과)" if count else "코드를 실행해 확인함(테스트 통과)"

    def _check_lines(self) -> list[str]:
        """검사 결과 줄. 테스트 줄은 실제로 실행해 확인했는지로 바꿔 한 줄만 쓴다."""
        confirmed = self._tests_confirmed()
        out = []
        for name in self._passed_checks:
            if name == "tests":
                if confirmed:
                    out.append(f"- {confirmed}")
                elif tests_forbidden_now(self._session):
                    out.append("- 시험은 돌리지 않음")
                elif not self._session.tests_unspecified:
                    out.append("- tests: 통과")
                continue
            out.append(f"- {name}: 통과")
        return out

    def _replay_block(self) -> str | None:
        cases = self._observer.rows("failure_cases")
        if not cases:
            return None
        report = run_cases(
            [(row["wrong_result"], row["catching_check"]) for row in cases],
            self._session.workspace.primary,
            self._config.limit("check_timeout_sec"),
        )
        if report.ok:
            return None
        return ToolError(
            "실패 사례 재생을 통과하지 못해 코드를 바꾸지 않음",
            report.text[:500],
            "ohbuba replay로 확인하세요. 재생이 통과하기 전에는 파일을 바꾸지 않습니다.",
        ).format()

    def set_profile(self, name: str) -> str:
        if name not in ("coder", "general"):
            return "프로필은 coder 또는 general입니다. 예: /프로필 coder"
        self._session.profile = name
        what = "코드 작업" if name == "coder" else "일반 질문"
        return f"현재 프로필: {name}({what}). 다음 메시지부터 이 방식으로 일합니다."

    def tidy(self) -> str:
        """장부, 계획, 최근 산출물 참조만 남기고 대화 원문을 비운다."""
        key = self._ledger.session_id
        try:
            self.new_conversation()
        except ConversationBusy:
            return "작업이 실행 중이라 대화를 비울 수 없습니다. 먼저 중지하세요."
        self._active_context().ledger_key = key  # /정리만 앞 대화의 지시·결정을 이어받는다(저장 형식은 그대로)
        return "대화를 비웠습니다. 새 대화로 시작합니다. 장부, 계획, 최근 산출물 참조는 그대로입니다."

    def review(self) -> str | None:
        """사용자가 요청할 때만 같은 맥락에서 한 번 검토한다. 응답은 출구로만 나간다."""
        try:
            return self._review()
        finally:
            locks.BUDGET.leave()  # 어느 길로 끝나도 예산 직렬화를 놓는다

    def _review(self) -> str | None:
        session = self._session
        limit = self._config.limit("review_per_session")
        if session.review_count >= limit:
            return f"검토는 한 세션에 {limit}번까지입니다. 이번 요청은 실행하지 않았고 파일도 바꾸지 않았습니다."
        assembled = assemble(
            system_prompt=session.system_prompt,
            tools=[],
            conversation=session.conversation,
            tail=self._tail(),
        )
        ask = (
            "완료 기준마다 아래 형식으로만 답하세요. 파일을 바꾸지 마세요.\n"
            "기준: 이름\n판정: PASS 또는 REVISE\n인용: 문제 원문\n이유: 한 줄\n수정: 방향\n"
            "문제가 없으면 PASS, 고칠 부분이 있으면 REVISE입니다."
        )
        messages = [*assembled.messages, {"role": "user", "content": ask}]
        if estimate_messages_tokens(messages) > self._config.limit("review_max_tokens"):
            return "검토를 시작하지 않았습니다. 토큰 상한을 넘습니다. /정리 또는 새 세션을 사용하세요."
        run_id = self._observer.start_run(session.session_id)
        self.last_run_id = run_id
        self.last_stop = None
        self._observer.mark_review(run_id)
        self._hold_budget()
        stop = self._daily_budget_stop(_RunState(run_id=run_id, started=self._clock.monotonic()))
        if stop is not None:  # 검토 횟수는 쓰지 않는다
            locks.BUDGET.leave()
            self._observer.end_run(run_id, stop.run_status)
            finish(self._sink, "error", self.status_info(), error=stop.error)
            return None
        session.review_count += 1
        timeout = float(self._config.limit("review_timeout_sec"))
        wall_start, mono_start = self._clock.time(), self._clock.monotonic()
        self._runless_call_id = run_id  # 재시도 중 실패한 시도도 이 기록에 남긴다(점검 A 낮음 5-15)
        try:
            response = self._model.complete(ModelRequest(
                messages=messages, tools=[], conv_id=session.conv_id, model=self._model_name,
                reasoning_effort=self._call_effort(), purpose="review", timeout_sec=timeout,
            ))
        except (ModelError, ProviderPause) as exc:  # ProviderPause는 ModelError가 아니다(점검 B C2)
            self._observer.end_run(run_id, "model_error")
            finish(self._sink, "error", self.status_info(), error=exc)
            return None
        finally:
            self._runless_call_id = None
        usage = response.usage
        table = self._config.price_table(self._model_name)
        cost = None if table is None else call_cost_usd(
            usage.input_tokens, usage.cached_tokens, usage.output_tokens, table,
            search_calls=usage.search_calls, search_usd_per_call=self._config.search_usd_per_call,
        )  # 검토 비용도 하루 합계에 넣는다(점검 B C2)
        self._observer.record_call(
            run_id=run_id, session_id=session.session_id, conv_id=session.conv_id, purpose="review",
            model=self._model_name, started_at=wall_start, latency_sec=self._clock.monotonic() - mono_start,
            usage=usage, tool_calls=0, slow=False, cost_usd=cost,
        )
        locks.BUDGET.leave()
        text = intent_hooks.visible(self, response.text or "")
        revise = any(item.upper() == "REVISE" for item in re.findall(r"판정:\s*(PASS|REVISE)", text))
        recognized = bool(re.findall(r"판정:\s*(PASS|REVISE)", text))
        self._observer.end_run(run_id, "review_revise" if revise else "review_pass")
        if revise:
            self.handle(
                "검토가 REVISE입니다. 아래에 지적된 부분만 고치세요. 다른 내용은 바꾸지 마세요.\n" + text,
                nudge=False, own_words=False
            )
            if changed_paths(session):
                self._observer.add_review_fix(run_id)
                if self.last_run_id is not None:
                    self._observer.add_review_fix(self.last_run_id)
            return None
        session.pending_answer = text
        failure = self._first_check_failure()
        if not recognized:
            failure = failure or "검토 결과를 PASS 또는 REVISE로 읽지 못했습니다. 파일을 바꾸지 않았습니다."
        if failure:
            finish(
                self._sink, "error", self.status_info(),
                error=OhbubaError("검사 실패", failure[:500], "검토 지적만 반영해 다시 요청하세요."),
            )
            return None
        finish(self._sink, "answer", self.status_info(), text=redact(text), checks_cleared=True)
        return None

    # ------------------------------------------------------------ 패치
    def _collect_patch(self) -> tuple[PatchInfo | None, str | None]:
        """작업 복사본의 변경을 패치로 만든다. 지난번과 같은 패치는 다시 보여 주지 않는다."""
        ws = self._session.workspace
        if ws.worktree is None:
            return None, None
        try:
            patch = worktree.make_patch(ws.git, ws.worktree, self._session.session_id)
        except ToolError as exc:
            return None, exc.what
        if patch is None or patch.path is None:
            return None, None
        digest = hashlib.sha256(patch.text.encode("utf-8")).hexdigest()
        if digest == self._last_patch_hash:
            return None, None
        self._last_patch_hash = digest
        self._env.artifacts.record(ws.display_original(patch.path), "패치")
        binary = "Binary files " in patch.text or "GIT binary patch" in patch.text
        sections = [part for part in patch.text.split("diff --git ") if part.strip()]
        binary_only = binary and all("Binary files " in part or "GIT binary patch" in part for part in sections)
        return PatchInfo(patch.text, patch.files, ws.display_original(patch.path), binary, binary_only,
                         original_watch.note(self._session)), None


def _similar(left: str, right: str) -> bool:
    def norm(text: str) -> str:
        first = text.strip().splitlines()[0] if text.strip() else ""
        return re.sub(r"\s+", " ", first).casefold()

    return norm(left) == norm(right)
