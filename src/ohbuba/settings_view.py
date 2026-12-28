"""설정 화면의 분류와 변경 처리(2F-50 PR-3).

분류의 근거는 설정 전수 조사 보고서(2F-48)의 표 A "제안" 열이다(`reports/settings-inventory/settings-table.md`).
시험이 이 표와 아래 목록이 같은지 확인한다. 표에 없는 새 설정은 보안 성격으로 다룬다(애매하면 보안).

- basic: 첫 화면의 8개. limit: 한도류(바로 바뀌고 [원래대로]가 있다). plain: 그 밖의 고급 항목(바로 바뀐다).
- security: 보안 성격. 바꾸려면 확인 카드 한 장을 거친다(바꾸기 전·후 값을 코드가 보여 주고, 확인해야 적용된다).
- fixed: 코드에서 읽는 곳을 못 찾은 항목. 지우지 않고 기본값으로 고정해 보여 주며 값을 바꾸는 요청은 거절한다.
- 모델·도구·외부 글은 이 경로를 쓰지 않는다. 쓰기 경로는 이 컴퓨터 + 세션·Origin + CSRF(server.py)가 막는다.
"""

from __future__ import annotations

import copy
import threading
import time
import uuid
from collections.abc import Callable
from typing import Any

from ohbuba import config_schema, config_store
from ohbuba.errors import ConfigError

BASIC_KEYS = ("approvals.mode", "budget.daily_usd", "limits.hard_max_minutes", "limits.interactive_cost_usd",
              "limits.grace.level_interactive", "memory.save_mode", "ui.theme", "channels.telegram.enabled")
CARD_KEYS = frozenset({"channels.telegram.enabled"})  # 값 줄이 아니라 연결 카드로 보이는 기본 항목
# 쓰이는 곳을 못 찾은 항목(2F-48 6절). 스키마에 있는 것만 화면에 나온다(나머지는 코드의 기본값 표에만 있음)
FIXED_KEYS = frozenset({"approvals.auto.keep_across_restart", "approvals.auto.confirm_by_speech",
                        "approvals.wait_counts_toward_run_limit", "memory.index_tool_output",
                        "attachments.allowed"})

_LIMIT = frozenset({
    "approvals.alert_after_sec", "approvals.card_ttl_min", "approvals.log.enabled", "approvals.log.retention_days", "approvals.max_total_wait_min",
    "approvals.remind_after_min", "approvals.wait_counts_toward_run_limit", "approvals.warn_wait_min",
    "context.working_set_max_tokens", "limits.grace.loop_no_progress_steps", "limits.grace.loop_repeat_calls",
    "limits.grace.loop_repeat_errors", "limits.max_concurrent_conversations", "provider.pause_notify", "provider.retry.base_delay_sec",
    "provider.retry.max_attempts_429", "provider.retry.max_attempts_5xx", "provider.retry.max_attempts_timeout",
    "provider.retry.max_retry_wait_sec", "queue.max_waiting", "queue.midrun_apply", "schedule.max_queue", "schedule.max_schedules",
    "ui.details_always_open", "ui.enter_to_send", "ui.font_size",
})

_PLAIN = frozenset({
    "intent.enabled", "verify.enabled", "multi_item.enabled", "knowhow_link.enabled", "compare.enabled", "compare.run_limit_usd", "compare.month_limit_usd", "methods.enabled", "gear.enabled", "signals.enabled",
    "ask_rules.enabled", "type_check.enabled", "read_write_check.enabled",
    "guards.block_repeats", "plan.enforce_steps", "reasoning.raise_on_failure", "escalation.enabled",
    "tuning.same_call_repeats", "tuning.short_run_calls", "tuning.no_progress_time_ratio",
    "approvals.scope_presets", "attachments.extract_max_chars", "attachments.keep_days", "attachments.max_file_mb",
    "attachments.max_files_per_message", "channels.cli.enabled", "channels.telegram.max_message_parts",
    "channels.telegram.max_send_chars", "channels.web.enabled", "channels.web.port", "config_version",
    "context.auto_compact_stage1_min_share", "context.auto_compact_tokens", "history.enabled",
    "history.retention_days", "history.scheduled_group_collapsed", "history.title_chars", "history.trash_days",
    "limits.review_call_max_usd", "limits.time_extension_mode", "memory.index_tool_output",
    "memory.load_budget_tokens", "memory.max_entries", "memory.max_entry_chars", "memory.max_saves_per_day",
    "memory.remote_view", "memory.require_evidence", "memory.search_max_calls_per_request",
    "memory.search_max_tokens", "memory.session_index", "memory.session_retention_days",
    "schedule.auto_disable_after_failures", "schedule.catchup_grace_min", "schedule.default_limits.max_cost_usd",
    "schedule.default_limits.max_minutes", "schedule.default_limits.max_steps", "schedule.default_memory",
    "schedule.default_notify", "schedule.default_on_approval_needed", "schedule.default_timezone",
    "schedule.digest_time", "schedule.min_interval_min", "schedule.per_schedule_daily_usd",
    "schedule.per_schedule_monthly_usd", "schedule.tick_sec", "schedule.total_daily_usd",
})

_SECURITY = frozenset({
    "gear3.max_minutes", "gear3.max_usd",
    "prohibit.enabled",
    "channels.telegram.outbound", "channels.telegram.read_all", "channels.telegram.send_files",
    "channels.telegram.schedule_cards",
    "approvals.approve_high_risk_remote", "approvals.auto.confirm_by_speech", "approvals.auto.keep_across_restart",
    "approvals.auto.pause_after_high_risk", "approvals.batch.enabled", "approvals.batch.max_items",
    "approvals.card.diff_max_lines", "approvals.card.show_diff", "approvals.confirm_hash_chars",
    "approvals.confirm_timeout_sec", "approvals.default_level", "approvals.max_approvals_per_task",
    "approvals.plan_grant_enabled", "approvals.plan_grant_max_minutes", "approvals.plan_grant_max_runs",
    "approvals.remote.allow_high_risk_requests", "approvals.remote.allow_rule_creation", "approvals.rules.enabled",
    "approvals.rules.folder_rules", "approvals.rules.folder_ttl_days", "approvals.rules.global_rules",
    "approvals.rules.global_ttl_days", "approvals.rules.max_rules", "approvals.rules.scheduled_use_rules",
    "approvals.rules.session_rules", "approvals.rules.suggest_after", "approvals.user_request.bulk_notice_threshold",
    "approvals.user_request.exclude_code_blocks", "approvals.user_request.notice_delay_sec",
    "approvals.user_request.skip_approval", "apps.enabled", "apps.idle_minutes", "apps.ollama_url",
    "apps.output_max_kb", "apps.relay_daily_requests", "apps.relay_daily_tokens", "apps.relay_enabled",
    "apps.relay_port", "attachments.allowed", "attachments.enabled", "channels.telegram.allowed_user_ids",
    "channels.telegram.locked", "channels.telegram.read_folders", "channels.web.host", "channels.web.lan",
    "commands.confirm_mode", "commands.log", "commands.max_per_turn", "commands.natural_language",
    "history.allow_lan", "limits.grace.level_scheduled", "limits.grace.levels.1.cost_x",
    "limits.grace.levels.1.max_extensions", "limits.grace.levels.1.steps_x", "limits.grace.levels.1.time_x",
    "limits.grace.levels.2.cost_x", "limits.grace.levels.2.max_extensions", "limits.grace.levels.2.steps_x",
    "limits.grace.levels.2.time_x", "limits.grace.levels.3.cost_x", "limits.grace.levels.3.max_extensions",
    "limits.grace.levels.3.steps_x", "limits.grace.levels.3.time_x", "memory.enabled", "pairing.code_digits",
    "pairing.code_ttl_min", "pairing.max_attempts", "provider.on_quota_exhausted", "safety.auto_pass.max_deletes",
    "safety.auto_pass.max_outside_files", "safety.auto_pass.max_outside_mb", "safety.backup_max_file_mb",
    "safety.backup_max_session_mb", "safety.backup_retention_days", "safety.non_git_backup", "safety.non_git_edit",
    "safety.provenance_boilerplate", "safety.provenance_local_window", "safety.push.allowed_remotes",
    "safety.push.max_added_bytes", "safety.push.protected_branches", "safety.remote_restore",
    "safety.screen_capture_max", "schedule.enabled", "skills.enabled", "skills.find_threshold",
    "skills.folder_skills", "skills.import_dir", "skills.max_loaded_per_conversation", "skills.max_skills",
    "skills.max_tools", "skills.propose_after_task", "skills.summary_max_chars", "skills.tool_output_max_kb",
    "skills.tools_enabled", "skills.tools_remote_any", "skills.tools_schedule_any", "skills.trash_days",
    "skills.versions_kept", "supervisor.extra_block.enabled", "supervisor.plan_check.enabled", "supervisor.plan_check.max_request_chars",
    "supervisor.plan_check.min_request_chars", "supervisor.plan_check.min_requirements",
    "supervisor.meta.notice.same_call", "supervisor.meta.notice.same_error",
    "supervisor.meta.notice.plan_stall", "supervisor.meta.notice.no_progress", "supervisor.meta.notice.compaction",
    "supervisor.meta.notice.evidence",
    "supervisor.checkpoint.enabled", "supervisor.verify.enabled",
    "reasoning.scheduled",
    "tools.shell.delete_exempt_session_created",
})

CONFIRM_TTL_SEC = 600
RECENT_MAX = 20
FIXED_TEXT = "이 설정은 지금 쓰이는 곳이 없어 기본값으로 고정돼 있어요. 바꿀 수 없어요."


_PHONE_RISK = "텔레그램 계정을 빼앗긴 사람도 같은 일을 할 수 있게 됩니다. 텔레그램 2단계 인증을 켜 두세요."
# 켤 때 확인 카드에 덧붙이는 경고(텔레그램 제약을 푸는 설정)
WARNINGS = {
    "approvals.approve_high_risk_remote": "경고: 폰에서 고위험 카드를 승인할 수 있게 됩니다. " + _PHONE_RISK,
    "approvals.remote.allow_high_risk_requests": "경고: 폰에서 시킨 고위험 작업이 알림 후 진행될 수 있습니다. " + _PHONE_RISK,
    "channels.telegram.outbound": "경고: 폰에서 시킨 일이 승인 카드를 거쳐 밖으로 푸시·발송할 수 있게 됩니다. " + _PHONE_RISK,
    "channels.telegram.read_all": "경고: 폰에서 시킨 일이 작업 공간 밖 파일을 읽고 그 내용이 텔레그램 서버를 거칠 수 있습니다. " + _PHONE_RISK,
    "channels.telegram.send_files": "경고: 작업 공간 파일이 텔레그램 서버를 거쳐 폰으로 갈 수 있습니다. " + _PHONE_RISK,
    "channels.telegram.approve_high_risk": "경고: 폰에서 삭제 같은 고위험 카드와 검토 카드를 승인할 수 있게 됩니다. " + _PHONE_RISK,
    "channels.telegram.schedule_cards": "경고: 폰 계정이 탈취되면 예약 작업의 카드를 승인할 수 있습니다.",
}


def kind_of(key: str) -> str:
    if key in FIXED_KEYS:
        return "fixed"
    if key in BASIC_KEYS:
        return "basic"
    if key in _LIMIT:
        return "limit"
    if key in _PLAIN:
        return "plain"
    return "security"  # 보안 성격 목록에 있거나, 표에 없는 새 항목(애매하면 보안)


def plain_value(value: Any) -> str:
    if isinstance(value, bool):
        return "켜짐" if value else "꺼짐"
    if isinstance(value, float):
        return f"{value:g}"
    if isinstance(value, (list, tuple)):
        return ", ".join(str(v) for v in value) if value else "(없음)"
    return "(비어 있음)" if value in (None, "") else str(value)


_GRACE = {0: "한도에 닿으면 바로 멈춰요.", 1: "한도에 닿아도 진전이 있으면 조금 더 해서 마쳐요.",
          2: "한도에 닿아도 진전이 있으면 보통만큼 더 해서 마쳐요.", 3: "한도에 닿아도 진전이 있으면 넉넉히 더 해서 마쳐요."}


def meaning(key: str, value: Any) -> str:
    """기본 화면 항목의 지금 값이 무슨 뜻인지 한 줄(코드가 만든다)."""
    if key == "approvals.mode":
        return "중간 위험부터 물어봐요." if value == "medium_up" else "위험이 큰 일(고위험)만 물어봐요."
    if key == "budget.daily_usd" and isinstance(value, (int, float)):
        return f"하루 {value:g}달러까지 쓰고 멈춰요."
    if key == "limits.hard_max_minutes" and isinstance(value, (int, float)):
        return f"한 번 작업은 길어져도 {value:g}분을 넘기지 않아요."
    if key == "limits.interactive_cost_usd" and isinstance(value, (int, float)):
        return f"한 번 작업이 {value:g}달러를 넘으면 멈춰요."
    if key == "limits.grace.level_interactive":
        return _GRACE.get(value, "")
    if key == "memory.save_mode":
        return {"auto": "기억은 저장한 뒤에 알려 줘요.", "confirm": "기억을 저장하기 전에 물어봐요.",
                "off": "기억을 저장하지 않아요."}.get(value, "")
    if key == "ui.theme":
        return {"system": "기기 설정에 맞춰 밝거나 어둡게 보여요.", "light": "항상 밝게 보여요.", "dark": "항상 어둡게 보여요."}.get(value, "")
    return ""


def get_value(raw: dict[str, Any], key: str) -> Any:
    node: Any = raw
    for part in key.split("."):
        node = node.get(part) if isinstance(node, dict) else None
    return node


def meta_for(raw: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """화면에 주는 항목별 정보: 분류, 기본값, 설명(코드의 한 줄 설명), 범위. 값 자체는 `values`로 따로 간다."""
    out: dict[str, dict[str, Any]] = {}
    for s in config_schema.SETTINGS:
        item: dict[str, Any] = {"kind": kind_of(s.path), "default": s.default, "desc": s.description}
        if s.min is not None:
            item["min"] = s.min
        if s.max is not None:
            item["max"] = s.max
        if s.choices is not None:
            item["choices"] = list(s.choices)
        if s.path in BASIC_KEYS:
            item["meaning"] = meaning(s.path, get_value(raw, s.path))
        out[s.path] = item
    return out


def _check_values(raw: dict[str, Any], changes: dict[str, Any]) -> None:
    """바꾼 뒤의 설정이 스키마에 맞는지 미리 본다(틀리면 ConfigError, 아무것도 저장하지 않는다)."""
    trial = copy.deepcopy(raw)
    for key, value in changes.items():
        node = trial
        *parents, leaf = key.split(".")
        for part in parents:
            child = node.get(part)
            if not isinstance(child, dict):
                child = node[part] = {}
            node = child
        node[leaf] = value
    config_schema.validate(trial)


class SettingsChanges:
    """웹 설정 화면의 값 바꾸기: 고정 거절, 보안 성격은 확인 카드, 나머지는 바로 적용하고 [원래대로]를 준다. 모두 감사 기록에 남긴다."""

    def __init__(self, *, config_path: Any = None, load_raw: Callable[[], dict[str, Any]],
                 audit: Callable[..., Any] | None = None, clock: Callable[[], float] = time.time) -> None:
        self.config_path = config_path
        self._load = load_raw
        self._audit = audit
        self._clock = clock
        self._lock = threading.Lock()
        self.recent: list[dict[str, Any]] = []
        self._pending: dict[str, dict[str, Any]] = {}

    # ------------------------------------------------------------ 요청
    def request(self, changes: dict[str, Any]) -> dict[str, Any]:
        """화면의 [저장]. 결과: {"status", "error"} 거절, {"confirm": 카드} 확인 필요, {"change_ids": [변경 번호], "changes"} 적용."""
        with self._lock:
            if not changes or any(not isinstance(k, str) for k in changes):
                return {"status": 400, "error": "바꿀 항목이 없습니다"}
            for key in changes:
                if key not in config_schema.BY_PATH:
                    return {"status": 400, "error": f"알 수 없는 설정입니다: {key}"}
                if key in FIXED_KEYS:
                    return {"status": 403, "error": FIXED_TEXT, "key": key}
            raw = self._load()
            try:
                _check_values(raw, changes)
            except ConfigError as exc:
                return {"status": 400, "error": exc.format().splitlines()[0]}
            before = {k: get_value(raw, k) for k in changes}
            if all(before[k] == changes[k] for k in changes):
                return {"status": 200, "change_ids": [], "changes": dict(changes), "unchanged": True}
            if any(kind_of(k) == "security" for k in changes):
                card_id = uuid.uuid4().hex[:12]
                self._expire()
                self._pending[card_id] = {"changes": dict(changes), "before": before, "ts": self._clock()}
                warnings = [WARNINGS[k] for k, v in changes.items() if k in WARNINGS and v not in (False, "deny", None)]
                return {"status": 200, "confirm": {
                    "id": card_id,
                    "items": [{"key": k, "before": plain_value(before[k]), "after": plain_value(changes[k])} for k in changes
                              if before[k] != changes[k]],
                    "note": " ".join(["보안과 관련된 설정이라 한 번 더 확인해요. 바꾸면 위 값으로 바로 저장돼요.", *warnings])}}
            return self._apply(changes, before, who="사용자 단추")

    def confirm(self, card_id: Any) -> dict[str, Any]:
        """확인 카드의 [바꾸기]. 값은 카드를 만들 때 코드가 계산해 둔 것만 쓰고, 그 사이 값이 바뀌었으면 적용하지 않는다."""
        with self._lock:
            self._expire()
            card = self._pending.pop(card_id, None) if isinstance(card_id, str) else None
            if card is None:
                return {"status": 404, "error": "확인할 변경이 없거나 시간이 지났어요. 다시 바꿔 주세요."}
            raw = self._load()
            if any(get_value(raw, k) != v for k, v in card["before"].items()):
                return {"status": 409, "error": "그 사이 값이 바뀌어서 적용하지 않았어요. 다시 바꿔 주세요."}
            return self._apply(card["changes"], card["before"], who="사용자 확인 카드")

    def cancel(self, card_id: Any) -> dict[str, Any]:
        with self._lock:
            if isinstance(card_id, str):
                self._pending.pop(card_id, None)
            return {"status": 200, "cancelled": True}

    def undo(self, change_id: Any) -> dict[str, Any]:
        with self._lock:
            entry = next((c for c in self.recent if c["id"] == change_id), None) if isinstance(change_id, str) else None
            if entry is None or entry["state"] != "applied":
                return {"status": 404, "error": "되돌릴 변경이 없어요."}
            if kind_of(entry["key"]) in ("security", "fixed"):
                return {"status": 403, "error": "보안과 관련된 설정은 설정 화면에서 확인 카드를 거쳐 바꿔야 해요."}
            raw = self._load()
            if get_value(raw, entry["key"]) != entry["after"]:
                return {"status": 409, "error": "그 사이 값이 또 바뀌어서 되돌리지 않았어요."}
            out = self._write({entry["key"]: entry["before"]}, f"{entry['key']}: {plain_value(entry['after'])} -> "
                              f"{plain_value(entry['before'])} | 채널: web | 되돌리기(사용자 단추)")
            if out is not None:
                return out
            entry["state"] = "undone"
            return {"status": 200, "undone": entry["key"], "changes": {entry["key"]: entry["before"]}}

    # ------------------------------------------------------------ 안쪽
    def _expire(self) -> None:
        now = self._clock()
        for cid in [c for c, v in self._pending.items() if now - v["ts"] > CONFIRM_TTL_SEC]:
            del self._pending[cid]

    def _write(self, changes: dict[str, Any], note: str) -> dict[str, Any] | None:
        try:
            config_store.update(changes, path=self.config_path)
        except ConfigError as exc:
            return {"status": 400, "error": exc.format().splitlines()[0]}
        if self._audit is not None:
            try:
                self._audit("setting_change", tool="settings", ok=True, detail=note)
            except Exception:  # noqa: BLE001 - 기록 실패가 이미 끝난 변경을 되돌리지는 않는다
                pass
        return None

    def _apply(self, changes: dict[str, Any], before: dict[str, Any], *, who: str) -> dict[str, Any]:
        note = "; ".join(f"{k}: {plain_value(before[k])} -> {plain_value(v)}" for k, v in changes.items() if before[k] != v)
        out = self._write(changes, f"{note} | 채널: web | 누른 사람: {who}")
        if out is not None:
            return out
        ids = []
        for key, value in changes.items():
            if before[key] == value:
                continue
            entry = {"id": uuid.uuid4().hex[:10], "key": key, "before": before[key], "after": value, "state": "applied",
                     "ts": self._clock()}
            self.recent.append(entry)
            ids.append(entry["id"])
        del self.recent[:-RECENT_MAX]
        return {"status": 200, "change_ids": ids, "changes": dict(changes)}

    def public_recent(self) -> list[dict[str, Any]]:
        """최근 변경(화면용): 설정 키와 보이는 값만. 되돌릴 수 있는 것에만 undo 표시."""
        return [{"id": c["id"], "key": c["key"], "before": plain_value(c["before"]), "after": plain_value(c["after"]),
                 "state": c["state"], "undo": c["state"] == "applied" and kind_of(c["key"]) not in ("security", "fixed"),
                 "ts": c["ts"]} for c in reversed(self.recent)]
