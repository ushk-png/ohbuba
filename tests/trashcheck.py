"""2F-27 시험 도우미: 어부바 휴지통에 들어간 파일 확인."""

from __future__ import annotations

from pathlib import Path

from ohbuba.config import ohbuba_home
from ohbuba.safety.trash import OhbubaTrash


def trash_entries():
    return OhbubaTrash(ohbuba_home()).list_entries()


def in_trash(name: str) -> bool:
    """원래 경로의 파일 이름이 name인 항목이 휴지통에 있고 내용이 남아 있는가."""
    return any(Path(e.original_path).name == name and Path(e.trash_path).is_file() for e in trash_entries())


def trash_count() -> int:
    return len(trash_entries())
