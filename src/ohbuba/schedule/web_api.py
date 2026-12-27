"""웹 '예약' 탭(2B-5). 화면에서 예약을 보고, 만들고, 바꾸고, 켜고 끄고, 지금 실행하고, 기록을 본다.

/예약 명령(2B-4)과 같은 저장소와 같은 규칙을 쓴다.
- 이 컴퓨터(loopback)에서만 만들기, 수정, 재개, 삭제, 파일 다시 확인을 한다. 같은 와이파이의 다른 기기(원격)는
  목록, 기록(결과 한 줄), 지금 실행, 일시정지만 된다(Rev 2.2: 원격에서 보호 항목을 바꾸지 않음).
- 만들기와 수정은 '미리보기'로 확인 카드 본문(지시문 전문, 다음 3회, 상한, 최악의 한 달 비용, 승인 범위)을 먼저 보이고,
  사용자가 그 내용 그대로 '저장'을 눌러야 저장한다. 미리보기와 저장 사이에 내용이 바뀌면(해시 불일치) 저장하지 않는다.
- 비어 있는 칸은 설정의 기본값(schedule.default_*)을 쓴다. 사용자가 넣은 값이 틀리면 기본값으로 바꾸지 않고 거절한다.
- 되돌릴 수 없음·외부 전송·시스템 범위는 지우지 않고 그대로 두되 "예약 실행에서는 하지 않음"을 함께 보인다.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import yaml

from ohbuba.safety.approval import action_hash
from ohbuba.safety.secrets import redact
from ohbuba.schedule import resume
from ohbuba.schedule.nongit import NONGIT_WARNING, edits_unrecoverable, settle
from ohbuba.schedule.present import (
    NEVER_NOTE,
    NEVER_UNATTENDED,
    STATUS_ICON,
    describe,
    local,
    one_line,
    parse_schedule_text,
    render_card,
)
from ohbuba.schedule.scheduler import FINAL, STATUS_LABELS, host_note
from ohbuba.schedule.spec import ScheduleError
from ohbuba.schedule.store import CREATED_BY, MEMORY, NOTIFY, ON_APPROVAL, ScheduleStore, from_dict

MINUTES = (5, 15, 25)
COSTS = (0.5, 1.0, 2.0)
SCOPE_CHOICES = {"read": ("읽기만", ["read"]), "write": ("파일 수정 포함", ["read", "reversible"])}
# Rev 2.5 X3-5: 승인 범위에서 실제로 쓸 수 있는 것을 쉬운 말로
SCOPE_HELP = {"read": "읽기: 파일 읽기, 검색, git 상태·기록 조회(git_status, git_log, git_diff, git_show). 셸 명령은 쓰지 않습니다",
              "write": "파일 수정 포함: 읽기에 더해 되돌릴 수 있는 수정(git 폴더의 파일 편집, 셸 명령)"}
SCOPE_RISK = ("git이 아닌 폴더에서는 예약이 고친 파일을 git으로 되돌릴 수 없어, 저장 전에 한 번 더 확인합니다"
              "(파일 편집과 셸 덮어쓰기 mv/cp, >, >>, sed -i, tee, truncate, dd만 백업되어 /백업 복원으로 되돌릴 수 있음)")
HISTORY_ROWS = 20
RESULT_SHOW_CHARS = 4000
LOCAL_ONLY = "이 컴퓨터에서 변경하세요. 예약 설정은 보호 항목이라 원격에서 바꾸지 않습니다."
REMOTE_OPS = ("run", "pause", "continue")  # continue: 더할 금액은 op 안에서 이 컴퓨터만 받는다
LOCAL_OPS = ("resume", "delete", "preview", "save", "confirm_preview", "confirm_save")


class WebScheduleError(Exception):
    pass


class ScheduleWeb:
    """웹 서버가 부르는 예약 탭 API. 반환은 (HTTP 상태, 본문)."""

    def __init__(self, cfg: Callable[[], dict[str, Any]], *, home: Callable[[], Any] | None = None,
                 workdir: Callable[[], str] | None = None, clock: Any = None) -> None:
        self._cfg = cfg
        self._home = home
        self._workdir = workdir
        self.clock = clock

    # ------------------------------------------------------------ 공통
    def cfg(self) -> dict[str, Any]:
        raw = self._cfg()
        return raw if isinstance(raw, dict) else {}

    def store(self) -> ScheduleStore:
        from ohbuba.schedule.commands import _SERVICE

        loop = _SERVICE.get("loop")
        if loop is not None:
            return loop.scheduler.store
        if self._home is not None:
            home = self._home()
        else:
            from ohbuba.config import ohbuba_home

            home = ohbuba_home()
        return ScheduleStore(home, self.cfg())

    def now(self) -> datetime:
        from ohbuba.schedule.commands import _SERVICE

        loop = _SERVICE.get("loop")
        clock = loop.scheduler.clock if loop is not None else self.clock
        if clock is None:
            return datetime.now(UTC)
        return datetime.fromtimestamp(clock.time(), UTC)

    def defaults(self) -> dict[str, Any]:
        s = self.cfg().get("schedule") or {}
        lim = s.get("default_limits") or {}
        return {"timezone": s.get("default_timezone", "Asia/Seoul"), "max_minutes": lim.get("max_minutes", 15),
                "max_cost_usd": lim.get("max_cost_usd", 1.0), "max_steps": lim.get("max_steps", 40),
                "notify": s.get("default_notify", "always"), "memory": s.get("default_memory", "read"),
                "on_approval_needed": s.get("default_on_approval_needed", "stop"), "scope": "read"}

    def __call__(self, data: dict[str, Any], remote: bool) -> tuple[int, dict[str, Any]]:
        op = str(data.get("op") or "list")
        try:
            if op == "list":
                return 200, self.listing(remote)
            if op == "history":
                return 200, self.history(self._sid(data), remote)
            if op not in REMOTE_OPS + LOCAL_OPS:
                return 400, {"error": "알 수 없는 요청입니다"}
            if remote and op not in REMOTE_OPS:
                return 403, {"error": LOCAL_ONLY}
            if op == "continue":
                return 200, self.op_continue(data, remote)
            return 200, getattr(self, "op_" + op)(data)
        except (ScheduleError, WebScheduleError) as exc:
            return 400, {"error": str(exc)}

    def _sid(self, data: dict[str, Any], *, must_exist: bool = True) -> str:
        sid = str(data.get("id") or "").strip()
        if not sid or "/" in sid or "\\" in sid or sid.startswith("."):
            raise WebScheduleError("예약 ID가 없습니다")
        if must_exist and not self.store().path(sid).exists():
            raise WebScheduleError(f"예약 {sid}을(를) 찾지 못했습니다")
        return sid

    # ------------------------------------------------------------ 목록
    def listing(self, remote: bool) -> dict[str, Any]:
        from ohbuba.schedule.commands import _SERVICE
        from ohbuba.schedule.limits import consecutive_failures, consecutive_limit_stops

        store = self.store()
        cfg = self.cfg()
        now = self.now()
        s_cfg = cfg.get("schedule") or {}
        items = []
        unread_total = 0
        for s in store.load_all():
            runs = store.runs(s.id)
            unread = sum(1 for r in runs[-50:] if r.get("unread"))
            unread_total += unread
            item: dict[str, Any] = {"id": s.id, "unread": unread}
            if s.error is not None:
                item.update(name=s.id, error=s.error, enabled=False)
                items.append(item)
                continue
            done = [r for r in runs if r.get("status") in FINAL]
            last = done[-1] if done else None
            nxt = None
            if s.runnable and not s.expired(now):
                text = store.read_state(s.id).get("next")
                try:
                    nxt = datetime.fromisoformat(text) if isinstance(text, str) else (s.spec.first_slot(now) if s.spec else None)
                except ValueError:
                    nxt = None
            running = next((r for r in reversed(runs) if r.get("status") in ("running", "queued")), None)
            item.update(
                name=s.name, schedule_text=describe(s.schedule), schedule=s.schedule, enabled=s.enabled,
                runnable=s.runnable, expired=s.expired(now), timezone=s.timezone,
                next=local(nxt, s.timezone) if nxt else None,
                last=self._run_view(s.name, last, s.timezone, remote=True) if last else None,
                active=STATUS_LABELS.get(str(running.get("status"))) if running else None,
                limits=dict(s.limits or {}), approval_scope=list(s.approval_scope or []),
                never=[x for x in s.approval_scope or [] if x in NEVER_UNATTENDED],
                scope_choice="write" if "reversible" in (s.approval_scope or []) else "read",
                notify=s.notify, memory=s.memory, on_approval_needed=s.on_approval_needed, expires=s.expires,
                failures=consecutive_failures(runs), limit_stops=consecutive_limit_stops(runs), unverified=store.verify(s.id), warnings=list(s.warnings),
                nongit_edits=edits_unrecoverable(s), nongit_edit_confirmed=s.nongit_edit_confirmed,
            )
            if not remote:  # 지시문 전문은 이 컴퓨터에서만(원격에는 한 줄 결과만 보인다)
                item["prompt"] = s.prompt
                item["workdir"] = s.workdir
            items.append(item)
        g = store.read_global()
        return {
            "items": items, "unread_total": unread_total, "remote": remote,
            "feature_enabled": bool(s_cfg.get("enabled", False)), "service": _SERVICE.get("loop") is not None,
            "paused": bool(g.get("paused")), "host_note": host_note(),
            "never_note": NEVER_NOTE, "defaults": self.defaults(),
            "choices": {"max_minutes": list(MINUTES), "max_cost_usd": list(COSTS),
                        "scope": {k: v[0] for k, v in SCOPE_CHOICES.items()}, "scope_risk": SCOPE_RISK,
                        "notify": list(NOTIFY), "memory": list(MEMORY), "on_approval_needed": list(ON_APPROVAL)},
            "max_schedules": int(s_cfg.get("max_schedules", 20)),
        }

    def _run_view(self, name: str, rec: dict[str, Any], tz: str, *, remote: bool) -> dict[str, Any]:
        when = rec.get("started_at") or rec.get("slot")
        try:
            stamp = local(datetime.fromisoformat(when), tz) if isinstance(when, str) else None
        except ValueError:
            stamp = None
        status = str(rec.get("status"))
        view = {"run_id": rec.get("run_id"), "at": stamp, "status": status, "label": STATUS_LABELS.get(status, status),
                "icon": STATUS_ICON.get(status, "•"), "manual": rec.get("trigger") == "manual", "resumed": rec.get("trigger") == "resume",
                "line": one_line(name, rec, STATUS_LABELS).split("] ", 1)[-1], "unread": bool(rec.get("unread"))}
        if rec.get("cost_usd") is not None:
            view["cost_usd"] = rec.get("cost_usd")
        if not remote and rec.get("result"):
            body = redact(str(rec.get("result")))
            view["result"] = body if len(body) <= RESULT_SHOW_CHARS else body[:RESULT_SHOW_CHARS] + " …(생략, 전체는 실행 기록 파일)"
        return view

    # ------------------------------------------------------------ 기록
    def history(self, sid: str, remote: bool) -> dict[str, Any]:
        from ohbuba.schedule.notify import mark_read

        store = self.store()
        sched = store.load(sid)
        name = sched.name if sched.error is None else sid
        tz = sched.timezone if sched.error is None else "Asia/Seoul"
        runs = [r for r in store.runs(sid) if r.get("status") in FINAL or r.get("status") in ("queued", "running")]
        rows = [self._run_view(name, r, tz, remote=remote) for r in reversed(runs[-HISTORY_ROWS:])]
        read = 0 if remote else mark_read(store, sid)  # 원격은 한 줄만 봤으므로 읽음으로 바꾸지 않는다
        out: dict[str, Any] = {"id": sid, "name": name, "runs": rows, "marked_read": read}
        multi = self.cfg().get("multi_item")
        stopped = resume.stopped_run(runs) if not isinstance(multi, dict) or multi.get("enabled", True) else None
        if stopped is not None:  # [이어하기] 단추를 보일 때만
            out["resumable"] = {"run_id": stopped.get("run_id"), "remaining_usd": resume.remaining_usd(stopped),
                                "can_add": not remote}
        if remote:
            out["note"] = "결과 본문은 이 컴퓨터의 웹 화면에서 봅니다."
        return out

    # ------------------------------------------------------------ 조작(원격도 됨)
    def op_run(self, data: dict[str, Any]) -> dict[str, Any]:
        from ohbuba.schedule.commands import run_now_result

        ok, text = run_now_result(self._sid(data))
        return {"ok": ok, "message": text}

    def op_continue(self, data: dict[str, Any], remote: bool) -> dict[str, Any]:
        from ohbuba.schedule.commands import resume_stopped_result

        ok, text = resume_stopped_result(
            self._sid(data), data_mode="refresh" if data.get("data_mode") == "refresh" else "saved",
            extra=data.get("extra_usd"), remote=remote)
        return {"ok": ok, "message": text}

    def op_pause(self, data: dict[str, Any]) -> dict[str, Any]:
        sid = self._sid(data)
        self.store().set_enabled(sid, False)
        return {"ok": True, "message": f"예약 {sid}을(를) 껐습니다."}

    # ------------------------------------------------------------ 조작(이 컴퓨터만)
    def op_resume(self, data: dict[str, Any]) -> dict[str, Any]:
        from ohbuba.schedule.commands import resume_result

        ok, text = resume_result(self.store(), self._sid(data), check_with="'파일 확인'으로")
        return {"ok": ok, "message": text}

    def op_delete(self, data: dict[str, Any]) -> dict[str, Any]:
        sid = self._sid(data)
        self.store().delete(sid)
        return {"ok": True, "message": f"예약 {sid}을(를) 지웠습니다. 실행 기록은 남겨 둡니다."}

    def _build(self, data: dict[str, Any]) -> tuple[Any, bool]:
        """화면 입력 → 예약. 빈 칸은 기본값(새로 만들 때) 또는 지금 값(수정할 때). 틀린 값은 거절."""
        store = self.store()
        f = data.get("fields") if isinstance(data.get("fields"), dict) else {}
        sid_raw = str(data.get("id") or "").strip()
        editing = bool(sid_raw)
        if editing:
            sid = self._sid(data)
            current = store.load(sid)
            if current.error is not None:
                raise WebScheduleError(f"{current.error}. 파일을 고친 뒤 다시 여세요")
            raw: dict[str, Any] = yaml.safe_load(current.to_yaml())
            before = list(current.warnings)
        else:
            name = str(f.get("name") or "").strip()
            if not name:
                raise WebScheduleError("이름을 적어 주세요")
            if not str(f.get("prompt") or "").strip():
                raise WebScheduleError("지시문(실행마다 할 일)을 적어 주세요")
            if not str(f.get("schedule") or "").strip():
                raise WebScheduleError("일정을 적어 주세요(예: 평일 09:00, 매일 21:30, 매주 월 10:00, 2시간마다)")
            workdir = self._workdir() if self._workdir is not None else None
            if not workdir:
                raise WebScheduleError("작업 폴더를 알 수 없습니다")
            nid = str(data.get("new_id") or "").strip() or store.new_id(name)  # 미리보기 때 정한 ID를 저장 때 그대로
            raw = {"id": nid, "name": name, "workdir": str(workdir), "created_by": "user_command",
                   "enabled": True}
            before = []
        if str(f.get("name") or "").strip():
            raw["name"] = str(f["name"]).strip()
        if str(f.get("prompt") or "").strip():
            raw["prompt"] = str(f["prompt"]).strip()
        if str(f.get("schedule") or "").strip():
            raw["schedule"] = parse_schedule_text(str(f["schedule"]), allow_cron=True)
        if str(f.get("timezone") or "").strip():
            raw["timezone"] = str(f["timezone"]).strip()
        limits = dict(raw.get("limits") or {})
        for key in ("max_minutes", "max_cost_usd", "max_steps"):
            value = f.get(key)
            if value in (None, ""):
                continue
            try:
                limits[key] = int(value) if key == "max_steps" else float(str(value).lstrip("$"))
            except (TypeError, ValueError) as exc:
                raise WebScheduleError(f"{key} 값이 숫자가 아닙니다: {value!r}") from exc
        if limits:
            raw["limits"] = limits
        choice = str(f.get("scope") or "").strip()
        if choice:
            if choice not in SCOPE_CHOICES:
                raise WebScheduleError("승인 범위는 '읽기만' 또는 '파일 수정 포함'입니다")
            kept = [x for x in raw.get("approval_scope") or [] if x in NEVER_UNATTENDED]
            if f.get("drop_never") is True:  # 사용자가 화면에서 직접 뺀 경우만 뺀다(조용히 지우지 않음)
                kept = []
            raw["approval_scope"] = SCOPE_CHOICES[choice][1] + kept
        for key, choices in (("notify", NOTIFY), ("memory", MEMORY), ("on_approval_needed", ON_APPROVAL)):
            value = str(f.get(key) or "").strip()
            if value:
                if value not in choices:
                    raise WebScheduleError(f"{key} 값은 {', '.join(choices)} 중 하나입니다")
                raw[key] = value
        if "expires" in f:
            value = str(f.get("expires") or "").strip()
            if value:
                raw["expires"] = value
            else:
                raw.pop("expires", None)
        if "stop_on_spike" in f:
            if bool(f.get("stop_on_spike")):
                raw["stop_on_spike"] = True
            else:
                raw.pop("stop_on_spike", None)
        if raw.get("created_by") not in CREATED_BY:
            raw["created_by"] = "user_command"
        sched = from_dict(raw, self.cfg())
        if sched.error is not None:
            raise WebScheduleError(sched.error)
        new = [w for w in sched.warnings if w not in before]
        if new:  # 사용자가 넣은 값이 틀리면 기본값으로 바꾸지 않고 저장하지 않는다
            raise WebScheduleError("저장하지 않았습니다: " + "; ".join(new))
        return sched, editing

    @staticmethod
    def _hash(sched: Any) -> str:
        return action_hash("schedule_web", {"schedule_file": sched.to_yaml()})

    def op_preview(self, data: dict[str, Any]) -> dict[str, Any]:
        sched, editing = self._build(data)
        if not editing:
            self.store().check(sched)  # 켜진 예약 수 상한 등은 미리 알려 준다
        # 비git 폴더 경고: 확인이 필요하면 '확인한 뒤 저장될 모습'(기록 포함)으로 카드와 해시를 만든다
        settled, needs, note = settle(sched, ack=True)
        title = "예약 수정 확인" if editing else "새 예약 확인"
        card = render_card(settled, self.cfg(), self.now(), created_by=settled.created_by, notes=[note] if note else None)
        out = {"ok": True, "title": title, "card": card, "hash": self._hash(settled), "id": settled.id,
               "never": [x for x in settled.approval_scope or [] if x in NEVER_UNATTENDED],
               "needs_nongit_ack": settle(sched)[1]}
        if out["needs_nongit_ack"]:
            out["nongit_warning"] = NONGIT_WARNING
        return out

    def op_save(self, data: dict[str, Any]) -> dict[str, Any]:
        sched, editing = self._build(data)
        sched, needs, _ = settle(sched, ack=data.get("nongit_ack") is True)
        if needs:
            raise WebScheduleError(NONGIT_WARNING + ". 미리보기를 다시 보고 저장하세요(또는 '읽기만'으로 바꾸세요)")
        if str(data.get("hash") or "") != self._hash(sched):
            raise WebScheduleError("미리보기 뒤에 내용이 바뀌었습니다. 미리보기를 다시 보고 저장하세요")
        if not editing:
            # 새 예약의 ID는 미리보기 때 정해졌다. 같은 ID가 그 사이 생겼으면 저장하지 않는다
            if self.store().path(sched.id).exists():
                raise WebScheduleError("같은 ID의 예약이 이미 있습니다. 미리보기를 다시 보세요")
        self.store().save(sched)
        from ohbuba.schedule.commands import _scope_note

        msg = f"예약 {sched.id}을(를) {'수정' if editing else '저장'}했습니다." + _scope_note(sched)
        from ohbuba.schedule.commands import _SERVICE

        if not (self.cfg().get("schedule") or {}).get("enabled", False):
            msg += " 예약 기능이 꺼져 있어 실행되지 않습니다(설정 > 예약 > 예약 작업 사용)."
        elif _SERVICE.get("loop") is None:
            msg += " 예약 실행기가 돌고 있지 않습니다. ohbuba web이나 서비스가 켜져 있어야 실행됩니다."
        return {"ok": True, "id": sched.id, "message": msg}

    def _current_for_confirm(self, data: dict[str, Any]) -> tuple[Any, str]:
        store = self.store()
        sid = self._sid(data)
        current = store.load(sid)
        if current.error is not None:
            raise WebScheduleError(f"{current.error}. 파일을 고친 뒤 다시 확인하세요")
        why = store.verify(sid)
        if why is None:
            raise WebScheduleError("이 예약의 파일은 저장 기록과 같습니다. 확인할 것이 없습니다")
        sched = current if current.created_by in CREATED_BY else replace(current, created_by="user_command")
        return sched, why

    def op_confirm_preview(self, data: dict[str, Any]) -> dict[str, Any]:
        sched, why = self._current_for_confirm(data)
        settled, _, note = settle(sched, ack=True)
        notes = [f"{why}. 지금 파일 내용 그대로 다시 저장할지 확인합니다"] + ([note] if note else [])
        card = render_card(settled, self.cfg(), self.now(), created_by=settled.created_by, notes=notes)
        needs = settle(sched)[1]
        out = {"ok": True, "title": f"예약 {sched.id} 파일 확인", "card": card, "hash": self._hash(settled),
               "id": sched.id, "needs_nongit_ack": needs}
        if needs:
            out["nongit_warning"] = NONGIT_WARNING
        return out

    def op_confirm_save(self, data: dict[str, Any]) -> dict[str, Any]:
        sched, _ = self._current_for_confirm(data)
        sched, needs, _ = settle(sched, ack=data.get("nongit_ack") is True)
        if needs:
            raise WebScheduleError(NONGIT_WARNING + ". 미리보기를 다시 보고 저장하세요")
        if str(data.get("hash") or "") != self._hash(sched):
            raise WebScheduleError("확인한 뒤에 파일이 또 바뀌었습니다. 다시 확인하세요")
        self.store().save(sched)
        from ohbuba.schedule.commands import _scope_note

        return {"ok": True, "id": sched.id, "message": f"예약 {sched.id}을(를) 지금 내용으로 다시 저장했습니다." + _scope_note(sched)}
