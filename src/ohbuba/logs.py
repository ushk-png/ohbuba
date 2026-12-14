"""서비스 로그: 크기를 제한해 돌려 쓰고(기본 파일당 5MB, 3개), 비밀 값과 접속 토큰은 가려서 쓴다."""

from __future__ import annotations

import io
import logging
import logging.handlers
import os
import re
import threading
from pathlib import Path

from ohbuba.safety.secrets import redact

MAX_BYTES = 5 * 1024 * 1024
BACKUPS = 3
_TOKEN = re.compile(r"(token=)[A-Za-z0-9_\-]+")


def mask(line: str) -> str:
    """비밀 값 모양과 일회용 접속 토큰, 홈 경로를 가린다."""
    home = str(Path.home())
    return _TOKEN.sub(r"\1****", redact(line)).replace(home, "~")


class _Handler(logging.handlers.RotatingFileHandler):
    def _open(self):  # 새로 만들어지는 파일도 소유자만 읽게
        stream = super()._open()
        try:
            os.chmod(self.baseFilename, 0o600)
        except OSError:
            pass
        return stream


class LogStream(io.TextIOBase):
    """stdout/stderr 대신 쓰는 스트림. 한 줄이 끝날 때마다 가려서 파일에 적는다."""

    def __init__(self, path: Path, max_bytes: int = MAX_BYTES, backups: int = BACKUPS) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
        self.path = path
        self._logger = logging.Logger(f"ohbuba.log.{id(self)}")
        self._handler = _Handler(path, maxBytes=max_bytes, backupCount=backups, encoding="utf-8")
        self._handler.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%Y-%m-%d %H:%M:%S"))
        self._logger.addHandler(self._handler)
        self._buffer = ""
        self._lock = threading.Lock()

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:
        with self._lock:
            self._buffer += text
            *lines, self._buffer = self._buffer.split("\n")
            for line in lines:
                if line.strip():
                    self._logger.warning(mask(line))
        return len(text)

    def flush(self) -> None:
        with self._lock:
            if self._buffer.strip():
                self._logger.warning(mask(self._buffer))
            self._buffer = ""
            self._handler.flush()

    def close(self) -> None:
        self.flush()
        self._handler.close()
        super().close()

