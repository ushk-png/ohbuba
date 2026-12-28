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
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))
from gitrepo import FIXTURE_IDENTITY  # noqa: E402 - 시험용 신원은 한 곳에서만 정한다
from ohbuba.compare import lockdown as core  # noqa: E402 - 격리는 제품의 것 한 벌을 쓴다
from ohbuba.compare.lockdown import ALLOW, EXTRA_FAKES, FAKE_CMDS, PROBES  # noqa: E402,F401


def build_lockbin(directory: Path) -> Path:
    return core.build_lockbin(directory, {**FAKE_CMDS, **EXTRA_FAKES})


@contextmanager
def locked_environment(base: Path) -> Iterator[Path]:
    lockbin = build_lockbin(base / "lockbin")
    values, drop = core.locked_env(base, lockbin, FIXTURE_IDENTITY)
    saved = {k: os.environ.get(k) for k in (*values, *drop)}
    for k in drop:
        del os.environ[k]
    os.environ.update(values)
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
