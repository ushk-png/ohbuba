"""shell_run: 테스트 실행처럼 보기로 안 되는 일에만 쓰는 셸 실행.

macOS와 Linux는 bash/zsh, Windows는 PowerShell. 1단계는 샌드박스 없이 내 컴퓨터에서 직접 돈다.
비밀 환경변수는 자식 프로세스에 넘기지 않고, 임시 폴더는 작업 공간 안(.ohbuba/tmp)으로 돌린다.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ohbuba.errors import ToolError
from ohbuba.safety.actions import ActionClass
from ohbuba.safety.scope import Scope
from ohbuba.tools.base import ToolEnv, ToolResult, load_description

SECRET_MARKERS = ("KEY", "TOKEN", "SECRET", "PASSWORD")
HARD_OUTPUT_CAP = 100_000  # 실패한 명령의 출력은 자르지 않지만, 메모리를 지키는 마지막 안전 한도


def is_secret_name(name: str) -> bool:
    upper = name.upper()
    return upper == "XAI_API_KEY" or any(marker in upper for marker in SECRET_MARKERS)


def child_env(base: Mapping[str, str], tmp_dir: Path) -> dict[str, str]:
    """비밀 환경변수를 뺀 자식 프로세스 환경. TMPDIR/TEMP/TMP는 작업 공간 안 임시 폴더."""
    env = {k: v for k, v in base.items() if not is_secret_name(k)}
    for name in ("TMPDIR", "TEMP", "TMP"):
        env[name] = str(tmp_dir)
    env["PYTHONUTF8"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"  # 바이트코드 캐시를 작업 복사본에 남기지 않는다
    return env


# Windows 차이: PowerShell의 -Command는 마지막 외부 명령이 실패하면 그 종료 코드 대신 1을 돌려준다.
# 실제 종료 코드를 모델이 알 수 있도록, 명령 뒤에서 $LASTEXITCODE를 그대로 넘긴다.
WINDOWS_EXIT_TAIL = "\n$__ok = $?\nif ($LASTEXITCODE) { exit $LASTEXITCODE }\nif (-not $__ok) { exit 1 }"


def shell_argv(command: str) -> list[str]:
    if sys.platform == "win32":
        exe = shutil.which("pwsh") or shutil.which("powershell") or "powershell"
        return [exe, "-NoProfile", "-NonInteractive", "-Command", command + WINDOWS_EXIT_TAIL]
    shell = os.path.basename(os.environ.get("SHELL", ""))
    exe = shutil.which(shell) if shell in ("bash", "zsh") else None
    return [exe or shutil.which("bash") or "sh", "-c", command]


def _kill_tree(proc: subprocess.Popen[bytes]) -> None:
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    else:
        import signal

        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    proc.kill()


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
        try:
            proc = subprocess.Popen(
                shell_argv(command), cwd=cwd, env=child_env(os.environ, tmp_dir),
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **kwargs,
            )
        except OSError as exc:
            raise ToolError("셸을 시작하지 못함", f"{type(exc).__name__}", "재시도하지 말고 사용자에게 알리세요.") from exc
        try:
            out, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            out, _ = proc.communicate()
            text = _decode(out)[-HARD_OUTPUT_CAP:]
            return ToolResult(
                False,
                f"시간 초과: {timeout}초 안에 끝나지 않아 명령을 중단했습니다.\n"
                f"중단 전까지의 출력:\n{text}\n"
                "다음: 더 짧게 끝나는 명령으로 나누거나 timeout_sec을 늘려 다시 호출하세요. "
                "같은 명령을 그대로 반복하지 마세요.",
                keep_full=True,
            )
        text = _decode(out)
        note = ""
        if len(text) > HARD_OUTPUT_CAP:
            note = f"\n…[출력이 {len(text)}글자라 마지막 {HARD_OUTPUT_CAP}글자만 보임]"
            text = text[-HARD_OUTPUT_CAP:]
        if proc.returncode == 0:
            return ToolResult(True, f"종료 코드 0\n{text}{note}")
        # 실패한 명령의 출력은 자르지 않는다
        return ToolResult(False, f"종료 코드 {proc.returncode}(실패)\n{text}{note}", keep_full=True)
