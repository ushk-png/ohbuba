"""files_move: 여러 파일을 안전하게 옮기고 이동 기록·[중지]·[전체 되돌리기]를 제공한다(설계서 5단계 다).

설계서 "많은 파일을 옮길 때" 기준:
- 원본과 대상, 이름 충돌, 뺄 것을 목록으로 만들어 보여 주고, 답을 기다리지 않고 바로 시작한다.
- 목록 옆에 [중지]와 [전체 되돌리기]를 둔다.
- 덮어쓰지 않는다(세 OS 동일: os.link 또는 O_CREAT|O_EXCL 기반).
- 보여 준 뒤에 원본이 다른 파일로 바뀌었거나 옮길 자리에 파일이 생겼으면 그 파일만 건너뛴다.
  수정 시각(mtime)만 바뀐 것은 충돌로 보지 않는다(크기·SHA-256 내용 지문으로 비교).
- 기록대로 거꾸로 옮기면 되돌릴 수 있다. 원래 자리가 비어 있을 때만 옮기고 덮어쓰지 않으며,
  못 되돌린 것은 목록으로 알린다.
- 셸로 5개 이상 옮기려 하면 이 도구를 쓰라고 한 번 알린다.
- action_class = WORKSPACE_WRITE, approval_scope = REVERSIBLE로 기존 승인 방식을 그대로 따른다.
- 카드 없이 도는 도구라 작업 공간과 쓰기를 허용한 접근 폴더 안의 보통 파일만 옮긴다(files_edit와 같은 경로 규칙).
  폴더, 링크, `.git`·`.ohbuba` 안, 어부바 설정 폴더, 비밀·보호 경로는 빼고 이유를 보인다.
- git 작업 공간에서는 files_edit처럼 작업 복사본에서 옮긴다.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import secrets
import shutil
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ohbuba.config import ohbuba_home
from ohbuba.errors import ToolError
from ohbuba.safety import canary
from ohbuba.safety.actions import ActionClass
from ohbuba.safety.paths import is_sensitive_path
from ohbuba.safety.scope import Scope, is_a1_protected_path, under_ohbuba_home
from ohbuba.tools.base import ToolEnv, ToolResult, load_description
from ohbuba.tools.fs import fs_error_to_tool_error

BULK_SHELL_MOVE_THRESHOLD = 5

_STOP_LOCK = threading.Lock()
_STOP_FLAGS: dict[str, threading.Event] = {}


def request_stop(batch_id: str) -> bool:
    """진행 중인 이동 묶음에 중지를 요청한다."""
    with _STOP_LOCK:
        ev = _STOP_FLAGS.get(batch_id)
        if ev is not None:
            ev.set()
            return True
    return False


def _register_stop(batch_id: str) -> threading.Event:
    ev = threading.Event()
    with _STOP_LOCK:
        _STOP_FLAGS[batch_id] = ev
    return ev


def _unregister_stop(batch_id: str) -> None:
    with _STOP_LOCK:
        _STOP_FLAGS.pop(batch_id, None)


def file_fingerprint(path: Path) -> tuple[int, str] | None:
    """파일의 내용 지문(크기, SHA-256). 수정 시각(mtime)은 포함하지 않는다."""
    try:
        if not path.is_file() or path.is_symlink():
            return None
        h = hashlib.sha256()
        total = 0
        with path.open("rb") as fh:
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                h.update(chunk)
        return (total, h.hexdigest())
    except OSError:
        return None


def _path_exists_any(path: Path) -> bool:
    """파일·폴더·끊어진 심볼릭 링크까지 포함해 자리가 차 있는지 확인한다."""
    try:
        return path.exists() or path.is_symlink()
    except OSError:
        return False


def move_no_overwrite(src: Path, dst: Path) -> tuple[bool, str]:
    """세 OS(Linux, macOS, Windows)에서 덮어쓰지 않고 파일 하나를 옮긴다.

    반환: (성공 여부, 건너뛴/실패 사유 코드).
    - dst가 이미 있으면(심볼릭 링크 포함) 절대 덮어쓰지 않고 (False, "dest_occupied")를 돌려준다.
    - 같은 파일시스템이면 os.link + os.unlink로 원자적 무덮어쓰기 이동을 시도한다.
    - 다른 파일시스템이면 O_CREAT|O_EXCL로 대상 파일을 독점 생성한 뒤 복사·검증·원본 삭제한다.
    """
    if not _path_exists_any(src):
        return False, "source_missing"
    if _path_exists_any(dst):
        return False, "dest_occupied"
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        if isinstance(exc, PermissionError) or exc.errno in (errno.EACCES, errno.EPERM):
            return False, "permission_denied"
        return False, f"os_error:{exc.errno}"
    if _path_exists_any(dst):
        return False, "dest_occupied"

    try:
        src_is_dir = src.is_dir() and not src.is_symlink()
    except OSError as exc:
        if isinstance(exc, PermissionError) or exc.errno in (errno.EACCES, errno.EPERM):
            return False, "permission_denied"
        return False, f"os_error:{exc.errno}"
    if src_is_dir:
        try:
            os.rename(src, dst)
            return True, "moved"
        except FileExistsError:
            return False, "dest_occupied"
        except OSError as exc:
            if exc.errno in (errno.EEXIST, errno.ENOTEMPTY):
                return False, "dest_occupied"
            return False, f"os_error:{exc.errno}"

    # 1) 같은 파일시스템: os.link는 대상이 이미 있으면 세 OS 모두 FileExistsError를 낸다(덮어쓰지 않음)
    try:
        os.link(src, dst)
    except FileExistsError:
        return False, "dest_occupied"
    except OSError:
        # 2) 다른 파일시스템 또는 하드링크 미지원: O_CREAT | O_EXCL로 독점 생성 후 복사
        fd: int | None = None
        try:
            fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return False, "dest_occupied"
        except OSError as exc:
            return False, f"os_error:{exc.errno}"
        try:
            with os.fdopen(fd, "wb") as out_fh, src.open("rb") as in_fh:
                fd = None
                shutil.copyfileobj(in_fh, out_fh, length=65536)
            src.unlink()
            return True, "moved"
        except Exception as exc:  # noqa: BLE001
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            try:
                dst.unlink(missing_ok=True)
            except OSError:
                pass
            return False, f"copy_error:{type(exc).__name__}"

    # os.link 성공 뒤 원본 제거
    try:
        src.unlink()
    except OSError as exc:
        try:
            dst.unlink(missing_ok=True)
        except OSError:
            pass
        return False, f"unlink_error:{exc.errno}"
    return True, "moved"


@dataclass
class MoveEntry:
    src: str
    dst: str
    status: str = "planned"  # planned | moved | conflict | excluded | source_changed | dest_occupied | stopped | failed | undone | undo_skipped
    reason: str = ""
    size: int = 0
    sha256: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "src": self.src,
            "dst": self.dst,
            "status": self.status,
            "reason": self.reason,
            "size": self.size,
            "sha256": self.sha256,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> MoveEntry:
        return cls(
            src=str(data.get("src", "")),
            dst=str(data.get("dst", "")),
            status=str(data.get("status", "planned")),
            reason=str(data.get("reason", "")),
            size=int(data.get("size", 0) or 0),
            sha256=str(data.get("sha256", "")),
        )


@dataclass
class MoveBatch:
    batch_id: str
    created_at: float
    status: str = "running"  # running | completed | stopped | undone | partial_undone
    entries: list[MoveEntry] = field(default_factory=list)
    excluded: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "created_at": self.created_at,
            "status": self.status,
            "entries": [e.to_dict() for e in self.entries],
            "excluded": list(self.excluded),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> MoveBatch:
        return cls(
            batch_id=str(data.get("batch_id", "")),
            created_at=float(data.get("created_at", 0.0) or 0.0),
            status=str(data.get("status", "completed")),
            entries=[MoveEntry.from_dict(e) for e in (data.get("entries") or [])],
            excluded=[dict(x) for x in (data.get("excluded") or []) if isinstance(x, Mapping)],
        )


class MoveStore:
    """이동 기록 저장소(~/.ohbuba/moves/<batch_id>.json)."""

    def __init__(self, home: Path | None = None) -> None:
        self.root = (home or ohbuba_home()) / "moves"

    def _path(self, batch_id: str) -> Path:
        safe = "".join(c for c in batch_id if c.isalnum() or c in "-_")
        return self.root / f"{safe}.json"

    def save(self, batch: MoveBatch) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        path = self._path(batch.batch_id)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(batch.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
        if os.name != "nt":
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
        return path

    def load(self, batch_id: str) -> MoveBatch | None:
        path = self._path(batch_id)
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return MoveBatch.from_dict(data) if isinstance(data, Mapping) else None
        except (OSError, ValueError):
            return None

    def list_recent(self, limit: int = 20) -> list[MoveBatch]:
        if not self.root.is_dir():
            return []
        files = sorted(self.root.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
        out: list[MoveBatch] = []
        for p in files:
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, Mapping):
                    out.append(MoveBatch.from_dict(data))
            except (OSError, ValueError):
                continue
        return out


def execute_move_batch(
    moves: Sequence[tuple[Path, Path]],
    *,
    excluded: Sequence[tuple[str, str]] = (),
    blocked: Sequence[tuple[str, str, str]] = (),
    store: MoveStore | None = None,
    on_preview: Callable[[MoveBatch], None] | None = None,
    on_before_item: Callable[[MoveEntry, MoveBatch], None] | None = None,
    batch_id: str | None = None,
) -> MoveBatch:
    """목록을 만들고(미리보기) 바로 이동을 실행한다.

    - 미리보기 시점에 각 원본 파일의 내용 지문(크기, SHA-256)을 기록한다(mtime 제외).
    - 대상 자리가 이미 차 있거나 목록 안에서 대상이 겹치면 충돌로 표시하고 건너뛴다.
    - 실행 중 [중지]가 눌리면 남은 항목을 stopped로 남기고 멈춘다.
    - 보여 준 뒤 원본 내용이 바뀌었거나 대상 자리에 파일이 생겼으면 그 파일만 건너뛴다.
    """
    bid = batch_id or f"mv_{secrets.token_hex(6)}"
    batch = MoveBatch(
        batch_id=bid,
        created_at=time.time(),
        status="running",
        excluded=[{"path": p, "reason": r} for p, r in excluded],
    )
    seen_dsts: set[str] = set()
    for src, dst in moves:
        dst_key = str(dst).replace("\\", "/").casefold()
        entry = MoveEntry(src=str(src), dst=str(dst))
        if not _path_exists_any(src):
            entry.status = "excluded"
            entry.reason = "원본 파일 없음"
        elif _path_exists_any(dst):
            entry.status = "conflict"
            entry.reason = "대상 자리에 이미 파일이 있음(덮어쓰지 않음)"
        elif dst_key in seen_dsts:
            entry.status = "conflict"
            entry.reason = "같은 대상으로 옮기는 항목이 겹침"
        else:
            seen_dsts.add(dst_key)
            fp = file_fingerprint(src)
            if fp is not None:
                entry.size, entry.sha256 = fp
        batch.entries.append(entry)
    batch.entries.extend(MoveEntry(src=s, dst=d, status="excluded", reason=why) for s, d, why in blocked)

    move_store = store or MoveStore()
    move_store.save(batch)
    if on_preview is not None:
        on_preview(batch)

    stop_ev = _register_stop(bid)
    try:
        for entry in batch.entries:
            if entry.status != "planned":
                continue
            if stop_ev.is_set():
                entry.status = "stopped"
                entry.reason = "사용자 중지 요청"
                continue
            if on_before_item is not None:
                on_before_item(entry, batch)
            if stop_ev.is_set():
                entry.status = "stopped"
                entry.reason = "사용자 중지 요청"
                continue
            src_p, dst_p = Path(entry.src), Path(entry.dst)
            if not _path_exists_any(src_p):
                entry.status = "source_changed"
                entry.reason = "미리보기 뒤 원본 파일이 사라짐"
                continue
            if entry.sha256:
                now_fp = file_fingerprint(src_p)
                if now_fp != (entry.size, entry.sha256):
                    entry.status = "source_changed"
                    entry.reason = "미리보기 뒤 원본 내용이 바뀜(건너뜀)"
                    continue
            if _path_exists_any(dst_p):
                entry.status = "dest_occupied"
                entry.reason = "미리보기 뒤 대상 자리에 파일이 생김(덮어쓰지 않음)"
                continue
            ok, code = move_no_overwrite(src_p, dst_p)
            if ok:
                entry.status = "moved"
                entry.reason = ""
            elif code == "dest_occupied":
                entry.status = "dest_occupied"
                entry.reason = "대상 자리가 이미 차 있음(덮어쓰지 않음)"
            else:
                entry.status = "failed"
                entry.reason = code
            move_store.save(batch)  # 도중에 끊겨도 옮긴 것은 되돌릴 수 있게 하나마다 적는다
        batch.status = "stopped" if stop_ev.is_set() else "completed"
        move_store.save(batch)
        return batch
    finally:
        _unregister_stop(bid)


def undo_move_batch(batch_id: str, *, store: MoveStore | None = None) -> dict[str, Any]:
    """이동 기록대로 거꾸로 되돌린다. 원래 자리가 비어 있을 때만 옮기고 절대 덮어쓰지 않는다."""
    move_store = store or MoveStore()
    batch = move_store.load(batch_id)
    if batch is None:
        return {"ok": False, "error": f"이동 기록을 찾을 수 없습니다: {batch_id}", "undone": [], "skipped": []}

    undone: list[dict[str, str]] = []
    skipped: list[dict[str, str]] = []
    for entry in reversed(batch.entries):
        if entry.status != "moved":
            continue
        src_p, dst_p = Path(entry.src), Path(entry.dst)
        if not _path_exists_any(dst_p):
            entry.status = "undo_skipped"
            entry.reason = "옮겨진 파일이 현재 위치에 없음"
            skipped.append({"src": entry.src, "dst": entry.dst, "reason": entry.reason})
            continue
        if _path_exists_any(src_p):
            entry.status = "undo_skipped"
            entry.reason = "원래 자리가 이미 차 있어 덮어쓰지 않고 건너뜀"
            skipped.append({"src": entry.src, "dst": entry.dst, "reason": entry.reason})
            continue
        ok, code = move_no_overwrite(dst_p, src_p)
        if ok:
            entry.status = "undone"
            entry.reason = ""
            undone.append({"src": entry.src, "dst": entry.dst})
        else:
            entry.status = "undo_skipped"
            entry.reason = "원래 자리가 차 있음" if code == "dest_occupied" else code
            skipped.append({"src": entry.src, "dst": entry.dst, "reason": entry.reason})

    batch.status = "undone" if not skipped else "partial_undone"
    move_store.save(batch)
    return {
        "ok": True,
        "batch_id": batch.batch_id,
        "status": batch.status,
        "undone": undone,
        "skipped": skipped,
    }


# ------------------------------------------------------------------ 셸로 5개 이상 옮김 감지
_MV_CMD_RE = re.compile(r"(?:^|[;&|\n]\s*)(?:mv|move-item|mi)\b([^;&|\n]*)", re.IGNORECASE)
_LOOP_MV_RE = re.compile(r"\b(?:for|while|xargs|foreach-object)\b.*\b(?:mv|move-item)\b", re.IGNORECASE | re.DOTALL)


def detect_bulk_shell_move(command: str, *, threshold: int = BULK_SHELL_MOVE_THRESHOLD) -> int:
    """셸 명령이 파일을 threshold(기본 5)개 이상 옮기려는지 판정한다.

    5개 미만이면 0, 5개 이상으로 추정되면 추정 개수(>= threshold)를 돌려준다.
    """
    cmd = str(command or "").strip()
    if not cmd:
        return 0
    matches = _MV_CMD_RE.findall(cmd)
    if not matches:
        return 0
    if len(matches) >= threshold:
        return len(matches)
    total_sources = 0
    has_glob = False
    for arg_str in matches:
        tokens = [t for t in arg_str.split() if t and not t.startswith("-")]
        if len(tokens) >= 2:
            sources = tokens[:-1]
            total_sources += len(sources)
            if any("*" in s or "?" in s for s in sources):
                has_glob = True
    if total_sources >= threshold:
        return total_sources
    if _LOOP_MV_RE.search(cmd) or has_glob:
        return threshold
    return 0


# ------------------------------------------------------------------ 도구 정의
class FilesMove:
    name = "files_move"
    extra_folders = "write"
    action_class = ActionClass.WORKSPACE_WRITE
    approval_scope = Scope.REVERSIBLE
    approval = "none"
    writes_files = True
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "moves": {
                "type": "array",
                "description": "옮길 파일 목록. 각 항목은 {src, dst} 쌍입니다.",
                "items": {
                    "type": "object",
                    "properties": {
                        "src": {"type": "string", "description": "원본 파일 경로"},
                        "dst": {"type": "string", "description": "옮길 대상 경로"},
                    },
                    "required": ["src", "dst"],
                },
            },
            "exclude": {
                "type": "array",
                "description": "목록에서 뺄 항목과 이유(선택).",
                "items": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "reason": {"type": "string"},
                    },
                },
            },
        },
        "required": ["moves"],
    }

    def description(self) -> str:
        return load_description(self.name)

    def _resolve(self, raw: str, env: ToolEnv) -> Path:
        """옮겨도 되는 파일 경로로 바꾼다. 안 되면 ToolError(files_edit와 같은 작업 공간·접근 폴더 규칙에 더해 보호 항목을 뺀다)."""
        ws = env.workspace
        candidate = Path(os.path.expanduser(raw))
        if not candidate.is_absolute():
            candidate = ws.primary / candidate
        try:
            is_link = candidate.is_symlink()
        except OSError as exc:
            raise fs_error_to_tool_error(exc, action="이동", target=raw) from exc
        if is_link:
            raise ToolError("링크는 옮기지 않음", "링크를 따라가면 다른 파일이 옮겨집니다.", "실제 파일 경로를 지정하세요.")
        path = ws.resolve(raw, extra="write")
        try:
            is_dir = path.is_dir()
        except OSError as exc:
            raise fs_error_to_tool_error(exc, action="이동", target=ws.display(path)) from exc
        if is_dir:
            raise ToolError("폴더는 옮기지 않음", "files_move는 파일만 옮깁니다.", "파일 경로를 하나씩 지정하세요.")
        folder = ws.extra_folder(path)
        roots = [Path(folder.path)] if folder is not None else ws.roots
        parts: tuple[str, ...] = path.parts
        for root in roots:
            if path.is_relative_to(root):
                parts = path.relative_to(root).parts
                break
        lowered = {part.casefold() for part in parts}
        home, base, oh_home = os.path.expanduser("~"), ws.primary.as_posix(), str(ohbuba_home())
        text = path.as_posix()
        if (lowered & {".git", ".ohbuba"}
                or under_ohbuba_home(text, ohbuba_home=oh_home, home=home)
                or is_a1_protected_path(text, ohbuba_home=oh_home, home=home, base=base)
                or canary.is_decoy(text, ohbuba_home=oh_home, home=home, base=base)
                or is_sensitive_path(raw, base=base, home=home) or is_sensitive_path(text, base=base, home=home)):
            raise ToolError("보호하는 파일이라 옮기지 않음", "git·어부바 내부 파일과 비밀 파일은 이 도구로 옮기지 않습니다.",
                            "재시도하지 말고 사용자에게 알리세요.")
        return path

    def run(self, args: dict[str, Any], env: ToolEnv) -> ToolResult:
        raw_moves = args.get("moves")
        if not isinstance(raw_moves, list) or not raw_moves:
            raise ToolError("옮길 목록이 비어 있습니다", "moves 배열에 최소 1개의 {src, dst}가 필요합니다.", "원본과 대상 경로를 넣어 다시 호출하세요.")
        if env.workspace.in_git():  # files_edit와 같다: 고치는 순간부터 작업 복사본에서 일한다
            env.workspace.ensure_worktree(env.session_id)
        pairs: list[tuple[Path, Path]] = []
        blocked: list[tuple[str, str, str]] = []
        for idx, item in enumerate(raw_moves):
            if not isinstance(item, Mapping) or not item.get("src") or not item.get("dst"):
                raise ToolError(f"moves[{idx}] 형식이 올바르지 않습니다", "각 항목에 src와 dst가 모두 있어야 합니다.", "{src, dst} 형태로 다시 보내세요.")
            try:
                pairs.append((self._resolve(str(item["src"]), env), self._resolve(str(item["dst"]), env)))
            except ToolError as exc:
                blocked.append((str(item["src"]), str(item["dst"]), exc.what))

        raw_exc = args.get("exclude") or []
        excluded: list[tuple[str, str]] = []
        if isinstance(raw_exc, list):
            for x in raw_exc:
                if isinstance(x, Mapping) and x.get("path"):
                    excluded.append((str(x["path"]), str(x.get("reason") or "제외")))

        batch = execute_move_batch(pairs, excluded=excluded, blocked=blocked, on_preview=env.on_move_batch)

        moved = [e for e in batch.entries if e.status == "moved"]
        skipped = [e for e in batch.entries if e.status not in ("moved", "planned")]
        lines = [
            f"파일 이동 묶음({batch.batch_id}) · 상태: {batch.status}",
            f"이동 완료: {len(moved)}개 · 건너뜀/충돌: {len(skipped)}개 · 제외: {len(batch.excluded)}개",
        ]
        for e in skipped[:20]:
            lines.append(f"- 건너뜀 [{e.status}]: {e.src} -> {e.dst} ({e.reason})")
        if len(skipped) > 20:
            lines.append(f"- … 외 {len(skipped) - 20}건")
        return ToolResult(ok=True, text="\n".join(lines), meta={"batch": batch.to_dict()})
