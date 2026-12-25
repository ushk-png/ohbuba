"""통합 허용 장부, 프로세스·파일 장부, 승인 해시 기록, 행동 집계 기록(A1 7~8절).

- PlanGrant는 흡수하지 않고 plan_grant.py 구조를 그대로 두며, 우선순위만 맞춘다(좁은 범위 먼저, 해시 일치 필수).
- 외부 행동과 비밀 읽기는 일반 허용(세션 한 번, 폴더 읽기, PlanGrant)으로 절대 풀리지 않는다.
- 장부·기록 파일은 ~/.ohbuba/safety/ 아래에 저장되며 모두 보호 항목이다.
- 크기(5MB)·보관 기간(30일) 상한을 넘으면 오래된 항목부터 정리한다.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ohbuba.safety import plan_grant as plan_grant_mod
from ohbuba.safety.pathcheck import is_within

DEFAULT_MAX_BYTES = 5 * 1024 * 1024
DEFAULT_MAX_DAYS = 30
_SECONDS_PER_DAY = 86400


def _prune_jsonl(path: Path, *, max_bytes: int, max_days: int, now: float) -> None:
    """보관 기간(30일)과 크기(5MB) 상한을 넘는 오래된 줄을 앞에서부터 지운다."""
    if not path.exists():
        return
    try:
        raw_lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    cutoff = now - max_days * _SECONDS_PER_DAY
    kept: list[str] = []
    for line in raw_lines:
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
            ts = float(obj.get("ts", now))
            if ts < cutoff:
                continue
        except (ValueError, TypeError):
            pass
        kept.append(line)
    encoded = [line + "\n" for line in kept]
    total = sum(len(x.encode("utf-8")) for x in encoded)
    idx = 0
    while total > max_bytes and idx < len(encoded):
        total -= len(encoded[idx].encode("utf-8"))
        idx += 1
    trimmed = "".join(encoded[idx:])
    if len(trimmed.encode("utf-8")) != path.stat().st_size or idx > 0 or len(kept) != len(raw_lines):
        tmp = path.with_suffix(".tmp")
        tmp.write_text(trimmed, encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)


@dataclass(frozen=True)
class AllowEntry:
    scope: str        # "run" | "session" | "plan"
    match_kind: str   # "secret_file_run" | "action_hash" | "folder_read" | "approved_action"
    key: str          # real file path | sha256 action_hash | real folder path
    created_at: float
    expires_at: float | None = None
    run_id: int | None = None
    conv: str = ""  # 세션 항목을 만든 대화 번호(같은 대화에서만 맞는다. 저장하지 않는다, 2F-54)

    def active(self, now: float, *, run_id: int | None = None) -> bool:
        if self.expires_at is not None and now >= self.expires_at:
            return False
        if self.scope == "run" and self.run_id is not None and run_id is not None and self.run_id != run_id:
            return False
        return True


class AllowLedger:
    """통합 허용 장부(PlanGrant는 외부 객체로 받아 가장 넓은 범위로만 참조)."""

    def __init__(
        self,
        ohbuba_home: Path | None = None,
        *,
        max_bytes: int = DEFAULT_MAX_BYTES,
        max_days: int = DEFAULT_MAX_DAYS,
    ) -> None:
        self._dir = (ohbuba_home / "safety") if ohbuba_home is not None else None
        self._max_bytes = max_bytes
        self._max_days = max_days
        self._entries: list[AllowEntry] = []
        self.conversation_fn: Callable[[], str] | None = None  # 지금 대화 번호(게이트가 넣는다, 2F-54)

    def _ensure_dir(self) -> Path | None:
        if self._dir is None:
            return None
        self._dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self._dir, 0o700)
        except OSError:
            pass
        return self._dir

    def _persist_entries(self) -> None:
        d = self._ensure_dir()
        if d is None:
            return
        path = d / "allow_ledger.json"
        data = [
            {
                "scope": e.scope,
                "match_kind": e.match_kind,
                "key": e.key,
                "created_at": e.created_at,
                "expires_at": e.expires_at,
                "run_id": e.run_id,
            }
            for e in self._entries
            if e.match_kind != "approved_action"  # 카드 [허용] 기억은 메모리에만 둔다
        ]
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)

    def grant_secret_file_run(
        self, file_path: str, *, run_id: int | None, now: float | None = None
    ) -> AllowEntry:
        """비밀 경로 카드의 '이 실행에서 이 파일 읽기 허용' 결과 등록."""
        ts = time.time() if now is None else now
        real = os.path.realpath(file_path)
        entry = AllowEntry(scope="run", match_kind="secret_file_run", key=real, created_at=ts, run_id=run_id)
        self._entries.append(entry)
        self._persist_entries()
        return entry

    def grant_session_once(
        self, action_hash: str, *, run_id: int | None, now: float | None = None
    ) -> AllowEntry:
        """5절 세션 한 번 승인: 같은 실행에서 정확히 같은 해시만 재사용."""
        ts = time.time() if now is None else now
        entry = AllowEntry(scope="run", match_kind="action_hash", key=action_hash, created_at=ts, run_id=run_id)
        self._entries.append(entry)
        self._persist_entries()
        return entry

    def grant_folder_read(
        self, folder_path: str, *, now: float | None = None, run_id: int | None = None
    ) -> AllowEntry:
        """4절 '이 폴더 읽기를 이번 대화 허용': 그 폴더와 하위 경로만, 읽기 전용.

        run_id를 주면 이번 실행 한정(A2: 말로 지목한 폴더 읽기 카드를 승인했을 때)."""
        ts = time.time() if now is None else now
        real = os.path.realpath(folder_path)
        scope = "run" if run_id is not None else "session"
        entry = AllowEntry(scope=scope, match_kind="folder_read", key=real, created_at=ts, run_id=run_id,
                           conv=self._conv() if scope == "session" else "")
        self._entries.append(entry)
        self._persist_entries()
        return entry

    def grant_approved_action(self, key: str, *, now: float | None = None) -> None:
        """이 컴퓨터의 카드 [허용]으로 승인한 행동. 이 대화 동안, 메모리에만(대화를 떠나면 clear_session이 지운다)."""
        ts = time.time() if now is None else now
        self._entries.append(AllowEntry(scope="session", match_kind="approved_action", key=key, created_at=ts,
                                        conv=self._conv()))

    def has_approved_action(self, key: str) -> bool:
        conv = self._conv()
        return any(e.match_kind == "approved_action" and e.key == key and e.conv == conv for e in self._entries)

    def clear_run(self, run_id: int | None = None) -> None:
        self._entries = [
            e for e in self._entries
            if not (e.scope == "run" and (run_id is None or e.run_id == run_id))
        ]
        self._persist_entries()

    def _conv(self) -> str:
        return self.conversation_fn() if self.conversation_fn is not None else ""

    def clear_session(self, conv: str | None = None) -> None:
        """세션 항목을 지운다. conv(또는 지금 대화)를 알면 그 대화의 것만, 모르면 모두. 실행 한정 항목은 건드리지 않는다."""
        conv = self._conv() if conv is None and self.conversation_fn is not None else conv
        if conv is None:
            self._entries.clear()
        else:
            self._entries = [e for e in self._entries if not (e.scope == "session" and (not e.conv or e.conv == conv))]
        self._persist_entries()

    def check(
        self,
        *,
        action_kind: str,
        target_kind: str,
        action_hash: str,
        target_paths: tuple[str, ...] = (),
        command: str | None = None,
        workspace: str = "",
        home: str = "",
        run_id: int | None = None,
        now: float | None = None,
        plan_grant: plan_grant_mod.PlanGrant | None = None,
        plan_shell: str = "posix",
    ) -> str | None:
        """좁은 범위부터 확인해 일치하는 허용 종류를 돌려준다. 없으면 None.

        우선순위:
        1. secret_file_run (특정 파일, 이번 실행, 읽기만)
        2. action_hash (정확한 해시 일치, 이번 실행 — 세션 한 번 승인)
        3. folder_read (특정 폴더, 이번 세션, 비비밀 읽기만)
        4. plan_grant (PlanGrant, 계획 범위 — 흡수하지 않고 그대로 조회)
        """
        ts = time.time() if now is None else now

        # 외부 행동은 어떤 허용으로도 풀리지 않는다(7절)
        if action_kind == "outbound":
            return None

        # 비밀 읽기는 일반 허용으로 풀리지 않고, 오직 해당 카드의 '이 실행에서 이 파일 읽기 허용'만 인정한다
        if target_kind == "secret_path":
            if action_kind != "read" or not target_paths:
                return None
            reals = [os.path.realpath(p) for p in target_paths]
            for e in self._entries:
                if e.match_kind == "secret_file_run" and e.active(ts, run_id=run_id):
                    if all(r == e.key for r in reals):
                        return "secret_file_run"
            return None

        # 2) 정확한 해시 일치(세션 한 번 승인, 이번 실행)
        for e in self._entries:
            if e.match_kind == "action_hash" and e.active(ts, run_id=run_id) and e.key == action_hash:
                return "session_once"

        # 3) 폴더 읽기 허용(이번 세션, 읽기만, 비비밀)
        if action_kind == "read" and target_paths:
            reals = [os.path.realpath(p) for p in target_paths]
            for e in self._entries:
                if e.match_kind == "folder_read" and e.active(ts, run_id=run_id):
                    if e.scope == "session" and e.conv and e.conv != self._conv():
                        continue  # 다른 대화에서 허용한 폴더 읽기는 이 대화에 맞지 않는다
                    if all(is_within(r, e.key) for r in reals):
                        return "folder_read"

        # 4) PlanGrant(계획 단위, 가장 넓은 범위 — 기존 구조 유지)
        if plan_grant is not None and command and workspace:
            matched = plan_grant_mod.matches_plan_grant(
                plan_grant,
                command,
                shell=plan_shell,
                workspace=workspace,
                home=home,
                now=ts,
            )
            if matched is not None:
                return f"plan_grant:{matched}"

        return None

    def record_approval_hash(
        self,
        action_hash: str,
        tool: str,
        *,
        decision: str,
        now: float | None = None,
    ) -> None:
        """승인 시각과 행동 해시를 보호 기록 파일에 남긴다(5절, 8절)."""
        d = self._ensure_dir()
        if d is None:
            return
        ts = time.time() if now is None else now
        path = d / "approval_hashes.jsonl"
        row = json.dumps({"ts": ts, "tool": tool, "action_hash": action_hash, "decision": decision}, ensure_ascii=False)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(row + "\n")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        _prune_jsonl(path, max_bytes=self._max_bytes, max_days=self._max_days, now=ts)


class ProcessFileLedger:
    """프로세스·파일 장부(7절): 이번 세션에서 어부바가 띄운 PID와 만든 파일 경로를 기록한다.

    셸로 만든 파일 등은 놓칠 수 있으며, 장부에 없으면 False를 돌려 카드가 뜨는 안전한 방향으로 실패한다.
    """

    def __init__(self, ohbuba_home: Path | None = None) -> None:
        self._dir = (ohbuba_home / "safety") if ohbuba_home is not None else None
        self._pids: dict[int, str] = {}
        self._files: set[str] = set()

    def _persist(self) -> None:
        if self._dir is None:
            return
        self._dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self._dir, 0o700)
        except OSError:
            pass
        path = self._dir / "process_file_ledger.json"
        payload = {"pids": {str(k): v for k, v in self._pids.items()}, "files": sorted(self._files)}
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)

    def record_pid(self, pid: int, label: str = "") -> None:
        self._pids[int(pid)] = label
        self._persist()

    def remove_pid(self, pid: int) -> None:
        self._pids.pop(int(pid), None)
        self._persist()

    def has_pid(self, pid: int) -> bool:
        return int(pid) in self._pids

    def record_file(self, path: str | Path) -> None:
        self._files.add(os.path.realpath(str(path)))
        self._persist()

    def remove_file(self, path: str | Path) -> None:
        self._files.discard(os.path.realpath(str(path)))
        self._persist()

    def has_file(self, path: str | Path) -> bool:
        return os.path.realpath(str(path)) in self._files


class ActionLog:
    """8절 행동 기록: 읽기는 폴더 단위 집계·개수만, 쓰기·삭제·종료·푸시만 개별 기록(5MB/30일 상한)."""

    def __init__(
        self,
        ohbuba_home: Path | None = None,
        *,
        max_bytes: int = DEFAULT_MAX_BYTES,
        max_days: int = DEFAULT_MAX_DAYS,
    ) -> None:
        self._dir = (ohbuba_home / "safety") if ohbuba_home is not None else None
        self._max_bytes = max_bytes
        self._max_days = max_days
        self._read_counts: dict[str, int] = {}

    def _ensure_dir(self) -> Path | None:
        if self._dir is None:
            return None
        self._dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self._dir, 0o700)
        except OSError:
            pass
        return self._dir

    def log_read(self, target_path: str) -> None:
        """읽기는 파일 개별 기록 없이 폴더 단위 개수만 집계한다."""
        real = os.path.realpath(target_path)
        folder = real if os.path.isdir(real) else os.path.dirname(real)
        self._read_counts[folder] = self._read_counts.get(folder, 0) + 1
        d = self._ensure_dir()
        if d is None:
            return
        path = d / "read_counts.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._read_counts, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)

    def read_counts(self) -> dict[str, int]:
        return dict(self._read_counts)

    def log_event(
        self,
        kind: str,
        *,
        tool: str,
        action_hash: str,
        detail: str = "",
        now: float | None = None,
    ) -> None:
        """쓰기·삭제·종료·푸시 및 카드 명령(첫 단어+사유) 개별 기록."""
        d = self._ensure_dir()
        if d is None:
            return
        ts = time.time() if now is None else now
        path = d / "events.jsonl"
        row = json.dumps(
            {"ts": ts, "kind": kind, "tool": tool, "action_hash": action_hash, "detail": detail},
            ensure_ascii=False,
        )
        with path.open("a", encoding="utf-8") as fh:
            fh.write(row + "\n")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        _prune_jsonl(path, max_bytes=self._max_bytes, max_days=self._max_days, now=ts)
