"""저장 이름 정리와 업로드 폴더 위치."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from ohbuba.config import ohbuba_home

_BAD = re.compile(r'[\x00-\x1f\x7f/\\:*?"<>|]')
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
MAX_NAME = 80
SIDECAR = ".extracted.txt"


def uploads_root() -> Path:
    return ohbuba_home() / "uploads"


def is_upload_path(path: Path) -> bool:
    try:
        path.resolve().relative_to(uploads_root().resolve())
    except (ValueError, OSError):
        return False
    return True


def is_other_session_upload(path: Path, session_id: str) -> bool:
    """첨부 보관 폴더 안이지만 이 대화의 세션 폴더(`uploads/<session_id>/`) 밖인가. 보관 폴더 자체도 밖이다."""
    if not is_upload_path(path):
        return False
    try:
        path.resolve().relative_to((uploads_root() / session_id).resolve())
    except (ValueError, OSError):
        return True
    return not session_id


def clean_name(raw: str) -> str:
    """경로 구분자와 제어 문자를 빼고 길이를 줄인다. 원래 이름은 표시용으로만 쓴다."""
    name = raw.replace("\\", "/").rsplit("/", 1)[-1]  # 경로 부분 제거(`../` 포함)
    name = _BAD.sub("_", name).strip(" .")
    while ".." in name:
        name = name.replace("..", ".")
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    if stem.lower() in _RESERVED:
        stem = "_" + stem
    keep = max(1, MAX_NAME - len(ext) - 1)
    stem = stem[:keep]
    out = f"{stem}.{ext}" if ext else stem
    return out or "file"


def extension(name: str) -> str:
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def content_hash8(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:8]


def label_of_stored(path: Path) -> str:
    """저장된 파일(또는 추출 글자 파일)의 표시 이름: `<해시8>-이름[.extracted.txt]` → 이름."""
    name = path.name
    if name.endswith(SIDECAR):
        name = name[: -len(SIDECAR)]
    return name.split("-", 1)[1] if "-" in name else name
