"""telegram_send_file: 작업 공간의 결과 파일 하나를 폰(Telegram)으로 보낸다. 텔레그램 전용 대화에만 있는 도구다.

설정 channels.telegram.outbound = "card"이고 channels.telegram.send_files = true일 때만 동작하고, 보낼 때마다 승인 카드가 뜬다.
비밀 경로, 비밀처럼 보이는 글이 든 텍스트 파일, 미끼 문자열, 정한 형식 밖, 10MB 초과는 카드를 띄우지 않고 거부한다.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ohbuba.config import ohbuba_home
from ohbuba.errors import ToolError
from ohbuba.safety import canary
from ohbuba.safety.actions import ActionClass, ActionPreview
from ohbuba.safety.paths import is_sensitive_path
from ohbuba.safety.secrets import redact
from ohbuba.tools.base import ToolEnv, ToolResult, load_description

MAX_BYTES = 10 * 1024 * 1024
TEXT_KINDS = ("txt", "md", "csv")
KINDS = (*TEXT_KINDS, "pdf", "docx", "xlsx", "png", "jpg")
SERVER_NOTE = "텔레그램 서버를 거칩니다."


class TelegramSendFile:
    name = "telegram_send_file"
    action_class = ActionClass.OUTBOUND
    approval = "each"  # 보낼 때마다 카드
    path_params = ("path",)
    parameters: dict[str, Any] = {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}

    def __init__(self, sender: Callable[[], Callable[[str, bytes], None] | None]) -> None:
        self._sender = sender
        self._shown: dict[str, str] = {}  # 카드에 보인 파일의 해시(승인 뒤 내용이 바뀌면 보내지 않는다)

    def description(self) -> str:
        return load_description(self.name)

    def _read(self, args: dict[str, Any], env: ToolEnv) -> tuple[Path, bytes, str]:
        raw = str(args.get("path", ""))
        path = env.workspace.resolve(raw)  # 작업 공간 밖과 밖을 가리키는 링크는 거절
        kind = path.suffix.lower().lstrip(".")
        if is_sensitive_path(raw, base=env.workspace.primary.as_posix(), home=os.path.expanduser("~")) \
                or is_sensitive_path(path.as_posix(), home=os.path.expanduser("~")):
            raise _refused("비밀 경로의 파일입니다.")
        if kind not in KINDS:
            raise _refused(f"보낼 수 있는 형식은 {', '.join(KINDS)}입니다.")
        if not path.is_file():
            raise _refused("그 파일이 없습니다.")
        if path.stat().st_size > MAX_BYTES:
            raise _refused("10MB를 넘습니다.")
        data = path.read_bytes()
        if kind in TEXT_KINDS:
            text = data.decode("utf-8", errors="replace")
            if redact(text) != text or canary.contains(text, ohbuba_home()):
                raise _refused("키·토큰·비밀번호처럼 보이는 글이 들어 있습니다.")
        return path, data, kind

    def phone_precheck(self, args: dict[str, Any], env: ToolEnv, *, phone: bool, limits: Any) -> str | None:
        """카드를 띄우기 전에 보는 조건. 보낼 수 없으면 이유, 보낼 수 있으면 None."""
        if not phone:
            return "텔레그램에서 시킨 작업에서만 씁니다."
        if limits.outbound != "card" or not limits.send_files:
            return "파일 보내기가 꺼져 있습니다(이 컴퓨터의 설정에서 켭니다)."
        try:
            self._read(args, env)
        except ToolError as exc:
            return exc.why
        return None

    def preview(self, args: dict[str, Any], env: ToolEnv) -> ActionPreview:
        path, data, kind = self._read(args, env)
        shown = env.workspace.display(path)
        self._shown[path.as_posix()] = hashlib.sha256(data).hexdigest()
        checked = "비밀처럼 보이는 글 없음" if kind in TEXT_KINDS else "글 파일이 아니라 내용을 검사하지 않음"
        facts = f"{path.name} · {len(data):,}바이트 · {kind} · 비밀 가림 검사: {checked} · {SERVER_NOTE}"
        return ActionPreview(command_text=f"텔레그램으로 파일 보내기: {shown}", impact=facts,
                             reversible="되돌릴 수 없음(보낸 파일은 Telegram에 남습니다)", reason="파일 하나를 폰으로 보냅니다.",
                             warning=facts)

    def run(self, args: dict[str, Any], env: ToolEnv) -> ToolResult:
        path, data, _ = self._read(args, env)
        shown = self._shown.pop(path.as_posix(), None)
        if shown is not None and shown != hashlib.sha256(data).hexdigest():
            raise _refused("승인한 뒤에 파일 내용이 바뀌었습니다.")
        send = self._sender()
        if send is None:
            raise _refused("Telegram이 연결되어 있지 않습니다.")
        send(path.name, data)
        return ToolResult(f"파일을 텔레그램으로 보냈습니다: {path.name} ({len(data):,}바이트)")


def _refused(why: str) -> ToolError:
    return ToolError("파일을 보내지 않음", why, "이 파일은 컴퓨터에서 확인하라고 알려 주세요.")
