"""/예약 명령(2B-4). 사용자 입력으로만 예약을 보고, 만들고, 바꾸고, 지운다.

    /예약                          목록(이름, 일정, 다음 실행, 마지막 결과, 켜짐 여부, 읽지 않은 결과)
    /예약 만들기 <말>               대화로 초안을 만들고 확인 카드(모델이 schedule_create로 초안, 사용자가 허용해야 저장)
    /예약 실행 <ID>                 지금 한 번 실행(사용자가 직접 시작한 실행으로 기록)
    /예약 일시정지 <ID>, 재개 <ID>   끄고 켜기
    /예약 수정 <ID> 키=값 …         사용자 입력으로만 수정(지시문을 바꾸면 카드로 다시 확인). 키 없이 쓰면 직접 고친 파일을 카드로 확인
    /예약 삭제 <ID>                 삭제(실행 기록은 유지)
    /예약 기록 <ID>                 최근 실행 목록과 결과(이 컴퓨터에서 보면 읽음으로 바뀜)

원격 채널(Telegram)에서는 목록, 기록(결과 한 줄만), 지금 실행, 일시정지만 된다. 예약 설정을 바꾸거나 켜는 일(만들기 저장,
수정, 재개, 삭제)은 보호 항목이라 이 컴퓨터(웹 화면, 터미널)에서 한다(Rev 2.2: 원격에서 보호 항목을 바꾸지 않음).
"""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from ohbuba.safety.approval import Card, action_hash
from ohbuba.safety.scope import Scope
from ohbuba.safety.secrets import redact
from ohbuba.schedule import resume
from ohbuba.schedule.limits import consecutive_limit_stops
from ohbuba.schedule.nongit import NONGIT_WARNING, settle
from ohbuba.schedule.present import (
    NEVER_UNATTENDED,
    STATUS_ICON,
    describe,
    local,
    one_line,
    parse_schedule_text,
    render_card,
)
from ohbuba.schedule.scheduler import FINAL, STATUS_LABELS
from ohbuba.schedule.spec import ScheduleError
from ohbuba.schedule.store import CREATED_BY, ScheduleStore

_SERVICE: dict[str, Any] = {}
LOCAL_CHANNELS = (None, "cli", "web")
HISTORY_ROWS = 10
RESULT_SHOW_CHARS = 1500
USAGE = ("사용법: /예약 · /예약 만들기 <말> · /예약 실행 <ID> · /예약 이어하기 <ID> [새로] [추가=금액] · /예약 일시정지 <ID> · /예약 재개 <ID> · "
         "/예약 수정 <ID> [이름= 일정= 시간= 비용= 단계= 범위= 승인필요시= 기억= 알림= 만료= 스킬= 지시문=] · "
         "/예약 삭제 <ID> · /예약 기록 <ID>")
LOCAL_ONLY = "이 명령은 이 컴퓨터(웹 화면이나 터미널)에서만 할 수 있습니다. 예약 설정은 보호 항목이라 원격에서 바꾸지 않습니다."
CREATE_EXAMPLE = "예: /예약 만들기 평일 아침 9시에 어제 이후 커밋과 CI 상태를 읽고 문제만 한 줄씩 정리해줘"
EDIT_KEYS = {
    "이름": "name", "name": "name", "일정": "schedule", "schedule": "schedule", "시간대": "timezone",
    "timezone": "timezone", "시간": "max_minutes", "max_minutes": "max_minutes", "비용": "max_cost_usd",
    "max_cost_usd": "max_cost_usd", "단계": "max_steps", "max_steps": "max_steps", "범위": "approval_scope",
    "approval_scope": "approval_scope", "승인필요시": "on_approval_needed", "on_approval_needed": "on_approval_needed",
    "기억": "memory", "memory": "memory", "알림": "notify", "notify": "notify", "만료": "expires", "expires": "expires",
    "스킬": "skills", "skills": "skills", "도구": "tools", "tools": "tools",
}
PROMPT_KEYS = ("지시문=", "prompt=")


def set_service(loop: Any) -> None:
    """웹 서버의 예약 루프(ScheduleLoop)를 등록한다. 지금 실행과 읽지 않은 결과가 쓴다."""
    _SERVICE["loop"] = loop


def clear_service() -> None:
    _SERVICE.clear()


def _cfg(kernel: Any) -> dict[str, Any]:
    config = getattr(kernel, "config", None)
    raw = getattr(config, "raw", None)
    if isinstance(raw, dict):
        return raw
    from ohbuba.config import load_config

    return load_config().raw


def _store(kernel: Any) -> ScheduleStore:
    loop = _SERVICE.get("loop")
    if loop is not None:
        return loop.scheduler.store
    from ohbuba.config import ohbuba_home

    return ScheduleStore(ohbuba_home(), _cfg(kernel))


def _now(kernel: Any) -> datetime:
    loop = _SERVICE.get("loop")
    clock = loop.scheduler.clock if loop is not None else getattr(kernel, "clock", None)
    if clock is None:
        return datetime.now(UTC)
    return datetime.fromtimestamp(clock.time(), UTC)


def schedule_command(rest: str, kernel: Any, channel: str | None = None, *, user: str | None = None,
                     by_model: bool = False) -> str:
    sub, _, arg = rest.strip().partition(" ")
    arg = arg.strip()
    remote = channel not in LOCAL_CHANNELS
    try:
        if not sub or sub == "목록":
            return _list(kernel)
        if sub == "만들기":
            return _create(arg, kernel, remote)
        sid, _, more = arg.partition(" ")
        if not sid:
            return USAGE
        store = _store(kernel)
        if not store.path(sid).exists():
            return f"예약 {sid}을(를) 찾지 못했습니다. /예약 으로 목록을 보세요."
        if sub == "실행":
            return _run_now(sid)
        if sub == "이어하기":
            if by_model:
                return "이어하기는 사용자만 할 수 있습니다. /예약 이어하기 <ID>를 직접 입력하거나 화면 단추를 눌러 주세요."
            return _resume_stopped(sid, more.strip(), remote or user == "web-remote")
        if sub == "일시정지":
            store.set_enabled(sid, False)
            return f"예약 {sid}을(를) 껐습니다. 다시 켜려면 /예약 재개 {sid}"
        if sub == "기록":
            return _history(store, sid, remote)
        if sub in ("재개", "수정", "삭제") and remote:
            return LOCAL_ONLY
        if sub == "재개":
            return _resume(store, sid)
        if sub == "삭제":
            store.delete(sid)
            return f"예약 {sid}을(를) 지웠습니다. 실행 기록은 남겨 둡니다."
        if sub == "수정":
            return _edit(store, sid, more.strip(), kernel)
    except ScheduleError as exc:
        return str(exc)
    return USAGE


# --- 목록 --------------------------------------------------------------------------------
def _list(kernel: Any) -> str:
    store = _store(kernel)
    cfg = _cfg(kernel)
    now = _now(kernel)
    items = store.load_all()
    head: list[str] = []
    if not (cfg.get("schedule") or {}).get("enabled", False):
        head.append("예약 기능이 꺼져 있습니다(schedule.enabled: false). 켜야 예약이 실행됩니다.")
    if store.read_global().get("paused"):
        head.append("⏸ 모든 예약이 일시 정지되어 있습니다(사용량 소진 등). /재개로 다시 켭니다.")
    if not items:
        return "\n".join([*head, "예약이 없습니다. " + CREATE_EXAMPLE])
    rows = []
    unread_total = 0
    for s in items:
        if s.error is not None:
            rows.append(f"- {s.id} · ⚠ {s.error}")
            continue
        state = store.read_state(s.id)
        nxt = None
        if s.runnable and not s.expired(now):
            text = state.get("next")
            try:
                nxt = datetime.fromisoformat(text) if isinstance(text, str) else (s.spec.first_slot(now) if s.spec else None)
            except ValueError:
                nxt = None
        runs = store.runs(s.id)
        done = [r for r in runs if r.get("status") in FINAL]
        last = done[-1] if done else None
        unread = sum(1 for r in runs[-50:] if r.get("unread"))
        unread_total += unread
        parts = [f"- {s.id} · {s.name} · {describe(s.schedule)}",
                 "다음: " + (local(nxt, s.timezone) if nxt else "없음"),
                 "마지막: " + (f"{STATUS_ICON.get(str(last.get('status')), '•')} "
                               f"{STATUS_LABELS.get(str(last.get('status')), last.get('status'))}" if last else "아직 없음"),
                 "켜짐" if s.enabled else "꺼짐"]
        stops = consecutive_limit_stops(runs)
        if stops:
            parts.append(f"연속 한도 중지 {stops}회")
        if store.verify(s.id) is not None:
            parts.append(f"⚠ 파일 확인 필요(/예약 수정 {s.id})")
        if unread:
            parts.append(f"읽지 않은 결과 {unread}건")
        rows.append(" · ".join(parts))
    enabled = sum(1 for s in items if s.runnable)
    head.insert(0, f"예약 {len(items)}개(켜짐 {enabled})" + (f" · 읽지 않은 결과 {unread_total}건" if unread_total else ""))
    return "\n".join([*head, *rows])


# --- 만들기 ------------------------------------------------------------------------------
def _create(text: str, kernel: Any, remote: bool) -> str:
    if not text:
        return "무엇을 언제 할지 말해 주세요. " + CREATE_EXAMPLE
    tool = kernel.tool("schedule_create") if callable(getattr(kernel, "tool", None)) else None
    if tool is None:
        return "이 실행에서는 예약 만들기 도구를 쓸 수 없습니다."
    previous = getattr(tool, "origin", "user_chat_confirmed")
    tool.origin = "user_command"
    try:
        kernel.handle(
            f"{text}\n\n(/예약 만들기: 위 요청으로 예약 초안을 schedule_create 도구로 만들어 확인 카드를 띄워 주세요. "
            "지시문은 내가 쓴 문장을 최대한 그대로 쓰고, 일정이 분명하지 않으면 먼저 물어봐 주세요."
            + (" 확인 카드는 이 컴퓨터의 웹 화면에서 허용할 수 있습니다." if remote else "") + ")")
    finally:
        tool.origin = previous
    return ""


# --- 지금 실행, 재개 ---------------------------------------------------------------------
def run_now_result(sid: str) -> tuple[bool, str]:
    """지금 실행. (성공 여부, 사용자에게 보일 문장). 웹 화면은 문장이 아니라 성공 여부로 가른다."""
    loop = _SERVICE.get("loop")
    if loop is None:
        return False, "예약 실행이 켜져 있지 않아(schedule.enabled, ohbuba web·service 실행 중) 지금 실행할 수 없습니다."
    ok, text = loop.scheduler.run_now(sid)
    return ok, text if ok else f"지금 실행하지 못했습니다: {text}"


def _run_now(sid: str) -> str:
    return run_now_result(sid)[1]


def resume_stopped_result(sid: str, *, data_mode: str, extra: Any, remote: bool) -> tuple[bool, str]:
    """멈춘 실행 이어하기. 명령과 웹 단추가 함께 쓴다. 더할 금액은 이 컴퓨터에서만 받는다."""
    amount = resume.parse_extra(extra)
    if amount is None:
        return False, "더할 금액은 0 이상의 숫자로 적어 주세요."
    if amount > 0 and remote:
        return False, "비용 추가는 이 컴퓨터에서만 할 수 있습니다. 남은 금액으로만 이어 가려면 추가 없이 다시 하세요."
    loop = _SERVICE.get("loop")
    if loop is None:
        return False, "예약 실행이 켜져 있지 않아(schedule.enabled, ohbuba web·service 실행 중) 이어 갈 수 없습니다."
    ok, text = loop.scheduler.resume_stopped(sid, data_mode=data_mode, extra_usd=amount)
    return ok, text if ok else f"이어 가지 못했습니다: {text}"


def _resume_stopped(sid: str, options: str, remote: bool) -> str:
    data_mode, extra = "saved", ""
    for word in options.split():
        if word == "새로":
            data_mode = "refresh"
        elif word.startswith("추가="):
            extra = word[len("추가="):]
        else:
            return "사용법: /예약 이어하기 <ID> [새로] [추가=금액]"
    return resume_stopped_result(sid, data_mode=data_mode, extra=extra, remote=remote)[1]


def resume_result(store: ScheduleStore, sid: str, check_with: str | None = None) -> tuple[bool, str]:
    """예약 켜기. (켰는지, 사용자에게 보일 문장). check_with는 파일이 바뀌었을 때 확인하는 방법(웹은 '파일 확인' 단추)."""
    sched = store.load(sid)
    if sched.error is not None:
        return False, sched.error
    bad = store.verify(sid)
    if bad is not None:
        return False, f"{bad}. 켜기 전에 {check_with or f'/예약 수정 {sid}로'} 지금 내용을 확인해 주세요."
    cap = int((store.cfg.get("schedule") or {}).get("max_schedules", 20)) if isinstance(store.cfg, dict) else 20
    if not sched.enabled and sum(1 for s in store.load_all() if s.runnable and s.id != sid) >= cap:
        return False, f"켜진 예약은 최대 {cap}개입니다. 다른 예약을 끈 뒤 다시 켜세요."
    store.set_enabled(sid, True)
    return True, f"예약 {sid}을(를) 켰습니다. 다음 실행 시각부터 동작합니다."


def _resume(store: ScheduleStore, sid: str) -> str:
    return resume_result(store, sid)[1]


# --- 기록 --------------------------------------------------------------------------------
def _history(store: ScheduleStore, sid: str, remote: bool) -> str:
    from ohbuba.schedule.notify import mark_read

    sched = store.load(sid)
    name = sched.name if sched.error is None else sid
    tz = sched.timezone if sched.error is None else "Asia/Seoul"
    runs = [r for r in store.runs(sid) if r.get("status") in FINAL or r.get("status") in ("queued", "running")]
    if not runs:
        return f"{name}: 실행 기록이 아직 없습니다."
    lines = [f"{name}({sid}) 최근 실행 {min(len(runs), HISTORY_ROWS)}건"]
    for r in reversed(runs[-HISTORY_ROWS:]):
        when = r.get("started_at") or r.get("slot")
        try:
            stamp = local(datetime.fromisoformat(when), tz) if isinstance(when, str) else "?"
        except ValueError:
            stamp = "?"
        manual = {"manual": " (직접 실행)", "resume": " (이어하기)"}.get(str(r.get("trigger")), "")
        lines.append(f"- {stamp}{manual} " + one_line(name, r, STATUS_LABELS).split("] ", 1)[-1])
        if r.get("tools") or r.get("tools_skipped"):  # 도구: 목록에 넣은 것(버전)과 넣지 못한 것(이유)
            used_t = ", ".join(r.get("tools") or []) or "없음"
            skipped_t = ", ".join(r.get("tools_skipped") or [])
            lines.append(f"  도구: {used_t}" + (f" · 쓰지 않음: {skipped_t}" if skipped_t else ""))
        if r.get("skills") or r.get("skills_skipped"):  # 2-E: 이 실행에서 쓴 스킬과 쓰지 않은 스킬(이유)
            used = ", ".join(r.get("skills") or []) or "없음"
            skipped = ", ".join(r.get("skills_skipped") or [])
            lines.append(f"  스킬: {used}" + (f" · 쓰지 않음: {skipped}" if skipped else ""))
    if remote:  # 원격: 결과 한 줄만(본문은 이 컴퓨터에서만)
        lines.append("결과 본문은 이 컴퓨터의 웹 화면이나 터미널에서 /예약 기록으로 봅니다.")
        return "\n".join(lines)
    latest = next((r for r in reversed(runs) if r.get("result")), None)
    if latest is not None:
        body = redact(str(latest.get("result")))
        if len(body) > RESULT_SHOW_CHARS:
            body = body[:RESULT_SHOW_CHARS] + " …(생략, 전체는 실행 기록 파일)"
        lines += ["", f"가장 최근 결과({latest.get('run_id')}):", body]
    read = mark_read(store, sid)
    if read:
        lines.append(f"(읽지 않은 결과 {read}건을 읽음으로 표시했습니다)")
    return "\n".join(lines)


# --- 수정 --------------------------------------------------------------------------------
def parse_edits(text: str) -> dict[str, str]:
    """키=값 목록. 지시문=은 줄 끝까지 전부(공백과 = 포함)를 값으로 본다."""
    prompt = None
    for key in PROMPT_KEYS:
        i = text.find(key)
        if i >= 0 and (i == 0 or text[i - 1].isspace()):
            prompt = text[i + len(key):].strip()
            text = text[:i]
            break
    out: dict[str, str] = {}
    for m in re.finditer(r"(\S+?)=(.*?)(?=\s+\S+?=|$)", text.strip()):
        key = EDIT_KEYS.get(m.group(1))
        if key is None:
            raise ScheduleError(f"모르는 항목입니다: {m.group(1)}. 쓸 수 있는 항목: {', '.join(sorted(set(EDIT_KEYS) - set(EDIT_KEYS.values())))}, 지시문")
        out[key] = m.group(2).strip().strip('"')
    if prompt is not None:
        out["prompt"] = prompt
    return out


def _apply(sched: Any, edits: dict[str, str]) -> Any:
    limits = dict(sched.limits or {})
    fields: dict[str, Any] = {}
    for key, value in edits.items():
        if key == "schedule":
            fields["schedule"] = parse_schedule_text(value, allow_cron=True)
        elif key in ("max_minutes", "max_cost_usd", "max_steps"):
            try:
                limits[key] = int(value) if key == "max_steps" else float(value.lstrip("$"))
            except ValueError as exc:
                raise ScheduleError(f"{key} 값이 숫자가 아닙니다: {value!r}") from exc
        elif key == "approval_scope":
            fields["approval_scope"] = [v.strip() for v in re.split(r"[,\s]+", value) if v.strip()]
        elif key == "skills":  # 예약에서 쓸 승인된 스킬(쉼표로 여럿). 없음이면 스킬 없이 실행
            fields["skills"] = [] if value in ("", "없음", "none") else [v.strip() for v in re.split(r"[,\s]+", value) if v.strip()]
        elif key == "tools":  # 예약에서 쓸 승인된 도구(쉼표로 여럿). 없음이면 도구 없이 실행
            fields["tools"] = [] if value in ("", "없음", "none") else [v.strip() for v in re.split(r"[,\s]+", value) if v.strip()]
        elif key == "expires":
            fields["expires"] = None if value in ("", "없음", "none") else value
        else:
            fields[key] = value
    return replace(sched, limits=limits, **fields)


def _ask(kernel: Any, title: str, body: str, payload: str, reason: str) -> bool:
    asker = getattr(kernel, "ask_user", None)
    if not callable(asker):
        return False
    args = {"schedule_file": payload}
    card = Card(title=title, tool="schedule_edit", command_text=body,
                impact="예약 파일을 저장합니다. 저장 뒤 정한 시각마다 사용자가 없을 때 이 내용으로 실행됩니다.",
                reversible="예(/예약 일시정지, /예약 삭제)", reasons=[reason], action_hash=action_hash("schedule_edit", args),
                args=args, risk="high", scope=Scope.CONFIG.value, protected=True)
    return bool(asker(card))


def _edit(store: ScheduleStore, sid: str, text: str, kernel: Any) -> str:
    import yaml

    from ohbuba.schedule.store import from_dict

    current = store.load(sid)
    if current.error is not None:
        return f"{current.error}. 파일을 고친 뒤 다시 /예약 수정 {sid}로 확인하세요."
    unverified = store.verify(sid)
    if not text:  # 직접 고친 파일을 지금 내용 그대로 카드로 확인
        if unverified is None:
            return f"예약 {sid}의 파일은 저장 기록과 같습니다. 바꿀 항목을 적어 주세요. " + USAGE
        sched = current if current.created_by in CREATED_BY else replace(current, created_by="user_command")
        sched, _, note = settle(sched, ack=True)  # 비git 폴더 경고는 같은 카드에 붙이고, 허용하면 확인 기록을 남긴다
        body = "예약 파일 다시 확인(직접 고친 내용)\n" + render_card(sched, store.cfg, _now(kernel), created_by=sched.created_by,
                                                            notes=[note] if note else None)
        if not _ask(kernel, f"예약 {sid} 파일 확인", body, sched.to_yaml(), f"{unverified}. 지금 내용으로 다시 저장할지 확인합니다."
                    + (f" {NONGIT_WARNING}." if note else "")):
            return "저장하지 않았습니다. 이 예약은 확인할 때까지 실행되지 않습니다."
        store.save(sched)
        return f"예약 {sid}을(를) 지금 내용으로 다시 저장했습니다." + _scope_note(sched)
    edits = parse_edits(text)
    if not edits:
        return USAGE
    updated = _apply(current, edits)
    checked = from_dict(yaml.safe_load(updated.to_yaml()), store.cfg)
    new_warnings = [w for w in checked.warnings if w not in current.warnings]
    if new_warnings:  # 사용자 입력이 틀리면 기본값으로 바꾸지 않고 저장하지 않는다
        return "저장하지 않았습니다: " + "; ".join(new_warnings)
    _, nongit_needed, _ = settle(checked)
    checked, _, nongit_note = settle(checked, ack=True)
    prompt_changed = "prompt" in edits and checked.prompt != current.prompt
    if prompt_changed or unverified is not None or nongit_needed:
        whys = []
        if prompt_changed:
            whys.append("지시문을 바꿉니다.")
        elif unverified is not None:
            whys.append(f"{unverified}.")
        if nongit_needed:  # 비git 폴더에서 파일 수정을 처음 허용: 경고 카드 한 번(보호 카드라 원격 승인 불가)
            whys.append(f"{NONGIT_WARNING}.")
        body = "예약 수정 확인\n" + render_card(checked, store.cfg, _now(kernel), created_by=checked.created_by,
                                             notes=[nongit_note] if nongit_note else None)
        if not _ask(kernel, f"예약 {sid} 수정 확인", body, checked.to_yaml(), " ".join(whys) + " 카드로 다시 확인합니다."):
            return "저장하지 않았습니다."
    store.save(checked)
    shown = ", ".join(f"{k}" for k in edits)
    return f"예약 {sid}을(를) 수정했습니다({shown})." + _scope_note(checked)


def _scope_note(sched: Any) -> str:
    never = [s for s in sched.approval_scope or [] if s in NEVER_UNATTENDED]
    if not never:
        return ""
    return (f"\n⚠ 승인 범위의 {', '.join(never)}은(는) 저장했지만 예약 실행에서는 하지 않습니다"
            "(허용해도 준비만 하고 멈춤. 실행은 사용자가 채팅에서 직접 지시).")
