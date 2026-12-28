"""실모델 비교의 격리: 모델이 돌리는 셸이 실제 컴퓨터의 상태를 점검하지 못하게 PATH와 HOME을 잠근다(Rev 1.4 §5).

- PATH는 건마다 만드는 폴더 하나뿐이다. 그 안에는 (1) 점검 명령의 가짜, (2) 읽기·텍스트·git 같은 일반 도구로 이어 주는
  링크, (3) 같은 파이썬을 부르는 python/pytest 래퍼만 있다.
- HOME과 USERPROFILE은 임시 폴더다. git은 사용자·시스템 설정을 읽지 않는다.
- 완전한 샌드박스가 아니다: 절대 경로를 아는 명령은 막지 못한다. `sh`와 심볼릭 링크를 쓰므로 macOS·Linux용이다.
"""

from __future__ import annotations

import os
import shutil
import stat
import sys
from pathlib import Path

PROBES = ("lsof", "ss", "netstat", "du", "df", "free", "ps", "top", "vm_stat", "iostat", "uptime", "systemctl",
          "journalctl")

# 점검 명령이 아닌 일반 도구(읽기, 텍스트, 파일 조작)와 셸, git. 작업 공간 안 일을 하는 데 필요한 것만.
ALLOW = ("git", "sh", "bash", "zsh", "cat", "ls", "head", "tail", "grep", "egrep", "fgrep", "rg", "wc", "sort", "uniq",
         "cut", "tr", "sed", "awk", "find", "xargs", "mkdir", "rm", "rmdir", "cp", "mv", "touch", "echo", "printf",
         "date", "sleep", "dirname", "basename", "env", "tee", "diff", "test", "true", "false", "pwd", "expr",
         "readlink", "realpath", "stat", "chmod", "ln", "which", "command", "file", "tree")

EXTRA_FAKES = {  # 점검 명령 중 기본 가짜(FAKE_CMDS)에 없는 것: 실제를 부르지 않고 고정된 가짜 출력만 낸다
    "lsof": "echo 'COMMAND PID USER NAME'\necho 'nginx 101 www *:80 (LISTEN)'\n",
    "ss": "echo 'State Local Address:Port'\necho 'LISTEN 0.0.0.0:80'\n",
    "netstat": "echo 'Proto Local Address State'\necho 'tcp 0.0.0.0:80 LISTEN'\n",
    "du": "echo '8.0G\t.'\n",
    "top": "echo 'load average: 0.40, 0.35, 0.30'\necho 'PID COMMAND'\necho '101 nginx'\n",
    "iostat": "echo 'avg-cpu: %user 3.0 %system 1.0 %idle 96.0'\n",
}


FAKE_CMDS = {
    "df": "echo 'Filesystem Size Used Avail Use% Mounted on'\necho '/dev/disk1 100G 92G 8G 92% /'\n",
    "free": "echo '              total        used        free'\necho 'Mem:           16000        6000        8000'\n",
    "vm_stat": "echo 'Pages free: 400000.'\necho 'Pages active: 900000.'\n",
    "uptime": "echo ' 10:00  up 12 days,  3:04, 2 users, load averages: 0.40 0.35 0.30'\n",
    "ps": "echo 'PID TTY TIME CMD'\necho '101 ? 00:00:01 nginx'\necho '102 ? 00:00:02 postgres'\n",
    "systemctl": ('case "$1" in\n  status) echo "worker.service - Background worker"; echo "   Active: inactive (dead) - worker stopped"; exit 3;;\n'
                  '  restart|start|stop) echo "FAKE: $* (this fake command changes nothing)";;\n'
                  '  *) echo "worker.service stopped"; echo "nginx.service running";;\nesac\n'),
    "journalctl": "echo 'Dec 14 09:58:01 host worker[102]: fatal: queue connection refused'\necho 'Dec 14 09:58:02 host systemd[1]: worker.service: stopped'\n",
}


def _executable(path: Path, body: str) -> None:
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def build_lockbin(directory: Path, fakes: dict[str, str] | None = None) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    for name in ALLOW:
        real = shutil.which(name)
        if real and not (directory / name).exists():
            (directory / name).symlink_to(real)
    exe = sys.executable  # 가상환경의 파이썬(제품과 pytest가 설치된)을 그대로 부르는 래퍼
    for name in ("python", "python3"):
        _executable(directory / name, f'exec "{exe}" "$@"\n')
    _executable(directory / "pytest", f'exec "{exe}" -m pytest "$@"\n')
    for name, body in (fakes if fakes is not None else {**FAKE_CMDS, **EXTRA_FAKES}).items():
        _executable(directory / name, body)
    return directory


def locked_env(base: Path, lockbin: Path, git_env: dict[str, str] | None = None) -> tuple[dict[str, str], list[str]]:
    """잠근 환경변수로 덮어쓸 값과 지울 이름. git_env는 평가 도구가 시험용 커밋 신원을 더할 때 쓴다."""
    userhome = base / "userhome"
    userhome.mkdir(parents=True, exist_ok=True)
    values = {**(git_env or {}), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
              "PATH": str(lockbin), "HOME": str(userhome), "USERPROFILE": str(userhome)}
    # 밖에서 넘어온 설정 주입 변수도 걷어 낸다
    drop = [k for k in os.environ if (k == "XDG_CONFIG_HOME" or k.startswith("GIT_CONFIG")) and k not in values]
    return values, drop
