"""`/기억` 명령(2A-4). 공통 명령 처리부가 한 번만 부르고, 채널 어댑터는 이 결과를 보여 준다."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

from ohbuba.command_registry import LOCAL_ONLY_TEXT
from ohbuba.errors import ToolError
from ohbuba.memory import rules
from ohbuba.memory.manager import MemoryManager
from ohbuba.memory.store import CONFIRMED, Entry
from ohbuba.sessionlog import SessionLog, project_id, render, search_terms

USAGE = ("사용법: /기억 · /기억 검색 <낱말> · /기억 수정 <ID> <새 내용> · /기억 삭제 <ID> · /기억 되돌리기 · "
         "/기억 모드 auto|confirm|off · /기억 새로고침 · /기억 프로젝트 연결 <옛 폴더 경로>")


REMOTE_CHARS = 80
REMOTE_RESULTS = 5


def _fmt(e: Entry, remote: bool = False) -> str:
    text = e.text if not remote or len(e.text) <= REMOTE_CHARS else e.text[:REMOTE_CHARS] + "…"
    return f"[{e.id}] {e.kind} · {e.ts} · {e.scope}: {text}"


def handle(rest: str, manager: MemoryManager, session_log: SessionLog | None, *, workspace: Path,
           refresh: Callable[[], str], session_id: str, remote: bool = False) -> str:
    sub, _, arg = rest.strip().partition(" ")
    arg = arg.strip()
    store = manager.store
    if remote:  # 원격 채널(Telegram): 보기·검색·삭제·되돌리기만. 수정, 모드, 새로고침, 연결은 이 컴퓨터에서
        if sub in ("수정", "모드", "새로고침", "프로젝트"):
            return LOCAL_ONLY_TEXT
        if not manager.settings.remote_view and sub in ("", "검색"):
            return "원격에서 기억을 보여 주지 않도록 설정되어 있습니다(memory.remote_view: false)."
    if not sub:
        entries = store.active()
        head = [f"기억 {len(entries)}개 (저장 모드: {manager.settings.save_mode})"]
        lines = [_fmt(e, remote) for e in entries] or ["(저장된 기억이 없습니다)"]
        return "\n".join(head + lines + [f"주의: {p}" for p in store.problems])
    if sub == "검색":
        if not arg:
            return "사용법: /기억 검색 <낱말>"
        out = []
        found = manager.search(arg)
        if remote:
            found = found[:REMOTE_RESULTS]
        out += [_fmt(e, remote) for e in found] or ["저장된 기억: 일치 없음(no_matches)"]
        if remote:
            out.append("지난 대화 검색은 이 컴퓨터에서만 보여 줍니다.")
        elif session_log is None:
            out.append("지난 대화: 세션 색인이 꺼져 있어 검색하지 못했습니다(search_failed)")
        else:
            out.append("지난 대화:\n" + render(session_log.search(arg, session_id=session_id), max_tokens=1500,
                                              terms=search_terms(arg)))
        return "\n".join(out)
    if sub == "삭제":
        if not arg:
            return "사용법: /기억 삭제 <ID>"
        try:
            gone = manager.forget(arg.split()[0])
        except ToolError as exc:
            return exc.format()
        manager.drain_events()
        return f"삭제했습니다: {_fmt(gone)}\n되돌리려면 /기억 되돌리기"
    if sub == "되돌리기":
        return manager.undo_last()
    if sub == "모드":
        msg = manager.set_mode(arg)
        manager.drain_events()  # 사용자가 직접 바꾼 것이라 이 응답이 알림이다
        return msg
    if sub == "새로고침":
        return refresh()
    if sub == "수정":
        entry_id, _, text = arg.partition(" ")
        old = store.get(entry_id) if entry_id else None
        if old is None or not old.active:
            return "사용법: /기억 수정 <ID> <새 내용> (ID는 /기억 으로 확인)"
        if not text.strip():
            return f"현재: {_fmt(old)}\n고치려면 /기억 수정 {entry_id} <새 내용>. 파일을 직접 고쳐도 됩니다: {store.path(old.scope)}"
        reason = rules.reject_reason(text, max_chars=manager.settings.max_entry_chars)
        if reason:
            return f"저장하지 않음: {reason}"
        new = Entry(store.new_id(), CONFIRMED, time.strftime("%Y-%m-%d %H:%M"), session_id, text.strip(), old.scope)
        store.replace_entry(Entry(old.id, f"대체됨(→ {new.id})", old.ts, old.session, old.text, old.scope))
        store.add(new)
        store.journal("update", session_id, id=new.id, replaces=old.id, scope=old.scope,
                      before=_dump(old), after=_dump(new), by="user")
        return f"수정했습니다: {_fmt(new)} (이전 항목 {old.id}는 '대체됨'으로 남음, /기억 되돌리기로 취소)"
    if sub == "프로젝트" and arg.startswith("연결"):
        old_path = arg[2:].strip()
        if not old_path:
            return "사용법: /기억 프로젝트 연결 <옛 폴더 경로>"
        moved = store.move_project(project_id(old_path))
        if moved is None:
            return f"옛 경로의 프로젝트 기억을 찾지 못했습니다: {old_path}"
        store.journal("link", session_id, old=old_path, new=str(workspace), moved=moved)
        return f"프로젝트 기억 {moved}개를 현재 작업 폴더로 옮겼습니다. 다음 세션부터(또는 /기억 새로고침) 반영됩니다."
    return USAGE


def _dump(e: Entry) -> dict:
    return {"id": e.id, "kind": e.kind, "ts": e.ts, "session": e.session, "text": e.text, "scope": e.scope}
