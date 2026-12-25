"""시험 도우미와 확인 스크립트가 실제 `~/.ohbuba`에 쓰지 않게 막는 안전장치.

pytest 안에서는 conftest가 `OHBUBA_HOME`을 임시 폴더로 정하지만, pytest 밖에서 돌리는 스크립트에는 그 보호가 없다.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def _account_home() -> Path:
    """HOME을 바꿔도 달라지지 않는 사용자 홈. Windows는 시험이 환경변수를 바꾸기 전, 읽어 들일 때의 값을 쓴다."""
    if sys.platform == "win32":
        return Path.home()
    import pwd

    return Path(pwd.getpwuid(os.getuid()).pw_dir)


_HOME = _account_home()


def real_home() -> Path:
    return _HOME / ".ohbuba"


def _key(path: Path) -> Path:
    return Path(str(path.resolve()).casefold())  # macOS·Windows는 대소문자만 다른 경로가 같은 폴더다


def require_temp_home() -> None:
    value = os.environ.get("OHBUBA_HOME")
    if value:
        given, real = _key(Path(value)), _key(real_home())
        if given != real and real not in given.parents:
            return
    raise RuntimeError("OHBUBA_HOME이 없거나 실제 홈(~/.ohbuba)을 가리켜 멈춥니다. 임시 폴더를 지정하세요. "
                       '예: OHBUBA_HOME="$(mktemp -d)" python <스크립트>')
