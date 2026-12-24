"""기억 저장소(2A-3). 원본은 Markdown 파일이고 변경 기록은 추가만 되는 JSONL이다.

`~/.ohbuba/memory/user.md`, `projects/<ID>.md`, `journal.jsonl`. 폴더 700, 파일 600(POSIX).
파일은 사용자가 직접 고쳐도 된다. 매번 파일에서 읽으며, 형식이 깨진 줄은 건너뛰고 문제 목록으로 알린다.

항목 형식(한 항목 = 머리 한 줄 + 들여쓴 본문 한~세 줄):
    - [m-3fa9c2] 확인됨 · 2026-12-15 10:00 · 세션 s_1a2b
      서버는 nginx 앞단에 둔다
대체된 항목은 머리의 종류가 `대체됨(→ m-xxxxxx)`이다(이전 값은 지우지 않는다).
"""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from ohbuba.fileio import write_private

CONFIRMED = "확인됨"
OBSERVED = "관찰, 미확인"
FILE_HEADER = "# OhBuba 기억 — 직접 고쳐도 됩니다. 항목은 `- [m-xxxxxx] 종류 · 시각 · 세션 ID` 머리와 들여쓴 본문입니다."
KEPT_HEADER = "# 아래 줄은 기억 형식이 아니라 읽지 않았지만, 지우지 않고 남겨 둡니다."
# 읽고-고치고-쓰기를 한 번에 하나만(웹 요청과 커널이 다른 스레드에서 같은 파일을 쓴다. 점검 A 중간 #5)
_WRITE_LOCK = threading.RLock()
HEAD = re.compile(r"^- \[(m-[0-9a-f]{6})\] (확인됨|관찰, 미확인|대체됨\(→ (m-[0-9a-f]{6})\)) · (.+?) · 세션 (\S+)\s*$")


@dataclass(frozen=True)
class Entry:
    id: str
    kind: str  # 확인됨 | 관찰, 미확인 | 대체됨(→ m-xxxxxx)
    ts: str
    session: str
    text: str
    scope: str  # user | project

    @property
    def active(self) -> bool:
        return not self.kind.startswith("대체됨")


def _private(path: Path, *, dir_: bool) -> None:
    if os.name == "nt":
        return
    try:
        path.chmod(0o700 if dir_ else 0o600)
    except OSError:
        pass


class MemoryStore:
    def __init__(self, home: Path, project: str) -> None:
        self.root = home / "memory"
        self.project = project
        self.problems: list[str] = []

    # --- 경로 ------------------------------------------------------------------
    def path(self, scope: str) -> Path:
        return self.root / "user.md" if scope == "user" else self.root / "projects" / f"{self.project}.md"

    def journal_path(self) -> Path:
        return self.root / "journal.jsonl"

    def _ensure(self, path: Path) -> None:
        for d in (self.root, path.parent):
            d.mkdir(parents=True, exist_ok=True)
            _private(d, dir_=True)

    # --- 읽기 ------------------------------------------------------------------
    def load(self, scope: str) -> list[Entry]:
        path = self.path(scope)
        entries: list[Entry] = []
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return entries
        cur: tuple[re.Match[str], list[str]] | None = None

        def flush() -> None:
            if cur is None:
                return
            m, body = cur
            entries.append(Entry(m.group(1), m.group(2), m.group(4), m.group(5), "\n".join(body).strip(), scope))

        for number, line in enumerate(lines, 1):
            m = HEAD.match(line)
            if m:
                flush()
                cur = (m, [])
            elif line.startswith("  ") and cur is not None:
                cur[1].append(line[2:])
            elif line.startswith("#"):
                flush()  # 주석 줄은 항목 본문을 끝낸다(아래의 '남겨 둔 줄'이 앞 항목 본문으로 섞이지 않게)
                cur = None
            elif line.strip():
                self.problems.append(f"{path.name} {number}번째 줄 형식이 깨져 건너뜀")
        flush()
        return entries

    def _unparsed_lines(self, path: Path) -> list[str]:
        """기억으로 읽지 않은 줄(사용자 주석, 형식이 다른 줄). 다시 쓸 때 지우지 않고 남긴다(점검 B S1)."""
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        kept: list[str] = []
        in_entry = False
        for line in lines:
            if HEAD.match(line):
                in_entry = True
            elif line.startswith("  ") and in_entry:
                continue
            elif line in (FILE_HEADER, KEPT_HEADER):
                in_entry = False
            elif line.strip():
                in_entry = in_entry and not line.startswith("#")
                kept.append(line)
        return kept

    def all_entries(self) -> list[Entry]:
        self.problems = []
        return self.load("user") + self.load("project")

    def active(self) -> list[Entry]:
        return [e for e in self.all_entries() if e.active]

    def get(self, entry_id: str) -> Entry | None:
        return next((e for e in self.all_entries() if e.id == entry_id), None)

    # --- 쓰기 ------------------------------------------------------------------
    def _write(self, scope: str, entries: list[Entry]) -> None:
        path = self.path(scope)
        self._ensure(path)
        kept = self._unparsed_lines(path)
        out = [FILE_HEADER, ""]
        for e in entries:
            out.append(f"- [{e.id}] {e.kind} · {e.ts} · 세션 {e.session}")
            out.extend("  " + ln for ln in e.text.splitlines() or [""])
        if kept:
            out.extend(["", KEPT_HEADER, *kept])
        if path.exists():  # 바로 앞 버전 하나를 남긴다(손으로 고친 내용을 되살릴 수 있게)
            backup = path.with_name(path.name + ".bak")
            backup.write_bytes(path.read_bytes())
            _private(backup, dir_=False)
        write_private(path, "\n".join(out) + "\n")

    def new_id(self) -> str:
        taken = {e.id for e in self.all_entries()}
        while True:
            candidate = "m-" + secrets.token_hex(3)
            if candidate not in taken:
                return candidate

    @staticmethod
    def write_lock() -> threading.RLock:
        """한도 검사와 쓰기를 한 덩어리로 하려는 쪽이 쓰는 같은 잠금(다시 잡아도 막히지 않는다)."""
        return _WRITE_LOCK

    def add(self, entry: Entry) -> None:
        with _WRITE_LOCK:
            self._write(entry.scope, self.load(entry.scope) + [entry])

    def replace_entry(self, entry: Entry) -> None:
        with _WRITE_LOCK:
            entries = [entry if e.id == entry.id else e for e in self.load(entry.scope)]
            self._write(entry.scope, entries)

    def remove(self, entry_id: str) -> Entry | None:
        with _WRITE_LOCK:
            for scope in ("user", "project"):
                entries = self.load(scope)
                hit = next((e for e in entries if e.id == entry_id), None)
                if hit is not None:
                    self._write(scope, [e for e in entries if e.id != entry_id])
                    return hit
        return None

    def move_project(self, old_project: str) -> int | None:
        """옛 프로젝트 ID의 기억을 현재 프로젝트로 옮긴다(합친다). 옮긴 개수, 없으면 None."""
        old = MemoryStore(self.root.parent, old_project)
        with _WRITE_LOCK:
            entries = old.load("project")
            if not entries or old_project == self.project:
                return None
            self._write("project", self.load("project") + entries)
            old.path("project").unlink(missing_ok=True)
        return len(entries)

    # --- 변경 기록 -------------------------------------------------------------
    def journal(self, op: str, session: str, **data: object) -> None:
        self._ensure(self.journal_path())
        record = {"ts": time.time(), "op": op, "session": session, **data}
        with self.journal_path().open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        _private(self.journal_path(), dir_=False)

    def journal_records(self) -> list[dict]:
        records: list[dict] = []
        try:
            lines = self.journal_path().read_text(encoding="utf-8").splitlines()
        except OSError:
            return records
        for number, line in enumerate(lines, 1):
            try:
                records.append(json.loads(line))
            except ValueError:
                self.problems.append(f"journal.jsonl {number}번째 줄이 깨져 건너뜀")
        return records

    def saves_today(self, now: float | None = None) -> int:
        day = time.strftime("%Y-%m-%d", time.localtime(now or time.time()))
        return sum(1 for r in self.journal_records()
                   if r.get("op") in ("save", "update")
                   and time.strftime("%Y-%m-%d", time.localtime(r.get("ts", 0))) == day)
