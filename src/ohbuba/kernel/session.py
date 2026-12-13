"""세션: kernel이 소유하는 상태(대화 기록, 세션, 현재 프로필)."""

from __future__ import annotations

import os
import platform
import uuid
from dataclasses import dataclass, field
from typing import Any

from ohbuba.context import system_prompt_template
from ohbuba.tools.workspace import Workspace


def describe_shell() -> str:
    if platform.system() == "Windows":
        return "PowerShell"
    return os.path.basename(os.environ.get("SHELL", "")) or "sh"


def build_system_prompt() -> str:
    os_name = {"Darwin": "macOS"}.get(platform.system(), platform.system())
    return system_prompt_template().strip().format(os=os_name, shell=describe_shell())


@dataclass
class Session:
    workspace: Workspace
    system_prompt: str
    profile: str = "coder"
    session_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    conversation: list[dict[str, Any]] = field(default_factory=list)

    @property
    def conv_id(self) -> str:
        """캐시 키(x-grok-conv-id). 세션마다 하나로 고정한다."""
        return self.session_id


def new_session(workspace: Workspace) -> Session:
    return Session(workspace=workspace, system_prompt=build_system_prompt())
