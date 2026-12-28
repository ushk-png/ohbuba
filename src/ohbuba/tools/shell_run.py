"""shell_run: 테스트 실행처럼 보기로 안 되는 일에만 쓰는 셸 실행.

macOS와 Linux는 bash/zsh, Windows는 PowerShell. 1단계는 샌드박스 없이 내 컴퓨터에서 직접 돈다.
비밀 환경변수는 자식 프로세스에 넘기지 않고, 임시 폴더는 작업 공간 안(.ohbuba/tmp)으로 돌린다.
"""

from __future__ import annotations

import os
import re
import selectors
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ohbuba.errors import ToolError
from ohbuba.proctree import KILL_WAIT_SEC
from ohbuba.proctree import kill_tree as _kill_tree
from ohbuba.restart import ENV_DEV, ENV_SERVICE
from ohbuba.safety.actions import ActionClass
from ohbuba.safety.scope import Scope
from ohbuba.tools.base import ToolEnv, ToolResult, load_description
from ohbuba.tools.truncate import truncate_shell_output

SECRET_MARKERS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "PASSPHRASE")
# 이름을 `_`로 나눈 조각이 이것과 똑같으면 비밀로 본다(점검 A S10). 조각 비교라 git 작성자 정보 변수, PWD·OLDPWD, PATH는 남는다
SECRET_PARTS = frozenset({"CREDENTIAL", "CREDENTIALS", "AUTH", "PAT", "PASSWD"})
# 비밀 표식에 걸려도 넘기는 이름: ssh-agent·gpg-agent 연결(빼면 ssh-agent로 하는 git push가 깨진다. 뺄지는 사용자 결정)
KEEP_NAMES = frozenset({"SSH_AUTH_SOCK", "GPG_AGENT_INFO"})
_GIT_CONFIG_GROUP = re.compile(r"GIT_CONFIG_(COUNT|KEY_\d+|VALUE_\d+)")
_URL_PASSWORD = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*://[^\s/@:]*:[^\s/@]+@")  # scheme://user:pass@host
HARD_OUTPUT_CAP = 100_000  # 실패한 명령의 출력은 자르지 않지만, 메모리를 지키는 마지막 안전 한도
READ_CAP_BYTES = 8 * 1024 * 1024  # 읽는 동안의 출력 상한(8MiB). 넘으면 프로세스 묶음을 끝낸다(결과는 위 글자 수로 자른다)
_CHUNK = 64 * 1024


def is_secret_name(name: str) -> bool:
    upper = name.upper()
    if upper in KEEP_NAMES:
        return False
    return upper == "XAI_API_KEY" or any(marker in upper for marker in SECRET_MARKERS) \
        or any(part in SECRET_PARTS for part in upper.split("_"))


def has_url_password(value: str) -> bool:
    """값에 비밀번호가 든 주소(scheme://user:pass@host)가 있는가. 예: DATABASE_URL, 프록시 주소."""
    return "://" in value and _URL_PASSWORD.search(value) is not None


OWN_PREFIX = "OHBUBA_"  # 어부바 자신의 설정 변수(A2 4.1.4: 실행하는 명령에 넘기지 않는다)


def clean_env(base: Mapping[str, str]) -> dict[str, str]:
    """어부바가 실행하는 명령에 넘길 깨끗한 환경(A2 4.1.4).

    빼는 것: 이름에 키·토큰·비밀번호·비밀을 뜻하는 낱말이 든 변수, 값에 비밀번호가 든 주소, 어부바 자신의 설정 변수(OHBUBA_*).
    PATH, HOME 같은 변수는 넘긴다. git의 GIT_CONFIG_COUNT·KEY_n·VALUE_n은 한 묶음이라 하나라도 빠지면 모두 뺀다
    (KEY_n만 빠지고 COUNT가 남으면 셸의 git이 전부 실패한다)."""
    env = {k: v for k, v in base.items()
           if not is_secret_name(k) and not has_url_password(v) and not k.upper().startswith(OWN_PREFIX)
           and k not in (ENV_DEV, ENV_SERVICE)}
    group = [k for k in base if _GIT_CONFIG_GROUP.fullmatch(k.upper())]
    if any(k not in env for k in group):
        for k in group:
            env.pop(k, None)
    return env


def child_env(base: Mapping[str, str], tmp_dir: Path) -> dict[str, str]:
    """비밀 환경변수와 어부바 설정·재시작용 환경변수를 뺀 자식 프로세스 환경. TMPDIR/TEMP/TMP는 작업 공간 안 임시 폴더."""
    env = clean_env(base)
    for name in ("TMPDIR", "TEMP", "TMP"):
        env[name] = str(tmp_dir)
    env["PYTHONUTF8"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"  # 바이트코드 캐시를 작업 복사본에 남기지 않는다
    return env


# Windows 차이: PowerShell의 -Command는 마지막 외부 명령이 실패하면 그 종료 코드 대신 1을 돌려준다.
# 실제 종료 코드를 모델이 알 수 있도록, 명령 뒤에서 $LASTEXITCODE를 그대로 넘긴다.
WINDOWS_EXIT_TAIL = "\n$__ok = $?\nif ($LASTEXITCODE) { exit $LASTEXITCODE }\nif (-not $__ok) { exit 1 }"
# Windows 차이: PowerShell은 파이프로 내보내는 글자를 콘솔 코드 페이지(한국어 Windows면 cp949)로 쓰는데, 결과는 UTF-8로 푼다.
# 명령 앞에서 출력 인코딩을 UTF-8로 맞춘다(콘솔이 없어 바꿀 수 없으면 그대로 둔다).
WINDOWS_UTF8_HEAD = "try { [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false) } catch { }\n"


def shell_argv(command: str) -> list[str]:
    if sys.platform == "win32":
        exe = shutil.which("pwsh") or shutil.which("powershell") or "powershell"
        return [exe, "-NoProfile", "-NonInteractive", "-Command", WINDOWS_UTF8_HEAD + command + WINDOWS_EXIT_TAIL]
    shell = os.path.basename(os.environ.get("SHELL", ""))
    exe = shutil.which(shell) if shell in ("bash", "zsh") else None
    return [exe or shutil.which("bash") or "sh", "-c", command]


def _collect(proc: subprocess.Popen[bytes], fd: int, timeout: float) -> tuple[bytes, bool, bool, bool]:
    """출력을 읽는다. 돌려주는 값: (출력, 시간 초과, 출력 상한 초과, 종료 대기 시간 초과).

    시간 초과나 상한 초과면 프로세스 묶음을 끝내고, 그 뒤로는 KILL_WAIT_SEC만 출력이 닫히기를 기다린다
    (묶음 밖으로 나간 자손이 파이프를 쥐고 있어도 끝없이 기다리지 않는다). fd는 출력 파이프의 읽는 쪽이다."""
    if sys.platform == "win32":
        return _collect_thread(proc, fd, timeout)
    os.set_blocking(fd, False)
    buf = bytearray()
    timed_out = capped = abandoned = False
    deadline = time.monotonic() + timeout
    kill_deadline: float | None = None
    try:
        with selectors.DefaultSelector() as sel:
            sel.register(fd, selectors.EVENT_READ)
            while True:
                now = time.monotonic()
                if kill_deadline is None and now >= deadline:
                    timed_out = True
                    _kill_tree(proc)
                    kill_deadline = now + KILL_WAIT_SEC
                if kill_deadline is not None and now >= kill_deadline:
                    abandoned = True
                    break
                if not sel.select((kill_deadline or deadline) - now):
                    continue
                try:
                    data = os.read(fd, _CHUNK)
                except BlockingIOError:
                    continue
                if not data:
                    break
                buf += data
                if len(buf) > READ_CAP_BYTES:
                    capped = True
                    _kill_tree(proc)
                    break
    finally:  # 예외가 나도 닫는다. 상한 초과나 포기면 남은 출력은 버린다(파이프를 쥔 자손은 쓰기에서 끝난다)
        os.close(fd)
    abandoned = _reap(proc) or abandoned
    return bytes(buf), timed_out, capped, abandoned


def _collect_thread(proc: subprocess.Popen[bytes], fd: int, timeout: float) -> tuple[bytes, bool, bool, bool]:
    """Windows: 파이프는 select로 기다릴 수 없어 읽는 스레드를 둔다. 끝나지 않는 읽기는 깨울 수 없으므로
    종료 대기 시간이 넘으면 그 스레드(데몬)를 두고 돌아온다. 파이프는 자손이 끝날 때 그 스레드가 닫는다."""
    buf = bytearray()
    over = threading.Event()
    lock = threading.Lock()

    def pump() -> None:
        try:
            while True:
                data = os.read(fd, _CHUNK)
                if not data:
                    break
                with lock:
                    if over.is_set():
                        continue  # 상한을 넘은 뒤로는 버린다
                    buf.extend(data)
                    if len(buf) > READ_CAP_BYTES:
                        over.set()
        except OSError:
            pass
        finally:
            os.close(fd)

    reader = threading.Thread(target=pump, daemon=True, name="ohbuba-shell-read")
    reader.start()
    timed_out = False
    deadline = time.monotonic() + timeout
    while reader.is_alive() and not over.is_set():
        if time.monotonic() >= deadline:
            timed_out = True
            break
        reader.join(0.05)
    capped = over.is_set()
    if timed_out or capped:
        _kill_tree(proc)
        reader.join(KILL_WAIT_SEC)
    abandoned = reader.is_alive()
    abandoned = _reap(proc) or abandoned
    with lock:
        return bytes(buf), timed_out, capped, abandoned


def _reap(proc: subprocess.Popen[bytes]) -> bool:
    """셸 프로세스의 끝을 짧게 기다린다. 끝나지 않으면 한 번 더 끝내고 True(종료 대기 시간 초과)."""
    try:
        proc.wait(timeout=KILL_WAIT_SEC)
        return False
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        return True


def _decode(data: bytes) -> str:
    return data.decode("utf-8", errors="replace").replace("\r\n", "\n")


class ShellRun:
    name = "shell_run"
    action_class = ActionClass.WORKSPACE_WRITE
    approval_scope = Scope.REVERSIBLE
    shell_command_param = "command"
    external_source = True
    writes_files = True
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "command": {"type": "string"},
            "timeout_sec": {"type": "integer", "minimum": 1},
        },
        "required": ["command"],
    }

    def description(self) -> str:
        return load_description(self.name)

    def run(self, args: dict[str, Any], env: ToolEnv) -> ToolResult:
        command = args["command"]
        if not command.strip():
            raise ToolError("명령이 비어 있음", "command가 빈 문자열입니다.", "실행할 명령을 지정하세요.")
        limits = env.limits
        timeout = min(args.get("timeout_sec", limits.shell_timeout_sec), limits.shell_timeout_max_sec)
        cwd = env.workspace.primary
        tmp_dir = cwd / ".ohbuba" / "tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)

        kwargs: dict[str, Any] = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        read_fd, write_fd = os.pipe()  # 출력 파이프를 직접 만들어 읽는 동안 크기와 시간을 잰다
        try:
            proc = subprocess.Popen(
                shell_argv(command), cwd=cwd, env=child_env(os.environ, tmp_dir),
                stdin=subprocess.DEVNULL, stdout=write_fd, stderr=subprocess.STDOUT, **kwargs,
            )
        except OSError as exc:
            os.close(read_fd)
            raise ToolError("셸을 시작하지 못함", f"{type(exc).__name__}", "재시도하지 말고 사용자에게 알리세요.") from exc
        finally:
            os.close(write_fd)  # 쓰는 쪽은 자식만 가진다(그래야 자식이 끝나면 읽기가 끝난다)
        out, timed_out, capped, abandoned = _collect(proc, read_fd, timeout)
        wait_note = (f"\n종료 대기 시간 초과: 명령을 끝낸 뒤 {KILL_WAIT_SEC:g}초 안에 출력이 닫히지 않아(출력을 쥔 자손 "
                     "프로세스가 남았을 수 있음) 더 기다리지 않았습니다.") if abandoned else ""
        if capped:
            text = _decode(out)[-HARD_OUTPUT_CAP:]
            return ToolResult(
                False,
                f"출력 상한 초과로 종료: 출력이 {READ_CAP_BYTES}바이트를 넘어 명령을 중단했습니다.\n"
                f"중단 전까지의 출력(마지막 {HARD_OUTPUT_CAP}글자까지):\n{text}{wait_note}\n"
                "다음: 출력을 파일로 보내거나(예: > out.txt) 필요한 부분만 거르는 명령으로 다시 호출하세요.",
                keep_full=True,
            )
        if timed_out:
            text = _decode(out)[-HARD_OUTPUT_CAP:]
            return ToolResult(
                False,
                f"시간 초과: {timeout}초 안에 끝나지 않아 명령을 중단했습니다.\n"
                f"중단 전까지의 출력:\n{text}{wait_note}\n"
                "다음: 더 짧게 끝나는 명령으로 나누거나 timeout_sec을 늘려 다시 호출하세요. "
                "같은 명령을 그대로 반복하지 마세요.",
                keep_full=True,
                meta={"timed_out": True},  # 영수증(2F-4 D1)이 "시간 초과, 실제 변경 여부는 알 수 없음"으로 센다
            )
        text = _decode(out)
        note = ""
        if len(text) > HARD_OUTPUT_CAP:
            note = f"\n…[출력이 {len(text)}글자라 마지막 {HARD_OUTPUT_CAP}글자만 보임]"
            text = text[-HARD_OUTPUT_CAP:]
        if proc.returncode == 0:
            # 출력 자르기(2F-24): 성공한 긴 출력은 앞 40줄 + 끝 60줄을 보이고 셸용 잘림 안내를 붙인다
            cut = truncate_shell_output(f"{text}{note}", max_chars=limits.output_max_chars,
                                        max_lines=limits.output_max_lines)
            if cut.truncated:
                return ToolResult(True, f"종료 코드 0\n{cut.text}", truncated=True)
            return ToolResult(True, f"종료 코드 0\n{text}{note}")
        # 실패한 명령의 출력은 자르지 않는다
        return ToolResult(False, f"종료 코드 {proc.returncode}(실패)\n{text}{note}", keep_full=True)
