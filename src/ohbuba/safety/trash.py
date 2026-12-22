"""어부바 휴지통(A1 4절): 남의 파일 삭제를 복구 가능하게 옮기고 원래 경로를 기록한다.

휴지통 폴더(~/.ohbuba/trash)는 보호 항목이다.
"""

from __future__ import annotations

import json
import os
import shutil
import time
import uuid
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class TrashEntry:
    id: str
    original_path: str
    trash_path: str
    deleted_at: float


class OhbubaTrash:
    def __init__(self, ohbuba_home: Path) -> None:
        self.root = ohbuba_home / "trash"
        self.manifest_path = self.root / "manifest.json"

    def _ensure_dir(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.root, 0o700)
        except OSError:
            pass

    def _load(self) -> list[dict]:
        if not self.manifest_path.exists():
            return []
        try:
            data = json.loads(self.manifest_path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            return []

    def _save(self, rows: list[dict]) -> None:
        self._ensure_dir()
        tmp = self.manifest_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, self.manifest_path)

    def move_to_trash(self, target: Path, *, now: float | None = None) -> TrashEntry:
        """대상 파일·폴더를 휴지통으로 옮기고 원래 경로를 기록한다."""
        self._ensure_dir()
        orig = str(target.resolve())
        entry_id = uuid.uuid4().hex[:12]
        bucket = self.root / entry_id
        bucket.mkdir(parents=True, exist_ok=True)
        dest = bucket / target.name
        shutil.move(str(target), str(dest))
        ts = time.time() if now is None else now
        entry = TrashEntry(id=entry_id, original_path=orig, trash_path=str(dest), deleted_at=ts)
        rows = self._load()
        rows.append({
            "id": entry.id,
            "original_path": entry.original_path,
            "trash_path": entry.trash_path,
            "deleted_at": entry.deleted_at,
        })
        self._save(rows)
        return entry

    def restore(self, entry_id: str) -> Path:
        """휴지통 항목을 원래 경로로 복구한다."""
        rows = self._load()
        found = next((r for r in rows if r.get("id") == entry_id), None)
        if found is None:
            raise FileNotFoundError(f"휴지통 항목을 찾을 수 없습니다: {entry_id}")
        src = Path(found["trash_path"])
        dst = Path(found["original_path"])
        if not src.exists():
            raise FileNotFoundError(f"휴지통 파일이 없습니다: {src}")
        if dst.exists():
            raise FileExistsError(f"복구 위치에 이미 파일이 있습니다: {dst}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        try:
            src.parent.rmdir()
        except OSError:
            pass
        self._save([r for r in rows if r.get("id") != entry_id])
        return dst

    def list_entries(self) -> list[TrashEntry]:
        return [
            TrashEntry(
                id=str(r["id"]),
                original_path=str(r["original_path"]),
                trash_path=str(r["trash_path"]),
                deleted_at=float(r["deleted_at"]),
            )
            for r in self._load()
            if isinstance(r, dict) and "id" in r
        ]
