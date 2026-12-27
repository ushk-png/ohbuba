"""무인 실행 정책(2B-2): 예약 실행은 사용자가 지켜보지 않는다는 전제로 권한을 만들 때 정한 범위 안에 묶는다.

설계 2-B "무인 실행 안전 규칙"과 "부재 중 승인"을 코드로 강제한다.

- 예약 도구 차단: 예약 생성·수정·삭제·즉시 실행 도구(schedule_*)는 모델에게 보이지 않고, 불러도 코드가 거부한다.
  예약 정의 폴더(~/.ohbuba/schedules/) 쓰기는 설정 변경(보호 항목)이고, 예약 실행에서는 승인 없이 거부한다.
  셸처럼 문자열 판정을 빠져나간 변경은 도구 실행 뒤 예약 정의 파일을 비교해 되돌린다.
- 권한 스냅샷: 예약 파일의 approval_scope를 실행 시작 때 복사해 쓰고 실행 중에 넓히지 않는다. 사용자의 승인 수준
  (모두 허용 등)과 "같은 종류 허용"은 보지 않는다. unknown(분류 없음)과 보호 항목은 미리 허용할 수 없다.
- 기억 읽기 전용: 저장·수정·삭제 도구는 빼고 거부한다. memory: off면 기억 검색도 빼고 기억을 불러오지 않는다.
- 부재 중 승인(on_approval_needed): stop(기본) 멈춤 / skip 그 단계만 건너뜀 / wait 카드를 채널로 보내고 기다림.
  고위험(보호 항목 포함)은 원격(Telegram)에서 승인할 수 없으므로 로컬 웹이 열려 있지 않으면 stop처럼 멈춘다.
- 되돌릴 수 없는 일(삭제·비git 덮어쓰기·외부 전송·서버 명령)은 approval_scope에 있거나 wait로 물을 수 있어도
  사용자가 없을 때는 하지 않는다. 준비한 행동만 기록하고 멈춘다(실행은 사용자가 채팅에서 직접 지시한다).
- 승인이 필요했던 일은 모두 실행 기록에 요청됨·승인·거부·만료·건너뜀으로 남긴다.
"""

from __future__ import annotations

import json
import os
import secrets
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ohbuba.gateway.cards import ApprovalPolicy, Risk, TaskWait, risk_of
from ohbuba.safety.approval import Card
from ohbuba.safety.scope import Scope, label
from ohbuba.safety.secrets import redact
from ohbuba.tools.base import ToolRegistry

SCHEDULE_TOOL_PREFIX = "schedule_"
# 2B-4에서 생길 예약 도구 이름. 접두어 schedule_로 시작하는 도구는 모두 같은 규칙을 따른다
SCHEDULE_TOOLS = frozenset({"schedule_create", "schedule_update", "schedule_delete", "schedule_run_now"})
MEMORY_WRITE_TOOLS = frozenset({"memory_save", "memory_update", "memory_forget"})
MEMORY_READ_TOOLS = frozenset({"memory_search"})
INTERNAL_TOOLS = frozenset({"plan_set", "ledger_record", "intent_set"})  # 계획·장부(컴퓨터를 건드리지 않음): 승인 범위와 무관
# 사용자가 없을 때 하지 않는 분류(설계: 되돌릴 수 없는 일 = 삭제, 비git 덮어쓰기, 외부 전송, 서버 명령)
NEVER_UNATTENDED = frozenset({Scope.IRREVERSIBLE.value, Scope.EXTERNAL.value, Scope.SYSTEM.value})
ALLOWABLE = frozenset(s.value for s in Scope if s is not Scope.UNKNOWN)

NONGIT_STOP_REASON = "비git 폴더의 파일 수정은 승인이 필요해 멈춤"  # Rev 2.5 X4-2
NONGIT_SKIP_REASON = "비git 폴더의 파일 수정은 승인이 필요해 이 단계만 건너뜁니다"
RESULT_LABELS = {"requested": "요청됨", "approved": "승인", "denied": "거부", "expired": "만료", "skipped": "건너뜀"}


def is_schedule_tool(name: str) -> bool:
    return name in SCHEDULE_TOOLS or name.startswith(SCHEDULE_TOOL_PREFIX)


def refuse_reason(name: str, memory: str) -> str | None:
    """예약 실행에서 쓸 수 없는 도구면 그 이유."""
    if name == "ohbuba_command":
        return "예약 실행 중에는 말 명령을 쓸 수 없습니다(예약이 설정·예약·기억을 바꾸지 못합니다)"
    if is_schedule_tool(name):
        return "예약 실행 중에는 예약을 만들거나 바꾸거나 지우거나 바로 실행할 수 없습니다(예약은 사용자만 만듭니다)"
    if name == "skill_draft_write":
        return "예약 실행에서는 스킬 초안을 쓰지 않습니다(스킬은 사용자가 이 컴퓨터에서 만들고 승인합니다)"
    if name == "knowhow_draft_write":
        return "예약 실행에서는 노하우를 저장하지 않습니다(사용자가 이 컴퓨터에서 승인합니다)"
    if name in MEMORY_WRITE_TOOLS:
        return "예약 실행에서는 기억을 저장·수정·삭제하지 않습니다(기억은 읽기 전용)"
    if memory == "off" and name in MEMORY_READ_TOOLS:
        return "이 예약은 기억을 쓰지 않도록 정해져 있습니다(memory: off)"
    return None


def unattended_registry(base: ToolRegistry, memory: str) -> ToolRegistry:
    """예약 실행용 도구 목록: 쓸 수 없는 도구는 모델에게 보이지 않게 뺀다."""
    tools = [base.get(n) for n in base.names if refuse_reason(n, memory) is None]
    return ToolRegistry([t for t in tools if t is not None])


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _write_bytes(path: Path, data: bytes) -> None:
    """임시 파일(600)에 바이트 그대로 쓰고 바꿔 끼운다."""
    from ohbuba.schedule.store import private

    tmp = path.with_name(path.name + f".{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)
    private(path)


class ScheduleFolderGuard:
    """예약 정의 파일(schedules/*.yaml)이 도구 실행 중에 바뀌면 되돌린다(셸 문자열 판정을 빠져나간 경우의 둘째 장치)."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def snapshot(self) -> dict[str, bytes]:
        """예약 정의(*.yaml)와 그 해시 기록(sigs/*.json, 2B-4)."""
        out: dict[str, bytes] = {}
        try:
            if self.root.is_dir():
                for p in [*sorted(self.root.glob("*.yaml")), *sorted(self.root.glob("sigs/*.json"))]:
                    out[p.relative_to(self.root).as_posix()] = p.read_bytes()
        except OSError:
            pass
        return out

    def restore_if_changed(self, snap: dict[str, bytes] | None) -> list[str]:
        if snap is None:
            return []
        now = self.snapshot()
        changed = sorted(n for n in set(snap) | set(now) if snap.get(n) != now.get(n))
        for name in changed:
            path = self.root / name
            try:
                if name in snap:
                    _write_bytes(path, snap[name])  # 바이트 그대로(Windows 줄바꿈 변환 없이)
                else:
                    path.unlink(missing_ok=True)
            except OSError:
                pass
        return changed


class UnattendedApprover:
    """예약 실행의 승인 대역. 커널에는 승인자(ask)이자 무인 실행 정책(refuse_tool, stop_reason)으로 들어간다."""

    def __init__(self, schedule: Any, *, ohbuba_home: Path, gateway: Any = None,
                 policy: ApprovalPolicy | None = None, clock: Any = None) -> None:
        # 권한 스냅샷: 실행 시작 때 복사한다. 실행 중에 예약 파일이 바뀌어도 넓어지지 않는다
        self.allowed: frozenset[str] = frozenset(s for s in list(schedule.approval_scope or []) if s in ALLOWABLE)
        self.mode = schedule.on_approval_needed if schedule.on_approval_needed in ("stop", "skip", "wait") else "stop"
        self.name = str(getattr(schedule, "name", "") or "예약")  # 카드에 붙이는 작업 이름(present가 예약 카드를 가려내므로 비워 두지 않는다)
        self.memory = schedule.memory if schedule.memory in ("read", "off") else "read"
        self.gateway = gateway
        self.policy = policy or getattr(gateway, "policy", None) or ApprovalPolicy()
        self.max_wait_sec = float(self.policy.max_total_wait_min) * 60
        self.max_approvals = int(self.policy.max_approvals_per_task)
        self.wait = TaskWait()
        self.waited_sec = 0.0  # 커널이 실행 시간 상한에서 뺀다(승인 대기는 실행 시간에 넣지 않는다)
        self.limit_reached: str | None = None  # 대화용 대기 상한 표시(예약 실행은 stop_reason을 쓴다)
        self.stop_reason: str | None = None  # 값이 생기면 커널이 정리 답 한 번 뒤에 멈춘다
        self.denial_message: str | None = None  # 게이트가 모델에게 줄 거절 문구
        self.approvals: list[dict[str, Any]] = []
        self.prepared: list[dict[str, Any]] = []  # 되돌릴 수 없어 준비만 하고 하지 않은 행동
        self.folder_guard = ScheduleFolderGuard(Path(ohbuba_home) / "schedules")
        # 1회 실행 상한(2B-3). 실행기가 시작 때 정한다. None이면 적용하지 않음
        self.max_cost_usd: float | None = None  # 세 겹 비용 상한 중 가장 작은 남은 금액
        self.max_cost_ceiling_usd: float | None = None  # 한도 재검토가 비용을 연장해도 넘지 못하는 값(예약별·전체 상한의 남은 금액)
        self.grace_level: int | None = getattr(schedule, "grace_level", None)  # 이 예약만의 유예 수준(없으면 설정값)
        self.cost_reason = "1회 비용 상한"
        self.max_steps: int | None = None  # 단계 수(도구 호출) 상한
        self.ohbuba_home = str(ohbuba_home)
        self._clock = clock
        self._skipped: set[str] = set()  # A2 6.3: 이번 실행에서 건너뛴 행동(같은 일을 다시 하려 하면 멈춘다)

    @property
    def stop_requested(self) -> bool:
        return bool(getattr(self.gateway, "stop_requested", False) is True)

    def progress_event(self, kind: str, text: str) -> None:
        """커널의 진행 단계를 웹 화면의 진행 줄(U6)로 넘긴다. 예약 실행 중으로 표시된 동안만(사용자 작업과 섞지 않음)."""
        gw = self.gateway
        if gw is None or not getattr(gw, "schedule_running", None) or kind in ("start", "done", "stopped"):
            return
        fn = getattr(gw, "progress_event", None)
        if callable(fn):
            fn(kind, text)

    # ------------------------------------------------------------------ 도구
    def refuse_tool(self, name: str) -> str | None:
        if self.stop_reason:
            return "예약 실행을 멈추는 중입니다. 더 이상 도구를 쓰지 말고 지금까지 한 일과 멈춘 이유를 정리해 답하세요"
        return refuse_reason(name, self.memory)

    # ------------------------------------------------------------------ 승인
    def _touches_schedules(self, card: Card) -> bool:
        if not card.protected:
            return False
        text = (card.command_text + " " + json.dumps(card.args, ensure_ascii=False)).replace("\\", "/").lower()
        return "/schedules" in text or "schedules/" in text

    def _entry(self, card: Card) -> dict[str, Any]:
        scope = card.scope if card.scope in Scope._value2member_map_ else Scope.UNKNOWN.value
        return {"tool": card.tool, "scope": scope, "scope_label": label(scope),
                "what": redact(card.command_text)[:300], "protected": bool(card.protected), "at": _now_iso()}

    def _refuse(self, entry: dict[str, Any], result: str, reason: str, *, stop: bool, by: str = "policy") -> bool:
        entry.update(result=result, result_label=RESULT_LABELS[result], by=by, reason=reason)
        if entry not in self.approvals:
            self.approvals.append(entry)
        if stop and self.stop_reason is None:
            self.stop_reason = f"{reason} ({entry['tool']}: {entry['what'][:120]})"
        nxt = ("작업을 멈춥니다. 더 이상 도구를 쓰지 말고 지금까지 한 일과 하지 못한 일을 정리해 답하세요."
               if stop else "같은 행동을 다시 시도하지 말고, 이 단계를 빼고 나머지 작업을 이어 가세요. 건너뛴 일은 답에 적으세요.")
        self.denial_message = f"오류: 예약 실행이라 이 행동을 하지 않았습니다.\n이유: {reason}.\n다음: {nxt}"
        return False

    def ask(self, card: Card) -> bool:
        self.denial_message = None
        self.last_skip = ""  # "expired": 사용자의 거절과 가려 승인 기록에 남긴다
        entry = self._entry(card)
        scope = entry["scope"]
        if self._touches_schedules(card):
            return self._refuse(entry, "denied", "예약 실행은 예약 정의 폴더(~/.ohbuba/schedules/)를 바꿀 수 없습니다",
                                stop=False)
        if scope in NEVER_UNATTENDED:
            self.prepared.append({"tool": card.tool, "scope_label": label(scope), "what": entry["what"],
                                  "impact": redact(card.impact)[:300], "reversible": card.reversible})
            return self._refuse(entry, "denied", f"{label(scope)} 일은 사용자가 없을 때 하지 않습니다. 준비만 하고 멈춥니다",
                                stop=True)
        if (not card.protected and scope in self.allowed and risk_of(card.risk) not in (Risk.HIGH, Risk.LOCAL)):
            return True  # 만들 때 허용한 분류(스냅샷)
        nongit = bool(getattr(card, "nongit", False))  # X4: 멈춘 이유를 정확히 적는다
        if self.mode == "skip":
            key = card.tool + ":" + json.dumps(card.args, ensure_ascii=False, sort_keys=True, default=str)
            if key in self._skipped:  # 건너뛴 일 없이는 나아갈 수 없다(작업의 핵심 경로): 멈추고 보고한다
                return self._refuse(entry, "denied", "건너뛴 일을 다시 하려 해 멈춤(작업의 핵심 경로로 보입니다)",
                                    stop=True)
            self._skipped.add(key)
            return self._refuse(entry, "skipped", NONGIT_SKIP_REASON if nongit else
                                f"승인 범위 밖({label(scope)})이라 이 단계만 건너뜁니다", stop=False)
        if self.mode == "wait":
            return self._wait(card, entry)
        return self._refuse(entry, "denied", NONGIT_STOP_REASON if nongit else f"승인이 필요해 멈춤({label(scope)})",
                            stop=True)

    def _wait(self, card: Card, entry: dict[str, Any]) -> bool:
        gw = self.gateway
        if self.wait.count >= self.max_approvals:
            return self._refuse(entry, "denied", f"승인 요청이 한 실행에 {self.max_approvals}건을 넘어 멈춤", stop=True)
        remaining = self.max_wait_sec - self.wait.seconds
        if remaining <= 0:
            return self._refuse(entry, "denied", f"승인 대기 합계가 {self.max_wait_sec / 60:g}분을 넘어 멈춤", stop=True)
        high = card.protected or risk_of(card.risk) in (Risk.HIGH, Risk.LOCAL)
        local_only = card.protected or risk_of(card.risk) is Risk.LOCAL  # 원격에서는 승인할 수 없다
        if gw is None or not gw.can_reach(Risk.LOCAL.value if local_only else Risk.HIGH.value if high else card.risk):
            why = ("고위험 일은 이 컴퓨터의 웹 화면에서만 승인할 수 있는데 웹 화면이 열려 있지 않아 멈춤" if high
                   else "승인 카드를 받을 채널이 열려 있지 않아 멈춤")
            return self._refuse(entry, "denied", why, stop=True)
        self.wait.count += 1
        entry.update(result="requested", result_label=RESULT_LABELS["requested"], by="user")
        self.approvals.append(entry)
        before = self.wait.seconds
        try:
            state = gw.present(card, self.wait, deadline_sec=remaining, schedule=self.name)
        except Exception:  # 채널 오류는 승인 실패로 본다(fail-closed)
            state = "denied"
        self.waited_sec += max(0.0, self.wait.seconds - before)
        if state == "approved":
            entry.update(result="approved", result_label=RESULT_LABELS["approved"], at_resolved=_now_iso())
            return True
        if state == "expired":
            self.last_skip = "expired"
            return self._refuse(entry, "expired", "승인을 기다리다 시간이 지나 멈춤", stop=True, by="user")
        return self._refuse(entry, "denied", "사용자가 승인 카드에서 거절해 멈춤", stop=True, by="user")

