"""재시작 약속(M1이 정하고 M2의 [재시작] 버튼이 부른다).

`restart_mode()`: 지금 이 프로세스를 누가 다시 켜 줄 수 있는가.
  - "dev"     `ohbuba dev`가 감시 중. 요청 파일을 남기면 바로 다시 시작한다.
  - "service" macOS LaunchAgent로 실행 중. `launchctl kickstart -k`로 다시 시작한다.
  - "none"    그냥 `ohbuba web`/`run`. 스스로 다시 켤 수 없으므로 사용자가 직접 다시 실행해야 한다.
`request_restart()`는 요청만 하고 곧바로 돌아온다(응답을 보낸 뒤 프로세스가 내려간다). 화면은 다시 연결될 때까지
기다려야 한다. 돌려주는 값은 `RestartResult(mode, ok, message)`이다.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from ohbuba.config import ohbuba_home

ENV_DEV = "OHBUBA_DEV"
ENV_SERVICE = "OHBUBA_SERVICE"
ENV_LABEL = "OHBUBA_SERVICE_LABEL"
DEFAULT_LABEL = "com.ohbuba.agent"


@dataclass(frozen=True)
class RestartResult:
    mode: str
    ok: bool
    message: str


def request_file() -> Path:
    return ohbuba_home() / "restart.request"


def service_label() -> str:
    return os.environ.get(ENV_LABEL) or DEFAULT_LABEL


def restart_mode() -> str:
    if os.environ.get(ENV_DEV):
        return "dev"
    if os.environ.get(ENV_SERVICE) and sys.platform == "darwin":
        return "service"
    return "none"


def request_restart() -> RestartResult:
    mode = restart_mode()
    if mode == "dev":
        path = request_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(time.time()), encoding="utf-8")
        return RestartResult(mode, True, "다시 시작을 요청했습니다. 잠시 뒤 화면이 다시 연결됩니다.")
    if mode == "service":
        target = f"gui/{os.getuid()}/{service_label()}"
        try:  # 이 프로세스도 내려가므로 떨어져서 실행하고 기다리지 않는다
            subprocess.Popen(["launchctl", "kickstart", "-k", target], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError as exc:
            return RestartResult(mode, False, f"다시 시작하지 못했습니다: {exc.strerror or exc}")
        return RestartResult(mode, True, "다시 시작을 요청했습니다. 잠시 뒤 화면이 다시 연결됩니다.")
    return RestartResult(mode, False, "이 실행은 스스로 다시 켤 수 없습니다. 터미널에서 ohbuba를 다시 실행하세요. "
                                      "(고쳐서 바로 반영하려면 `ohbuba dev`나 `ohbuba service`로 실행)")
