"""macOS 백그라운드 서비스(사용자 계정 LaunchAgent). 관리자 권한이 필요 없다.

`ohbuba service install | start | stop | restart | status | logs | uninstall`
로그인 때 자동 시작은 기본 꺼짐이다(`install --autostart`로 켠다). 로그는 `~/.ohbuba/logs/`에 5MB씩 3개를 돌려 쓰고,
비밀 값과 접속 토큰은 가려서 쓴다. 현재 접속 주소는 `status`가 보여 준다(소유자 전용 파일에서 읽고, 한 번 쓰면 사라진다).
"""

from __future__ import annotations

import argparse
import os
import plistlib
import re
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import TextIO

from ohbuba.config import ohbuba_home
from ohbuba.restart import ENV_SERVICE, service_label

KEYCHAIN_NOTE = ("처음 한 번 macOS가 키체인 접근 허용을 묻는 창을 띄울 수 있습니다. 봇 토큰을 안전하게 저장하려는 것이니 "
                 "'항상 허용'을 고르세요(Mac 로그인 암호는 사용자가 직접 입력합니다).")
Runner = Callable[[list[str]], tuple[int, str]]


def _run(cmd: list[str]) -> tuple[int, str]:
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    try:
        text, _ = proc.communicate(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
        text, _ = proc.communicate()
    return proc.returncode, (text or "").strip()


def logs_dir() -> Path:
    return ohbuba_home() / "logs"


def log_file() -> Path:
    return logs_dir() / "ohbuba.log"


def login_file() -> Path:
    return ohbuba_home() / "web-login.url"


class Service:
    def __init__(self, out: TextIO, *, runner: Runner = _run, agents_dir: Path | None = None, label: str | None = None,
                 uid: int | None = None, python: str | None = None, sleep: Callable[[float], None] = time.sleep) -> None:
        self.out = out
        self.run = runner
        self.label = label or service_label()
        self.agents_dir = agents_dir or Path.home() / "Library" / "LaunchAgents"
        self.uid = os.getuid() if uid is None else uid
        self.python = python or sys.executable
        self.sleep = sleep

    # ------------------------------------------------------------ 경로와 상태
    @property
    def plist(self) -> Path:
        return self.agents_dir / f"{self.label}.plist"

    @property
    def target(self) -> str:
        return f"gui/{self.uid}/{self.label}"

    def say(self, text: str) -> None:
        self.out.write(text + "\n")

    def installed(self) -> bool:
        return self.plist.exists()

    def state(self) -> tuple[bool, str | None, str | None]:
        """(올라와 있나, 상태, pid)."""
        code, text = self.run(["launchctl", "print", self.target])
        if code != 0:
            return False, None, None
        state = re.search(r"^\s*state = (\S+)", text, re.M)
        pid = re.search(r"^\s*pid = (\d+)", text, re.M)
        return True, state.group(1) if state else None, pid.group(1) if pid else None

    def _launchctl(self, *args: str) -> tuple[int, str]:
        return self.run(["launchctl", *args])

    # ------------------------------------------------------------ 명령
    def install(self, workspace: Path | None, port: int | None, lan: bool, autostart: bool) -> int:
        ws = (workspace or Path.cwd()).resolve()
        if ws == Path.home().resolve() or ws == Path(ws.anchor):
            self.say("작업 공간으로 쓸 수 없는 폴더입니다(홈 폴더나 루트). 프로젝트 폴더로 이동하거나 --workspace로 지정하세요.")
            return 2
        args = [self.python, "-m", "ohbuba", "web", "--workspace", str(ws)]
        if port is not None:
            args += ["--port", str(port)]
        if lan:
            args.append("--lan")
        args += ["--log-file", str(log_file())]
        env = {ENV_SERVICE: "1", "OHBUBA_PERSIST_SESSIONS": "1", "OHBUBA_LOGIN_FILE": str(login_file()),
               "PYTHONUNBUFFERED": "1", "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "OHBUBA_SERVICE_LABEL": self.label}
        if os.environ.get("OHBUBA_HOME"):
            env["OHBUBA_HOME"] = os.environ["OHBUBA_HOME"]
        data = {
            "Label": self.label, "ProgramArguments": args, "WorkingDirectory": str(ws),
            "RunAtLoad": bool(autostart), "KeepAlive": False, "EnvironmentVariables": env,
            "StandardOutPath": str(logs_dir() / "launchd.log"), "StandardErrorPath": str(logs_dir() / "launchd.log"),
            "ProcessType": "Interactive",
            "ThrottleInterval": 2,  # 기본 10초면 restart가 그만큼 늦게 시작된다
        }
        blob = plistlib.dumps(data)
        if self.installed():
            if self.plist.read_bytes() == blob:
                self.say("이미 같은 설정으로 설치되어 있습니다.")
                return 0
            if self.state()[0]:
                self.say("실행 중인 서비스의 설정은 바꿀 수 없습니다. `ohbuba service uninstall` 뒤에 다시 install 하세요.")
                return 2
        self.agents_dir.mkdir(parents=True, exist_ok=True)
        logs_dir().mkdir(parents=True, exist_ok=True)
        tmp = self.plist.with_name(self.plist.name + ".tmp")
        tmp.write_bytes(blob)
        os.replace(tmp, self.plist)
        self.say(f"설치했습니다: {self.plist.name} (작업 공간: {ws.name})")
        self.say("로그인 때 자동 시작: " + ("켜짐" if autostart else "꺼짐(켜려면 --autostart로 다시 install)"))
        self.say(KEYCHAIN_NOTE)
        self.say("시작: ohbuba service start")
        return 0

    def start(self) -> int:
        if not self.installed():
            self.say("설치되어 있지 않습니다. 먼저 `ohbuba service install`을 실행하세요.")
            return 2
        loaded, state, _ = self.state()
        if loaded and state == "running":
            self.say("이미 실행 중입니다. 코드를 고쳤다면 `ohbuba service restart`를 쓰세요.")
            return 0
        if not loaded:
            code, text = self._launchctl("bootstrap", f"gui/{self.uid}", str(self.plist))
            if code != 0:
                self.say(f"시작하지 못했습니다: {text}")
                return 1
        self._launchctl("kickstart", self.target)
        return self._wait_running("시작")

    def stop(self) -> int:
        loaded, _, _ = self.state()
        if not loaded:
            self.say("실행 중이 아닙니다.")
            return 0
        code, text = self._launchctl("bootout", self.target)
        if code != 0:
            self.say(f"멈추지 못했습니다: {text}")
            return 1
        for _ in range(40):  # bootout은 바로 돌아오지만 프로세스가 내려가는 데 잠깐 걸린다
            if not self.state()[0]:
                break
            self.sleep(0.25)
        self.say("멈췄습니다.")
        return 0

    def restart(self) -> int:
        if not self.installed():
            self.say("설치되어 있지 않습니다. 먼저 `ohbuba service install`을 실행하세요.")
            return 2
        loaded, _, _ = self.state()
        if not loaded:
            return self.start()
        code, text = self._launchctl("kickstart", "-k", self.target)
        if code != 0:
            self.say(f"다시 시작하지 못했습니다: {text}")
            return 1
        return self._wait_running("다시 시작")

    def _wait_running(self, what: str) -> int:
        for _ in range(40):
            _, state, pid = self.state()
            if state == "running" and pid:
                self.say(f"{what}했습니다(pid {pid}). 접속 주소는 `ohbuba service status`에서 확인하세요.")
                return 0
            self.sleep(0.25)
        self.say(f"{what} 요청은 보냈지만 실행 중으로 확인하지 못했습니다. `ohbuba service logs`를 확인하세요.")
        return 1

    def status(self) -> int:
        if not self.installed():
            self.say("설치되어 있지 않습니다.")
            return 0
        loaded, state, pid = self.state()
        data = plistlib.loads(self.plist.read_bytes())
        self.say(f"설치됨: {self.plist.name}")
        self.say("상태: " + (f"{state or '알 수 없음'}" + (f" (pid {pid})" if pid else "") if loaded else "멈춤"))
        self.say("로그인 때 자동 시작: " + ("켜짐" if data.get("RunAtLoad") else "꺼짐"))
        self.say(f"로그: {log_file()}")
        url = _read_login()
        if loaded and url:
            self.say(f"접속 주소: {url}")
        elif loaded:
            self.say("접속 주소: 이미 로그인한 브라우저로 http://127.0.0.1:8765/ 를 여세요(포트는 로그 참고). "
                     "새 브라우저는 `ohbuba service restart`로 새 주소를 받으세요.")
        return 0

    def logs(self, lines: int, follow: bool) -> int:
        path = log_file()
        if not path.exists():
            self.say("아직 로그가 없습니다.")
            return 0
        text = path.read_text(encoding="utf-8", errors="replace").splitlines()
        for line in text[-lines:]:
            self.say(line)
        if follow:
            self.out.flush()
            pos = path.stat().st_size
            try:
                while True:
                    self.sleep(1.0)
                    size = path.stat().st_size if path.exists() else 0
                    if size < pos:
                        pos = 0  # 돌려 쓰기로 새 파일이 됨
                    if size > pos:
                        with path.open("rb") as f:
                            f.seek(pos)
                            self.out.write(f.read().decode("utf-8", errors="replace"))
                            self.out.flush()
                            pos = f.tell()
            except KeyboardInterrupt:
                pass
        return 0

    def uninstall(self) -> int:
        self.stop()
        removed = []
        if self.plist.exists():
            self.plist.unlink()
            removed.append(self.plist.name)
        for pattern in ("ohbuba.log*", "launchd.log"):
            for f in logs_dir().glob(pattern) if logs_dir().is_dir() else []:
                f.unlink(missing_ok=True)
                removed.append(f.name)
        for f in (login_file(), ohbuba_home() / "web-sessions.json"):
            if f.exists():
                f.unlink()
                removed.append(f.name)
        try:
            logs_dir().rmdir()
        except OSError:
            pass
        self.say("지웠습니다: " + (", ".join(removed) if removed else "없음"))
        self.say("설정, 대화 기록, 로그인 정보(~/.ohbuba/)는 그대로 둡니다.")
        return 0


def _read_login() -> str | None:
    try:
        return login_file().read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def add_arguments(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest="service_command", required=True)
    install = sub.add_parser("install", help="LaunchAgent를 설치합니다(시작은 하지 않음)")
    install.add_argument("--workspace", type=Path, default=None, help="읽기 범위(기본: 현재 폴더)")
    install.add_argument("--port", type=int, default=None)
    install.add_argument("--lan", action="store_true")
    install.add_argument("--autostart", action="store_true", help="로그인할 때 자동으로 시작(기본 꺼짐)")
    for name, text in (("start", "시작"), ("stop", "멈춤"), ("restart", "다시 시작(코드를 고친 뒤 반영)"),
                       ("status", "상태와 접속 주소"), ("uninstall", "서비스와 서비스 로그를 지움")):
        sub.add_parser(name, help=text)
    logs = sub.add_parser("logs", help="로그 보기")
    logs.add_argument("-n", "--lines", type=int, default=100)
    logs.add_argument("-f", "--follow", action="store_true")


def run_service(args: argparse.Namespace, out: TextIO) -> int:
    if sys.platform != "darwin":
        out.write("`ohbuba service`는 macOS에서만 지원합니다. 다른 OS에서는 `ohbuba web`을 직접 실행하세요.\n")
        return 2
    svc = Service(out)
    cmd = args.service_command
    if cmd == "install":
        return svc.install(args.workspace, args.port, args.lan, args.autostart)
    if cmd == "logs":
        return svc.logs(args.lines, args.follow)
    return getattr(svc, cmd)()
