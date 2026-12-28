"""예약 알림(2B-4): 실행 결과와 문제를 채널(웹, Telegram)로 짧게 보낸다.

- notify(예약마다): always 모든 결과 한 줄 / on_issue 완료가 아닐 때만 / digest 하루 한 번 모아서(문제는 즉시)
- 알림 대기(schedules/notices.json)에 쌓고 보낼 수 있는 채널이 있을 때 보낸다. 2B-3이 쌓은 전체 정지·비용 상한·
  자동 정지 알림도 같은 길로 나간다. 어느 채널에도 못 보내면 쌓아 두었다가 사용자가 접속하면 보낸다.
- Telegram에는 결과 한 줄과 "자세히" 웹 주소(이 컴퓨터에서만 열림)만 보낸다. 실행 결과 본문은 보내지 않는다.
- 결과는 사용자가 /예약 기록 <ID>(이 컴퓨터의 웹·터미널)로 볼 때까지 "읽지 않은 결과"로 센다.
- 어떤 오류도 예약 실행과 웹 서버를 멈추지 않는다(fail-open, 부르는 쪽이 잡는다).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import datetime, time
from typing import Any

from ohbuba.safety.secrets import redact
from ohbuba.schedule.present import one_line, skipped_count
from ohbuba.schedule.scheduler import FINAL, STATUS_LABELS, _iso
from ohbuba.schedule.spec import zone

RECENT_PER_SCHEDULE = 50  # 알림 거리를 찾을 때 예약마다 보는 최근 실행 기록 수
TELEGRAM_LINE_MAX = 200
DEFAULT_DIGEST = "21:00"


def _hhmm(text: Any) -> time | None:
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", str(text or "").strip())
    return time(int(m.group(1)), int(m.group(2))) if m else None


class Notifier:
    def __init__(self, store: Any, gateway: Any, cfg: dict[str, Any], clock: Any, *,
                 web_base: Callable[[], str | None] | None = None) -> None:
        self.store = store
        self.gateway = gateway
        self.clock = clock
        self.web_base = web_base
        self.reload(cfg)
        self._web_seen = False
        self.sent: list[tuple[str, str]] = []  # (채널, 문구) 보낸 기록(시험·로그용, 최근 것만)

    def reload(self, cfg: dict[str, Any]) -> None:
        """알림의 시간대와 요약 시각을 다시 읽는다."""
        s = cfg.get("schedule", {}) if isinstance(cfg.get("schedule"), dict) else {}
        self.tz_name = str(s.get("default_timezone", "Asia/Seoul"))
        self.warnings: list[str] = []
        at = _hhmm(s.get("digest_time", DEFAULT_DIGEST))
        if at is None:
            self.warnings.append(f"schedule.digest_time 값 {s.get('digest_time')!r}이(가) HH:MM이 아니라 {DEFAULT_DIGEST}을 씁니다")
            at = _hhmm(DEFAULT_DIGEST)
        self.digest_at: time = at  # type: ignore[assignment]

    def now(self) -> datetime:
        from ohbuba.schedule.present import now_utc

        return now_utc(self.clock)

    # --- 실행 기록 → 알림 대기 ---------------------------------------------------------------
    def collect(self) -> int:
        """끝난 실행 중 아직 알림을 정하지 않은 것을 알림 대기에 쌓는다. 쌓은 수."""
        root = self.store.root / "runs"
        added = 0
        for d in sorted(root.iterdir()) if root.is_dir() else []:
            if not d.is_dir():
                continue
            sid = d.name
            records = self.store.runs(sid, last=RECENT_PER_SCHEDULE)
            todo = [r for r in records if r.get("status") in FINAL and "notified" not in r]
            if not todo:
                continue
            sched = self.store.load(sid) if self.store.path(sid).exists() else None
            name = sched.name if sched is not None and sched.error is None else sid
            mode = sched.notify if sched is not None and sched.error is None else "always"
            for rec in todo:
                rid = str(rec.get("run_id"))
                kind = self._kind(rec, mode)
                if kind != "none":
                    text = one_line(name, rec, STATUS_LABELS)
                    if self.store.add_notice(f"run:{sid}:{rid}", "digest_item" if kind == "digest" else kind, text,
                                             schedule_id=sid, at=rec.get("ended_at") or _iso(self.now()), run_id=rid):
                        added += 1
                self.store.update_run(sid, rid, notified=kind, unread=kind != "none")
        return added

    @staticmethod
    def _kind(rec: dict[str, Any], mode: str) -> str:
        status = rec.get("status")
        if rec.get("notice_sent") or rec.get("limit") or status == "paused":
            return "none"  # 따로 한 번 알렸다(파일 조작, 비용 상한은 기간마다 한 번, 전체 정지는 정지할 때 한 번)
        if status == "completed" and skipped_count(rec):  # A2 6.3: 건너뛴 일이 있으면 완료여도 바로 알린다
            return "issue"
        if status == "completed":
            return {"always": "result", "on_issue": "none", "digest": "digest"}.get(mode, "result")
        return "issue"  # 한도, 승인 필요, 오류, 놓침, 중단됨, 건너뜀: 어떤 방식이든 바로 보낸다

    # --- 하루 요약 -----------------------------------------------------------------------
    def digest(self) -> bool:
        """digest 예약의 완료 결과를 하루 한 번(digest_time) 한 줄로 묶는다."""
        now = self.now()
        local = now.astimezone(zone(self.tz_name))
        if local.time() < self.digest_at:
            return False
        today = local.date().isoformat()
        state = self.store.read_global()
        if state.get("last_digest") == today:
            return False
        items = self.store.notices()
        folded = [n for n in items if n.get("kind") == "digest_item" and not n.get("delivered")]
        for n in folded:
            n["delivered"], n["folded_into"] = True, f"digest:{today}"
        if folded:
            self.store.write_notices(items)
            counts: dict[str, int] = {}
            for n in folded:
                sid = str(n.get("schedule_id"))
                counts[sid] = counts.get(sid, 0) + 1
            names = []
            for sid, c in counts.items():
                sched = self.store.load(sid) if self.store.path(sid).exists() else None
                names.append(f"{sched.name if sched is not None and sched.error is None else sid} {c}회")
            text = f"🗓 [예약 하루 요약] 완료 {len(folded)}건: " + ", ".join(names)
            self.store.add_notice(f"digest:{today}", "digest", text, at=_iso(now))
        state = self.store.read_global()
        state["last_digest"] = today
        self.store.write_global(state)
        return bool(folded)

    # --- 보내기 ------------------------------------------------------------------------
    def _url(self, n: dict[str, Any]) -> str | None:
        base = self.web_base() if self.web_base is not None else None
        if not base:
            return None
        sid = n.get("schedule_id")
        return f"{base.rstrip('/')}/#schedule={sid}" if sid else base.rstrip("/") + "/"

    def text_for(self, n: dict[str, Any], remote: bool) -> str:
        text = redact(" ".join(str(n.get("text") or "").split()))
        if not text.startswith(("✅", "⏹", "✋", "❌", "⏸", "⏭", "⚠", "•", "🗓")):
            text = "⚠ [예약] " + text
        sid = n.get("schedule_id")
        if not remote:
            return text + (f" (/예약 기록 {sid})" if sid else "")
        if len(text) > TELEGRAM_LINE_MAX:  # 원격: 한 줄과 웹 주소만(본문은 보내지 않음)
            text = text[: TELEGRAM_LINE_MAX - 1] + "…"
        url = self._url(n)
        return text + (f"\n자세히: {url} (이 컴퓨터에서만 열림)" if url else "")

    def flush(self) -> int:
        """보낼 수 있는 채널이 있으면 쌓인 알림을 보낸다. 보낸 알림 수."""
        items = self.store.notices()
        pending = [n for n in items if not n.get("delivered") and n.get("kind") != "digest_item"]
        if not pending or self.gateway is None:
            return 0
        channels = self.gateway.reachable_channels()
        if not channels:
            return 0  # 보낼 곳이 없으면 쌓아 두고 다음 접속 때 보낸다(읽지 않은 결과)
        stamp = _iso(self.now())
        for n in pending:
            for name, remote in channels:
                text = self.text_for(n, remote)
                self.gateway.notify(text, name)
                self.sent = [*self.sent[-99:], (name, text)]
            n["delivered"], n["delivered_at"], n["channels"] = True, stamp, [c for c, _ in channels]
        self.store.write_notices(items)
        return len(pending)

    # --- 읽지 않은 결과 --------------------------------------------------------------------
    def unread(self) -> dict[str, int]:
        out: dict[str, int] = {}
        root = self.store.root / "runs"
        for d in sorted(root.iterdir()) if root.is_dir() else []:
            if d.is_dir():
                n = sum(1 for r in self.store.runs(d.name, last=RECENT_PER_SCHEDULE) if r.get("unread"))
                if n:
                    out[d.name] = n
        return out

    def greet_viewer(self) -> bool:
        """웹 화면이 새로 열렸고 읽지 않은 결과가 있으면 한 번 알린다(다음에 사용자가 접속할 때)."""
        if self.gateway is None:
            return False
        web = any(name == "web" for name, _ in self.gateway.reachable_channels())
        fresh = web and not self._web_seen
        self._web_seen = web
        if not fresh:
            return False
        unread = self.unread()
        if not unread:
            return False
        total = sum(unread.values())
        ids = ", ".join(sorted(unread))
        self.gateway.notify(f"읽지 않은 예약 결과 {total}건이 있습니다({ids}). /예약 기록 <ID>로 봅니다.", "web")
        return True

    def step(self) -> None:
        self.collect()
        self.digest()
        self.flush()
        self.greet_viewer()


def mark_read(store: Any, sid: str) -> int:
    """예약 하나의 읽지 않은 결과를 읽음으로 바꾼다(/예약 기록을 이 컴퓨터에서 봤을 때)."""
    n = 0
    for rec in store.runs(sid):
        if rec.get("unread"):
            store.update_run(sid, str(rec.get("run_id")), unread=False)
            n += 1
    return n
