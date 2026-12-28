"""`ohbuba doctor`의 기억 점검(2A-5): 색인 건강, 기억 파일 형식, 권한, 변경 기록 일치, 오래된 세션 기록."""

from __future__ import annotations

import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

from ohbuba.dbconn import fetchone
from ohbuba.memory.store import MemoryStore
from ohbuba.sessionlog import SessionLog

OLD_DAYS = 180


def memory_checks(home: Path, raw: dict[str, Any], *, rebuild: bool = False) -> list[tuple[str, str, str, str]]:
    """(수준, 이름, 내용, 조치) 목록. 수준은 ok|warn|fail."""
    out: list[tuple[str, str, str, str]] = []
    mem = raw.get("memory", {})
    if not mem.get("enabled", True):
        return [("ok", "기억", "꺼져 있음(memory.enabled: false)", "")]
    out += _index(home, mem, rebuild)
    out += _files(home)
    return out


def _index(home: Path, mem: dict[str, Any], rebuild: bool) -> list[tuple[str, str, str, str]]:
    db = home / "state.db"
    if not mem.get("session_index", True):
        return [("ok", "세션 색인", "꺼져 있음(memory.session_index: false)", "")]
    if not db.is_file():
        return [("ok", "세션 색인", "아직 기록이 없음", "")]
    log = None
    try:
        log = SessionLog(db)
        problem = log.check()
        if problem and rebuild:
            log.rebuild()
            problem = log.check()
            if problem is None:
                return [("ok", "세션 색인", "다시 만들었고 이제 맞음", "")]
        waiting = log.waiting() if problem is None else 0
        done = "기록과 색인이 맞음" + (f"(색인을 기다리는 기록 {waiting}건은 다음 대화 때 저절로 채워짐)" if waiting else "")
        out = [("ok", "세션 색인", done, "")] if problem is None else [
            ("warn", "세션 색인", problem, "ohbuba doctor --rebuild-index")]
        old = fetchone(log._db, "SELECT COUNT(*) FROM messages WHERE ts < ?", (time.time() - OLD_DAYS * 86400,))[0]
        if old:
            out.append(("warn", "오래된 세션 기록", f"{OLD_DAYS}일이 지난 기록 {old}건",
                        "memory.session_retention_days를 정하면 시작 때 지웁니다(0이면 지우지 않음)"))
        return out
    except sqlite3.OperationalError as exc:
        if "locked" in str(exc):
            return [("warn", "세션 색인", "다른 ohbuba가 쓰는 중이라 점검하지 못함", "ohbuba를 끄고 다시 점검하세요")]
        return [("fail", "세션 색인", f"열지 못함({exc})", "state.db를 옮겨 두고 다시 켜면 새로 만듭니다")]
    except Exception as exc:  # noqa: BLE001 - 점검은 어떤 오류도 결과로 바꾼다
        return [("fail", "세션 색인", f"열지 못함({type(exc).__name__})", "state.db를 옮겨 두고 다시 켜면 새로 만듭니다")]
    finally:
        if log is not None:
            log._db.close()  # 점검이 만든 연결을 남기지 않는다(실행 중인 ohbuba와 잠금이 겹치지 않게)


def _files(home: Path) -> list[tuple[str, str, str, str]]:
    root = home / "memory"
    if not root.is_dir():
        return [("ok", "기억 파일", "아직 저장된 기억이 없음", "")]
    out: list[tuple[str, str, str, str]] = []
    store = MemoryStore(home, "doctor")
    entries = list(store.load("user"))
    projects = root / "projects"
    for path in sorted(projects.glob("*.md")) if projects.is_dir() else []:
        entries += MemoryStore(home, path.stem).load("project")
    if store.problems:
        out.append(("warn", "기억 파일 형식", f"깨진 줄 {len(store.problems)}개(건너뜀): {store.problems[0]}", "파일을 열어 해당 줄을 고치거나 지우세요"))
    else:
        out.append(("ok", "기억 파일 형식", f"항목 {len(entries)}개, 깨진 줄 없음", ""))
    loose = []
    if sys.platform != "win32":
        for p in [root, *root.rglob("*")]:
            mode = p.stat().st_mode & 0o777
            if mode & 0o077:
                loose.append(p)
    out.append(("warn", "기억 파일 권한", f"다른 사용자가 열 수 있는 항목 {len(loose)}개", f"chmod -R go-rwx {root}")
               if loose else ("ok", "기억 파일 권한", "소유자 전용", ""))
    ids = {e.id for e in entries}
    records = store.journal_records()
    bad = [r for r in records if r.get("op") == "save" and r.get("id") not in ids and not _later_gone(records, r)]
    if store.problems and any("journal" in p for p in store.problems):
        out.append(("warn", "기억 변경 기록", "journal.jsonl에 깨진 줄이 있음", "기록은 추가만 되므로 깨진 줄만 지우세요"))
    elif bad:
        out.append(("warn", "기억 변경 기록", f"기록에는 저장됐는데 파일에 없는 항목 {len(bad)}개",
                    "파일을 직접 고쳤다면 정상입니다. 아니면 /기억 되돌리기 기록을 확인하세요"))
    else:
        out.append(("ok", "기억 변경 기록", f"기록 {len(records)}건, 파일과 맞음", ""))
    return out


def _later_gone(records: list[dict], rec: dict) -> bool:
    return any(r.get("id") == rec.get("id") and r.get("op") in ("forget", "undo") for r in records)


__all__ = ["memory_checks"]
