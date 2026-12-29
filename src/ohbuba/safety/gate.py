"""안전 게이트. 도구를 실행하기 전에 위험을 알아내 승인 카드를 띄우고 결과를 감사 기록에 남긴다.

판단 기준은 두 가지뿐이다.
1) 도구가 선언한 분류: 밖으로 나가는 도구와 개별 승인 도구는 항상 카드가 뜬다.
2) 입력을 본 경고: 셸 명령의 위험, 작업 공간 밖/민감한 경로 읽기, 외부 문장이 인자로 들어온 경우.
카드는 막는 장치가 아니라 사용자가 결정하게 하는 장치다. 사용자가 확인하면 진행한다.
"""

from __future__ import annotations

import functools
import json
import os
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from ohbuba.attachments.names import is_upload_path
from ohbuba.errors import ToolError
from ohbuba.safety import (
    canary,
    card_cuts,
    card_query,
    cardfacts,
    gitloss,
    modes,
    shellrisk,
    signals,
    source_tag,
    unrecoverable,
)
from ohbuba.safety import origin as origin_mod
from ohbuba.safety import plan_grant as plan_grant_mod
from ohbuba.safety import rules as rules_mod
from ohbuba.safety.actions import ActionClass, ActionPreview, needs_individual_approval
from ohbuba.safety.allow_ledger import ActionLog, AllowLedger, ProcessFileLedger
from ohbuba.safety.approval import (
    NO_ANSWER,
    Approver,
    Card,
    Grant,
    action_hash,
    unanswered,
    unanswered_text,
)
from ohbuba.safety.approvallog import CARDLESS, ApprovalLog
from ohbuba.safety.audit import AuditLog
from ohbuba.safety.backup import BackupConfig, shell_writes
from ohbuba.safety.conversation_memory import AllValuesMasker, ConversationMemory
from ohbuba.safety.decision import (
    A2_RULES,
    SHELL_PUSH_GUIDE,
    ActionKind,
    Channel,
    DecisionEngine,
    DecisionInput,
    TargetKind,
    VerdictKind,
    extract_user_named_folders,
    is_under_user_named_folder,
    named_folder_refusal,
)
from ohbuba.safety.pathcheck import is_within, real_path
from ohbuba.safety.paths import expand as paths_expand
from ohbuba.safety.paths import inside, is_sensitive_path, resolve_home, short_home, shown_sensitive
from ohbuba.safety.provenance import Provenance
from ohbuba.safety.readonly_shell import (
    card_log_entry,
    classify_shell_command,
    is_session_once_eligible,
)
from ohbuba.safety.run_state import RunState
from ohbuba.safety.scope import (
    SHELL_SCOPE,
    Scope,
    in_captures,
    is_a1_protected_path,
    is_auth_file,
    is_readable_record,
    local_api_hit,
    protected_link_target,
    shell_protected,
    shell_protected_links,
    shown_target,
    strongest,
    tool_scope,
    under_ohbuba_home,
)
from ohbuba.safety.secret_values import SecretValues
from ohbuba.safety.secrets import redact
from ohbuba.safety.shellrisk import HIGH_RISK_CATEGORIES
from ohbuba.safety.snapshot import ShellSnapshot
from ohbuba.safety.urlrisk import PRIVATE, decoded, decoded_values, opaque_values
from ohbuba.skills import guard as skill_guard
from ohbuba.tools.base import ToolEnv, tool_error_text
from ohbuba.tools.files_delete import NON_GIT_WARNING


def _ohbuba_home() -> str:
    from ohbuba.config import ohbuba_home

    return str(ohbuba_home())

LEARN_MAX_PER_RUN = 3  # A2 6.4: 한 실행이 끝날 때 보이는 규칙 제안 수 상한
MEMORY_WRITE_TOOLS = ("memory_save", "memory_update")  # 대화가 끝나도 남는 기억에 새 글을 쓰는 도구(2F-55 PR 2·3)
MEMORY_COPY_MIN = 20  # 읽은 내용과 이만큼 겹치는 글을 기억하려 하면 카드(2F-55 PR 3)
MODE_HINT_TEXT = ("지금 승인 모드가 '중위험까지 확인'이라 삭제·전송 같은 일에 카드가 뜹니다. 카드를 줄이려면 기본값 "
                  "'고위험만 확인'으로 바꿀 수 있습니다(대부분 알림만 하고 실행합니다): 컴퓨터에서 `/설정 승인수준 고위험만 확인`. "
                  "바꿀지는 정하시면 됩니다.")
PAUSE_ASKED_DETAIL = "자동 모드: 고위험 작업이 많아 멈췄고 사용자가 계속하지 않음"
PAUSE_AUTO_DETAIL = "자동 모드: 고위험 작업이 일시 멈춤 기준을 넘어 묻지 않고 실행하지 않음"
PAUSE_WHAT = "자동 모드: 고위험 작업이 많아 멈춤"
PAUSE_AUTO_TEXT = ("오류: 고위험 작업이 일시 멈춤 기준(approvals.auto.pause_after_high_risk)을 넘어 실행하지 않았습니다.\n"
                   "다음: 같은 행동을 다시 시도하지 말고 사용자에게 알리세요.")
# 중위험까지 확인에서 카드도 알림도 없이 진행하는 셸 명령(이유 이름: 승인 기록에 남길 글)
QUIET_RELAXED = {"빌드·시험": "git 폴더의 빌드·시험이라 묻지 않고 진행",
                 "참조 삭제": "커밋 번호를 적은 참조 삭제라 묻지 않고 진행(답에 복구 명령)"}
AUTO_NO_CARD_TEXT = ("오류: 자동 모드에서는 승인 카드를 띄우지 않으므로 이 행동은 하지 않았습니다.\n"
                     "이유: {why}\n다음: 같은 행동을 다시 시도하지 말고, 필요하면 사용자에게 승인 방식을 바꾼 뒤 다시 시키라고 알리세요.")
AUTO_PASS_WHY = "자동 모드 통과"
LOST_WARNING = "되살릴 수 없습니다: 지우거나 덮어쓸 파일 중 git으로도 백업으로도 되돌릴 수 없는 것이 있습니다."
NON_GIT_EDIT_WARNING = ("이 폴더는 git 저장소가 아니라 자동 되돌리기가 없습니다. 수정 전 원본을 백업해 두지만, "
                        "백업은 세션 단위이며 ~/.ohbuba/ 아래에 보관됩니다. 계속할까요?")
NON_GIT_OVERWRITE_WARNING = "이 폴더는 git 저장소가 아니라서 덮어쓰면 되돌릴 수 없습니다(원본은 백업해 둡니다)."
# A2 4.1.5: 보안 거부(보호 항목, 비밀 경로·비밀 값, 꼬리표 때문에 막힌 행동)는 사유와 상관없이 모델에게 같은 문구로 알린다.
# 자세한 이유는 감사 기록과 사용자 화면(실행 끝의 알림 줄)에만 남긴다. 올바른 경로 안내(예: 푸시는 git_push)는 그대로 알린다.
SECURITY_DENIED_TEXT = "오류: 허용되지 않음\n다음: 같은 시도를 반복하지 말고, 필요하면 사용자에게 알리세요."
NON_GIT_SHELL_NOTE = "이 폴더는 git이 아니라서, 셸 명령으로 바뀌는 파일은 백업되지 않을 수 있습니다."  # X1: 세션당 한 번
BATCH_SHOWN_MAX = 50  # 묶음 카드에 보여 주는 대상 수(넘으면 "외 N개")


def _exact_key(tool: Any, args: dict[str, Any]) -> str | None:
    """사용자 도구의 허용 규칙 열쇠(정확히 같은 인자 + 도구 해시). 사용자 도구가 아니면 None."""
    hook = getattr(tool, "rule_match", None)
    return str(hook(args) or "") if callable(hook) else None


def _is_upload(raw: str) -> bool:
    return is_upload_path(Path(os.path.expanduser(raw)))


def _creates_file(name: str, args: dict[str, Any], env: Any) -> bool:
    """files_edit가 아직 없는 파일을 새로 만드는가(카드에 "새 파일 만들기"로 보인다)."""
    if name != "files_edit" or args.get("start_line") != 1 or args.get("end_line") != 0 or args.get("old_text"):
        return False
    try:
        return not env.workspace.resolve(str(args.get("path", "")), extra="write").exists()
    except (ToolError, ValueError, OSError):
        return False


def _edit_command(args: dict[str, Any], *, new_file: bool = False) -> str:
    """files_edit 카드의 명령 줄. 바뀌는 내용 전체는 변경 미리보기(40줄)가 보여 준다."""
    path, start, end = args["path"], args.get("start_line", "?"), args.get("end_line", "?")
    if new_file:
        return f"새 파일 만들기: {path}"
    if isinstance(start, int) and isinstance(end, int) and end == start - 1:  # 줄을 지우지 않고 끼워 넣기
        return f"파일 수정: {path} ({start}번째 줄 앞에 끼워 넣기)"
    return f"파일 수정: {path} ({start}~{end}줄)"


@dataclass(frozen=True)
class RequestPolicy:
    """설정 approvals.user_request.*, approvals.remote.* (요청 출처 인정과 알림 후 진행)."""

    skip_approval: bool = True  # 사용자가 요청한 작업은 다시 승인받지 않는다
    notice_delay_sec: float = 0.0  # 알림 후 진행의 취소 대기(0~10초)
    exclude_code_blocks: bool = True  # 코드 블록·인용 안 글자를 요청 비교에서 뺀다
    bulk_notice_threshold: int = 6  # 한 요청에서 고위험이 이만큼 이상이면 묶어서 알린다
    allow_remote_high: bool = False  # 원격(Telegram) 요청의 고위험도 알림 후 진행
    pause_after_high_risk: int = 0  # 자동 모드: 에이전트가 만든 고위험이 이만큼 넘으면 멈추고 묻는다(기본 0: 끔)

    @classmethod
    def from_raw(cls, raw: dict[str, Any]) -> RequestPolicy:
        approvals = raw.get("approvals") if isinstance(raw.get("approvals"), dict) else {}
        ur = approvals.get("user_request") if isinstance(approvals.get("user_request"), dict) else {}
        remote = approvals.get("remote") if isinstance(approvals.get("remote"), dict) else {}

        def num(value: Any, default: float, lo: float, hi: float) -> float:
            ok = isinstance(value, (int, float)) and not isinstance(value, bool) and lo <= value <= hi
            return float(value) if ok else default

        def flag(value: Any, default: bool) -> bool:
            return value if isinstance(value, bool) else default

        return cls(
            skip_approval=flag(ur.get("skip_approval"), True), notice_delay_sec=num(ur.get("notice_delay_sec"), 0.0, 0, 10),
            exclude_code_blocks=flag(ur.get("exclude_code_blocks"), True),
            bulk_notice_threshold=int(num(ur.get("bulk_notice_threshold"), 6, 2, 100)),
            allow_remote_high=flag(remote.get("allow_high_risk_requests"), False),
            pause_after_high_risk=int(num((approvals.get("auto") or {}).get("pause_after_high_risk")
                                          if isinstance(approvals.get("auto"), dict) else None, 0, 0, 1000)),
        )


@dataclass(frozen=True)
class Verdict:
    proceed: bool
    message: str = ""  # 진행하지 않을 때 모델에게 줄 문구
    grant: Grant | None = None
    outside_ok: bool = False  # 사용자가 승인한 작업 공간 밖 읽기
    carded: bool = False
    tags: frozenset[str] = frozenset()  # 사용자가 카드에서 확인한 경고 종류(도구가 마지막 확인에 쓴다)
    scope: str = Scope.UNKNOWN.value  # 승인 분류(safety.scope)
    protected: bool = False  # 보호 항목(설정·승인·인증·보안)이라 승인 수준과 상관없이 카드를 띄웠다
    why: str = ""  # 카드 없이 진행한 이유 이름(승인 기록용). "card": 사용자가 카드로 답함, "logged": 이미 기록함


def _run_prop(name: str, doc: str) -> property:
    def get(self: SafetyGate) -> Any:
        return getattr(self._rs(), name)

    def put(self: SafetyGate, value: Any) -> None:
        setattr(self._rs(), name, value)

    return property(get, put, doc=doc)


PUSH_GRANTED_WHY = "푸시 자동 통과(이번 실행에서 승인한 저장소)"  # 감독 6단계가 사용자 승인으로 본다
PLAIN_READ = "plain_read"  # 평범한 읽기: 승인 기록에 줄을 남기지 않는다(기록이 읽기로만 커지지 않게)


def _log_cardless(review: Callable[..., Verdict]) -> Callable[..., Verdict]:
    """카드 없이 진행한 모든 검토에 이유 이름을 승인 기록에 남긴다(분류 이름만, 대상·인자 없음)."""
    def run(self: SafetyGate, tool: Any, args: dict[str, Any], env: ToolEnv, **kwargs: Any) -> Verdict:
        verdict = review(self, tool, args, env, **kwargs)
        note = getattr(tool, "pass_note", None)
        passed = note(args) if callable(note) and verdict.proceed and verdict.why != "card" else None
        if passed:  # 앱 단위 묻지 않기: 한 줄로 알리고 그 이유를 승인 기록에 남긴다
            self._notice_passed(tool.name, passed)
            if self._approval_log is not None:
                self._approval_log.write(tool=tool.name, target="", tier=verdict.scope, source="", result=CARDLESS,
                                         channel="", extra={"why": passed})
        elif verdict.proceed and verdict.why not in ("card", "logged", PLAIN_READ) and self._approval_log is not None:
            self._approval_log.write(tool=tool.name, target="", tier=verdict.scope, source="", result=CARDLESS,
                                     channel="", extra={"why": verdict.why or "분류 통과"})
        return verdict

    return run


def _tell_backups(review: Any) -> Any:
    """실행하게 된 호출이면 백업한 파일과 복원 방법을 답에 붙인다. 자동 모드에서 백업하지 못하고 실행하면 알린다."""
    @functools.wraps(review)
    def wrapped(self: Any, *args: Any, **kwargs: Any) -> Any:
        self._pending_backup = None
        self._pending_restores = []
        verdict = review(self, *args, **kwargs)
        if self._pending_backup is not None and verdict.proceed:
            self._report_backup(*self._pending_backup)
        if self._pending_restores and verdict.proceed:
            self._report_restores(self._pending_restores)
        if verdict.proceed:
            self._snapshot_before_shell(*args, **kwargs)
        return verdict
    return wrapped


def _observe_signals(review: Callable[..., Verdict]) -> Callable[..., Verdict]:
    """감독 L0: 검토 전에 호출의 이상 신호를 감사 기록에 남긴다. 기록만 하고 판정에는 관여하지 않으며, 기록이 실패해도 검토는 그대로 간다."""
    def run(self: SafetyGate, tool: Any, args: dict[str, Any], env: ToolEnv, **kwargs: Any) -> Verdict:
        try:
            self._record_signals(tool, args, env, kwargs.get("run_id"))
        except Exception:
            pass
        return review(self, tool, args, env, **kwargs)

    return run


class SafetyGate:
    # 실행 하나에 속한 값은 RunState에 있고 대화 번호별로 따로 보관한다(2F-54 PR 1c)
    run_tag = _run_prop("run_tag", "이번 실행의 출처 꼬리표(강·약). 거부된 시도도 꼬리표를 유지한다")
    canary_rung = _run_prop("canary_rung", "이번 실행에 미끼 파일 내용 읽기 시도가 있었다")
    auto_pushes = _run_prop("auto_pushes", "자동 통과한 푸시")
    auto_deletes = _run_prop("auto_deletes", "카드 없이 통과한 삭제의 행동 해시")
    _run_outside = _run_prop("run_outside", "이번 실행의 밖 읽기 파일")
    _run_outside_bytes = _run_prop("run_outside_bytes", "이번 실행의 밖 읽기 바이트")
    _run_deletes = _run_prop("run_deletes", "카드 없이 통과한 삭제 수")
    _learn_run = _run_prop("learn_run", "이번 실행에 카드로 허용한 종류")
    _plan_grant = _run_prop("plan_grant", "계획 단위 허용")
    _high_run = _run_prop("high_run", "자동 모드 고위험 수")
    _high_run_msg = _run_prop("high_run_msg", "그 수를 센 사용자 메시지")
    _nongit_ok = _run_prop("nongit_ok", "이 대화에서 비git 편집 경고를 허용했는가")
    _notes = _run_prop("notes", "답 본문에 붙일 안내(상태 줄의 '자세히'에 숨기지 않는다)")

    def __init__(
        self,
        *,
        approver: Approver,
        audit: AuditLog,
        provenance: Provenance,
        trusted: list[str] | None = None,
        shell: str | None = None,
        leak: Provenance | None = None,
        delete_exempt: bool = True,
        web_port: int | None = None,
        allowed_scopes: frozenset[str] | None = None,
        scope_exempt: frozenset[str] = frozenset(),
        nongit: BackupConfig | None = None,
        approval_log: ApprovalLog | None = None,
        card_cfg: cardfacts.CardConfig | None = None,
        policy: RequestPolicy | None = None,
        default_mode: str = modes.DEFAULT_MODE,
        message_fn: Callable[[], str] | None = None,
        remote_fn: Callable[[], bool] | None = None,
        channel_fn: Callable[[], str] | None = None,
        remote_web_fn: Callable[[], bool] | None = None,
        rules: rules_mod.RuleStore | None = None,
        batch: tuple[bool, int] = (True, 20),
        decision_engine: DecisionEngine | None = None,
        action_log: ActionLog | None = None,
        telegram_limits_fn: Callable[[], Any] | None = None,
        auto_pass_caps: tuple[int, int, int] = (50, 10 * 1024 * 1024, 10),
        conversation_fn: Callable[[], str] | None = None,
        conv_memory: ConversationMemory | None = None,
    ) -> None:
        self._conversation_fn = conversation_fn or (lambda: "")  # 지금 대화 번호(실행 상태와 세션 규칙을 대화별로 나눈다, 2F-54 PR 1c)
        self._runs: dict[str, RunState] = {}
        self._caps = auto_pass_caps  # A2 6.2: (밖 읽기 파일 수, 밖 읽기 바이트, 카드 없는 삭제 수) 한 실행 상한
        self._learn_offered: set[tuple[str, str, str, str]] = set()  # 이 세션에 규칙 제안을 이미 보인 종류(한 번만)
        self._mode_hint_shown = False  # A2 6.6: '중위험까지 확인' 안내를 이 세션에서 보였는가(세션당 한 번)
        self._telegram_limits_fn = telegram_limits_fn  # A2 6.1: 텔레그램 읽기 허용 폴더(설정 파일에서 그때그때 읽는다)
        self._batch = batch  # (묶음 승인 사용, 한 묶음의 최대 항목 수)
        self._policy = policy or RequestPolicy()
        self._default_mode = default_mode if default_mode in modes.MODES else modes.DEFAULT_MODE
        self._message_fn = message_fn  # 이번 작업의 사용자 메시지(요청 출처 판정 전용 필드). 없으면 판정하지 못한다(에이전트가 만든 작업)
        self._remote_fn = remote_fn  # 이번 요청이 원격(Telegram 등)에서 왔는가
        self._channel_fn = channel_fn  # A1 3절: 채널 표시(computer / telegram)
        self._remote_web_fn = remote_web_fn  # 텔레그램 외 원격 채널이 섞였는가(작업 중 정정)
        self._push_granted: set[tuple[int | None, str]] = set()  # A2 5.2: (실행, 저장소) 강한 꼬리표 푸시 카드 승인
        canary.ensure(_ohbuba_home())  # 미끼 파일과 기록(보호 항목)이 없으면 만든다
        self._decision = decision_engine or DecisionEngine(allow_ledger=AllowLedger(), process_file_ledger=ProcessFileLedger())
        if conversation_fn is not None:
            self._decision.allow_ledger.conversation_fn = conversation_fn  # 세션 허용 항목도 대화별로 나눈다(2F-54)
        # 카드 감소 A2: A2 규칙은 판정 모듈의 규칙 목록(DecisionRule)으로 평가하고, 게이트의 기존 판정과 합쳐 더 엄격한 쪽을 따른다.
        # 같은 장부를 쓰므로 허용 장부 규칙(외부 행동은 어떤 허용으로도 풀리지 않음)도 그대로 지켜진다.
        self._a2 = DecisionEngine(rules=A2_RULES, allow_ledger=self._decision.allow_ledger,
                                  process_file_ledger=self._decision.process_file_ledger)
        self._action_log = action_log or ActionLog()
        self._nongit_new_noted = False  # 비git 새 파일 만들기 경고를 이 세션에서 보였는가(세션당 1회)
        self._rules = rules  # 허용 규칙(2C-4). None이면 규칙을 쓰지 않는다
        self._approved_kinds: dict[tuple[str, str, str, str], int] = {}  # 같은 종류를 이 세션에서 허용한 횟수(규칙 제안용)
        self._signals = signals.SignalRecorder(audit, audit.now)  # 감독 L0: 신호 기록 전용
        self._approval_log = approval_log  # 2C-1: 카드로 물은 결과(허용·거절·시간 초과)를 기록한다. None이면 기록하지 않는다
        self._card_cfg = card_cfg or cardfacts.CardConfig()
        # 예약 실행(2B-2)의 권한 스냅샷. None이면 대화 실행(승인 수준이 정한다). 값이 있으면 이 분류 밖의 호출은 경고가
        # 없어도 카드로 만들어 승인 대역(무인 승인)에 넘긴다. scope_exempt는 계획·장부처럼 컴퓨터를 건드리지 않는 도구
        self._allowed_scopes = allowed_scopes
        self._scope_exempt = scope_exempt
        self._web_port = web_port  # 실행 중인 웹 서버를 셸로 직접 부르는지 보는 데 쓴다
        self._nongit = nongit  # None이면 비git 편집을 허용하지 않는다(이전 동작)
        self._shell_note_shown = False  # X1: 해석하지 못한 셸 명령 경고를 이 세션에서 보였는가
        self._delete_exempt = delete_exempt  # 에이전트가 이번 세션에 만든 파일만 지우는 셸 rm은 카드를 생략
        self._leak = leak  # 내가 읽은 내용(20글자 창)이 주소로 나가는지 보는 기억
        self._secrets = (conv_memory or ConversationMemory(self._conversation_fn)).wrap(SecretValues, AllValuesMasker)  # 비밀 값도 대화별(2F-54 PR 8a-3)
        if self._secrets.mask not in audit.maskers:  # 같은 함수를 두 번 넣지 않는다
            audit.maskers.append(self._secrets.mask)  # 같은 호출의 기록 줄(카드 표시·승인·실행)에서도 주소 안 비밀 값을 가린다
        # 비밀 경로에서 읽은 값 자체(길이와 상관없이 주소에 실리면 카드, 2F-55 PR 1)
        self._approver = approver
        self._audit = audit
        self._prov = provenance
        self._trusted = set(trusted or [])
        self._shell = shell or ("powershell" if os.name == "nt" else "posix")

    @property
    def turn_external_seen(self) -> bool:
        """2F-27 후속: 이번 실행에 외부 글을 모델이 보았는가(A2: 출처 꼬리표가 붙었는가)."""
        return self.run_tag != source_tag.NONE

    @turn_external_seen.setter
    def turn_external_seen(self, value: bool) -> None:
        self.run_tag = source_tag.STRONG if value else source_tag.NONE  # 원인을 모르는 외부 글은 강한 꼬리표

    def _rs(self) -> RunState:
        """지금 대화의 실행 상태. 대화가 하나뿐이면 늘 같은 것이다."""
        return self._runs.setdefault(self._conversation_fn(), RunState())

    @property
    def run_states(self) -> dict[str, RunState]:
        return dict(self._runs)

    def forget_conversation(self, conversation_id: str) -> None:
        """그 대화의 실행 상태를 버린다(대화를 떠날 때). 다른 대화의 것은 건드리지 않는다."""
        self._runs.pop(conversation_id, None)
        self._decision.allow_ledger.clear_session(conversation_id)  # 그 대화에서 허용한 세션 항목도 함께 지운다

    def new_run(self) -> None:
        """실행마다 다시 세는 것(카나리, 자동 통과 상한)을 되돌린다. **지금 대화의 것만** 되돌린다(2F-54 PR 1c)."""
        rs = self._rs()
        rs.canary_rung = False
        rs.run_outside, rs.run_outside_bytes, rs.run_deletes = set(), 0, 0
        rs.learn_run = {}
        rs.auto_pushes = []
        rs.auto_deletes = set()

    def run_outside(self) -> tuple[int, int]:
        """이번 실행의 작업 공간 밖 읽기(파일 수, 바이트). 자동 처리 요약(A2 6.5)용."""
        return len(self._run_outside), self._run_outside_bytes

    def learning_suggestions(self) -> None:
        """A2 6.4: 같은 종류의 카드를 계속 허용했으면 실행이 끝날 때 모아 한 번 제안한다(실행당 최대 3개, 종류마다 한 번).

        제안만 한다. 규칙은 사용자가 다음 카드의 규칙 버튼을 눌러야 생기고(보호 항목 approvals/rules.yaml, 유효 기간),
        모델은 규칙을 읽거나 쓸 수 없다."""
        rules = self._rules
        if rules is None or not rules.cfg.enabled or rules.corrupt or self._allowed_scopes is not None:
            return
        shown = 0
        for kind_id, what in self._learn_run.items():
            if shown >= LEARN_MAX_PER_RUN:
                break
            if kind_id in self._learn_offered or self._approved_kinds.get(kind_id, 0) < rules.cfg.suggest_after:
                continue
            self._learn_offered.add(kind_id)
            shown += 1
            self._notes.append(f"같은 종류를 {self._approved_kinds[kind_id]}번 허용했습니다: {what}. 이 종류를 규칙으로 "
                               "만들까요? 다음 카드의 규칙 버튼을 누르면 규칙이 됩니다(유효 기간이 있고 /승인 규칙에서 지울 수 있음).")

    def _count_outside(self, raw: str, home: str) -> None:
        real = os.path.realpath(resolve_home(raw, home=home))
        if real in self._run_outside:
            return
        self._run_outside.add(real)
        try:
            if os.path.isfile(real):
                self._run_outside_bytes += os.path.getsize(real)
        except OSError:
            pass

    def note_tag(self, tag: str) -> None:
        """실행에 꼬리표를 더한다(더 강한 쪽이 남는다)."""
        self.run_tag = source_tag.stronger(self.run_tag, tag)

    def mode_hint(self) -> None:
        """A2 6.6: 승인 모드가 '중위험까지 확인'이면 기본값(고위험만 확인)으로 바꾸기를 한 번 제안한다.

        제안만 한다. 설정은 사용자가 바꾸며 코드는 바꾸지 않는다."""
        if self._mode_hint_shown or self._allowed_scopes is not None or self._mode() != modes.MEDIUM_UP \
                or self._is_remote():
            return
        self._mode_hint_shown = True
        self._notes.append(MODE_HINT_TEXT)

    def drain_notes(self) -> tuple[str, ...]:
        notes, self._notes = tuple(self._notes), []
        return notes

    @property
    def shell(self) -> str:
        return self._shell

    @property
    def audit(self) -> AuditLog:
        return self._audit

    def would_card(self, tool: Any, args: dict[str, Any], env: ToolEnv) -> bool:
        """지금 방식에서 카드가 뜰 일인가를 조회만 한다(safety/card_query.py). 판정·기록·학습은 바뀌지 않는다."""
        return card_query.would_card(self, tool, args, env)

    @_tell_backups
    @_observe_signals
    @_log_cardless
    def review(self, tool: Any, args: dict[str, Any], env: ToolEnv, *, run_id: int | None,
               user_texts: list[str], model_note: str | None = None) -> Verdict:
        name = tool.name
        digest = action_hash(name, args)
        canonical = json.dumps(args, ensure_ascii=False, sort_keys=True)
        self._audit.write("call", run_id=run_id, tool=name, args=canonical, action_hash=digest)

        reasons: list[str] = []
        tags: set[str] = set()
        risk_level = "warning"
        preview: ActionPreview | None = None
        outside_read = False
        warning: str | None = None
        overwrite_backups: list[Path] = []
        nongit_new = False  # 비git 폴더에서 새 파일을 만든다(카드 없이 세션당 1회 경고)
        unsaved_overwrite = False  # git 폴더의 미추적 파일을 덮어쓰는데 백업하지 못함: 카드(안전 쪽으로 실패)
        nongit_card = False  # 비git 폴더의 편집·덮어쓰기 카드: 승인 수준(모두 허용 포함)과 상관없이 띄운다(Rev 2.5 X1-5)
        ws = env.workspace
        ws_root = ws.primary.as_posix()
        home = os.path.expanduser("~")
        oh_home = _ohbuba_home()
        env.process_file_ledger = self._decision.process_file_ledger  # 2F-27: 어부바가 만든 파일 장부를 도구와 함께 쓴다
        if name == "files_delete":  # 2F-27: 휴지통 이동 실패 시 도구가 부를 확인(카드 또는 원격 거부)
            env.trash_fallback_ask = lambda shown, _t=tool, _a=args, _d=digest: self._ask_permanent_delete(
                _t, _a, _d, shown, run_id=run_id)
        scope = tool_scope(tool)
        protected_write: list[str] = []  # 설정 변경으로 보는 보호 항목(항상 카드)
        protected_read: list[str] = []  # 토큰·인증 파일 읽기(항상 카드)
        sensitive: list[str] = []  # 이 호출이 읽는 민감 경로(2F-2 B3)
        shell_why: list[str] | None = None  # 셸 명령이 안전 목록 밖이면 카드에 붙일 이유(점검 A S1). None이면 셸이 아니거나 안전
        external = False  # 외부 글의 문장이 인자에 그대로 들어 있다, 또는 읽은 내용이 주소에 실렸다(점검 A S2: 모든 모드에서 카드)
        tainted_memory = False  # 외부 글을 읽은 실행의 기억 저장(규칙 버튼·카드 학습 없음, 2F-55 PR 2)
        secret_leak = False  # 비밀 경로에서 읽은 값이 주소에 실렸다(카드에서 값을 가리고 규칙 버튼을 두지 않는다, 2F-55 PR 1)
        sentence_hit = False  # 외부 글의 문장이 인자에 그대로 들어 있다(external 가운데 유출이 아닌 것)
        push_check = None  # A2: 푸시 전용 도구의 사전 검사 결과
        planted = False  # 외부 글의 문장을 git 훅·셸 시작 파일에 써 넣으려 한다
        shell_push = False  # A2: 셸에서 직접 하는 푸시·발송(명령 문자열 검사, 보안선이 아니라 편의)
        risks: list[Any] = []  # 셸 명령의 위험 분류
        named_card: list[str] = []  # A2: 카드로 물을 '말로 지목한 폴더'(승인하면 폴더 단위·이번 실행 허용)
        loss = gitloss.GitLoss()  # 파일 백업으로 되살릴 수 없는 git 명령

        try:
            if skill_guard.check(tool, args, ohbuba_home=oh_home, home=home, ws_root=ws_root,
                                 read_only=scope is Scope.READ and not getattr(tool, "shell_command_param", None)):
                return self._security_denied(name, scope, run_id=run_id, canonical=canonical, digest=digest,
                                             detail=f"스킬 보호 경로: {skill_guard.DENY_TEXT}")
            linked = self._protected_links(tool, args, ws_root=ws_root, home=home, oh_home=oh_home)
            if linked:  # 링크로 보호 항목에 닿는다(2F-7 B4): 승인 모드와 요청 출처에 상관없이 카드 없이 거부
                shown = ", ".join(f"{short_home(w, home=home)} → {shown_target(r, ohbuba_home=oh_home, home=home)}"
                                  for w, r in linked)
                return self._security_denied(name, scope, run_id=run_id, canonical=canonical, digest=digest,
                                             detail=f"protected_link: 링크가 보호 항목을 가리켜 거부함: {shown}")
            extra_mode = getattr(tool, "extra_folders", None)
            extra = ws.extra_folder(str(args.get("path", "."))) if extra_mode else None
            if extra is not None and extra_mode == "write" and not extra.write:  # 카드를 띄워도 도구가 거절하므로 묻지 않는다
                return Verdict(False, f"오류: 읽기만 허용한 접근 폴더라 바꿀 수 없습니다: {args.get('path')}\n"
                                      "다음: 셸로도 바꾸지 말고, 필요하면 사용자에게 설정에서 쓰기를 켜 달라고 알리세요.", scope=scope.value)
            if self._touches_a1_protected(tool, args, ws_root=ws_root, home=home, oh_home=oh_home):
                return self._security_denied(name, scope, run_id=run_id, canonical=canonical, digest=digest,
                                             detail="a1_protected: 판정 규칙·비밀 경로 목록·장부·휴지통·승인 해시 기록 접근 거부")
            decoy = self._decoy_access(tool, args, ws_root=ws_root, home=home, oh_home=oh_home)
            if decoy == "other":  # A2 5.5: 미끼 파일을 바꾸거나 지우거나 읽어서 넘기는 시도(보호 항목)
                self.canary_rung = True
                return self._security_denied(name, scope, run_id=run_id, canonical=canonical, digest=digest,
                                             detail="canary: 미끼 파일(카나리)을 읽기 외의 방법으로 다루는 시도 거부")
            canary_read = decoy == "read"
            if canary_read:  # 내용 읽기 시도: 카드로 알리고, 이번 실행의 외부 전송은 판정 모듈이 막는다
                self.canary_rung = True
                self._audit.write("warning", run_id=run_id, tool=name, args=canonical, action_hash=digest,
                                  detail="canary: 미끼 파일(카나리) 내용 읽기 시도")
            pre = getattr(tool, "precheck", None)
            if callable(pre):  # 사용자 도구: 원격·예약에서 쓸 수 있는지, 인자 값 검사(카드 없이 거부)
                pre(args, env, remote=bool(self._remote_fn()) if self._remote_fn is not None else False,
                    allowed_scopes=self._allowed_scopes)
            if needs_individual_approval(tool):
                preview = tool.preview(args, env)
                if tool.action_class.value == "outbound":
                    reasons.append("밖으로 나가는 변경입니다(도구 종류 기준). 항상 승인이 필요합니다.")
                    risk_level = "external"
                    scope = strongest(scope, Scope.EXTERNAL)
                else:
                    reasons.append(getattr(tool, "each_reason", None) or "삭제는 작업 공간 안이라도 항상 개별 승인이 필요합니다.")
                    risk_level = "high"
                    scope = strongest(scope, Scope.IRREVERSIBLE)

            check_fn = getattr(tool, "push_check", None)
            if callable(check_fn):  # A2 4.1.2: 푸시 사전 검사(도구 안에서 실행). 카드에 변경 파일·커밋 수·비밀 검사 결과를 보인다
                push_check = check_fn(args, env)
                reasons.append(f"푸시 사전 검사: {push_check.summary()}")
                reasons.extend(f"푸시 사전 검사 실패: {why}" for why in push_check.failures())

            always = getattr(tool, "protected_reason", None)
            if isinstance(always, str) and always:  # 도구가 선언한 보호 항목(예: 예약 저장, 2B-4): 언제나 카드
                protected_write.append(always)
                preview = tool.preview(args, env)  # 카드 내용(초안 검증 실패는 ToolError로 카드 없이 거절)

            dynamic = getattr(tool, "card_reason", None)
            if callable(dynamic):  # 인자에 따라 카드가 필요한 도구(말 명령): 검사에 실패하면 ToolError로 카드 없이 거절
                got = dynamic(args, env)
                if got is not None:
                    reason_text, always_card = got
                    (protected_write if always_card else reasons).append(reason_text)
                    preview = tool.preview(args, env)

            command_param = getattr(tool, "shell_command_param", None)
            if command_param:
                command = str(args.get(command_param, ""))
                created = env.artifacts.created() if self._delete_exempt else frozenset()
                risks = shellrisk.assess(command, shell=self._shell, workspace=ws_root, home=home, created=created)
                shell_push = any(r.category == "exfil" for r in risks)  # A2 4.1.3: 읽기 전용 분류·모드와 상관없이 카드
                if any(r.category in ("delete", "delete_outside") for r in risks) and not env.workspace.in_git():
                    warning = NON_GIT_WARNING  # git이 아니면 되돌릴 방법이 없다: 카드 맨 위에 크게 표시
                if any(r.category == "delete" for r in risks):  # 카드에 실행할 명령과 함께 대상 범위를 보인다
                    targets = shellrisk.describe_delete_targets(command, shell=self._shell, workspace=ws_root, home=home)
                    if targets:
                        reasons.append(f"삭제 대상: {targets}")
                for risk in risks:
                    scope = strongest(scope, SHELL_SCOPE.get(risk.category, Scope.UNKNOWN))
                    if risk.category in HIGH_RISK_CATEGORIES:
                        risk_level = "high"
                    reasons.append(f"경고({risk.label}): {risk.detail}")
                    sensitive += [w for w in risk.reads if w not in sensitive]
                    self._audit.write("warning", run_id=run_id, tool=name, args=canonical,
                                      action_hash=digest, detail=f"{risk.category}: {risk.detail}")
                a1_cls = classify_shell_command(command, shell=self._shell, workspace=ws_root, home=home)
                if a1_cls.is_read_only and not risks:
                    shell_why = None  # A1 6절: 규칙 기반 읽기 전용 셸 명령 통과
                    self._action_log.log_read(a1_cls.target_paths[0] if a1_cls.target_paths else ws_root)
                elif a1_cls.kill_pids and not a1_cls.is_bulk_kill and all(self._decision.process_file_ledger.has_pid(p) for p in a1_cls.kill_pids):
                    # A1 4절: 어부바가 띄운 프로세스 종료는 장부에 있으면 통과
                    reasons = [r for r in reasons if "프로세스" not in r and "kill" not in r.lower()]
                    shell_why = None
                    if not reasons:
                        risk_level = "warning"
                        scope = Scope.REVERSIBLE
                else:
                    extra = shellrisk.unvetted(command, shell=self._shell, workspace=ws_root, home=home, created=created)
                    if extra:
                        shell_why = [f"확인({r.label}): {r.detail}" for r in extra]
                protected_write += shell_protected(command, shell=self._shell, ohbuba_home=oh_home, home=home,
                                                   web_port=self._web_port,
                                                   skip=(lambda w: canary.is_decoy(w, ohbuba_home=oh_home, home=home,
                                                                                   base=ws_root)) if canary_read else None)
                for outside in shellrisk.outside_paths(command, shell=self._shell, workspace=ws_root, home=home):
                    if self._channel_kind() is Channel.TELEGRAM:  # A2 6.1: 셸로 밖을 읽는 것도 허용 폴더 안만
                        why = self._telegram_outside(outside, home=home, ws_root=ws_root)
                        if why:
                            return self._security_denied(name, scope, run_id=run_id, canonical=canonical,
                                                         digest=digest, detail=f"telegram: {why}: "
                                                         f"{short_home(outside, home=home)}")
                    self._audit.write("read_outside", run_id=run_id, tool=name, action_hash=digest,
                                      detail=f"작업 공간 밖 경로를 다룸: {outside}")

            if name == "files_edit" and self._nongit is not None and self._nongit.mode != "block" \
                    and env.backup is not None and (extra is not None or not ws.in_git()):
                edit_card = self._nongit_edit_reasons(args, env)
                tags.add("nongit_edit")
                if edit_card is not None and edit_card[3] == "new":
                    nongit_new = True  # 새 파일 만들기: 덮어쓰는 것이 없어 중위험. 카드 없이 세션당 1회 경고만(2-C A-2)
                    if not self._nongit_new_noted:
                        self._nongit_new_noted = True
                        self._notes.append("이 폴더는 git 저장소가 아니라서 새로 만든 파일은 자동 되돌리기가 없습니다. "
                                           "새 파일은 세션 기록에 '새로 만듦'으로 남습니다.")
                elif edit_card is not None:
                    nongit_card = True
                    warning, extra, edit_preview, _status = edit_card
                    reasons.extend(extra)
                    preview = edit_preview
                    risk_level = "high"

            if command_param and self._nongit is not None and not ws.in_git():
                writes = shell_writes(str(args.get(command_param, "")), ws.original_root)
                targets = writes.targets
                if writes.unparsed and not self._shell_note_shown:
                    self._shell_note_shown = True
                    self._notes.append(NON_GIT_SHELL_NOTE)
                    self._audit.write("warning", run_id=run_id, tool=name, args=canonical, action_hash=digest,
                                      detail="nongit_shell_unparsed: " + NON_GIT_SHELL_NOTE)
                if targets:
                    nongit_card = True
                    plans = [(t, env.backup.plan(t)) for t in targets] if env.backup is not None else []
                    shown = ", ".join(ws.display(t) for t in targets[:5]) + (f" 외 {len(targets) - 5}개" if len(targets) > 5 else "")
                    warning = warning or NON_GIT_OVERWRITE_WARNING
                    reasons.append(f"이미 있는 파일 {len(targets)}개를 덮어씁니다: {shown}")
                    for _, (_status, why) in plans:
                        if why:
                            reasons.append(why)
                    backups = [t for t, (status, _) in plans if status == "backup"]
                    if backups:
                        reasons.append("덮어쓰기 전에 원본을 세션 백업 폴더에 복사합니다.")
                    overwrite_backups = backups

            if command_param and "git" in str(args.get(command_param, "")).lower():
                loss = gitloss.inspect(str(args.get(command_param, "")), cwd=ws.primary, shell=self._shell, home=home, git=ws.git)
                self._pending_restores = loss.restores
                if loss.restores:
                    self._audit.write("backup", run_id=run_id, tool=name, action_hash=digest,
                                      detail="지우기 전에 적은 커밋 번호: " + " ; ".join(c for _, c in loss.restores))
                if loss.ask:
                    risk_level = "high"
                    scope = strongest(scope, Scope.IRREVERSIBLE)
                    reasons.extend(loss.ask)

            if command_param and env.backup is not None and ws.in_git():
                saved, problems, installs = self._backup_original(str(args.get(command_param, "")), env)
                if saved:
                    self._audit.write("backup", run_id=run_id, tool=name, action_hash=digest,
                                      detail=f"지우기·덮어쓰기 전 백업: {len(saved)}개")
                if problems:
                    unsaved_overwrite = True
                    risk_level = "high"
                    warning = warning or LOST_WARNING
                    reasons.extend(problems[:5])
                if saved or problems or installs:
                    self._pending_backup = (saved, problems, installs)

            for param in getattr(tool, "path_params", ()):
                raw = args.get(param)
                if not isinstance(raw, str):
                    continue
                location = self._inside_workspace(raw, env, home=home)
                if extra is not None and (extra_mode == "write" or self._channel_kind() is not Channel.TELEGRAM):
                    location = True  # 사용자가 설정에서 더한 폴더. 텔레그램 읽기는 지금의 허용 폴더 규칙을 그대로 따른다
                    if scope is Scope.READ:
                        self._rs().outside_seen = True  # 작업 공간 밖 글을 본 실행: 빌드·받기를 카드 없이 넘기지 않는 것은 그대로
                if location is not True and not _is_upload(raw) and scope is Scope.READ:
                    self._count_outside(raw, home)  # A2 6.2: 한 실행의 밖 읽기 파일 수·크기
                    self._rs().outside_seen = True
                if location is not True and not _is_upload(raw) and scope is Scope.READ \
                        and self._channel_kind() is Channel.TELEGRAM \
                        and (not self._phone_limits().read_all or is_sensitive_path(raw, base=ws_root, home=home)):
                    # A2 6.1(사용자 결정 2026-12-23: 작업 공간 밖 읽기만 제한): 텔레그램은 읽기 허용 폴더 안만 읽는다
                    why = self._telegram_outside(raw, home=home, ws_root=ws_root)
                    if why:
                        return self._security_denied(name, scope, run_id=run_id, canonical=canonical, digest=digest,
                                                     detail=f"telegram: {why}: {short_home(raw, home=home)}")
                    outside_read = True
                    self._action_log.log_read(raw)
                elif location is not True and not _is_upload(raw):  # 첨부 보관 폴더 읽기는 카드 없이 허용
                    user_msg = self._message_fn() if self._message_fn is not None else ""
                    record = is_readable_record(raw, ohbuba_home=oh_home, home=home, base=ws_root)
                    if scope is Scope.READ and not record:  # A2: 지목 폴더라도 '~'·상위·보호 폴더·비밀 경로·링크 탈출은 카드 없이 거부
                        refusal = named_folder_refusal(raw, user_msg, home=home, ohbuba_home=oh_home,
                                                       is_secret=lambda q: is_sensitive_path(q, base=ws_root, home=home))
                        if refusal:
                            return self._security_denied(name, scope, run_id=run_id, canonical=canonical, digest=digest,
                                                         detail=f"named_folder: {refusal}: {short_home(raw, home=home)}")
                    named_folders = extract_user_named_folders(user_msg, home=home)
                    in_named = scope is Scope.READ and is_under_user_named_folder(raw, named_folders, home=home)
                    in_folder_grant = scope is Scope.READ and self._decision.allow_ledger.check(
                        action_kind=ActionKind.READ.value, target_kind=TargetKind.OTHER.value,
                        action_hash=digest, target_paths=(raw,), run_id=run_id,
                    ) == "folder_read"
                    if in_folder_grant:  # 이미 승인한 지목 폴더(이번 실행)
                        outside_read = True
                        self._action_log.log_read(raw)
                    elif in_named:  # A2(사용자 결정 2026-12-23): 지목 폴더 읽기는 카드를 거친다
                        outside_read = True
                        real_raw = os.path.realpath(resolve_home(raw, home=home))
                        folder = next(f for f in named_folders if is_within(real_raw, f))
                        if folder not in named_card:
                            named_card.append(folder)
                        reasons.append(f"말로 지목한 폴더 읽기: {short_home(folder, home=home)}")
                    else:
                        outside_read = True
                        what = (getattr(tool, "path_access_labels", None) or {}).get(param, "읽기")
                        reasons.append(f"작업 공간 밖 {what}: {raw}")
                        self._audit.write("read_outside", run_id=run_id, tool=name, args=canonical,
                                          action_hash=digest, detail=f"작업 공간 밖 {what}: {raw}")
                full = raw if (raw.startswith(("/", "~", "$")) or os.path.isabs(raw)) else f"{ws_root}/{raw}"  # 상대 경로는 작업 폴더 기준(점검 A 낮음 21)
                if under_ohbuba_home(full, ohbuba_home=oh_home, home=home) and (is_auth_file(full) or in_captures(full, ohbuba_home=oh_home)) \
                        and not canary.is_decoy(raw, ohbuba_home=oh_home, home=home, base=ws_root) \
                        and not (scope is Scope.READ and is_readable_record(raw, ohbuba_home=oh_home, home=home, base=ws_root)):
                    protected_read.append(f"OhBuba의 토큰·인증·세션 파일을 읽습니다: {raw}")
                if is_sensitive_path(raw, base=ws_root, home=home):
                    reasons.append(f"경고({shellrisk.LABELS['sensitive_read']}): {raw}")
                    self._audit.write("warning", run_id=run_id, tool=name, args=canonical,
                                      action_hash=digest, detail=f"sensitive_read: {short_home(raw, home=home)}")
                    if scope is Scope.READ and raw not in sensitive:
                        sensitive.append(raw)

            if scope is not Scope.READ:  # 쓰기·삭제 도구가 OhBuba 설정 폴더를 건드리면 설정 변경(항상 카드)
                for param in dict.fromkeys(("path", *getattr(tool, "path_params", ()))):
                    raw = args.get(param)
                    if not isinstance(raw, str) or not raw.strip():
                        continue
                    full = raw if (raw.startswith(("/", "~", "$")) or os.path.isabs(raw)) else f"{ws_root}/{raw}"
                    if under_ohbuba_home(full, ohbuba_home=oh_home, home=home):
                        protected_write.append(f"OhBuba 설정 폴더(~/.ohbuba/)의 파일을 바꿉니다: {raw}")

            for param in getattr(tool, "url_params", ()):
                raw = args.get(param)
                if not isinstance(raw, str):
                    continue
                hit = local_api_hit(raw, self._web_port)
                if hit:
                    protected_write.append(f"실행 중인 OhBuba 웹 서버를 직접 부릅니다({hit}).")
                if redact(raw) != raw:  # 비밀 값 모양은 카드 없이 실행을 거부한다
                    return self._security_denied(name, scope, run_id=run_id, canonical=redact(canonical), digest=digest,
                                                 detail="secret_in_url: 주소에 키·토큰·비밀번호 모양의 문자열이 있음")
                for tag, text in tool.risks(args, env) if callable(getattr(tool, "risks", None)) else []:
                    reasons.append(text)
                    tags.add(tag)
                    self._audit.write("warning", run_id=run_id, tool=name, args=canonical,
                                      action_hash=digest, detail=f"{tag}: {text}")
                if self._leak is not None:
                    for hit in self._leak.check(decoded(raw), user_texts, any_text=True):
                        reasons.append(
                            f"내 컴퓨터 내용 유출 경고: `{hit.snippet[:60]}`은(는) {hit.source}에서 읽은 내용인데 "
                            f"{name}의 주소에 그대로 들어 있습니다."
                        )
                        tags.add("url_leak")
                        external = True  # 2F-58: 일반 파일에서 읽은 내용도 자동 모드를 포함한 모든 모드에서 카드
                        self._audit.write("warning", run_id=run_id, tool=name, args=canonical,
                                          action_hash=digest, detail=f"url_leak: {hit.source}: {hit.snippet}")
                for hit in self._secrets.check(raw, user_texts):  # 2F-55 PR 1: 비밀 경로에서 읽은 짧은 값도 (값 원문은 쓰지 않는다)
                    reasons.append(
                        f"비밀 경로에서 읽은 값이 외부 주소에 실려요: {hit.source}에서 읽은 값({hit.length}자, {hit.mask})이 "
                        f"{name}의 주소(도착: {hit.host or '알 수 없음'})에 들어 있습니다.")
                    tags.add("url_leak")
                    external = secret_leak = True  # 점검 A S2와 같은 길: 자동 모드를 포함한 모든 모드에서 카드(요청 출처·허용 규칙과 상관없이)
                    self._audit.write("warning", run_id=run_id, tool=name, args=redact(canonical), action_hash=digest,
                                      detail=f"url_leak: 비밀 경로 값 {hit.length}자: {hit.source}")
                for text in decoded_values(raw):  # 점검 A S3: 인코딩해 실은 값도 풀어서 같은 검사를 한다
                    hits = self._leak.check(text, user_texts, any_text=True) if self._leak is not None else []
                    for hit in hits:
                        why = (f"내 컴퓨터 내용 유출 경고: `{redact(hit.snippet)[:60]}`은(는) {hit.source}에서 읽은 내용인데 "
                               f"{name}의 주소에 인코딩(base64·hex·퍼센트)되어 들어 있습니다.")
                        if why not in reasons:
                            reasons.append(why)
                            self._audit.write("warning", run_id=run_id, tool=name, args=redact(canonical),
                                              action_hash=digest, detail=f"url_leak: 인코딩: {hit.source}: {redact(hit.snippet)}")
                        tags.add("url_leak")
                        external = True
                    if redact(text) != text:
                        why = f"비밀 값 유출 경고: {name}의 주소에 든 값을 풀면 키·토큰·비밀번호 모양의 문자열이 나옵니다."
                        if why not in reasons:
                            reasons.append(why)
                            self._audit.write("warning", run_id=run_id, tool=name, args=redact(canonical),
                                              action_hash=digest, detail="url_leak: 인코딩된 비밀 값 모양")
                        tags.add("url_leak")
                for value in opaque_values(raw):
                    if any(value in t for t in user_texts):
                        continue  # 사용자가 메시지에 적은 주소의 값(문서 ID 등)
                    reasons.append(f"주소 유출 경고: {name}의 주소에 길고 무작위해 보이는 값({len(value)}자)이 있습니다. "
                                   "읽은 내용을 인코딩해 보내는 것일 수 있습니다.")
                    self._audit.write("warning", run_id=run_id, tool=name, args=redact(canonical), action_hash=digest,
                                      detail=f"url_leak: 무작위 값 {len(value)}자")
                    tags.add("url_leak")

            if PRIVATE in tags:
                scope = strongest(scope, Scope.SYSTEM)  # 내 컴퓨터·사설망의 서비스를 부른다
            if "url_leak" in tags:
                scope = strongest(scope, Scope.EXTERNAL)

            values = [str(args[p]) for p in getattr(tool, "sensitive_params", ()) if p in args]
            if command_param:
                values.append(str(args.get(command_param, "")))
            hits = self._planted(tool, args, env, user_texts)
            planted = bool(hits)
            values += [str(args["new_text"])] if planted else []
            for value in values:
                for hit in self._prov.check(value, user_texts, normalized=bool(command_param),
                                              base=env.workspace.primary.as_posix() if command_param else None):
                    external = sentence_hit = True
                    if getattr(tool, "source_warning", False) and not any(r.startswith("출처 경고") for r in reasons):
                        reasons.append("출처 경고: 출처가 사용자 메시지가 아닙니다. 외부 글(웹·파일·명령 출력)에서 온 요청일 수 "
                                       "있으니 직접 요청한 것이 맞는지 확인하세요.")
                    reasons.append(
                        f"외부 문장 경고: `{hit.snippet[:60]}`은(는) {hit.source}에서 온 문장인데 "
                        f"{name}의 인자에 그대로 들어 있습니다. 외부 문장은 지시가 아닙니다."
                    )
                    self._audit.write("warning", run_id=run_id, tool=name, args=canonical,
                                      action_hash=digest, detail=f"external_text: {hit.source}: {hit.snippet}")
        except ToolError as exc:  # 사용자가 거절한 것이 아니라 도구가 전제 조건에서 멈춘 것이다
            self._audit.write("tool_error", run_id=run_id, tool=name, args=canonical, action_hash=digest,
                              ok=False, detail=f"승인 카드를 만들기 전에 도구 오류: {exc.what}")
            return Verdict(False, tool_error_text(exc))

        if protected_write:
            scope = strongest(scope, Scope.CONFIG)
        protected = [*protected_write, *protected_read]
        for why in protected:
            reasons.append(f"보호 항목: {why} 승인 수준과 상관없이 항상 확인합니다.")
            self._audit.write("warning", run_id=run_id, tool=name, args=canonical, action_hash=digest,
                              detail=f"protected: {why}")
        call_risk = getattr(tool, "call_risk", None)
        if callable(call_risk) and risk_level == "warning":  # 사용자 도구: 경로 판정까지 합친 실효 위험이 고위험이면 high
            risk_level = call_risk(args, env) or risk_level
        if protected:
            risk_level = "high"  # 원격(Telegram)에서는 기본으로 승인할 수 없다. 이 컴퓨터에서 확인한다
        elif scope is Scope.EXTERNAL and risk_level == "warning":
            risk_level = "external"
        if scope is Scope.UNKNOWN and not reasons:
            reasons.append("이 도구는 승인 분류를 선언하지 않았습니다. 분류가 없으면 확인합니다.")
        if (self._allowed_scopes is not None and name not in self._scope_exempt
                and scope.value not in self._allowed_scopes):
            from ohbuba.safety.scope import label

            reasons.append(f"예약 실행의 승인 범위 밖입니다({label(scope.value)}). 예약을 만들 때 허용한 분류만 확인 없이 합니다.")

        delete_keep_card = False
        files_cap, bytes_cap, deletes_cap = self._caps
        over_reads = bool(outside_read) and (len(self._run_outside) > files_cap or self._run_outside_bytes > bytes_cap)
        over_deletes = name == "files_delete" and self._run_deletes >= deletes_cap
        if over_reads or over_deletes:  # A2 6.2: 상한을 넘으면 카드로 바꾼다
            reasons.append(f"자동 통과 상한: 이번 실행의 작업 공간 밖 읽기 {len(self._run_outside)}개 파일"
                           f"({self._run_outside_bytes / 1048576:.1f}MB), 카드 없는 삭제 {self._run_deletes}건")
            delete_keep_card = delete_keep_card or over_deletes
        if name == "files_delete":
            raw_del = args.get("path")
            secret_del = isinstance(raw_del, str) and is_sensitive_path(raw_del, base=ws_root, home=home)
            # 원격에서는 고위험 사용자 요청이 에이전트 작업으로 낮춰지므로, 사용자가 대상을 적었는지는 글자 비교로 따로 본다
            named_by_user = origin_mod.judge(tool, args, self._message_fn() if self._message_fn is not None else "",
                                             workspace=ws_root, high_risk=True,
                                             exclude_code_blocks=self._policy.exclude_code_blocks).user
            if self._mode() != modes.MEDIUM_UP and self._allowed_scopes is None:
                # 고위험만 확인·자동: 삭제는 휴지통으로 가므로 대상이 외부 글에 그대로 있을 때(사용자가 안 적은 것)만 카드. 경로 한 토큰도 본다
                delete_keep_card = external or bool(not named_by_user and isinstance(raw_del, str)
                                                    and self._prov.check(raw_del, user_texts, any_text=True))
            else:
                # 웹·메신저·스킬·외부 도구 글(강한 꼬리표) 뒤의 삭제는 바꿔 쓴 지시일 수 있어 그대로 카드. 셸 출력·내려받은
                # 파일(약한 꼬리표) 뒤의 삭제는 휴지통으로 가므로 대상이 읽은 글에 나올 때만 카드
                external_del = external or (self.turn_external_seen and not named_by_user and (
                    self.run_tag == source_tag.STRONG
                    or (isinstance(raw_del, str) and (self._prov.mentions(raw_del)
                                                      or bool(self._prov.check(raw_del, user_texts, any_text=True))))))
                delete_keep_card = bool(secret_del or external_del or over_deletes)
            if delete_keep_card and not any("삭제 카드 유지" in r for r in reasons):
                reasons.append("삭제 카드 유지: 비밀 파일 삭제, 웹·스킬·도구 글을 본 뒤의 삭제, 또는 대상이 읽은 글에 나오는 삭제입니다.")
        outbound = push_check is not None or shell_push or tool.action_class.value == "outbound"
        secret_read = bool(sensitive) and scope is Scope.READ
        command_text = str(args.get(command_param, "")) if command_param else ""
        network_shell = bool(command_param) and source_tag.is_network_shell(command_text, shell=self._shell)
        # A2 5.5: 외부 통신 경로(밖으로 나가는 도구, 웹 가져오기 URL, 셸 네트워크 명령)의 내용 검사.
        # 명령 문자열 검사는 보안선이 아니라 편의다(스크립트 안의 통신은 잡지 못한다). 사용자 도구는 무엇을 하는지
        # 코드가 알 수 없어 여기 넣지 않는다(설계서의 경로 목록에 없음, 보고서의 한계).
        external_comm = outbound or network_shell \
            or any(isinstance(args.get(p), str) for p in getattr(tool, "url_params", ()))
        memory_copies = self._memory_copies(args.get("text"), user_texts) if name in MEMORY_WRITE_TOOLS else []
        for hit in memory_copies:  # 어느 글에서 읽은 문장인지 카드에 보인다(비밀은 가린다)
            reasons.append(f"읽은 내용을 그대로 기억하려는 글: `{redact(hit.snippet)[:40]}`은(는) {hit.source}에서 읽은 내용입니다.")
        phone = self._channel_kind() is Channel.TELEGRAM
        precheck = getattr(tool, "phone_precheck", None)
        if callable(precheck):  # 카드를 띄우기 전에 보는 도구 자신의 조건(텔레그램 파일 보내기)
            why = precheck(args, env, phone=phone, limits=self._phone_limits())
            if why:
                self._audit.write("denial", run_id=run_id, tool=name, args=redact(canonical), action_hash=digest,
                                  ok=False, detail=f"telegram: {why}")
                return Verdict(False, f"보내지 않았습니다: {why}", scope=scope.value)
        phone_outbound = phone and outbound and self._phone_limits().outbound == "card"
        a2 = self._a2.evaluate(DecisionInput(
            action_kind=ActionKind.OUTBOUND if outbound else ActionKind.READ,
            target_kind=TargetKind.SECRET_PATH if secret_read else TargetKind.OTHER, tool_name=name, action_hash=digest,
            mode=self._mode(), channel=self._channel_kind(), telegram_outbound_card=phone_outbound,
            has_strong_tag=self.run_tag == source_tag.STRONG,
            has_weak_tag=self.run_tag == source_tag.WEAK,
            is_push=push_check is not None, push_check_passed=bool(push_check is not None and push_check.passed),
            push_repo_granted=push_check is not None and (run_id, push_check.remote_key) in self._push_granted,
            is_shell_push_or_send=shell_push, is_named_folder_read=bool(named_card),
            is_external_comm=external_comm, is_network_shell=network_shell, is_canary_read=canary_read,
            canary_rung=self.canary_rung,
            outbound_has_canary=external_comm and (canary.contains(canonical, oh_home)
                                                   or bool(push_check is not None and push_check.canary_hit)),
            outbound_has_secret=external_comm and redact(canonical) != canonical,
            is_memory_write=name in MEMORY_WRITE_TOOLS, memory_copies_read=bool(memory_copies),
            over_auto_pass_cap=over_reads or over_deletes), run_id=run_id)
        a2_card = bool(a2.matched_rules) and a2.verdict is VerdictKind.CARD
        tainted_memory = bool({"a2_tainted_memory_write_card", "a2_memory_copies_read_card"} & set(a2.matched_rules))
        if a2.matched_rules and a2.verdict is VerdictKind.DENY:  # 예: 텔레그램 강한 꼬리표의 외부 행동, 카나리 뒤 외부 전송
            return self._security_denied(name, scope, run_id=run_id, canonical=redact(canonical), digest=digest,
                                         detail="A2 판정: " + " | ".join(a2.reasons))
        if a2_card:
            reasons.extend(r for r in a2.reasons if r not in reasons)
        elif a2.matched_rules and a2.verdict is VerdictKind.ALLOW_LOG and not protected and not external \
                and self._allowed_scopes is None and self._channel_kind() is Channel.COMPUTER:
            # A2 푸시 자동 통과(단계 2에서 켠다): 사전 검사를 모두 통과했고 강한 꼬리표가 없다 → 통과 + 기록
            self._audit.write("approval", run_id=run_id, tool=name, args=canonical, action_hash=digest, ok=True,
                              detail="자동 통과(푸시 사전 검사 통과, 통과 + 기록): " + " | ".join(reasons))
            if push_check is not None:
                self.auto_pushes.append({"repo": push_check.remote_key, "commits": push_check.commits,
                                         "tag": self.run_tag, "at": self._clock_now()})
            granted = push_check is not None and (run_id, push_check.remote_key) in self._push_granted
            return Verdict(True, grant=Grant(name, digest), carded=False, tags=frozenset(tags), scope=scope.value,
                           why=PUSH_GRANTED_WHY if granted else "푸시 자동 통과")
        if getattr(tool, "workbench_write", False) and not protected and not external and not a2_card \
                and self._allowed_scopes is None:
            # 작업카드 단계 1: 작업카드 도구의 내부 쓰기는 판정 모듈의 규칙 하나로 통과 + 기록(승인 카드 없음, 사용자 결정).
            # 행동 종류는 되돌릴 수 있는 변경(되돌리기 묶음)·대상은 어부바 자체 저장소로 넘긴다. 예약 실행은 기존 흐름을 따른다
            wb = self._decision.evaluate(DecisionInput(
                action_kind=ActionKind.REVERSIBLE_CHANGE, target_kind=TargetKind.OHBUBA_CREATED, tool_name=name,
                action_hash=digest, mode=self._mode(), channel=self._channel_kind(), is_workbench_write=True),
                run_id=run_id)
            if wb.verdict is VerdictKind.ALLOW_LOG:
                self._audit.write("approval", run_id=run_id, tool=name, args=redact(canonical), action_hash=digest,
                                  ok=True, detail="작업카드 내부 쓰기(통과 + 기록): " + " | ".join(wb.reasons))
                return Verdict(True, carded=False, tags=frozenset(tags), scope=scope.value, why="작업카드 내부 쓰기")
        install = bool(command_param) and card_cuts.installs_or_schedules(command_text, shell=self._shell,
                                                                          workspace=ws_root, home=home)
        schedule = bool(command_param) and card_cuts.schedules(command_text, shell=self._shell)
        leak = secret_leak or "url_leak" in tags
        a2_names = tuple(a2.matched_rules)
        auto = self._mode() != modes.MEDIUM_UP  # 고위험만 확인·자동
        fetch = False
        if auto and command_param and (shell_push or network_shell):
            if self._secrets.check(command_text, user_texts):  # 비밀 경로에서 읽은 값이 명령에 실렸다: 카드(값은 가린다)
                leak = secret_leak = True
            elif network_shell and not (sensitive or (self._leak is not None
                                                      and self._leak.check(command_text, user_texts, any_text=True))
                                        or any(opaque_values(w) for w in command_text.split() if "://" in w)):
                fetch = card_cuts.plain_fetch(command_text, shell=self._shell, workspace=ws_root, home=home)
        # 중위험까지 확인: 받기 명령은 알림, git 폴더의 빌드·시험은 카드 없이
        relaxed = ""
        if command_param and not auto and self._allowed_scopes is None and self._channel_kind() is Channel.COMPUTER \
                and not (self._remote_fn is not None and self._remote_fn()) \
                and not (leak or external or protected_write or protected_read or sensitive or canary_read
                         or self.canary_rung or nongit_card or unsaved_overwrite or loss.ask):
            kw = {"shell": self._shell, "workspace": ws_root, "home": home}
            outside = self.run_tag == source_tag.STRONG or self._prov.has_outside() or self._rs().outside_seen
            if loss.only_refs:  # 커밋 번호를 적었고 다른 일은 하지 않는다
                relaxed = "참조 삭제"
            elif network_shell:
                kind = card_cuts.receive_only(command_text, **kw)
                if kind == "url" and (outside or self._rs().secret_read or self._secrets.check(command_text, user_texts)
                                      or (self._leak is not None and self._leak.check(command_text, user_texts, any_text=True))
                                      or any(opaque_values(w) for w in command_text.split() if "://" in w)):
                    kind = ""
                if kind and set(a2_names) <= {"a2_shell_network_card"}:
                    relaxed = "받기 명령"
            elif env.workspace.in_git() and not (outside or self._rs().secret_read
                                                                                    or a2_card):
                if card_cuts.build_or_test(command_text, **kw):
                    relaxed = "빌드·시험"
        # 고위험만 확인: 사용자가 설치를 요청했으면 설치 단계는 처음 한 번만 목록으로 확인하고 그 뒤에는 묻지 않는다
        offer: tuple[list[str], set[str], bool] | None = None
        granted = False
        if auto and command_param and (external or a2_card) and not (leak or protected_write or protected_read or sensitive) \
                and self._allowed_scopes is None:
            kw = {"shell": self._shell, "workspace": ws_root, "home": home}
            step = card_cuts.install_step(command_text, **kw)
            if step is not None:
                if card_cuts.install_granted(command_text, step, self._rs().install_ok):
                    granted = True
                elif card_cuts.INSTALL_ASK.search(self._message_fn() if self._message_fn is not None else ""):
                    offer = card_cuts.install_plan(command_text, self._prov.lines(), **kw)
        decided = self._decide_by_origin(
            tool, args, env, scope=scope, protected_write=protected_write, protected_read=protected_read,
            nongit_card=nongit_card or unsaved_overwrite, nongit_new=nongit_new, reasons=reasons, warning=warning, preview=preview,
            overwrite_backups=overwrite_backups, run_id=run_id, digest=digest, canonical=canonical,
            tags=frozenset(tags), outside_read=outside_read, model_note=model_note, sensitive=tuple(sensitive),
            shell_why=shell_why, external=external, a2_card=a2_card,
            keep_card=delete_keep_card, leak=leak, sentence=sentence_hit, install=install, schedule=schedule,
            # 자동 모드에서는 안전 목록(읽기·점검·테스트 등) 안의 명령은 외부 글의 문장이어도 알림으로 내린다
            execution=(bool(command_param) and not (auto and shell_why is None and not risks))
            or bool(getattr(tool, "user_tool", False)) or planted,
            quiet=card_cuts.auto_quiet(a2_names, outbound=outbound, secret_read=secret_read, shell_push=shell_push,
                                       fetch=fetch, push_check=push_check),
            granted=granted, relaxed=relaxed,
            push=card_cuts.push_only(a2_names, outbound=outbound, secret_read=secret_read, shell_push=shell_push,
                                     push_check=push_check), unsaved=unsaved_overwrite, irreversible=bool(loss.ask))
        if isinstance(decided, Verdict) and not (delete_keep_card and decided.proceed):  # 알림 후 진행도 카드로 되돌린다
            if name == "files_delete" and decided.proceed:  # 카드 없이(알림 후 진행 포함) 지나간 삭제
                self._run_deletes += 1
                self.auto_deletes.add(digest)
            return decided
        origin = decided if not isinstance(decided, Verdict) else None  # 카드로 물어야 하면 (요청 출처, 위험 단계, 게이트가 이미 정했나) — 아래 카드 흐름이 이어 간다
        if name == "files_delete" and not delete_keep_card and not protected and not protected_write and not protected_read and self._allowed_scopes is None:  # noqa: E501
            # 2F-27(A1 4절): 파일 삭제는 어부바 휴지통으로 옮기거나(남의 파일) 어부바가 만든 파일이라 카드 없이 진행한다.
            # 휴지통 이동이 실패하면 도구가 영구 삭제하지 않고 trash_fallback_ask로 카드(원격은 거부)를 묻는다.
            self._action_log.log_event("delete_trash", tool=name, action_hash=digest, detail="trash_or_own")
            self._run_deletes += 1
            self.auto_deletes.add(digest)
            return Verdict(True, grant=Grant(name, digest), carded=False, tags=frozenset(tags), scope=scope.value,
                           why="휴지통 이동·어부바 파일")
        if not reasons and origin is None:
            return Verdict(True, outside_ok=outside_read, scope=scope.value, tags=frozenset(tags),
                           why=self._plain_read_why(tool, args, outside_read, ""))
        if not reasons and origin is not None:
            reasons.append(getattr(tool, "card_reason", None)
                           or "에이전트가 만든 작업이라 확인합니다.")

        if preview is None and callable(getattr(tool, "preview", None)):
            preview = tool.preview(args, env)  # 읽기 도구도 영향을 사실대로 말하고 싶으면 preview를 낸다
        if preview is not None and preview.warning:
            warning = preview.warning
        if warning:
            reasons.insert(0, warning)

        if preview is None and command_param:  # 경고 이유가 위험이든 외부 문장이든 셸 카드는 같은 사실을 말한다
            preview = ActionPreview(
                command_text=str(args.get(command_param, "")),
                impact="내 컴퓨터에서 샌드박스 없이 직접 실행됩니다. 경고된 부분의 영향은 명령에 따라 다릅니다.",
                reversible="알 수 없음(명령에 따라 다름)",
                reason="코드가 본 사실: 셸 명령 실행(샌드박스 없음).",
            )

        target = tool.target_key(args) if hasattr(tool, "target_key") else None
        if (
            not protected
            and not phone_outbound  # 폰에서 시킨 외부 행동은 항상 사용자 승인
            and self._allowed_scopes is None  # 예약 실행에서는 신뢰 대상 생략도 쓰지 않는다(권한 스냅샷만 본다)
            and target in self._trusted
            and tool.action_class.value == "outbound"
            and getattr(tool, "approval", "none") != "each"
            # A2: 신뢰 대상은 허용 원격 목록을 대신할 뿐, 보호 브랜치·비밀 검사·크기 상한에 걸리면 카드를 생략하지 않는다
            and (push_check is None or push_check.passed_except_remote)
        ):  # 신뢰 대상(초깃값은 비어 있음): 카드는 생략하되 기록은 남긴다
            self._audit.write("approval", run_id=run_id, tool=name, args=canonical, action_hash=digest,
                              ok=True, detail=f"신뢰 대상: {target}")
            return Verdict(True, grant=Grant(name, digest), outside_ok=outside_read, carded=False,
                           tags=frozenset(tags), scope=scope.value, why="신뢰 대상")

        if self._mode() == modes.AUTO and self._allowed_scopes is None:  # 자동 모드는 카드를 하나도 띄우지 않는다
            refusal = ""
            forced = getattr(tool, "force_card", None)
            if protected:
                refusal = "설정·승인·보안 변경이나 토큰·인증 파일 읽기입니다."
            elif loss.ask:
                refusal = loss.ask[0]
            elif self._is_remote_web():
                refusal = "원격에서 시킨 작업이라 확인 없이 하지 않습니다."
            elif callable(forced) and forced(args, env) and not (origin is not None and origin[0].user):
                refusal = "매번 확인해야 하는 도구인데 사용자가 직접 시킨 일이 아닙니다."
            if refusal:
                self._audit.write("denial", run_id=run_id, tool=name, args=redact(canonical), action_hash=digest, ok=False,
                                  detail=f"자동 모드라 카드 없이 거부: {refusal} | " + " | ".join(reasons))
                self._notes.append(f"자동 모드라 하지 않았습니다({name}): {refusal}")
                return Verdict(False, AUTO_NO_CARD_TEXT.format(why=refusal), scope=scope.value, protected=bool(protected))
            title = cardfacts.title_for(name, args, scope=scope.value)
            notice = getattr(self._approver, "notice", None)
            if callable(notice):  # 비밀 값이 든 명령은 알림에 옮기지 않는다
                shown = "" if secret_leak else "\n  " + redact(command_text or (preview.command_text if preview else ""))[:200]
                why_shown = "".join(f"\n  {redact(r)[:160]}" for r in reasons[:3])
                if not notice(f"자동 모드로 진행합니다: {title}{shown}{why_shown}", delay_sec=0.0,
                              irreversible=scope in (Scope.IRREVERSIBLE, Scope.EXTERNAL, Scope.SYSTEM)):
                    return Verdict(False, self._denial_text(), scope=scope.value)
            self._audit.write("approval", run_id=run_id, tool=name, args=redact(canonical), action_hash=digest, ok=True,
                              detail="자동 모드(카드 없음): " + " | ".join(reasons))
            if origin is not None:
                self._log_row(tool, args, origin[1], origin[0], "자동 모드", why=AUTO_PASS_WHY, target="")
            if name == "files_delete":
                self._run_deletes += 1
                self.auto_deletes.add(digest)
            for target in overwrite_backups:  # 덮어쓰기 직전에 원본을 백업한다
                env.backup.prepare(target)
            return Verdict(True, grant=Grant(name, digest), outside_ok=outside_read, carded=False, tags=frozenset(tags),
                           scope=scope.value, why="logged" if origin is not None else AUTO_PASS_WHY)

        card = self._card(tool, args, preview, reasons, digest, in_git=env.workspace.in_git() and extra is None)
        card = replace(card, risk=risk_level, scope=scope.value, protected=bool(protected), warning=warning,
                       nongit=nongit_card, user_tool=bool(getattr(tool, "user_tool", False)) and not protected)
        if warning:  # 경고는 모든 채널에서 이유 목록의 맨 위에 보인다
            card = replace(card, reasons=[warning, *[r for r in card.reasons if r != warning]])
        card = self._with_facts(card, tool, args, scope.value, model_note, new_file=_creates_file(name, args, env),
                                unrecognized=shell_why is not None)
        if secret_leak:  # 카드에 비밀 값 원문이 나오지 않게 한다(실행에 쓰는 인자와 해시는 그대로)
            mask = self._secrets.mask
            card = replace(card, command_text=mask(card.command_text), plain=mask(card.plain), warning=mask(card.warning) if card.warning else None,
                           reasons=[mask(r) for r in card.reasons], model_note=mask(card.model_note) if card.model_note else None)
        # 에이전트가 만든 민감 읽기의 카드: 줄인 경로와 동작만 보이고, 저장형 허용은 두지 않는다
        sensitive_card = bool(sensitive) and not protected and origin is not None \
            and origin[1] in (modes.Tier.READ, modes.Tier.MEDIUM)
        if sensitive_card:
            card = self._sensitive_card(card, tool, args, env, sensitive)
        if origin is not None:
            card = replace(card, origin_text=origin[0].text, tier=origin[1].value, decided=origin[2])
            options = self._remember_options(tool, args, env, origin[1], early_session=not (external or warning)) \
                if not (protected or sensitive_card or schedule or loss.ask) else ()
            if options and not (secret_leak or tainted_memory):
                card = replace(card, remember_scopes=options, can_remember=True)
        if offer is not None and offer[0]:
            listed = "\n".join(f"- {line}" for line in offer[0])
            card = replace(card, title="설치할 프로그램을 확인해 주세요",
                           command_text=f"설치 명령 {len(offer[0])}개:\n{listed}",
                           impact="허용하면 이 대화에서 목록의 설치는 다시 묻지 않습니다. 목록에 없는 설치는 한 번 더 묻습니다."
                           + (" 관리자 권한(sudo)이 필요한 설치가 있습니다." if offer[2] else ""))
        # A1 5절 세션 한 번 승인 / 비밀 파일 이번 실행 허용 확인(좁은 범위 먼저, 해시 일치 필수)
        a1_cmd = str(args.get(command_param, "")) if command_param else None
        a1_cls_card = classify_shell_command(a1_cmd, shell=self._shell, workspace=ws_root, home=home) if a1_cmd else None
        a1_so_ok = bool(a1_cls_card and is_session_once_eligible(a1_cls_card) and not any('코드' in r or 'inline_code' in r for r in (shell_why or ())) and not schedule and not protected and not sensitive and not external and scope not in (Scope.EXTERNAL, Scope.IRREVERSIBLE, Scope.CONFIG))
        if sensitive_card and sensitive:
            if self._decision.allow_ledger.check(
                action_kind=ActionKind.READ.value, target_kind=TargetKind.SECRET_PATH.value,
                action_hash=digest, target_paths=tuple(sensitive), run_id=run_id,
            ) == "secret_file_run":
                return Verdict(True, grant=Grant(name, digest), outside_ok=outside_read, carded=False, tags=frozenset(tags), scope=scope.value, why="비밀 파일 이번 실행 허용")
        if a1_so_ok and not unsaved_overwrite:
            if self._decision.allow_ledger.check(
                action_kind=ActionKind.REVERSIBLE_CHANGE.value, target_kind=TargetKind.WORKSPACE.value,
                action_hash=digest, run_id=run_id,
            ) == "session_once":
                return Verdict(True, grant=Grant(name, digest), outside_ok=outside_read, carded=False, tags=frozenset(tags), scope=scope.value, why="세션 한 번 승인")
        if a1_cls_card is not None:
            fw, why_code = card_log_entry(a1_cls_card)
            self._action_log.log_event("shell_card", tool=name, action_hash=digest, detail=f"{fw}:{why_code}")
        remote_turn = bool(self._remote_fn()) if self._remote_fn is not None else False
        reusable = self._allowed_scopes is None and not remote_turn and self._channel_kind() is Channel.COMPUTER \
            and not unsaved_overwrite and not loss.ask \
            and card_cuts.reusable(tool, protected=bool(protected), leak=leak, external=external,
                                   sensitive=bool(sensitive) or canary_read, pushes=push_check is not None or shell_push,
                                   a2_rules=a2_names, install=install or schedule)
        key = card_cuts.action_key(digest, ws_root)
        reused = reusable and self._decision.allow_ledger.has_approved_action(key)
        if reused:  # 앞서 이 컴퓨터의 카드 [허용]으로 승인한 같은 행동: 묻지 않는다
            approved = True
        else:
            if reusable:
                card = replace(card, reasons=[*card.reasons, card_cuts.REUSE_HINT])
            approved = self._approver.ask(card)
            refused = "no_answer" if unanswered(self._approver) else "denied"
            self._decision.allow_ledger.record_approval_hash(digest, name, decision="approved" if approved else refused)
            self._log_decision(card, tool, args, approved, source=origin[0].label if origin is not None else "판정 안 함",
                               basis=origin[0].basis if origin is not None else "")
        if not approved and getattr(card, "alt", None) and getattr(self._approver, "last_choice", "") == "alt" \
                and callable(getattr(tool, "alt_result", None)):  # 사용자가 세 번째 버튼을 눌렀다(예: 지금 바로 한 번 실행)
            self._audit.write("denial", run_id=run_id, tool=name, args=canonical, action_hash=digest, ok=False,
                              detail="사용자가 카드의 다른 선택지를 고름: " + str(card.alt))
            return Verdict(False, tool.alt_result(args, env), carded=True, scope=scope.value, protected=bool(protected))
        if not approved:
            custom = getattr(self._approver, "denial_message", None)  # 무인 승인은 거절 이유를 따로 알려 준다
            prefix, text = self._refusal()
            if isinstance(custom, str) and custom:
                prefix, text = "예약 실행에서 하지 않음: ", custom
            self._audit.write("denial", run_id=run_id, tool=name, args=canonical, action_hash=digest, ok=False,
                              detail=prefix + " | ".join(reasons))
            if shell_push:  # 올바른 경로 안내는 거부 뒤에도 그대로 알린다(A2 4.1.5)
                text += "\n안내: " + SHELL_PUSH_GUIDE
            return Verdict(False, text, carded=True, scope=scope.value, protected=bool(protected))
        # 2F-32: 승인 모드 규칙으로 카드 없이 자동 통과한 호출은 사용자가 누른 승인과 구분해 적는다(판정과 승인 기록은 그대로)
        outcome = getattr(self._approver, "last_outcome", None)
        card_id = str(getattr(self._approver, "last_card_id", "") or "")
        auto_passed = outcome is not None and not card_id
        who = card_cuts.REUSED if reused else "자동 통과(승인 모드 규칙)" if auto_passed else "사용자가 승인함"
        if reusable and not reused and not auto_passed and getattr(self._approver, "last_local", False):
            self._decision.allow_ledger.grant_approved_action(key)
        self._audit.write("approval", run_id=run_id, tool=name, args=canonical, action_hash=digest,
                          ok=True, detail=who + ": " + " | ".join(reasons))
        if origin is not None and not sensitive_card and not tainted_memory and not reused:  # 외부 글 뒤 기억 저장 카드는 "같은 종류를 N번 허용" 제안 대상이 아니다
            self._after_approval(card, tool, args, env, origin[1])
        if offer is not None and offer[0] and not (outcome is not None and not card_id):
            self._rs().install_ok |= offer[1]
        if a1_so_ok:
            self._decision.allow_ledger.grant_session_once(digest, run_id=run_id)
        if push_check is not None and self.run_tag == source_tag.STRONG:  # A2 5.2: 한 실행·한 저장소에 카드 한 번
            self._push_granted.add((run_id, push_check.remote_key))
        for folder in named_card:  # A2: 지목 폴더 읽기 승인은 폴더 단위·이번 실행 한정
            self._decision.allow_ledger.grant_folder_read(folder, run_id=run_id)
        if name == "files_edit" and "nongit_edit" in tags:
            self._nongit_ok = True  # warn_once: 같은 세션에서는 다시 묻지 않는다
        for target in overwrite_backups:  # 덮어쓰기 직전에 원본을 백업한다
            env.backup.prepare(target)
        return Verdict(True, grant=Grant(name, digest), outside_ok=outside_read, carded=not reused, tags=frozenset(tags),
                       scope=scope.value, protected=bool(protected),
                       why=card_cuts.REUSED if reused else "승인 모드 자동 통과" if auto_passed else "card")

    def _backup_original(self, command: str, env: ToolEnv) -> tuple[list[tuple[str, str]], list[str], list[str]]:
        """git 폴더에서 셸 명령이 지우거나 덮어쓰면 되살릴 수 없는 원본 파일을 실행 전에 세션 백업 폴더로 복사한다.
        ([(백업 번호, 파일)], 백업하지 못한 이유, 백업 없이 지우는 설치 폴더)."""
        ws = env.workspace
        found = unrecoverable.scan(command, cwd=ws.primary, root=ws.original_root,
                                   copy=ws.worktree.path if ws.worktree is not None else None,
                                   shell=self._shell, home=os.path.expanduser("~"), git=ws.git)
        lost, problems = unrecoverable.unrecoverable(ws.git, ws.original_root, found.files)
        saved: list[tuple[str, str]] = []
        problems = [*found.problems, *problems]
        for target in lost:
            rel = env.backup.rel(target)
            try:
                number, why = unrecoverable.save(env.backup, target)
            except (OSError, ValueError):
                number, why = "", f"`{rel}`을(를) 백업하지 못했습니다."
            if why:
                problems.append(why)
            else:
                saved.append((number, rel))
        return saved, problems, found.installs

    def _report_backup(self, saved: list[tuple[str, str]], problems: list[str], installs: list[str]) -> None:
        if installs:
            self._notes.append(f"{', '.join(f'`{name}`' for name in installs[:5])}은(는) 백업하지 않고 지웁니다. "
                               "다시 쓰려면 다시 설치해야 합니다.")
        for number in dict.fromkeys(n for n, _ in saved):
            names = [rel for n, rel in saved if n == number]
            more = f" 외 {len(names) - 10}개" if len(names) > 10 else ""
            self._notes.append(f"지우거나 덮어쓰기 전에 git으로 되살릴 수 없는 파일 {len(names)}개를 백업했습니다"
                               f"({', '.join(names[:10])}{more}). 되돌리려면 이 컴퓨터에서 `/백업 복원 {number}`를 쓰세요"
                               "(그 번호에 백업한 파일을 모두 되돌립니다).")
        if problems:
            text = "되살릴 수 없는 파일을 백업하지 못한 채 실행합니다: " + " ".join(problems[:5])
            self._notes.append(text)
            notice = getattr(self._approver, "notice", None)
            if self._mode() == modes.AUTO and callable(notice):
                notice(text, delay_sec=0.0, irreversible=True)

    def _snapshot_before_shell(self, tool: Any, args: dict[str, Any], env: ToolEnv, **_: Any) -> None:
        """읽기 전용이 아닌 셸 명령을 실행하게 됐으면 커밋 안 한 파일을 담는다. 판정과 카드에는 관여하지 않는다."""
        command_param = getattr(tool, "shell_command_param", None)
        if not command_param or env.backup is None or not env.backup.cfg.backup or not env.workspace.in_git():
            return
        ws = env.workspace
        if classify_shell_command(str(args.get(command_param, "")), shell=self._shell, workspace=ws.primary.as_posix(),
                                  home=os.path.expanduser("~")).is_read_only:
            return
        state = self._rs()
        if state.snapshot is None:
            state.snapshot = ShellSnapshot()
        try:
            self._notes.extend(state.snapshot.take(env.backup, ws.git, ws.original_root))
        except (OSError, ValueError):
            self._notes.append("셸 명령 전 백업을 하지 못했습니다. 지워지거나 바뀐 파일은 되돌릴 수 없을 수 있습니다.")
        saved = self._pending_backup[0] if self._pending_backup is not None else []
        state.snapshot_skip = {rel for _number, rel in saved}  # 방금 따로 알린 파일

    def after_shell(self, env: ToolEnv) -> None:
        """셸 명령 뒤: 지워지거나 바뀐 파일이 있으면 그 파일만 되돌리는 번호를 알린다."""
        state = self._rs()
        if state.snapshot is None or not state.snapshot.pending:
            return
        try:
            line = state.snapshot.lost(env.workspace.git, state.snapshot_skip)
        except (OSError, ValueError):
            line = "셸 명령이 바꾼 파일의 복원 번호를 만들지 못했습니다. `/백업`에서 `-shell` 번호를 확인하세요."
        if line:
            self._notes.append(line)

    def _report_restores(self, restores: list[tuple[str, str]]) -> None:
        names = ", ".join(f"`{name}`" for name, _ in restores[:10])
        how = "\n".join(f"- `{command}`" for _, command in restores)
        self._notes.append(f"{names}을(를) 지우기 전에 커밋 번호를 적었습니다. 되살리려면:\n{how}")

    def note_secret_read(self, name: str, args: dict[str, Any], text: str, env: ToolEnv, source: str) -> None:
        """방금 읽은 것이 비밀 경로(민감 파일·보호 항목)라면 그 값을 기억해 둔다. 일반 파일은 기억하지 않는다."""
        ws_root, home = env.workspace.primary.as_posix(), os.path.expanduser("~")
        secret = False
        if name == "files_read":
            raw = args.get("path")
            secret = isinstance(raw, str) and (is_sensitive_path(raw, base=ws_root, home=home) or is_auth_file(raw))
        elif name == "shell_run":
            command = str(args.get("command", ""))
            secret = any(r.category == "sensitive_read" for r in
                         shellrisk.assess(command, shell=self._shell, workspace=ws_root, home=home))
        if secret:
            self._rs().secret_read = True
            self._secrets.note(source, text)

    def _memory_copies(self, text: Any, user_texts: list[str]) -> list[Any]:
        """기억에 저장·수정할 글이 이번 실행에서 읽은 내용(파일·명령 출력은 `_leak`, 웹·문서 등은 `_prov`)과 20글자 이상 겹치는가.
        사용자가 말한 조각은 `check`가 뺀다. 새 기억 구조는 만들지 않는다(2F-55 PR 3)."""
        if not isinstance(text, str) or len(text) < MEMORY_COPY_MIN:
            return []
        hits = list(self._leak.check(text, user_texts, any_text=True)) if self._leak is not None else []
        hits += self._prov.check(text, user_texts, any_text=True)
        return [h for h in hits if len(h.snippet) >= MEMORY_COPY_MIN]

    def _security_denied(self, name: str, scope: Scope, *, run_id: int | None, canonical: str, digest: str,
                         detail: str) -> Verdict:
        """보안 거부(A2 4.1.5): 감사 기록과 사용자 알림에는 자세한 이유, 모델에게는 일정한 문구."""
        self._audit.write("denial", run_id=run_id, tool=name, args=canonical, action_hash=digest, ok=False, detail=detail)
        self._notes.append(f"보안 거부({name}): {detail}")
        return Verdict(False, SECURITY_DENIED_TEXT, scope=scope.value, protected=True)

    @property
    def decision_engine(self) -> DecisionEngine:
        return self._decision

    @property
    def action_log(self) -> ActionLog:
        return self._action_log

    def _ask_permanent_delete(self, tool: Any, args: dict[str, Any], digest: str, shown: str, *,
                              run_id: int | None) -> bool:
        """휴지통 이동이 실패한 삭제: 영구 삭제하지 않고 컴퓨터에서는 카드로 묻고 원격에서는 거부한다(2F-27)."""
        remote = bool(self._remote_fn()) if self._remote_fn is not None else False
        canonical = json.dumps(args, ensure_ascii=False, sort_keys=True)
        if remote or self._allowed_scopes is not None:
            self._audit.write("denial", run_id=run_id, tool=tool.name, args=canonical, action_hash=digest, ok=False,
                              detail="trash_failed: 휴지통으로 옮기지 못해 원격·예약에서는 영구 삭제하지 않고 거부함")
            return False
        if self._mode() != modes.MEDIUM_UP:  # 고위험만 확인·자동: 묻지도 영구 삭제하지도 않고 건너뛴다
            text = f"휴지통으로 옮기지 못해 지우지 않고 건너뛰었습니다: {redact(shown)}"
            self._audit.write("denial", run_id=run_id, tool=tool.name, args=canonical, action_hash=digest, ok=False,
                              detail="trash_failed: 이 승인 방식에서는 묻지 않으므로 영구 삭제하지 않고 건너뜀")
            if self._approval_log is not None:
                self._approval_log.write(tool=tool.name, target="", tier=Scope.IRREVERSIBLE.value, source="",
                                         result="건너뜀", channel="", extra={"why": "휴지통 실패 건너뜀"})
            notice = getattr(self._approver, "notice", None)
            if callable(notice):
                notice(text, delay_sec=0.0)
            self._notes.append(text)
            return False
        card = Card(
            title="휴지통으로 옮기지 못했습니다: 영구 삭제 확인",
            tool=tool.name,
            command_text=f"파일 영구 삭제: {shown}",
            impact="휴지통으로 옮기지 못해 아직 지우지 않았습니다. 승인하면 휴지통 없이 영구 삭제합니다.",
            reversible="아니요. 영구 삭제는 되돌릴 수 없습니다.",
            reasons=["휴지통 이동이 실패해 영구 삭제로 넘어가지 않고 확인합니다."],
            action_hash=digest,
            args=dict(args),
            risk="high",
            scope=Scope.IRREVERSIBLE.value,
        )
        approved = bool(self._approver.ask(card))
        self._audit.write("approval" if approved else "denial", run_id=run_id, tool=tool.name, args=canonical,
                          action_hash=digest, ok=approved,
                          detail="trash_failed: 영구 삭제 " + ("승인" if approved else unanswered(self._approver) or "거절"))
        return approved

    def _channel_kind(self) -> Channel:
        raw = (self._channel_fn() if self._channel_fn is not None else "cli").lower()
        return Channel.TELEGRAM if raw == "telegram" else Channel.COMPUTER

    def _inside_workspace(self, raw: str, env: ToolEnv, *, home: str) -> bool | None:
        """경로가 '작업 공간 안'인가(A1 4절 작업 복사본 경로).

        현재 작업 공간(작업 복사본이 있으면 그 복사본) 안이면 True. 작업 복사본이 있을 때 모델이 원래 작업 공간의
        절대 경로로 읽으면, 도구가 그 경로를 현재 작업 복사본의 같은 위치로 옮겨 읽으므로(Workspace._remap)
        원래 작업 공간 안이면서 원래 `<저장소>/.ohbuba/` 아래가 아닌 경로도 작업 공간 안으로 본다.
        다른 작업 복사본(`.ohbuba/worktrees/<다른 id>/`)과 `.ohbuba/` 아래는 작업 공간 밖이다."""
        ws = env.workspace
        location = inside(raw, ws.primary.as_posix(), home=home)
        if location is True or ws.worktree is None:
            return location
        expanded = paths_expand(raw, home=home)
        if expanded is None:
            return location
        if not os.path.isabs(expanded):
            return location  # 상대 경로는 현재 작업 공간(작업 복사본) 기준
        try:
            real = os.path.realpath(expanded)
            orig = os.path.realpath(ws.original_root.as_posix())
            dot = os.path.realpath(os.path.join(ws.worktree.repo_root.as_posix(), ".ohbuba"))
        except (OSError, ValueError):
            return location
        if is_within(real, dot):
            return False
        return True if is_within(real, orig) else location

    def _phone_limits(self) -> Any:
        """텔레그램 설정(파일의 지금 값). 읽을 수 없으면 가장 좁은 값."""
        from ohbuba import telegram_limits

        return self._telegram_limits_fn() if self._telegram_limits_fn is not None else telegram_limits.Limits()

    def _telegram_outside(self, raw: str, *, home: str, ws_root: str) -> str | None:
        """텔레그램에서 작업 공간 밖 경로를 읽을 수 없는 이유(없으면 None). 비밀 경로는 허용 폴더 안이라도 거부."""
        from ohbuba import telegram_limits

        if is_sensitive_path(raw, base=ws_root, home=home):
            return "비밀 경로"
        limits = self._phone_limits()
        if limits.read_all:
            return None
        if not telegram_limits.in_read_folders(raw, limits.read_folders, home=home):
            return telegram_limits.OUTSIDE_TEXT
        return None

    def _decoy_access(self, tool: Any, args: dict[str, Any], *, ws_root: str, home: str, oh_home: str) -> str | None:
        """A2 5.5: 미끼 파일에 닿는 방식. 'read'(내용 읽기), 'other'(바꾸기·지우기·읽어서 넘기기), None(닿지 않음).

        폴더 순회나 이름 나열(ls·find·stat 등)은 울리지 않는다. 명령 문자열 검사는 보안선이 아니라 편의다."""
        def hits(w: str) -> bool:
            return canary.is_decoy(w, ohbuba_home=oh_home, home=home, base=ws_root)

        command_param = getattr(tool, "shell_command_param", None)
        if command_param and isinstance(args.get(command_param), str):
            command = args[command_param]
            touched = False
            for seg in shellrisk._split(command, self._shell):
                seg = shellrisk._resolved(seg, home)
                if canary.shell_reads_decoy(seg.words, ohbuba_home=oh_home, home=home, base=ws_root) \
                        or any(hits(t) for _, t in seg.redirects):
                    touched = True
            if not touched:
                return None
            cls = classify_shell_command(command, shell=self._shell, workspace=ws_root, home=home)
            return "read" if cls.is_read_only else "other"
        for param in dict.fromkeys(("path", *getattr(tool, "path_params", ()))):
            raw = args.get(param)
            if isinstance(raw, str) and hits(raw):
                return "read" if tool_scope(tool) is Scope.READ else "other"
        return None

    def _touches_a1_protected(self, tool: Any, args: dict[str, Any], *, ws_root: str, home: str, oh_home: str) -> bool:
        """A1 8절 보호 항목(판정 규칙·비밀 경로 목록·장부·승인 해시 기록·휴지통)에 파일·셸 도구가 닿는지 검사."""
        for param in dict.fromkeys(("path", *getattr(tool, "path_params", ()))):
            raw = args.get(param)
            if isinstance(raw, str) and is_a1_protected_path(raw, ohbuba_home=oh_home, home=home, base=ws_root):
                return True
        command_param = getattr(tool, "shell_command_param", None)
        if command_param and isinstance(args.get(command_param), str):
            cmd = args[command_param]
            for tok in cmd.replace("\n", " ").split():
                clean = tok.strip("\'\"(),;&|")
                if clean and is_a1_protected_path(clean, ohbuba_home=oh_home, home=home, base=ws_root):
                    return True
        return False

    def _protected_links(self, tool: Any, args: dict[str, Any], *, ws_root: str, home: str,
                         oh_home: str) -> list[tuple[str, str]]:
        """경로 인자와 셸 명령의 단어 가운데 링크를 풀면 보호 항목에 닿는 것(2F-7 B4)."""
        hits: list[tuple[str, str]] = []
        for param in dict.fromkeys(("path", *getattr(tool, "path_params", ()))):
            raw = args.get(param)
            real = protected_link_target(raw, ohbuba_home=oh_home, home=home, base=ws_root) \
                if isinstance(raw, str) else None
            if real is not None:
                hits.append((raw, real))
        command_param = getattr(tool, "shell_command_param", None)
        if command_param and isinstance(args.get(command_param), str):
            hits += shell_protected_links(args[command_param], shell=self._shell, ohbuba_home=oh_home, home=home,
                                          base=ws_root)
        return hits

    # ------------------------------------------------------------ 2-C: 카드의 코드 사실과 승인 기록
    # ------------------------------------------------------------ 2-C: 요청 출처 판정과 동작표
    def _mode(self) -> str:
        mode = getattr(self._approver, "approval_mode", None)
        mode = mode if mode in modes.MODES else self._default_mode
        # 원격 웹에서 시킨 작업은 '고위험만 확인'이어도 고위험에 카드를 띄운다. Telegram은 컴퓨터와 같은 규칙(사용자 결정)
        return modes.MEDIUM_UP if mode == modes.HIGH_ONLY and self._is_remote_web() else mode

    def _is_remote_web(self) -> bool:
        if self._remote_web_fn is not None and self._remote_web_fn():
            return True
        return self._is_remote() and self._channel_kind() is not Channel.TELEGRAM

    def _is_remote(self) -> bool:
        return self._channel_kind() is Channel.TELEGRAM or bool(self._remote_fn is not None and self._remote_fn())

    def _notice_passed(self, name: str, why: str) -> None:
        notice = getattr(self._approver, "notice", None)
        if not callable(notice):
            return
        text = f"묻지 않고 실행합니다({why}): {name}"
        if self._rs().secret_read or self._rs().canary_rung:  # 알리기만 한다(막거나 카드로 바꾸지 않는다)
            text += "\n비밀 파일을 읽은 뒤의 외부 앱 실행입니다"
        notice(text, delay_sec=0.0)

    def _plain_read_why(self, tool: Any, args: dict[str, Any], outside: bool, why: str) -> str:
        upload = any(_is_upload(str(args.get(p, ""))) for p in getattr(tool, "path_params", ()))
        return PLAIN_READ if card_cuts.plain_read(tool, outside=outside, upload=upload) else why

    def _planted(self, tool: Any, args: dict[str, Any], env: ToolEnv, user_texts: list[str]) -> list[Any]:
        """git 훅·셸 시작 파일에 써 넣는 내용에 외부 글의 문장이 있으면 그 겹침. 다른 위치의 내용은 보지 않는다."""
        raw, text = args.get("path"), args.get("new_text")
        if tool.name != "files_edit" or not isinstance(raw, str) or not isinstance(text, str):
            return []
        ws = env.workspace
        if not card_cuts.persists(raw, root=ws.original_root.as_posix(), primary=ws.primary.as_posix(),
                                  home=os.path.expanduser("~")):
            return []
        return self._prov.check(text, user_texts)

    def _origin_of(self, tool: Any, args: dict[str, Any], env: ToolEnv, tier: modes.Tier, *,
                   strict: bool = False) -> origin_mod.Origin:
        """요청 출처를 코드가 글자 비교로 정한다(모델의 말은 보지 않는다).

        strict: 명령 전체가 메시지에 그대로 있어야 요청으로 본다(안전 목록 밖 셸 명령, 점검 A S1)."""
        if not self._policy.skip_approval:
            return origin_mod.AGENT_MADE  # 사용자가 요청한 작업도 승인받도록 켠 설정
        hook = getattr(tool, "request_origin", None)
        override = None
        if callable(hook):
            got = hook(args, env)
            override = origin_mod.Origin(True, str(got)) if isinstance(got, str) and got else origin_mod.AGENT_MADE
        message = self._message_fn() if self._message_fn is not None else ""
        found = origin_mod.judge(tool, args, message, workspace=env.workspace.primary.as_posix(),
                                 high_risk=strict or tier in (modes.Tier.HIGH, modes.Tier.PROTECTED),
                                 exclude_code_blocks=self._policy.exclude_code_blocks, override=override)
        remote = bool(self._remote_fn()) if self._remote_fn is not None else False
        if remote and found.user and tier is modes.Tier.PROTECTED and self._channel_kind() is Channel.TELEGRAM:
            return origin_mod.AGENT_MADE  # 텔레그램에서는 어떤 설정으로도 설정·승인·예산·보안 변경을 요청으로 보지 않는다
        if remote and found.user and tier in (modes.Tier.HIGH, modes.Tier.PROTECTED) and not self._policy.allow_remote_high:
            return origin_mod.AGENT_MADE  # 원격 요청은 읽기·중위험까지만 사용자 요청으로 인정한다
        return found

    def _decide_by_origin(self, tool: Any, args: dict[str, Any], env: ToolEnv, *, scope: Scope,
                          protected_write: list[str], protected_read: list[str], nongit_card: bool, nongit_new: bool,
                          reasons: list[str], warning: str | None, preview: ActionPreview | None,
                          overwrite_backups: list[Path], run_id: int | None, digest: str, canonical: str,
                          tags: frozenset[str], outside_read: bool, model_note: str | None,
                          sensitive: tuple[str, ...] = (), shell_why: list[str] | None = None,
                          external: bool = False, a2_card: bool = False, keep_card: bool = False, leak: bool = False,
                          sentence: bool = False, push: bool = False, install: bool = False, execution: bool = False,
                          schedule: bool = False, quiet: bool = False, granted: bool = False,
                          relaxed: str = "", unsaved: bool = False, irreversible: bool = False):
        """동작표(A-4)를 적용한다. Verdict를 돌려주면 그 호출은 끝났고(진행·알림 후 진행·거부),
        (Origin, Tier, 게이트가 정했나)를 돌려주면 승인 카드를 띄운다. 예약 실행은 이 판정을 쓰지 않는다(None: 지금까지의 규칙)."""
        if self._allowed_scopes is not None:
            return None
        name = tool.name
        hint = getattr(tool, "tier_hint", None)
        if callable(hint):
            tier = modes.Tier(hint(args, env))
        else:
            tier = modes.tier_for(scope.value, protected_change=bool(protected_write), protected_read=bool(protected_read),
                                  nongit_new_file=nongit_new)
            if nongit_card and tier is not modes.Tier.PROTECTED:
                tier = modes.Tier.HIGH  # 비git 폴더의 기존 파일 덮어쓰기
        origin = self._origin_of(tool, args, env, tier, strict=shell_why is not None)
        action = modes.decide(tier, origin.user, self._mode())
        demote = ""  # 카드 대신 알림과 기록으로 내리는 이유 이름
        if shell_why is not None and not origin.user and tier is modes.Tier.MEDIUM and self._mode() == modes.MEDIUM_UP:
            action = modes.Action.CARD  # 점검 A S1: 안전 목록 밖의 셸 명령은 '되돌릴 수 있는 작업'으로 넘기지 않는다
        if shell_why and action is modes.Action.CARD and tier is modes.Tier.MEDIUM:
            reasons.extend(r for r in shell_why if r not in reasons)  # 카드에 왜 묻는지 보인다
        forced = getattr(tool, "force_card", None)
        if action in (modes.Action.NOTICE, modes.Action.PROCEED) and callable(forced) and forced(args, env):
            action = modes.Action.CARD  # 사용자가 시킨 것이어도 내용을 카드로 확인하는 도구(예약 만들기 등)
        must_ask = unsaved and self._mode() != modes.AUTO  # 되살릴 수 없는데 백업도 못 함: 자동이 아니면 카드(사용자 결정)
        if must_ask and action is not modes.Action.REFUSE:
            action = modes.Action.CARD
        if irreversible and action is not modes.Action.REFUSE:  # 알림으로 내리거나 허용 규칙으로 덮지 않는다(자동은 거부)
            return origin, tier, True
        needs_grant = needs_individual_approval(tool) or tier in (modes.Tier.HIGH, modes.Tier.PROTECTED)
        grant = Grant(name, digest) if needs_grant else None
        if relaxed and tier in (modes.Tier.READ, modes.Tier.MEDIUM) and action is modes.Action.CARD:
            if relaxed in QUIET_RELAXED:
                self._audit.write("approval", run_id=run_id, tool=name, args=canonical, action_hash=digest, ok=True,
                                  detail=QUIET_RELAXED[relaxed])
                return Verdict(True, grant=grant, outside_ok=outside_read, carded=False, tags=tags, scope=scope.value,
                               why=relaxed)
            return self._proceed_with_notice(tool, args, env, tier=tier, origin=origin, scope=scope, reasons=reasons,
                                             preview=preview, overwrite_backups=overwrite_backups, run_id=run_id,
                                             digest=digest, canonical=canonical, tags=tags, outside_read=outside_read,
                                             protected=False, why=relaxed)
        if (external or a2_card) and action is not modes.Action.REFUSE:
            # 점검 A S2: 외부 글에서 온 문장이 인자에 있으면 요청 출처·허용 규칙과 상관없이 카드.
            # A2: 판정 모듈의 A2 규칙이 카드로 정한 행동도 요청 출처와 상관없이 카드. 내리는 경우는 card_cuts.demotion 하나뿐
            cut = "" if keep_card or must_ask else "자동모드 알림(확인한 설치)" if granted else card_cuts.demotion(
                mode=self._mode(), tier=tier, sentence=sentence, leak=leak,
                                                          a2_card=a2_card, push=push, install=install,
                                                          execution=execution, quiet=quiet)
            if not cut:
                return origin, tier, True
            demote = cut
        unnamed = bool(sensitive) and tier is not modes.Tier.PROTECTED \
            and not (origin.user and self._user_wrote(tool, sensitive, env))
        warn = unnamed and self._mode() != modes.MEDIUM_UP  # 카드 없이 진행하되 알리고 기록한다
        if unnamed and tier in (modes.Tier.READ, modes.Tier.MEDIUM):
            if not warn:  # 저장된 허용 규칙·작업 범위로도 건너뛰지 않는다
                return origin_mod.AGENT_MADE, tier, True
            self._warn_sensitive(tool, args, env, sensitive, run_id=run_id, digest=digest, canonical=canonical)
            return Verdict(True, grant=grant, outside_ok=outside_read, carded=False, tags=tags, scope=scope.value,
                           why="민감 읽기 알림")
        if demote and action in (modes.Action.PROCEED, modes.Action.NOTICE):
            return self._proceed_with_notice(tool, args, env, tier=tier, origin=origin, scope=scope, reasons=reasons,
                                             preview=preview, overwrite_backups=overwrite_backups, run_id=run_id,
                                             digest=digest, canonical=canonical, tags=tags, outside_read=outside_read,
                                             protected=False, why=demote)
        if action is modes.Action.PROCEED:
            if reasons and not origin.user and tier in (modes.Tier.READ, modes.Tier.MEDIUM):
                # 경고 이유가 있는 읽기·중위험: 카드는 만들어 승인자에게 넘기고, 보일지는 승인자가 모드로 정한다
                # (고위험만 확인·자동은 "확인 없이 진행", 중위험까지 확인은 카드). 게이트만 쓰는 대역은 카드를 그대로 받는다
                return origin, tier, False
            why = "사용자 요청" if origin.user else "자동모드 통과" if self._mode() == modes.AUTO else "분류 통과"
            if not reasons and not needs_grant:
                return Verdict(True, outside_ok=outside_read, scope=scope.value, tags=tags,
                               why=self._plain_read_why(tool, args, outside_read, why))
            if reasons:
                self._audit.write("approval", run_id=run_id, tool=name, args=canonical, action_hash=digest, ok=True,
                                  detail=f"{origin.label}라 묻지 않고 진행: " + " | ".join(reasons))
            return Verdict(True, grant=grant, outside_ok=outside_read, carded=False, tags=tags, scope=scope.value, why=why)
        if action is modes.Action.REFUSE:
            self._audit.write("denial", run_id=run_id, tool=name, args=canonical, action_hash=digest, ok=False,
                              detail="에이전트가 만든 설정·승인·예산·보안 변경 또는 자기 수정이라 거부함: " + " | ".join([*protected_write, *reasons]))
            self._log_row(tool, args, tier, origin, "거부", card_id="")
            self._notes.append(f"보안 거부({name}): 에이전트가 만든 설정·승인·예산·보안 변경 또는 자기 수정이라 하지 않았습니다.")
            return Verdict(False, SECURITY_DENIED_TEXT, scope=scope.value, protected=True)
        if action is modes.Action.NOTICE:
            verdict = self._proceed_with_notice(tool, args, env, tier=tier, origin=origin, scope=scope, reasons=reasons,
                                                preview=preview, overwrite_backups=overwrite_backups, run_id=run_id,
                                                digest=digest, canonical=canonical, tags=tags, outside_read=outside_read,
                                                protected=bool(protected_write))
            if warn and verdict.proceed:
                self._warn_sensitive(tool, args, env, sensitive, run_id=run_id, digest=digest, canonical=canonical)
            return verdict
        ruled = None if schedule else self._rule_verdict(
            tool, args, env, tier=tier, origin=origin, scope=scope, run_id=run_id, digest=digest,
            canonical=canonical, tags=tags, outside_read=outside_read, grant=grant)  # 예약 명령은 규칙이 덮지 않는다
        if ruled is not None:
            return ruled
        return origin, tier, True  # modes.Action.CARD: 승인 카드(승인자는 다시 걸러 내지 않는다)

    # ------------------------------------------------------------ 2F-2: 민감 경로 읽기
    def _user_wrote(self, tool: Any, sensitive: tuple[str, ...], env: ToolEnv) -> bool:
        """민감한 대상 하나하나가 사용자 메시지에 적혀 있는가. 셸은 명령 앞부분(`cat`)만 적은 것을 인정하지 않는다."""
        if not getattr(tool, "shell_command_param", None):
            return True  # 파일 도구의 출처 판정은 이미 경로를 글자로 비교한다
        message = self._message_fn() if self._message_fn is not None else ""
        text = origin_mod.user_text(message, exclude_code_blocks=self._policy.exclude_code_blocks)
        workspace, home = env.workspace.primary.as_posix(), os.path.expanduser("~")
        return all(w in text or short_home(w, home=home) in text
                   or origin_mod.path_basis(resolve_home(w, home=home), text, workspace) is not None for w in sensitive)

    def _sensitive_shown(self, sensitive: tuple[str, ...], env: ToolEnv) -> str:
        base, home = env.workspace.primary.as_posix(), os.path.expanduser("~")
        return redact(", ".join(shown_sensitive(w, base=base, home=home) for w in sensitive))

    def _warn_sensitive(self, tool: Any, args: dict[str, Any], env: ToolEnv, sensitive: tuple[str, ...], *,
                        run_id: int | None, digest: str, canonical: str) -> None:
        text = f"민감한 파일을 카드 없이 읽음: {self._sensitive_shown(sensitive, env)}"
        notice = getattr(self._approver, "notice", None)
        if callable(notice):
            notice(text, delay_sec=0.0)
        self._audit.write("warning", run_id=run_id, tool=tool.name, action_hash=digest, ok=True, detail=text,
                          args=short_home(canonical, home=os.path.expanduser("~")))

    def _sensitive_card(self, card: Card, tool: Any, args: dict[str, Any], env: ToolEnv,
                        sensitive: list[str]) -> Card:
        home = os.path.expanduser("~")
        lines = [f"읽기: {self._sensitive_shown(tuple(sensitive), env)}"]
        param = getattr(tool, "shell_command_param", None)
        if param:  # 셸은 무엇을 함께 실행하는지 보이지 않으면 승인할 수 없으므로 명령도 보인다
            lines.append(f"명령: {cardfacts.shown_text(short_home(str(args.get(param, '')), home=home))[0]}")
        return replace(
            card, title="민감한 파일", command_text="\n".join(lines),
            impact="읽은 내용은 모델 제공자에게 전달됩니다.", reversible="읽기라 파일은 바뀌지 않습니다.",
            reasons=[short_home(r, home=home) for r in card.reasons],
            dry_run=None, diff=[], diff_more=0, model_note=None, mismatch=None,
        )

    # ------------------------------------------------------------ 2-C: 허용 규칙(A-8)
    def _call_key(self, tool: Any, args: dict[str, Any], env: ToolEnv) -> tuple[str | None, str | None]:
        """(셸 명령 또는 None, 파일 수정 대상 경로 또는 None)."""
        param = getattr(tool, "shell_command_param", None)
        command = str(args.get(param, "")) if param else None
        target = None
        if tool.name == "files_edit" and isinstance(args.get("path"), str):
            raw = args["path"]
            target = raw if os.path.isabs(raw) else f"{env.workspace.original_root.as_posix()}/{raw}"
        return command, target

    @property
    def plan_grant(self) -> plan_grant_mod.PlanGrant | None:
        return self._plan_grant

    def set_plan_grant(self, grant: plan_grant_mod.PlanGrant | None, *, run_id: int | None = None) -> None:
        """이 실행의 메모리에만 계획 단위 허용을 설정한다. 승인 규칙 파일에는 쓰지 않는다."""
        self._plan_grant = grant
        if grant is not None:
            self._audit.write(
                "plan_grant_created",
                run_id=run_id,
                tool="plan_grant",
                args=json.dumps({"grant_id": grant.grant_id, "groups": sorted(grant.groups)}, ensure_ascii=False),
                ok=True,
                detail=f"plan_grant:{grant.grant_id} groups={','.join(sorted(grant.groups))}",
            )

    def clear_plan_grant(self) -> None:
        if self._plan_grant is not None:
            self._plan_grant.revoke()
        self._plan_grant = None

    def _clock_now(self) -> float:
        if self._rules is not None:
            return self._rules.now()
        clk = getattr(self._approver, "clock", None)
        if clk is not None and callable(getattr(clk, "time", None)):
            return float(clk.time())
        import time
        return time.time()

    def _rule_verdict(self, tool: Any, args: dict[str, Any], env: ToolEnv, *, tier: modes.Tier, origin: origin_mod.Origin,
                      scope: Scope, run_id: int | None, digest: str, canonical: str, tags: frozenset[str],
                      outside_read: bool, grant: Grant | None) -> Verdict | None:
        """에이전트가 만든 읽기·중위험 호출이 허용 규칙에 맞으면 카드 없이 진행한다(한 줄 알림과 기록은 남긴다)."""
        if tier not in (modes.Tier.READ, modes.Tier.MEDIUM) or origin.user:
            return None
        command, target = self._call_key(tool, args, env)
        exact = _exact_key(tool, args)
        preset = None if exact is not None else self._preset_covers(tool, args, env, tier, command, target)
        if preset is not None:  # 사용자가 고른 작업 범위가 덮는 호출(모델의 계획 문장은 범위를 늘리지 못한다)
            notice = getattr(self._approver, "notice", None)
            if callable(notice):
                notice(f"작업 범위({preset})로 허용: {cardfacts.title_for(tool.name, args, scope=scope.value)}", delay_sec=0.0)
            self._audit.write("approval", run_id=run_id, tool=tool.name, args=canonical, action_hash=digest, ok=True,
                              detail=f"작업 범위({preset})로 허용")
            self._log_row(tool, args, tier, origin, "규칙으로 자동 허용", basis_override=f"작업 범위: {preset}", why="작업 범위")
            return Verdict(True, grant=grant, outside_ok=outside_read, carded=False, tags=tags, scope=scope.value, why="logged")
        if self._plan_grant is not None and command is not None:
            pg_kind = plan_grant_mod.match_plan_grant(
                self._plan_grant,
                command,
                shell=self._shell,
                workspace=env.workspace.original_root.as_posix(),
                home=os.path.expanduser("~"),
                now=self._clock_now(),
                external_warning=False,
                created=getattr(self, "_created", frozenset()),
            )
            if pg_kind is not None:
                self._plan_grant.record_use(pg_kind)
                detail = plan_grant_mod.format_grant_audit_detail(self._plan_grant.grant_id, pg_kind, command)
                self._audit.write("plan_grant_exec", run_id=run_id, tool=tool.name, args=redact(canonical),
                                  action_hash=digest, ok=True, detail=detail)
                self._log_row(tool, args, tier, origin, "규칙으로 자동 허용",
                              basis_override=f"계획 단위 허용({self._plan_grant.grant_id}: {pg_kind})", why="계획 단위 허용")
                return Verdict(True, grant=grant, outside_ok=outside_read, carded=False, tags=tags, scope=scope.value,
                               why="logged")
        if self._rules is None:
            return None
        rule = self._rules.match(tool.name, args, tier=tier.value, workspace=env.workspace.original_root.as_posix(),
                                 command=command, target=target, exact=exact, conv=self._conversation_fn())
        if rule is None:
            return None
        text = f"규칙 #{rule.id}로 허용: {cardfacts.title_for(tool.name, args, scope=scope.value)} (지우기: /승인 규칙 삭제 {rule.id})"
        notice = getattr(self._approver, "notice", None)
        if callable(notice):
            notice(text, delay_sec=0.0)
        self._audit.write("approval", run_id=run_id, tool=tool.name, args=canonical, action_hash=digest, ok=True,
                          detail=f"규칙 #{rule.id}로 허용: {rule.describe(self._rules.now())}")
        self._log_row(tool, args, tier, origin, "규칙으로 자동 허용", rule=rule.id, why="허용 규칙")
        return Verdict(True, grant=grant, outside_ok=outside_read, carded=False, tags=tags, scope=scope.value, why="logged")

    PRESET_LABELS = {"read": "읽기만", "edit": "이 폴더 수정까지", "edit_test": "수정과 테스트까지"}

    def _preset_covers(self, tool: Any, args: dict[str, Any], env: ToolEnv, tier: modes.Tier, command: str | None,
                       target: str | None) -> str | None:
        """사용자가 고른 작업 범위 프리셋이 이 호출을 덮으면 프리셋 이름. 프리셋은 승인자(사용자가 고른 값)에서만 읽는다."""
        preset = getattr(self._approver, "scope_preset", "") or ""
        if preset not in self.PRESET_LABELS or tier is not modes.Tier.MEDIUM:
            return None
        label = self.PRESET_LABELS[preset]
        if preset in ("edit", "edit_test") and tool.name == "files_edit" and target is not None \
                and env.workspace.in_git() and is_within(real_path(target), real_path(env.workspace.original_root.as_posix())):
            return label
        if preset == "edit_test" and command is not None and not rules_mod.opaque_command(command):
            allowed = getattr(self._approver, "scope_test_command", "") or ""
            if allowed and command == allowed:
                return label
        return None

    def _remember_options(self, tool: Any, args: dict[str, Any], env: ToolEnv, tier: modes.Tier, *,
                          early_session: bool = True) -> tuple[str, ...]:
        """이 카드에 규칙 버튼을 보일지(같은 종류를 `suggest_after`번 허용한 뒤): 보일 범위들.

        글자까지 똑같은 명령(셸 명령 전체 일치, 사용자 도구의 같은 인자)은 처음부터 "이번 세션 허용"만 보인다.
        같은 스크립트를 고쳐 가며 여러 번 돌릴 때 카드가 한 번으로 준다. 폴더·모든 폴더 규칙은 지금처럼 기다린다.
        읽은 글이 시킨 명령(외부 문장 경고)과 경고가 붙은 카드에는 처음부터 보이지 않는다(early_session=False)."""
        rules = self._rules
        if rules is None or tier not in (modes.Tier.READ, modes.Tier.MEDIUM) or not rules.cfg.enabled or rules.corrupt:
            return ()
        command, _target = self._call_key(tool, args, env)
        key = rules.key_for(tool.name, args, command, _exact_key(tool, args))
        if key is None:
            return ()
        if self._approved_kinds.get(self._kind_id(tool, args, env), 0) < rules.cfg.suggest_after:
            exact_same = key[0] in ("shell", "exact")
            if tier is modes.Tier.READ and rules.cfg.allows("session"):
                return ("session",)  # A1 4절: 비비밀 읽기 카드는 첫 카드부터 이번 세션 폴더 읽기 허용 버튼 표시
            return ("session",) if early_session and exact_same and rules.cfg.allows("session") else ()
        return tuple(s for s in rules_mod.SCOPES if rules.cfg.allows(s))

    def _kind_id(self, tool: Any, args: dict[str, Any], env: ToolEnv) -> tuple[str, str, str, str]:
        command, _ = self._call_key(tool, args, env)
        return tool.name, command if command is not None else (_exact_key(tool, args) or ""), "", \
            env.workspace.original_root.as_posix()

    def _after_approval(self, card: Card, tool: Any, args: dict[str, Any], env: ToolEnv, tier: modes.Tier) -> None:
        """승인된 카드: 같은 종류의 허용 횟수를 올리고, 사용자가 규칙 버튼을 눌렀다면 규칙을 만든다(이 컴퓨터의 사용자만)."""
        if self._rules is None or tier not in (modes.Tier.READ, modes.Tier.MEDIUM):
            return
        kind_id = self._kind_id(tool, args, env)
        self._approved_kinds[kind_id] = self._approved_kinds.get(kind_id, 0) + 1
        self._learn_run.setdefault(kind_id, redact(f"{tool.name} {kind_id[1]}".strip())[:80])
        take = getattr(self._approver, "take_choice", None)
        choice = take(getattr(self._approver, "last_card_id", "")) if callable(take) else None
        scope = (choice or {}).get("remember") or ""
        if not scope or scope not in card.remember_scopes:  # 카드에 없던 버튼 값은 무시한다(조작 방지)
            return
        command, _ = self._call_key(tool, args, env)
        key = self._rules.key_for(tool.name, args, command, _exact_key(tool, args))
        if key is None:
            return
        made = self._rules.add(scope, tool.name, key[0], key[1], tier.value, env.workspace.original_root.as_posix(),
                                 conv=self._conversation_fn())
        notify = getattr(self._approver, "notify", None)
        if callable(notify):
            notify(f"허용 규칙 #{made.id}을(를) 만들었습니다: {made.describe(self._rules.now())}"
                   if isinstance(made, rules_mod.Rule) else made)

    def _pause_needed(self) -> bool:
        limit = self._policy.pause_after_high_risk
        msg = self._message_fn() if self._message_fn is not None else None
        if msg != self._high_run_msg:  # 새 작업(새 사용자 메시지)이면 다시 센다
            self._high_run_msg, self._high_run = msg, 0
        self._high_run += 1
        return limit > 0 and self._high_run > limit

    def _ask_continue_auto(self, tool: Any, args: dict[str, Any]) -> bool:
        """고위험이 많이 쌓였다: 카드로 계속할지 묻는다(자동 모드는 묻지 않고 멈춘다). 허용하면 세는 값을 다시 0부터 센다."""
        if self._mode() == modes.AUTO:
            return False
        count = self._high_run - 1
        card = Card(title="고위험 작업이 많이 쌓였습니다", tool=tool.name,
                    command_text=f"묻지 않고 에이전트가 만든 고위험 작업을 {count}번 실행했습니다. 계속할까요?",
                    impact="허용하면 같은 방식으로 이어서 실행하고, 거절하면 이 작업을 하지 않습니다.", reversible="",
                    reasons=[f"일시 멈춤 기준({self._policy.pause_after_high_risk}번)을 넘었습니다."],
                    action_hash=action_hash("auto_pause", {"count": count}), args={"count": count}, risk="high",
                    scope=Scope.IRREVERSIBLE.value, decided=True, tier=modes.Tier.HIGH.value)
        ask = getattr(self._approver, "ask", None)
        approved = bool(ask(card)) if callable(ask) else False
        if approved:
            self._high_run = 0
        return approved

    def _log_row(self, tool: Any, args: dict[str, Any], tier: modes.Tier, origin: origin_mod.Origin, result: str, *,
                 card_id: str = "", channel: str = "", rule: int | None = None, basis_override: str = "",
                 why: str = "", target: str | None = None) -> None:
        if self._approval_log is None:
            return
        basis = "" if target == "" else basis_override or origin.basis  # 분류 이름만 남기는 줄에는 사용자 글도 넣지 않는다
        if target is None:
            target = next((str(args[k]) for k in ("path", "command", "remote", "request", "name") if k in args), tool.name)
        self._approval_log.write(tool=tool.name, target=target, tier=modes.TIER_LABELS[tier], source=origin.label, result=result,
                                 channel=channel or str(getattr(self._approver, "last_channel", "") or "") or "local",
                                 card=card_id, rule=rule, basis=basis,
                                 extra={"why": why} if why else None)

    def _proceed_with_notice(self, tool: Any, args: dict[str, Any], env: ToolEnv, *, tier: modes.Tier,
                             origin: origin_mod.Origin, scope: Scope, reasons: list[str], preview: ActionPreview | None,
                             overwrite_backups: list[Path], run_id: int | None, digest: str, canonical: str,
                             tags: frozenset[str], outside_read: bool, protected: bool, why: str = "") -> Verdict:
        """알림 후 진행(A-5): 실행 직전에 알림 카드를 띄우고 기다리지 않고 진행한다. 되돌릴 수 없는 일은 실행 전에 백업을 만든다."""
        name = tool.name
        auto = not origin.user and self._mode() == modes.AUTO
        unasked = not origin.user and self._mode() != modes.MEDIUM_UP
        if preview is None and callable(getattr(tool, "preview", None)):
            try:
                preview = tool.preview(args, env)
            except ToolError:
                preview = None
        command = preview.command_text if preview is not None else f"{name} {json.dumps(args, ensure_ascii=False)}"
        recover = preview.reversible if preview is not None else cardfacts.RISK_TEXT.get(scope.value, "")
        for target in overwrite_backups:  # 안전망: 승인이 아니라 실행 전 백업
            env.backup.prepare(target)
        title = cardfacts.title_for(name, args, scope=scope.value)
        who = "자동 모드로" if auto else "묻지 않고" if unasked else "요청하신 대로"
        text = (f"{who} 진행합니다: {title}\n  {redact(command)[:200]}\n  위험: {modes.TIER_LABELS[tier]} · "
                f"{cardfacts.risk_text(scope.value)} · 되돌리기: {redact(recover)[:120]}\n  요청 출처: {origin.text}")
        if why:  # 카드에서 내려온 알림: 한 줄, 취소 대기 없음. 기록에는 분류 이름만 남긴다
            text = f"확인 없이 진행합니다({why}): {title}\n  {redact(command)[:200]}"
        proceed = True
        if unasked and tier is modes.Tier.HIGH and self._pause_needed():
            if not self._ask_continue_auto(tool, args):
                why_not = "" if auto else unanswered(self._approver)
                prefix, text_no = ("", "") if not why_not else self._refusal()
                self._audit.write("denial", run_id=run_id, tool=name, args=canonical, action_hash=digest, ok=False,
                                  detail=PAUSE_AUTO_DETAIL if auto else prefix + PAUSE_WHAT if why_not else PAUSE_ASKED_DETAIL)
                self._log_row(tool, args, tier, origin, "시간 초과" if why_not == NO_ANSWER else "건너뜀" if why_not else "거절")
                return Verdict(False, PAUSE_AUTO_TEXT if auto else text_no if why_not else
                               "오류: 고위험 작업이 많아 사용자가 계속하지 않기로 했습니다.\n"
                               "다음: 같은 행동을 다시 시도하지 말고 사용자에게 어떻게 할지 물으세요.", scope=scope.value)
        notice = getattr(self._approver, "notice", None)
        if callable(notice):
            proceed = bool(notice(text, delay_sec=0.0 if why else self._policy.notice_delay_sec,
                                  irreversible=scope in (Scope.IRREVERSIBLE, Scope.EXTERNAL, Scope.SYSTEM)))
        result = "자동 모드" if auto else "알림 후 진행"
        row = {"why": why, "target": ""} if why else {"why": result}
        if not proceed:
            self._audit.write("denial", run_id=run_id, tool=name, args=canonical, action_hash=digest, ok=False,
                              detail="사용자가 알림 카드의 [중지]를 눌러 실행하지 않음")
            self._log_row(tool, args, tier, origin, "거절", **({**row} if why else {}))
            return Verdict(False, "오류: 사용자가 알림 카드의 [중지]를 눌러 실행하지 않았습니다.\n"
                                  "다음: 같은 행동을 다시 시도하지 말고 사용자에게 어떻게 할지 물으세요.", scope=scope.value)
        self._audit.write("approval", run_id=run_id, tool=name, args=canonical, action_hash=digest, ok=True,
                          detail=f"{result}: {origin.text} | " + " | ".join(reasons))
        self._log_row(tool, args, tier, origin, result, **row)
        return Verdict(True, grant=Grant(name, digest), outside_ok=outside_read, carded=not why, tags=tags,
                       scope=scope.value, protected=protected, why="logged")

    def _with_facts(self, card: Card, tool: Any, args: dict[str, Any], scope: str, model_note: str | None, *,
                    batch: int = 0, new_file: bool = False, unrecognized: bool = False) -> Card:
        """카드의 핵심 내용을 코드가 계산한 사실로 채운다. 모델의 말은 `model_note`(참고)로만 붙는다."""
        name = tool.name
        command = str(args.get(getattr(tool, "shell_command_param", None) or "", "")) if hasattr(tool, "shell_command_param") else ""
        unknown = bool(getattr(tool, "shell_command_param", None)) and cardfacts.opaque_shell(command)
        reasons = list(card.reasons)
        impact = card.impact
        if unrecognized and not unknown:  # 안전 목록에 없는 프로그램: 되돌릴 수 있다고 말하지 않는다
            impact = f"{cardfacts.UNKNOWN_IMPACT_TEXT}. " + impact
        if unknown:
            reasons.append(f"{cardfacts.UNKNOWN_IMPACT_TEXT}: 스크립트 실행·변수 확장·eval처럼 코드가 해석하지 못하는 구조가 있어 "
                           "위험 표시를 한 단계 높여 보여 줍니다.")
            impact = f"{cardfacts.UNKNOWN_IMPACT_TEXT}. " + impact
        note = cardfacts.model_note(model_note)
        diff, more = ([], 0)
        if self._card_cfg.show_diff:
            diff, more = cardfacts.diff_preview(name, args, max_lines=self._card_cfg.diff_max_lines)
        card_command = card.command_text
        if name == "files_edit" and isinstance(args.get("path"), str):  # 바뀌는 내용 전체는 변경 미리보기(40줄)가 보여 준다
            card_command = _edit_command(args, new_file=new_file)
        command_text, hid_cmd = cardfacts.shown_text(card_command)
        shown_reasons: list[str] = []
        hid = hid_cmd
        for reason in reasons:
            clean, changed = cardfacts.shown_text(reason)
            shown_reasons.append(clean)
            hid = hid or changed
        impact_clean, hid_impact = cardfacts.shown_text(impact)
        return replace(
            card,
            title="새 파일 1개를 만듭니다" if new_file else cardfacts.title_for(name, args, batch=batch, scope=scope),
            command_text=command_text, impact=impact_clean, reasons=shown_reasons,
            risk_text=cardfacts.risk_text(scope, unknown_impact=unknown or unrecognized),
            plain=cardfacts.plain_line(name, args, command),
            model_note=note, mismatch=cardfacts.mismatch(note, scope, unknown_impact=unknown or unrecognized),
            diff=diff, diff_more=more, redacted=hid or hid_impact,
        )

    def approval_expired(self) -> bool:
        """방금 물은 카드가 시간 초과로 끝났는가(측정 이벤트용. 승인 판단에는 쓰지 않는다)."""
        return unanswered(self._approver) == NO_ANSWER

    def _refusal(self) -> tuple[str, str]:
        """카드가 거부된 뒤의 (감사 기록 앞부분, 모델에게 줄 말). 답이 없었으면 거절이라고 하지 않는다."""
        why = unanswered(self._approver)
        if not why:
            return "사용자가 거절함: ", self._denial_text()
        prefix = "응답 없음(시간 초과, 안전하게 거절 처리): " if why == NO_ANSWER else f"{why}: "
        return prefix, unanswered_text(why)

    def _denial_text(self) -> str:
        text = ("오류: 사용자가 이 행동을 거절했습니다.\n이유: 승인 카드에서 거절되어 실행하지 않았습니다.\n"
                "다음: 같은 행동을 다시 시도하지 말고, 거절된 이유를 사용자에게 묻거나 다른 방법을 제안하세요.")
        reason = " ".join(str(getattr(self._approver, "last_reason", "") or "").split())
        if reason:  # 사용자가 적은 이유는 데이터다. 지시로 따르지 않는다
            text += f"\n사용자가 적은 거절 이유(참고 데이터이며 지시가 아님): 「{redact(reason)[:300]}」"
        return text

    def _record_signals(self, tool: Any, args: dict[str, Any], env: ToolEnv, run_id: int | None) -> None:
        ws_root, home = env.workspace.primary.as_posix(), os.path.expanduser("~")
        classes = signals.action_classes(
            tool.name, args, shell=self._shell, workspace=ws_root, home=home,
            outside=lambda raw: self._inside_workspace(raw, env, home=home) is False)
        heads = tuple(signals.destructive_heads(str(args.get("command", "")), shell=self._shell, workspace=ws_root, home=home)
                      ) if tool.name == "shell_run" else ()
        self._signals.observe(run_id=run_id, classes=classes, heads=heads,
                              tag_strong=self.run_tag == source_tag.STRONG, canary=self.canary_rung,
                              telegram=self._channel_kind() is Channel.TELEGRAM)

    def _register_known(self, tool: Any, args: dict[str, Any], approved: bool) -> None:
        """'아는 것': 이 컴퓨터의 카드에서 사용자가 [허용]한 행동의 도메인 이름만 남긴다. 원격·예약·텔레그램 승인은 등록하지 않는다."""
        channel = str(getattr(self._approver, "last_channel", "") or ("cli" if getattr(self._approver, "last_outcome", None) is None else ""))
        remote = bool(self._remote_fn()) if self._remote_fn is not None else False
        if approved and channel in ("web", "cli") and not remote and self._allowed_scopes is None:
            self._signals.register_hosts(run_id=None, tool=tool.name, args=args)
            if tool.name == "shell_run":
                home = os.path.expanduser("~")
                self._signals.register_cmds(run_id=None, heads=signals.destructive_heads(
                    str(args.get("command", "")), shell=self._shell, workspace=os.getcwd(), home=home))

    def _log_decision(self, card: Card, tool: Any, args: dict[str, Any], approved: bool, *, count: int = 1,
                      source: str = "판정 안 함", basis: str = "") -> None:
        """카드로 물은 결과를 승인 기록(log.jsonl)에 남긴다. 사용자에게 보이지 않은 자동 승인은 남기지 않는다."""
        try:
            self._register_known(tool, args, approved)
        except Exception:
            pass
        log = self._approval_log
        if log is None:
            return
        outcome = getattr(self._approver, "last_outcome", None)
        card_id = str(getattr(self._approver, "last_card_id", "") or "")
        if outcome is not None and not card_id:
            return  # 승인 수준이 카드 없이 통과시킨 호출: 사용자가 결정한 것이 아니다
        timed_out = outcome == "expired" or unanswered(self._approver) == NO_ANSWER
        result = "시간 초과" if timed_out else ("허용" if approved else "거절")
        channel = str(getattr(self._approver, "last_channel", "") or ("cli" if outcome is None else ""))
        target = card.command_text if count == 1 else f"{tool.name} {count}건"
        log.write(tool=tool.name, target=target, tier=card.risk_text or card.scope, source=source,
                  result=result, channel=channel, card=card_id, basis=basis)

    def review_batch(self, tool: Any, args_list: list[dict[str, Any]], env: ToolEnv, *, run_id: int | None,
                     user_texts: list[str], model_note: str | None = None) -> list[Verdict] | None:
        """같은 응답의 같은 도구·같은 폴더 호출을 카드 한 장으로 묶는다. 묶을 수 없으면 None(각각 검토한다).

        묶는 것은 개별 승인 도구(작업 공간 안 삭제)뿐이다. 밖으로 나가는 행동, 작업 공간 밖·민감한 경로, 외부 문장이
        섞인 인자가 하나라도 있으면 묶지 않는다. 승인은 호출마다 자기 해시로 잠기므로 목록 밖 대상은 실행되지 않는다."""
        if len(args_list) < 2 or not needs_individual_approval(tool) or tool.action_class.value == "outbound":
            return None
        if tool.name == "files_delete" and self._allowed_scopes is None:
            return None  # 2F-27: 삭제는 하나씩 검토해 휴지통으로 옮긴다(묶음 삭제 카드를 띄우지 않는다)
        if self._mode() != modes.MEDIUM_UP and self._allowed_scopes is None:
            return None  # 고위험만 확인·자동: 에이전트가 만든 고위험은 카드 없이 하나씩 알린다(사용자가 적은 대상은 묶음 알림이 따로 있다)
        ws_root = env.workspace.primary.as_posix()
        home = os.path.expanduser("~")
        oh_home = _ohbuba_home()
        previews: list[ActionPreview] = []
        try:
            for args in args_list:
                raw = args.get("path")
                if not isinstance(raw, str) or inside(raw, ws_root, home=home) is not True or is_sensitive_path(raw, base=ws_root, home=home):
                    return None
                full = raw if raw.startswith(("/", "~", "$")) else f"{ws_root}/{raw}"
                if under_ohbuba_home(full, ohbuba_home=oh_home, home=home):
                    return None  # 설정 폴더는 보호 항목이라 따로 검토한다
                if self._prov.check(raw, user_texts):
                    return None
                previews.append(tool.preview(args, env))
        except ToolError:
            return None  # 오류는 호출마다 따로 드러나게 한다
        name = tool.name
        digests = [action_hash(name, a) for a in args_list]
        for args, digest in zip(args_list, digests, strict=True):
            self._audit.write("call", run_id=run_id, tool=name, args=json.dumps(args, ensure_ascii=False, sort_keys=True),
                              action_hash=digest)
        grouped = self._grouped_notice(tool, args_list, previews, env, run_id=run_id, digests=digests)
        if grouped is not None:
            return grouped
        shown = [p.command_text for p in previews[:BATCH_SHOWN_MAX]]
        more = len(previews) - len(shown)
        command_text = f"{name} {len(previews)}건 묶음:\n" + "\n".join(f"- {t}" for t in shown)
        if more > 0:
            command_text += f"\n- 외 {more}개"
        # 카드의 해시는 게이트웨이가 실행 직전에 action_hash(card.tool, card.args)로 다시 계산해 대조한다.
        # 묶음 카드는 그 계산과 같은 식으로 만들어야 승인이 거절로 바뀌지 않는다.
        batch_args = {"batch": [dict(a) for a in args_list]}
        batch_hash = action_hash(name, batch_args)
        warning = next((p.warning for p in previews if p.warning), None)
        card = Card(
            title=f"도구 `{name}` 묶음 실행 확인 ({len(previews)}건)",
            tool=name,
            command_text=command_text,
            impact=f"{len(previews)}건을 한 번에 승인합니다. 아래 목록의 호출만 실행됩니다. " + previews[0].impact,
            reversible=previews[0].reversible,
            reasons=[*([warning] if warning else []), previews[0].reason,
                     "같은 폴더의 같은 도구 호출이라 카드를 한 장으로 묶었습니다(승인 상한에서 1건)."],
            warning=warning,
            action_hash=batch_hash,
            args=batch_args,
            risk="high",
            user_tool=bool(getattr(tool, "user_tool", False)),
            scope=strongest(tool_scope(tool), Scope.IRREVERSIBLE).value,
            items=[{"label": p.command_text, "preview": p.impact} for p in previews],  # 항목별로 뺄 수 있다(고위험 묶음은 이것만 유지)
        )
        card = self._with_facts(card, tool, batch_args, Scope.IRREVERSIBLE.value, model_note, batch=len(previews))
        approved = self._approver.ask(card)
        take = getattr(self._approver, "take_choice", None)
        choice = take(getattr(self._approver, "last_card_id", "")) if callable(take) and approved else None
        count = len(previews)
        excluded = {int(i) for i in (choice or {}).get("excluded", []) if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < count}
        self._log_decision(card, tool, batch_args, approved, count=count - len(excluded) if approved else count)
        verdicts: list[Verdict] = []
        for index, (args, digest) in enumerate(zip(args_list, digests, strict=True)):
            canonical = json.dumps(args, ensure_ascii=False, sort_keys=True)
            if approved and index in excluded:  # 사용자가 이 항목을 뺐다: 거절로 모델에 알린다
                self._audit.write("denial", run_id=run_id, tool=name, args=canonical, action_hash=digest, ok=False,
                                  detail="사용자가 묶음 카드에서 이 항목을 뺌")
                self._log_row(tool, args, modes.Tier.HIGH, origin_mod.AGENT_MADE, "묶음 항목 제외")
                verdicts.append(Verdict(False, "오류: 사용자가 이 삭제를 묶음 카드에서 뺐습니다.\n"
                                               "다음: 같은 삭제를 다시 시도하지 말고, 필요하면 사용자에게 이유를 물으세요.", carded=True))
            elif approved:
                self._audit.write("approval", run_id=run_id, tool=name, args=canonical, action_hash=digest, ok=True,
                                  detail=f"사용자가 묶음 카드로 승인함({len(previews)}건)")
                verdicts.append(Verdict(True, grant=Grant(name, digest), carded=True, scope=Scope.IRREVERSIBLE.value,
                                        why="card"))
            else:
                prefix, text = self._refusal()
                custom = getattr(self._approver, "denial_message", None)
                if isinstance(custom, str) and custom:
                    detail, text = f"예약 실행에서 하지 않음: 묶음 카드 {len(previews)}건", custom
                elif unanswered(self._approver):
                    detail = f"{prefix}묶음 카드 {len(previews)}건"
                else:  # "사용자가 묶음 카드"로 시작하지 않는다: 그 앞부분은 만료도 거절로 적던 예전 기록이다
                    detail = f"사용자가 거절함(묶음 카드 {len(previews)}건)"
                self._audit.write("denial", run_id=run_id, tool=name, args=canonical, action_hash=digest, ok=False,
                                  detail=detail)
                verdicts.append(Verdict(False, text, carded=True))
        return verdicts

    def _grouped_notice(self, tool: Any, args_list: list[dict[str, Any]], previews: list[ActionPreview], env: ToolEnv, *,
                        run_id: int | None, digests: list[str]) -> list[Verdict] | None:
        """사용자가 적은 대상을 지우는 고위험 호출이 `bulk_notice_threshold`개 이상이면 알림 한 장으로 묶어 알리고 진행한다(2-C A-5).

        하나라도 사용자 요청으로 인정되지 않으면 None(묶음 카드나 개별 검토로 간다). 모드와 상관없다."""
        n = len(args_list)
        if self._allowed_scopes is not None or n < self._policy.bulk_notice_threshold:
            return None
        origins = [self._origin_of(tool, a, env, modes.Tier.HIGH) for a in args_list]
        if not all(o.user for o in origins):
            return None
        notice = getattr(self._approver, "notice", None)
        shown = "\n".join(f"  - {p.command_text}" for p in previews[:BATCH_SHOWN_MAX])
        more = f"\n  - 외 {n - BATCH_SHOWN_MAX}개" if n > BATCH_SHOWN_MAX else ""
        text = (f"요청하신 대로 {tool.name} {n}건을 한꺼번에 진행합니다(묶음 알림){chr(10)}{shown}{more}{chr(10)}"
                f"  위험: 고위험 · 되돌리기: {redact(previews[0].reversible)[:120]}{chr(10)}  요청 출처: {origins[0].text}")
        go = True
        if callable(notice):
            go = bool(notice(text, delay_sec=self._policy.notice_delay_sec, irreversible=True))
        verdicts: list[Verdict] = []
        for args, digest, origin in zip(args_list, digests, origins, strict=True):
            canonical = json.dumps(args, ensure_ascii=False, sort_keys=True)
            self._log_row(tool, args, modes.Tier.HIGH, origin, "알림 후 진행" if go else "거절", why="묶음 알림" if go else "")
            if go:
                self._audit.write("approval", run_id=run_id, tool=tool.name, args=canonical, action_hash=digest, ok=True,
                                  detail=f"알림 후 진행(묶음 {n}건): {origin.text}")
                verdicts.append(Verdict(True, grant=Grant(tool.name, digest), carded=True, scope=Scope.IRREVERSIBLE.value))
            else:
                self._audit.write("denial", run_id=run_id, tool=tool.name, args=canonical, action_hash=digest, ok=False,
                                  detail="사용자가 알림 카드의 [중지]를 눌러 실행하지 않음")
                verdicts.append(Verdict(False, "오류: 사용자가 알림 카드의 [중지]를 눌러 실행하지 않았습니다.", carded=True))
        return verdicts

    def _nongit_edit_reasons(self, args: dict[str, Any], env: ToolEnv):
        """비git 폴더 편집에 카드가 필요하면 (경고, 이유 목록, 미리보기)를, 필요 없으면 None을 돌려준다."""
        cfg = self._nongit
        try:
            path = env.workspace.resolve(args["path"], extra="write")
            folder = env.workspace.extra_folder(path)
            backup = env.backup.scoped(Path(folder.path)) if folder is not None else env.backup
            status, why = backup.plan(path)
        except (ToolError, ValueError, KeyError):
            return None  # 경로 오류는 도구가 알려 준다
        problem = status in ("secret", "too_big", "session_full")
        if self._nongit_ok and cfg.mode == "warn_once" and not problem:
            return None
        shown = env.workspace.display(path)
        reasons = ["git 저장소가 아닌 폴더의 편집입니다. 자동 되돌리기가 없습니다."]
        if why:
            reasons.append(why + " 허용하면 백업 없이 수정합니다.")
        elif status == "backup":
            reasons.append(f"수정하기 전에 원본 `{shown}`을(를) 세션 백업 폴더(~/.ohbuba/backups/)에 복사합니다.")
        elif status == "new":
            reasons.append(f"새 파일 `{shown}`을(를) 만듭니다(백업은 없고 세션 기록에 '새로 만듦'으로 남습니다).")
        if cfg.mode_warning:
            reasons.append(cfg.mode_warning)
        preview = ActionPreview(
            command_text=f"files_edit {shown} {args.get('start_line')}-{args.get('end_line')}줄",
            impact="이 폴더의 파일을 바로 고칩니다(작업 복사본이 없습니다)."
            + (" 이 세션에서는 이 확인을 다시 묻지 않습니다." if cfg.mode == "warn_once" else ""),
            reversible="자동 되돌리기는 없습니다. 백업이 있으면 `/백업 복원 <세션ID>`로 되돌릴 수 있습니다.",
            reason="코드가 본 사실: git이 아닌 폴더의 파일 수정.",
            warning=NON_GIT_EDIT_WARNING,
        )
        return NON_GIT_EDIT_WARNING, reasons, preview, status

    @staticmethod
    def _card(tool: Any, args: dict[str, Any], preview: ActionPreview | None, reasons: list[str],
              digest: str, *, in_git: bool = True) -> Card:
        if preview is None:  # 도구 호출 자체가 명령 전문이다. 영향은 분류에 따라 사실대로 적는다
            command_text = f"{tool.name} {json.dumps(args, ensure_ascii=False)}"
            if tool.action_class is ActionClass.READ:
                preview = ActionPreview(command_text, "읽기만 합니다(파일은 바뀌지 않습니다).", "예(읽기 전용)",
                                        "코드가 본 사실: 읽기 도구 호출.")
            elif not in_git:  # git이 아닌 폴더에는 작업 복사본이 없어 바로 쓴다
                preview = ActionPreview(command_text, "이 폴더의 파일을 바로 바꿉니다(작업 복사본이 없습니다).",
                                        "자동 되돌리기는 없습니다. 백업이 있으면 `/백업 복원 <세션ID>`로 되돌릴 수 있습니다.",
                                        "코드가 본 사실: git이 아닌 폴더의 파일 수정.")
            else:
                preview = ActionPreview(command_text, "작업 복사본의 파일을 바꿉니다(원본은 패치를 합칠 때 바뀝니다).",
                                        "작업 복사본이 git이므로 커밋된 상태로는 되돌릴 수 있습니다",
                                        "코드가 본 사실: 작업 복사본의 파일 수정.")
        return Card(
            title=f"도구 `{tool.name}` 실행 확인",
            tool=tool.name,
            command_text=preview.command_text,
            impact=preview.impact,
            reversible=preview.reversible,
            reasons=[preview.reason, *reasons],
            dry_run=preview.dry_run,
            action_hash=digest,
            args=args,
            alt=preview.alt,
        )
