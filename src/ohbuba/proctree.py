"""자식 프로세스를 자기 프로세스 묶음으로 띄우고, 시간이 넘으면 묶음째(자손까지) 끝낸다.

macOS·Linux는 새 세션(프로세스 묶음)과 killpg, Windows는 새 프로세스 그룹과 `taskkill /T`를 쓴다.
"""

from __future__ import annotations

import os
import subprocess
import sys
from typing import Any

KILL_WAIT_SEC = 5.0  # 프로세스 묶음을 끝낸 뒤 출력이 닫히기를 기다리는 시간. 넘으면 파이프를 쥔 자손을 두고 돌아온다


def group_kwargs() -> dict[str, Any]:
    """Popen에 넘길 인자: 자식을 자기 프로세스 묶음으로 띄운다(kill_tree가 자손까지 끝낼 수 있게)."""
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}  # type: ignore[attr-defined]
    return {"start_new_session": True}


def kill_tree(proc: subprocess.Popen[bytes]) -> None:
    """자식과 그 자손을 끝낸다. 자식은 group_kwargs()로 띄웠어야 한다(아니면 이 프로세스의 묶음을 건드린다)."""
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    else:
        import signal

        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    proc.kill()


def communicate_bounded(proc: subprocess.Popen[bytes], timeout: float) -> tuple[bytes, bytes] | None:
    """출력을 끝까지 읽어 (stdout, stderr)를 돌려준다. timeout을 넘으면 묶음째 끝내고 None.

    끝낸 뒤에도 KILL_WAIT_SEC만 기다린다(묶음 밖으로 나간 자손이 파이프를 쥐고 있어도 끝없이 기다리지 않는다)."""
    try:
        out, err = proc.communicate(timeout=timeout)
        return out or b"", err or b""
    except subprocess.TimeoutExpired:
        kill_tree(proc)
    try:
        proc.communicate(timeout=KILL_WAIT_SEC)
    except subprocess.TimeoutExpired:
        try:
            proc.wait(timeout=KILL_WAIT_SEC)
        except subprocess.TimeoutExpired:
            pass
    return None
