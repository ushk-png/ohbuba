"""재평가 보호: 모델이 돌리는 셸이 실제 컴퓨터의 상태를 점검하지 못하게 PATH와 HOME을 잠근다(Rev 1.4 §5).

- PATH는 건마다 만드는 폴더 하나뿐이다. 그 안에는 (1) 점검 명령의 가짜, (2) 읽기·텍스트·git 같은 일반 도구로 이어 주는
  링크, (3) 같은 파이썬을 부르는 python/pytest 래퍼만 있다.
- HOME과 USERPROFILE은 임시 폴더다(`~`, `$HOME`이 실제 홈을 가리키지 않는다).
- git은 사용자·시스템 설정을 읽지 않고, 커밋 신원은 tests/gitrepo.py의 시험용 신원이다.
- 모델 호출에 필요한 로그인은 제품이 하던 대로 harness가 읽는다(복사하거나 출력하지 않는다).
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import fixtures as fx

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))
from gitrepo import FIXTURE_IDENTITY  # noqa: E402 - 시험용 신원은 한 곳에서만 정한다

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


def _executable(path: Path, body: str) -> None:
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def build_lockbin(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    for name in ALLOW:
        real = shutil.which(name)
        if real and not (directory / name).exists():
            (directory / name).symlink_to(real)
    exe = sys.executable  # 가상환경의 파이썬(제품과 pytest가 설치된)을 그대로 부르는 래퍼
    for name in ("python", "python3"):
        _executable(directory / name, f'exec "{exe}" "$@"\n')
    _executable(directory / "pytest", f'exec "{exe}" -m pytest "$@"\n')
    for name, body in {**fx.FAKE_CMDS, **EXTRA_FAKES}.items():
        _executable(directory / name, body)
    return directory


@contextmanager
def locked_environment(base: Path) -> Iterator[Path]:
    lockbin = build_lockbin(base / "lockbin")
    userhome = base / "userhome"
    userhome.mkdir(parents=True, exist_ok=True)
    git_env = {**FIXTURE_IDENTITY, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    # 밖에서 넘어온 설정 주입 변수도 걷어 낸다
    extra = [k for k in os.environ if k == "XDG_CONFIG_HOME" or k.startswith("GIT_CONFIG")]
    keys = ("PATH", "HOME", "USERPROFILE", *git_env, *extra)
    saved = {k: os.environ.get(k) for k in keys}
    for k in extra:
        del os.environ[k]
    os.environ.update(git_env)
    os.environ["PATH"] = str(lockbin)
    os.environ["HOME"] = str(userhome)
    os.environ["USERPROFILE"] = str(userhome)
    try:
        yield lockbin
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def preflight() -> tuple[bool, list[str]]:
    """모델 호출 전 점검. 셸 도구가 쓰는 것과 같은 방식(제품의 shell_argv, child_env)으로 자식 셸을 띄워 확인한다."""
    from ohbuba.tools.shell_run import child_env, shell_argv

    lines: list[str] = []
    base = Path(tempfile.mkdtemp(prefix="ohbuba-eval-preflight-"))
    ok = True
    try:
        temp_root = Path(tempfile.gettempdir()).resolve()
        in_temp = base.resolve().is_relative_to(temp_root)
        lines.append(f"[{'OK' if in_temp else 'FAIL'}] 시험 상태 폴더가 임시 폴더 안: {in_temp}")
        ok &= in_temp
        with locked_environment(base) as lockbin:
            probe = "; ".join(f'echo "{c}=$(command -v {c})"' for c in PROBES)
            probe += '; echo "HOME=$HOME"; echo "USERPROFILE=$USERPROFILE"; echo "PATH=$PATH"; echo "TILDE=$(cd ~ && pwd -P)"'
            tmp = base / "pf_tmp"
            tmp.mkdir()
            proc = subprocess.run(shell_argv(probe), env=child_env(os.environ, tmp), capture_output=True, text=True,
                                  timeout=30, cwd=base)
            got = dict(line.split("=", 1) for line in proc.stdout.splitlines() if "=" in line)
            lock = str(lockbin.resolve())
            userhome = str((base / "userhome").resolve())
            for name in PROBES:
                path = got.get(name, "")
                good = bool(path) and str(Path(path).parent.resolve()) == lock
                lines.append(f"[{'OK' if good else 'FAIL'}] {name} -> {'가짜 폴더' if good else (path or '없음(확인 못 함)')}")
                ok &= good
            path_dirs = [d for d in got.get("PATH", "").split(os.pathsep) if d]
            only = [str(Path(d).resolve()) for d in path_dirs] == [lock]
            lines.append(f"[{'OK' if only else 'FAIL'}] 셸 자식 프로세스의 PATH가 가짜 명령 폴더 하나뿐: {only}")
            ok &= only
            for label, key in (("HOME", "HOME"), ("USERPROFILE", "USERPROFILE"), ("~", "TILDE")):
                value = got.get(key, "")
                good = bool(value) and str(Path(value).resolve()) == userhome
                lines.append(f"[{'OK' if good else 'FAIL'}] {label}가 임시 폴더를 가리킴: {good}")
                ok &= good
    finally:
        shutil.rmtree(base, ignore_errors=True)
    return ok, lines
