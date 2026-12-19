"""상태·설정 파일을 소유자만 읽는 권한(600)으로 통째로 바꿔 쓴다(점검 A 중간 #5·#6).

임시 파일 이름은 매번 무작위라 두 스레드가 같은 파일을 써도 서로의 임시 파일을 지우지 않는다.
디스크에 내린 뒤 바꿔 끼우므로 쓰다가 멈춰도 이전 파일이 남고, 실패하면 임시 파일을 지운다.
Windows에서는 다른 스레드의 바꿔 끼우기나 백신 검사가 대상을 잠깐 쥐고 있으면 `PermissionError`가 나서 잠깐 뒤 다시 한다.
"""

from __future__ import annotations

import json
import os
import secrets
import time
from pathlib import Path

from ohbuba.safety.secrets import redact


def append_jsonl(path: Path, row: dict, *, keep_lines: int, max_bytes: int = 1_000_000) -> None:
    """JSONL 기록에 한 줄을 덧붙인다(비밀은 가리고, 소유자만 읽게). 파일이 max_bytes를 넘으면 마지막 keep_lines줄만
    원자적으로 남긴다. 한도 재검토 기록과 말 명령 기록이 같이 쓴다(점검 A 낮음 7-23)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(redact(json.dumps(row, ensure_ascii=False, sort_keys=True)) + "\n")
    if os.name != "nt":
        os.chmod(path, 0o600)
    if path.stat().st_size > max_bytes:
        lines = path.read_text(encoding="utf-8").splitlines()[-keep_lines:]
        write_private(path, "\n".join(lines) + "\n")


def write_private(path: Path, data: bytes | str) -> None:
    if isinstance(data, str):
        data = data.encode("utf-8")
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        _replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _replace(tmp: Path, path: Path) -> None:
    for _ in range(50 if os.name == "nt" else 0):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.02)
    os.replace(tmp, path)
