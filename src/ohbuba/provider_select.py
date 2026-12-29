"""공급자 고르기: 설정에 저장하고, 화면과 CLI에 로그인 상태를 알려 준다. 고른 값은 새 대화부터 쓴다."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

from ohbuba import auth, config_store
from ohbuba.config import load_config
from ohbuba.models import claude_cli
from ohbuba.models.provider import PROVIDERS, model_catalog

TITLES = {"xai": "Grok(xAI)", "claude-cli": "Claude(Pro 구독)"}
_KEYS = frozenset({"model.provider", "model.name"})


def save_provider(name: str, config_path: Path | None) -> dict[str, str]:
    """설정 파일에 공급자와 그 첫 모델을 쓴다. 쓴 model 묶음 값을 돌려준다."""
    chosen = {"provider": name, "name": model_catalog(name)[0].name}
    config_store.update({f"model.{k}": v for k, v in chosen.items()}, path=config_path, unlisted=_KEYS)
    return chosen


def logged_in(name: str) -> bool:
    if name == "claude-cli":
        return claude_cli.status().usable
    return auth.load_token() is not None


def states() -> list[dict[str, Any]]:
    """화면에 보여 줄 공급자별 상태. 계정 정보와 토큰은 넣지 않는다."""
    signed = auth.load_token() is not None
    claude = claude_cli.status()
    if not claude.installed:
        detail = f"Claude Code가 설치되어 있지 않습니다. {claude_cli.INSTALL_HINT}"
    elif claude.usable:
        detail = f"로그인됨({claude.expiry_text()})" if claude.expires_at else "로그인됨"
    elif claude.subscription:
        detail = "어부바에서 연결을 해제했습니다"
    elif claude.logged_in:
        detail = "구독 로그인이 아닙니다. 다시 로그인하세요"
    else:
        detail = "로그인되어 있지 않습니다"
    return [
        {"id": "xai", "title": TITLES["xai"], "logged_in": signed, "installed": True,
         "detail": "로그인됨" if signed else "로그인되어 있지 않습니다", "warning": "", "note": ""},
        {"id": "claude-cli", "title": TITLES["claude-cli"], "logged_in": claude.usable, "installed": claude.installed,
         "detail": detail, "warning": claude.expiry_warning(), "note": claude_cli.LIMITS_NOTE},
    ]


def provider_api(kernel: Any, op: str, data: dict[str, Any], local: bool) -> tuple[int, dict[str, Any]]:
    """보기는 어디서나, 고르기는 이 컴퓨터에서만. 진행 중인 대화는 바꾸지 않는다."""
    result = ""
    if op == "set":
        if not local:
            return 403, {"error": "이 컴퓨터에서 변경하세요"}
        name = data.get("provider")
        if not isinstance(name, str) or name not in PROVIDERS.names():
            return 400, {"error": "없는 공급자입니다"}
        if not logged_in(name):
            return 400, {"error": "먼저 로그인하세요"}
        if name != kernel.config.provider:
            kernel.config.raw["model"].update(save_provider(name, getattr(kernel, "config_path", None)))
        result = "applied" if kernel.use_default_model() else "next"
    return 200, {"providers": states(), "selected": kernel.config.provider, "result": result}


def login_claude(out: TextIO, config_path: Path | None, *, call: Callable[..., int] = subprocess.call) -> int:
    exe = claude_cli.find_claude()
    if exe is None:
        out.write(f"claude 명령이 없습니다. {claude_cli.INSTALL_HINT}\n")
        return 1
    out.write("Claude Code의 로그인을 실행합니다. 브라우저에서 구독 계정으로 로그인하세요.\n")
    out.flush()
    call([exe, "auth", "login"], env=claude_cli.child_env())  # 터미널을 그대로 넘긴다(코드를 붙여 넣을 수 있게)
    state = claude_cli.status()
    if not state.subscription:
        out.write("구독 로그인이 확인되지 않았습니다. 다시 실행해 주세요.\n")
        return 1
    claude_cli.set_disconnected(False)
    save_provider("claude-cli", config_path)
    out.write(f"로그인됐습니다. 새 대화부터 Claude를 씁니다. {state.expiry_text()}\n{claude_cli.LIMITS_NOTE}\n")
    return 0


def logout_claude(out: TextIO, config_path: Path | None) -> int:
    claude_cli.set_disconnected(True)
    out.write("어부바에서 Claude 연결을 해제했습니다. 평소 쓰는 Claude Code의 로그인은 그대로입니다.\n"
              "완전히 끊으려면 `claude auth logout`을 실행하세요.\n")
    if load_config(config_path).provider == "claude-cli":
        save_provider("xai", config_path)
        out.write("새 대화부터는 Grok을 씁니다.\n")
    return 0
