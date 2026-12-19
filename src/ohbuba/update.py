"""`ohbuba update`(2F-6a H1): 사용자가 터미널에서 직접 실행하는 업데이트.

- 현재 버전과 패키지 저장소(PyPI)의 최신 버전을 보여 주고, 새 버전이 있으면 [y/N]으로 묻는다. `y`일 때만 설치한다.
- 확인을 건너뛰는 옵션, 저장소 주소나 패키지 이름을 바꾸는 옵션은 없다. 패키지 이름은 `ohbuba`로 고정한다.
- 입력이 터미널(TTY)이 아니면 아무것도 하지 않는다(모델의 셸, 예약 작업, 웹, Telegram에서 실행되는 것을 막는다).
  채널 명령이나 모델 도구로 노출하지 않는다. 모델의 셸에서는 `ohbuba` 명령 자체가 보호 항목이다.
- 개발용 설치(편집 가능 설치 또는 OHBUBA_DEV)는 설치하지 않고 git으로 업데이트하라고 안내한다.
- 설치 뒤 서버나 서비스를 자동으로 다시 시작하지 않고 안내만 한다.
- 네트워크 접속은 최신 버전 확인(fetch_latest_version)과 설치(pip_install) 두 곳뿐이다. 시험은 두 함수를 가짜로 넣는다.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TextIO

from ohbuba.proctree import communicate_bounded, group_kwargs
from ohbuba.safety.secrets import redact

PACKAGE = "ohbuba"
PYPI_URL = "https://pypi.org/pypi/ohbuba/json"
FETCH_TIMEOUT_SEC = 15
INSTALL_TIMEOUT_SEC = 600
_VERSION = re.compile(r"^[0-9][0-9A-Za-z.+!-]{0,40}$")
NOT_TTY = "`ohbuba update`는 터미널에서 직접 실행하세요. 입력이 터미널이 아니어서 아무것도 하지 않았습니다."
DEV_NOTE = "개발용 설치로 보입니다. 설치하지 않았습니다. 개발용 설치는 git으로 업데이트하세요(예: `git pull`)."
RESTART = "설치를 마쳤습니다. 실행 중인 OhBuba(웹, Telegram, 서비스)는 자동으로 다시 시작하지 않았습니다. 다시 시작해야 새 버전이 적용됩니다."
SERVICE_RESTART = "macOS 서비스로 돌리고 있다면 `ohbuba service restart`로 서비스를 다시 시작하세요."


def current_version() -> str:
    try:
        from importlib.metadata import version

        return version(PACKAGE)
    except Exception:
        from ohbuba import __version__

        return __version__


def fetch_latest_version() -> str:
    """패키지 저장소(PyPI)의 최신 버전. 실패하면 예외."""
    import urllib.request

    with urllib.request.urlopen(PYPI_URL, timeout=FETCH_TIMEOUT_SEC) as resp:  # noqa: S310 - 고정된 https 주소
        data = json.loads(resp.read(2_000_000).decode("utf-8"))
    return str(data["info"]["version"])


def _editable() -> bool:
    try:
        from importlib.metadata import distribution

        text = distribution(PACKAGE).read_text("direct_url.json")
    except Exception:
        return False
    try:
        return bool((json.loads(text or "{}").get("dir_info") or {}).get("editable"))
    except ValueError:
        return False


def detect_install_kind() -> str:
    """"dev"(편집 가능 설치나 OHBUBA_DEV), "pipx"(pipx가 만든 환경), "pip"(그 밖)."""
    if os.environ.get("OHBUBA_DEV") or _editable():
        return "dev"
    parts = [p.lower() for p in Path(sys.prefix).parts]
    if any("pipx" in p for p in parts) and "venvs" in parts:
        return "pipx"
    return "pip"


def install_command(kind: str, version: str) -> list[str]:
    if kind == "pipx":
        return ["pipx", "upgrade", PACKAGE]
    return [sys.executable, "-m", "pip", "install", "--upgrade", f"{PACKAGE}=={version}"]


def pip_install(package: str, version: str, kind: str) -> tuple[int, str]:
    """실제 설치(지금 실행 중인 같은 파이썬 환경, pipx면 pipx 업그레이드). (종료 코드, 오류 출력)."""
    if package != PACKAGE:
        return 2, "패키지 이름이 다릅니다"
    try:
        proc = subprocess.Popen(install_command(kind, version), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, **group_kwargs())
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, f"{type(exc).__name__}: {exc}"
    done = communicate_bounded(proc, INSTALL_TIMEOUT_SEC)  # 멈추면 자손까지 끝내고 짧게만 정리를 기다린다
    if done is None:
        return 1, f"설치가 {INSTALL_TIMEOUT_SEC}초 안에 끝나지 않아 중단했습니다."
    normal, problem = (data.decode("utf-8", errors="replace") for data in done)
    return proc.returncode, problem or normal


def _service_installed() -> bool:
    if sys.platform != "darwin":
        return False
    try:
        from ohbuba import service

        with open(os.devnull, "w", encoding="utf-8") as sink:  # 닫지 않던 핸들(점검 A 낮음 7-24)
            return service.Service(sink).installed()
    except Exception:
        return False


def _key(version: str) -> tuple:
    """간단한 버전 비교 키. 숫자 마디(끝의 0은 무시: 0.1 == 0.1.0)를 먼저 비교하고, 같으면 꼬리가 붙은 쪽
    (0.1.0rc1, 0.1.0.dev1 같은 사전 배포)을 정식보다 낮게 본다. 애매하면 낮게 보아 설치를 권하지 않는다."""
    m = re.match(r"^(\d+(?:\.\d+)*)(.*)$", version)
    if not m:
        return ((), 0, version)
    release = [int(n) for n in m.group(1).split(".")]
    while release and release[-1] == 0:
        release.pop()
    return (tuple(release), 0 if m.group(2) else 1, m.group(2))


def _first_line(text: str) -> str:
    for line in str(text or "").splitlines():
        if line.strip():
            return redact(line.strip())[:200]
    return "알 수 없는 오류"


def run_update(out: TextIO, inp: TextIO, *, fetch_latest: Callable[[], str] | None = None,
               installer: Callable[[str, str, str], tuple[int, str]] | None = None,
               current_version: Callable[[], str] | None = None, install_kind: Callable[[], str] | None = None,
               service_installed: Callable[[], bool] | None = None) -> int:
    fetch = fetch_latest or fetch_latest_version
    install = installer or pip_install
    read_version = current_version or globals()["current_version"]
    kind_of = install_kind or detect_install_kind
    has_service = service_installed or _service_installed
    isatty = getattr(inp, "isatty", None)
    if not (callable(isatty) and isatty()):
        out.write(NOT_TTY + "\n")
        return 2
    current = read_version()
    out.write(f"현재 버전: {current}\n")
    kind = kind_of()
    if kind == "dev":
        out.write(DEV_NOTE + "\n")
        return 0
    try:
        latest = str(fetch()).strip()
    except Exception as exc:
        out.write(f"최신 버전을 확인하지 못했습니다({type(exc).__name__}). 설치하지 않았습니다.\n")
        return 1
    if not _VERSION.match(latest):
        out.write("저장소가 알 수 없는 형식의 버전을 알려 왔습니다. 설치하지 않았습니다.\n")
        return 1
    out.write(f"최신 버전: {latest}\n")
    if _key(latest) <= _key(current):
        out.write("이미 최신 버전입니다.\n")
        return 0
    out.write(f"현재 {current} → 새 {latest}을 설치합니다. 계속할까요? [y/N] ")
    out.flush()
    answer = (inp.readline() or "").strip().lower()
    if answer not in ("y", "yes"):
        out.write("\n설치하지 않았습니다.\n")
        return 0
    code, detail = install(PACKAGE, latest, kind)
    if code != 0:
        out.write(f"설치 실패: {_first_line(detail)}\n")
        out.write(f"현재 버전: {read_version()}\n")
        out.write("설치가 중간에 실패해 지금 환경이 바뀌었을 수 있습니다. `ohbuba --help`가 동작하는지 확인하세요.\n")
        return 1
    out.write(RESTART + "\n")
    if has_service():
        out.write(SERVICE_RESTART + "\n")
    return 0
