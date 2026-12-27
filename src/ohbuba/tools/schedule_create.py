"""예약 만들기 도구(2B-4): 모델은 초안만 만들고, 사용자가 확인 카드에서 허용해야 저장된다.

- 항상 확인 카드: 보호 항목(설정 변경)으로 선언해 승인 수준(모두 허용 포함)과 "같은 종류 허용"에 상관없이 카드가 뜬다.
  카드에는 지시문 전문, 일정과 다음 3회 시각, 상한, 최악의 경우 한 달 비용, 승인 범위, 기억, 알림이 보인다.
- 해시 잠금: 카드의 해시는 도구 인자 전체다. 승인한 인자와 저장할 인자가 같을 때만 저장한다(지시문을 바꿔치기 못함).
- 승인 범위와 부재 중 동작은 인자로 받지 않는다(모델 도구는 승인 설정을 바꾸지 못한다, Rev 2.2). 초안은 언제나 설정의
  기본값(읽기만, stop)이고, 넓히려면 사용자가 `/예약 수정 <ID> 범위=...`로 직접 바꾼다.
- 출처 경고: 지시문이나 이름이 웹·파일·명령 출력에서 온 문장과 겹치면 카드에 "출처가 사용자 메시지가 아님"을 붙인다.
- 예약 실행 중에는 이 도구가 보이지 않고 불러도 거부된다(schedule_ 접두어, 2B-2).
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime
from typing import Any

from ohbuba.errors import ToolError
from ohbuba.safety.actions import ActionClass, ActionPreview
from ohbuba.safety.scope import Scope
from ohbuba.schedule.spec import ScheduleError
from ohbuba.tools.base import ToolEnv, ToolResult, load_description

COST_CHOICES = {"0.5": 0.5, "1": 1.0, "2": 2.0}  # 화면과 같은 선택지(설계: $0.5/$1/$2)
MINUTE_CHOICES = [5, 15, 25]


class ScheduleCreate:
    name = "schedule_create"
    action_class = ActionClass.WORKSPACE_WRITE
    approval_scope = Scope.CONFIG
    protected_reason = "예약을 저장합니다(사용자가 확인 카드에서 허용해야 저장되고, 저장 뒤 사용자가 없을 때 실행됩니다)."
    source_warning = True  # 외부 문장이 지시문에 들어가면 "출처가 사용자 메시지가 아님"
    sensitive_params = ("prompt", "name")
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "schedule": {"type": "string"},
            "prompt": {"type": "string"},
            "timezone": {"type": "string"},
            "max_minutes": {"type": "integer", "enum": MINUTE_CHOICES},
            "max_cost_usd": {"type": "string", "enum": list(COST_CHOICES)},
            "max_steps": {"type": "integer", "minimum": 1, "maximum": 200},
            "memory": {"type": "string", "enum": ["read", "off"]},
            "notify": {"type": "string", "enum": ["always", "on_issue", "digest"]},
            "expires": {"type": "string"},
        },
        "required": ["name", "schedule", "prompt"],
    }

    def __init__(self, cfg: dict[str, Any] | None = None, clock: Any = None) -> None:
        self._cfg = cfg
        self.clock = clock
        self.origin = "user_chat_confirmed"  # `/예약 만들기` 명령이 처리하는 동안은 user_command

    def description(self) -> str:
        return load_description(self.name)

    def request_origin(self, args: dict[str, Any], env: ToolEnv) -> str | None:
        """요청 출처(2-C): 사용자가 입력한 `/예약 만들기`이거나, 말로 시킨 것을 모델이 부르고 사용자가 확인 카드로 직접 확인하는 경우.
        어느 쪽이든 `force_card`가 내용을 카드로 확인하게 하므로 카드 없이 저장되는 길은 없다."""
        return "/예약 만들기(사용자가 입력한 명령)" if self.origin == "user_command" else "예약 확인 카드(사용자가 카드에서 직접 확인)"

    def force_card(self, args: dict[str, Any], env: ToolEnv) -> bool:
        return True  # 사람이 없을 때 도는 일을 만드는 것이라 내용을 항상 카드로 확인한다

    def cfg(self) -> dict[str, Any]:
        if self._cfg is not None:
            return self._cfg
        from ohbuba.config import load_config

        try:
            return load_config().raw
        except Exception:
            from ohbuba.config import Config

            return Config().raw

    def _now(self) -> datetime:
        return datetime.fromtimestamp(self.clock.time(), UTC) if self.clock is not None else datetime.now(UTC)

    def _store(self):
        from ohbuba.config import ohbuba_home
        from ohbuba.schedule.store import ScheduleStore

        return ScheduleStore(ohbuba_home(), self.cfg())

    def draft(self, args: dict[str, Any], env: ToolEnv, origin: str | None = None):
        """인자로 예약 초안을 만든다(저장하지 않음). ID는 인자의 해시로 정해 카드와 저장이 같은 ID를 쓴다."""
        from ohbuba.schedule.present import parse_schedule_text
        from ohbuba.schedule.store import Schedule

        cfg = self.cfg()
        d = cfg.get("schedule", {}) if isinstance(cfg.get("schedule"), dict) else {}
        try:
            schedule = parse_schedule_text(args["schedule"])
        except ScheduleError as exc:
            raise ToolError("일정을 알아보지 못함", str(exc), "일정을 예처럼 고쳐 다시 호출하세요.") from exc
        name = " ".join(str(args["name"]).split())[:80]
        prompt = str(args["prompt"]).strip()
        if not name or not prompt:
            raise ToolError("예약 이름이나 지시문이 비어 있음", "name과 prompt를 채워야 합니다.",
                            "사용자가 말한 지시를 prompt에 그대로 넣어 다시 호출하세요.")
        limits: dict[str, Any] = dict(d.get("default_limits") or {})
        if "max_minutes" in args:
            limits["max_minutes"] = args["max_minutes"]
        if "max_cost_usd" in args:
            limits["max_cost_usd"] = COST_CHOICES[args["max_cost_usd"]]
        if "max_steps" in args:
            limits["max_steps"] = args["max_steps"]
        digest = hashlib.sha256(repr(sorted(args.items())).encode("utf-8")).hexdigest()
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:30] or "schedule"
        sched = Schedule(
            id=f"{slug}-{digest[:6]}", name=name, schedule=schedule, prompt=prompt,
            workdir=str(env.workspace.original_root), timezone=str(args.get("timezone") or d.get("default_timezone", "Asia/Seoul")),
            limits=limits, approval_scope=["read"], on_approval_needed=str(d.get("default_on_approval_needed", "stop")),
            memory=str(args.get("memory") or d.get("default_memory", "read")),
            notify=str(args.get("notify") or d.get("default_notify", "always")),
            expires=args.get("expires") or None, created_by=origin or self.origin)
        try:
            return self._store().check(sched)
        except ScheduleError as exc:
            raise ToolError("예약 초안이 올바르지 않음", str(exc), "고쳐 다시 호출하거나 사용자에게 물으세요.") from exc

    def preview(self, args: dict[str, Any], env: ToolEnv) -> ActionPreview:
        from ohbuba.schedule.present import render_card

        sched = self.draft(args, env)
        notes = []
        if self._store().path(sched.id).exists():
            notes.append("같은 내용의 예약이 이미 있습니다. 허용하면 그 예약을 이 내용으로 다시 저장합니다")
        if (self.cfg().get("prohibit") or {}).get("enabled", True):  # 작업 설계서 3단계: 만들 때 금지 대상을 확인받는다
            from ohbuba.kernel.prohibit_hooks import card_lines

            lines = card_lines(sched.prompt, lambda token: (env.workspace.original_root / token).exists())
            if lines:
                notes.append("금지 대상을 확인하세요(틀리면 거절하고 지시문을 고치세요):\n" + "\n".join(lines))
        text = render_card(sched, self.cfg(), self._now(), created_by=self.origin, notes=notes)
        return ActionPreview(
            command_text="예약 만들기 확인\n" + text,
            impact=f"예약 파일을 만듭니다(~/.ohbuba/schedules/{sched.id}.yaml). 저장 뒤 정한 시각마다 사용자가 없을 때 실행됩니다.",
            reversible="예(/예약 일시정지, /예약 삭제. 실행 기록은 남음)",
            reason="모델이 만든 예약 초안입니다. 허용하기 전에는 저장되지 않습니다.",
        )

    def run(self, args: dict[str, Any], env: ToolEnv) -> ToolResult:
        if env.grant is None or not env.grant.matches(self.name, args):  # 게이트와 별개의 마지막 방어선
            raise ToolError("확인 카드 없이 예약을 저장할 수 없음", "예약은 사용자가 확인 카드에서 허용해야만 저장됩니다.",
                            "재시도하지 말고 사용자에게 알리세요.")
        return ToolResult(True, self.save(self.draft(args, env)))

    def save(self, sched, now: datetime | None = None) -> str:
        """초안을 저장하고 결과 안내문을 돌려준다(말 명령 `예약 만들기`도 같은 저장 경로를 쓴다)."""
        from ohbuba.schedule.present import next_three
        from ohbuba.schedule.scheduler import host_note

        try:
            saved = self._store().save(sched)
        except (ScheduleError, OSError) as exc:
            raise ToolError("예약을 저장하지 못함", str(exc)[:200], "사용자에게 알리세요.") from exc
        lines = [f"예약을 저장했습니다: {saved.name} (ID {saved.id})"]
        times = next_three(saved, now or self._now())
        if times:
            lines.append(f"다음 실행: {times[0]}")
        cfg = self.cfg()
        if not (cfg.get("schedule") or {}).get("enabled", False):
            lines.append("예약 기능이 꺼져 있습니다(schedule.enabled: false). 설정에서 켜야 실행됩니다.")
        lines.append("예약은 ohbuba web 또는 ohbuba service가 켜져 있을 때만 실행됩니다.")
        note = host_note()
        if note:
            lines.append(note)
        lines.append("승인 범위는 읽기만입니다. 넓히려면 사용자가 /예약 수정 " + saved.id + " 범위=... 로 직접 바꿉니다.")
        return "\n".join(lines)
