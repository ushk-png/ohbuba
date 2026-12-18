"""상태·설정 파일을 소유자만 읽는 권한(600)으로 통째로 바꿔 쓴다(점검 A 중간 #5·#6).

임시 파일 이름은 매번 무작위라 두 스레드가 같은 파일을 써도 서로의 임시 파일을 지우지 않는다.
디스크에 내린 뒤 바꿔 끼우므로 쓰다가 멈춰도 이전 파일이 남고, 실패하면 임시 파일을 지운다.
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path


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
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
