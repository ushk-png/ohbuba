"""실행 중인 OhBuba 서버 포트 공유(2F-28). 어부바를 여러 개 띄워도 서로의 서버를 막는다.

각 서버는 포트를 묶은 뒤 자기 항목을 `<상태 폴더>/safety/ports/<프로세스 번호>-<포트>.json`에 따로 쓴다
(서버마다 파일이 달라 잠금이 필요 없고, 임시 파일에 쓴 뒤 바꿔 끼운다). 정상 종료하면 자기 파일을 지운다.
이 폴더는 safety/ 아래라 보호 항목이다(모델의 파일·셸 도구로 읽기·쓰기·삭제 불가). 서버 코드만 쓴다.

읽다가 무엇이든 이상하면(폴더를 못 읽음, 깨진 항목) None을 돌려주고, 부르는 쪽은 +19 범위 전체를 막는다.
낡은 항목은 프로세스가 확실히 죽었을 때만 지운다. 확인할 수 없으면(Windows 등) 남겨서 계속 막는다.
"""

from __future__ import annotations

import json
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path


def ports_dir(home: Path) -> Path:
    return home / "safety" / "ports"


def publish(home: Path, port: int) -> Path | None:
    """이 프로세스의 서버 항목을 쓴다. 쓰지 못하면 None(다른 어부바가 이 포트를 못 볼 수 있다)."""
    from ohbuba.fileio import write_private

    path = ports_dir(home) / f"{os.getpid()}-{port}.json"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        write_private(path, json.dumps({"pid": os.getpid(), "port": port, "started": time.time()}))
    except OSError:
        return None
    return path


def withdraw(path: Path | None) -> None:
    if path is not None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass  # 지우지 못하면 남아서 계속 막는다(막는 쪽으로만 틀린다)


def _entry(path: Path) -> tuple[int, int]:
    data = json.loads(path.read_text(encoding="utf-8"))
    pid, port = data["pid"], data["port"]
    for v in (pid, port):
        if isinstance(v, bool) or not isinstance(v, int):
            raise ValueError("항목 값이 정수가 아님")
    if pid <= 0 or not 0 < port < 65536:
        raise ValueError("항목 값이 범위 밖")
    return pid, port


def shared_ports(home: Path) -> set[int] | None:
    """폴더의 모든 서버 포트. 폴더가 없으면 빈 집합, 읽다가 오류가 나면 None(넓게 막으라는 뜻)."""
    folder = ports_dir(home)
    ports: set[int] = set()
    try:
        if not folder.exists():
            return ports
        for path in folder.iterdir():
            if path.suffix != ".json":
                continue  # 쓰는 중인 임시 파일(.이름.json.xxxx.tmp)
            try:
                ports.add(_entry(path)[1])
            except FileNotFoundError:
                continue  # 목록을 읽은 뒤 정상 종료로 지워진 항목
    except Exception:
        return None
    return ports


def pid_dead(pid: int) -> bool:
    """프로세스가 확실히 없을 때만 True. Windows에서는 os.kill(pid, 0)이 프로세스를 끝내므로 확인하지 않는다."""
    if sys.platform == "win32" or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        return False  # 권한 없음 등: 살아 있을 수 있다
    return False


def prune_stale(home: Path, *, dead: Callable[[int], bool] | None = None) -> int:
    """비정상 종료로 남은 항목 중 프로세스가 확실히 죽은 것만 지운다(서버 시작 때). 지운 수."""
    dead = dead or pid_dead
    removed = 0
    try:
        paths = list(ports_dir(home).glob("*.json"))
    except OSError:
        return 0
    for path in paths:
        try:
            pid, _ = _entry(path)
        except Exception:
            continue  # 깨진 항목은 남긴다(읽는 쪽이 넓게 막는다)
        if pid != os.getpid() and dead(pid):
            withdraw(path)
            removed += 1
    return removed
