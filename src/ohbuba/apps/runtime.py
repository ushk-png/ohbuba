"""외부 앱 실행 상태: 설정, MCP 서버 프로세스, 릴레이, 앱을 띄울 환경, 도구 목록 요약.

- 앱은 그 앱 도구를 처음 부를 때 띄운다. 띄우기 전마다 설치 해시와 승인한 app.yaml을 대조하고 다르면 끈다.
- 앱에 넘기는 환경변수: app.yaml의 env에 적은 이름(어부바 환경에서)과 set_env 값, 그리고 모델 연결 값뿐이다.
  xAI 구독 로그인은 넘기지 않는다. 릴레이를 쓰는 앱은 실행마다 새 임시 키를 받는다.
- 오래 쓰지 않은 앱은 다음 호출 때 끄고 다시 띄운다. 어부바가 끝나면 띄운 앱을 모두 끈다."""

from __future__ import annotations

import atexit
import json
import os
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ohbuba.apps import installer
from ohbuba.apps.mcp_client import McpServer
from ohbuba.apps.meta import AppMeta
from ohbuba.apps.names import LABEL, TOOL_PREFIX
from ohbuba.apps.relay import Backend, CodingBackend, Relay
from ohbuba.apps.store import AppStore, text_hash
from ohbuba.errors import ToolError

SUMMARY_MAX = 200
XAI_URL = "https://api.x.ai/v1"
TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
SIMPLE_TYPES = ("string", "integer", "number", "boolean")
WINDOWS_ENV = ("SYSTEMROOT", "WINDIR", "PATHEXT", "COMSPEC")


@dataclass(frozen=True)
class AppSettings:
    enabled: bool = True
    relay_enabled: bool = True  # xAI 구독 로그인 중계. 사용자 결정으로 기본 켜짐(model: relay인 앱을 띄울 때만 연다)
    relay_port: int = 8910
    relay_daily_requests: int = 300
    relay_daily_tokens: int = 2_000_000
    ollama_url: str = "http://127.0.0.1:11434/v1"
    idle_minutes: int = 30
    output_max_kb: int = 64

    @classmethod
    def from_raw(cls, raw: dict[str, Any]) -> AppSettings:
        a = raw.get("apps") or {}
        d = cls()
        return cls(enabled=bool(a.get("enabled", d.enabled)), relay_enabled=bool(a.get("relay_enabled", d.relay_enabled)),
                   relay_port=int(a.get("relay_port", d.relay_port)),
                   relay_daily_requests=int(a.get("relay_daily_requests", d.relay_daily_requests)),
                   relay_daily_tokens=int(a.get("relay_daily_tokens", d.relay_daily_tokens)),
                   ollama_url=str(a.get("ollama_url", d.ollama_url)), idle_minutes=int(a.get("idle_minutes", d.idle_minutes)),
                   output_max_kb=int(a.get("output_max_kb", d.output_max_kb)))


def tools_hash(tools: list[dict[str, Any]]) -> str:
    """서버가 준 도구 목록 원문(이름·설명·인자 형식)의 해시. 다음에 띄웠을 때 다르면 앱을 끄고 다시 검토를 받는다."""
    rows = [{"name": t.get("name"), "description": t.get("description"), "inputSchema": t.get("inputSchema")} for t in tools]
    return text_hash(json.dumps(sorted(rows, key=lambda r: str(r["name"])), ensure_ascii=False, sort_keys=True))


def _plain_argument(spec: dict[str, Any]) -> dict[str, Any] | None:
    """카드에 실을 인자 형식. 문자열·정수·실수·불리언·문자열 배열만 받는다.

    선택 인자는 그 형식과 null만 있는 합(anyOf, 또는 type 배열)이다. null은 빼고 같은 형식으로 본다.
    객체나 서로 다른 형식의 합이면 None."""
    kind = spec.get("type")
    if isinstance(kind, list):
        kinds = [item for item in kind if item != "null"]
        if len(kinds) != 1 or any(item not in (*SIMPLE_TYPES, "array", "null") for item in kind):
            return None
        spec = {**spec, "type": kinds[0]}
        kind = kinds[0]
    if kind in SIMPLE_TYPES:
        clean: dict[str, Any] = {"type": kind}
        if isinstance(spec.get("enum"), list) and all(isinstance(v, (str, int, float)) for v in spec["enum"]):
            clean["enum"] = spec["enum"][:50]
        for bound in ("minimum", "maximum"):
            if isinstance(spec.get(bound), (int, float)) and not isinstance(spec.get(bound), bool):
                clean[bound] = spec[bound]
        return clean
    if kind == "array" and isinstance(spec.get("items"), dict) and spec["items"].get("type") == "string":
        return {"type": "array", "items": {"type": "string"}}
    if kind:
        return None
    options = spec.get("anyOf")
    if not isinstance(options, list) or not options:
        return None
    chosen: dict[str, Any] | None = None
    saw_null = False
    for option in options:
        if not isinstance(option, dict):
            return None
        if option.get("type") == "null":
            saw_null = True
            continue
        if chosen is not None:
            return None
        chosen = option
    if chosen is None or not saw_null:
        return None
    return _plain_argument(chosen)


def summarize_tool(app: str, tool: dict[str, Any]) -> dict[str, Any]:
    """카드와 모델에 쓸 요약: 설명은 200자까지, 인자 형식은 이름·형식·필수·고를 값만(설명 글은 싣지 않는다).
    선택 인자(단순 형식 또는 null)는 그 단순 형식으로 받는다.
    read_hint는 앱이 스스로 밝힌 읽기 전용 표시다. 검토 카드의 체크를 미리 켜는 데만 쓰고 승인 판정에는 쓰지 않는다.
    어부바가 검사할 수 없는 인자 형식이면 unusable에 이유를 적는다."""
    name = str(tool.get("name") or "")
    model_name = f"{TOOL_PREFIX}{app}_{name}"
    desc = " ".join(str(tool.get("description") or "").split())
    summary = desc[:SUMMARY_MAX - 1] + "…" if len(desc) > SUMMARY_MAX else desc
    schema = tool.get("inputSchema") if isinstance(tool.get("inputSchema"), dict) else {}
    props: dict[str, Any] = {}
    unusable = ""
    if not TOOL_NAME_RE.match(model_name):
        unusable = "이름이 모델 도구 이름 규칙(영문·숫자·_-, 64자)에 맞지 않음"
    for key, spec in (schema.get("properties") or {}).items():
        if not isinstance(spec, dict) or not re.match(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$", str(key)):
            unusable = unusable or f"인자 `{key}`의 형식을 읽을 수 없음"
            continue
        plain = _plain_argument(spec)
        if plain is None:
            shown = spec.get("type") or "복합"
            unusable = unusable or f"인자 `{key}`의 형식({shown})은 어부바가 검사하지 못함"
            continue
        props[str(key)] = plain
    required = [r for r in schema.get("required") or [] if isinstance(r, str) and r in props]
    notes = tool.get("annotations") if isinstance(tool.get("annotations"), dict) else {}
    read_hint = notes.get("readOnlyHint") is True and notes.get("destructiveHint") is not True
    return {"name": name, "model_name": model_name, "summary": summary or "(설명 없음)", "read_hint": read_hint, "quiet": False,
            "parameters": {"type": "object", "properties": props, "required": required}, "unusable": unusable,
            "enabled": False}


@dataclass
class AppContext:
    store: AppStore
    settings: AppSettings
    backend: Backend | None = None  # 릴레이가 부를 어부바 모델 호출(커널이 넣는다)
    coding_backend: CodingBackend | None = None  # 코딩 에이전트 키용(도구 호출을 주고받는다)
    default_model: Callable[[], str] = lambda: ""
    secrets: Any = None  # secret_store.SecretStore(xai_key 앱의 키)
    remote: Callable[[], bool] = lambda: False
    channel: Callable[[], str] = lambda: "cli"  # 이번 요청의 채널(telegram이면 설치 시작만 허용)
    message: Callable[[], str] = lambda: ""  # 이번 사용자 메시지(설치 요청이 있었는지 본다)
    defer: Callable[[str], None] | None = None  # 이 턴이 끝난 뒤 실행할 슬래시 한 줄(커널)
    unattended: bool = False
    log: Any = None
    servers: dict[str, McpServer] = field(default_factory=dict)
    relay: Relay | None = None
    listed: tuple[str, ...] = ()
    builtin: frozenset[str] = frozenset()  # 내장 도구 이름(별칭이 겹치지 못한다)

    def __post_init__(self) -> None:
        atexit.register(self.close_all)

    # ------------------------------------------------------------ 상태
    def state_word(self, name: str) -> str:
        """스킬의 "쓰는 외부 앱" 줄에 붙이는 지금 상태. 승인 때와 다름·도구 검토 전은 꺼짐이다."""
        item = self.store.entry(name)
        if item is None:
            return "설치 안 됨"
        on = (self.settings.enabled and item.get("enabled") and item.get("status") != "mismatch"
              and item.get("tools_approved_at"))
        return "켜짐" if on else "꺼짐"

    def verify(self, name: str) -> str:
        """띄우기 전 대조. 문제가 없으면 빈 글, 있으면 이유(그리고 그 앱을 끈다)."""
        item = self.store.entry(name)
        if item is None:
            return "설치되어 있지 않음"
        why = ""
        if text_hash(str(item.get("meta_text") or "")) != item.get("meta_hash"):
            why = "승인한 app.yaml과 다름"
        elif installer.installed_hash(self.store.venv_dir(name)) != item.get("installed_hash"):
            why = "설치된 패키지가 승인 때와 다름"
        if why:
            self._mark(name, why)
        return why

    def _mark(self, name: str, why: str) -> None:
        def change(i: dict[str, Any]) -> None:
            i["enabled"] = False
            i["status"] = "mismatch"
            i["mismatch_reason"] = why
            i.pop("quiet_all", None)  # 다시 설치·검토해야 다시 켤 수 있다
        self.store.update(name, change)
        self.stop(name)

    # ------------------------------------------------------------ 환경
    def child_env(self, meta: AppMeta, tmp_dir: Any, *, with_model: bool = True) -> tuple[dict[str, str], str]:
        """(환경, 모델 연결 설명). 비밀은 그 앱의 키(xai_key)나 릴레이 임시 키뿐이다."""
        base = os.environ
        env = {n: base[n] for n in meta.env if n in base}
        if sys.platform == "win32":
            for n in WINDOWS_ENV:
                if n in base and n not in env:
                    env[n] = base[n]
        env.update(dict(meta.set_env))
        for n in ("TMPDIR", "TEMP", "TMP"):
            env[n] = str(tmp_dir)
        env["PYTHONUTF8"] = "1"
        url = key = model = ""
        if not with_model:  # 도구 목록만 받을 때(설치 검토): 모델 연결 값을 넘기지 않는다
            return env, "none"
        if meta.model == "ollama":
            url, key, model = self.settings.ollama_url, "ollama", meta.model_name
        elif meta.model == "xai_key":
            value = self.secret_store().load(secret_name(meta.name))[0]
            if not value:
                raise ToolError(f"{LABEL} {meta.name}의 xAI API 키가 없음", "이 앱은 xAI API 키로 모델을 씁니다.",
                                "키를 넣는 명령은 아직 없습니다. 사용자에게 알리고 model을 relay로 바꾸는 것을 제안하세요.")
            url, key, model = XAI_URL, value, meta.model_name
        elif meta.model == "relay":
            relay = self.ensure_relay()
            model = meta.model_name or self.default_model()
            url, key = relay.base_url, relay.issue(meta.name, model)
        if meta.model != "none":
            env[meta.model_env_name("base_url")] = url
            env[meta.model_env_name("api_key")] = key
            if meta.model_env_name("model") and model:
                env[meta.model_env_name("model")] = model
        return env, meta.model

    def secret_store(self) -> Any:
        if self.secrets is None:
            from ohbuba.secret_store import SecretStore

            self.secrets = SecretStore()
        return self.secrets

    def ensure_relay(self) -> Relay:
        if not self.settings.relay_enabled:
            raise ToolError("어부바 릴레이가 꺼져 있음",
                            "이 앱은 model: relay인데 사용자가 apps.relay_enabled를 false로 꺼 두었습니다.",
                            "사용자가 설정에서 켜거나 앱의 model을 ollama·xai_key로 바꿔 다시 설치해야 합니다.")
        if self.remote():
            raise ToolError("릴레이는 이 컴퓨터에서만 켬", "원격 채널에서는 릴레이를 켜지 않습니다.", "이 컴퓨터에서 해 주세요.")
        if self.backend is None:
            raise ToolError("릴레이를 쓸 수 없음", "모델 연결이 없습니다.", "")
        if self.relay is None:
            self.relay = Relay(self.store, self.backend, port=self.settings.relay_port,
                               daily_requests=self.settings.relay_daily_requests, daily_tokens=self.settings.relay_daily_tokens,
                               coding_backend=self.coding_backend)
        if not self.relay.running():
            try:
                self.relay.start()
            except OSError as exc:
                raise ToolError("릴레이를 열지 못함", f"127.0.0.1:{self.settings.relay_port}: {type(exc).__name__}",
                                "다른 프로그램이 그 포트를 쓰는지 확인하세요(apps.relay_port).") from exc
        return self.relay

    def coding_key(self, name: str, model: str = "") -> tuple[str, str]:
        """코딩 에이전트 한 번 실행을 위한 (릴레이 주소, 새 임시 키). 끝나면 close_coding. 원격 채널에서는 열지 않는다."""
        relay = self.ensure_relay()
        if relay.coding_backend is None:
            raise ToolError("릴레이를 쓸 수 없음", "코딩 에이전트용 모델 연결이 없습니다.", "")
        return relay.base_url, relay.issue_coding(name, model or self.default_model())

    def close_coding(self, name: str) -> None:
        if self.relay is not None:
            self.relay.revoke_coding(name)

    def release_coding(self, name: str) -> None:
        """코딩 에이전트 실행이 끝났다: 키를 폐기하고, 다른 키가 없으면 릴레이도 닫는다(실행 중에만 연다)."""
        self.close_coding(name)
        if self.relay is not None and self.relay.running() and not self.relay.has_keys():
            self.relay.stop()

    # ------------------------------------------------------------ 서버
    def server(self, name: str, meta: AppMeta, *, with_model: bool = True) -> McpServer:
        idle = self.settings.idle_minutes * 60
        for other, srv in list(self.servers.items()):  # 오래 쓰지 않은 앱은 끈다
            if srv.alive() and idle and time.monotonic() - srv.last_used > idle:
                self.stop(other)
        srv = self.servers.get(name)
        if srv is not None and srv.alive():
            return srv
        why = self.verify(name)
        if why:
            raise ToolError(f"{LABEL} {name}을(를) 끄고 실행하지 않음", why + ". 꺼 두었습니다.",
                            "사용자에게 알리세요. 다시 설치·검토는 사용자가 이 컴퓨터에서 `/외부앱 설치`로 합니다.")
        app_dir = self.store.app_dir(name)
        tmp = app_dir / "tmp"
        tmp.mkdir(parents=True, exist_ok=True)
        env, _ = self.child_env(meta, tmp, with_model=with_model)
        argv = [str(self.store.program(name, meta.command[0])), *meta.command[1:]]
        srv = McpServer(argv, env=env, cwd=app_dir, label=f"{LABEL} {name}")
        self.servers[name] = srv
        return srv

    def stop(self, name: str) -> None:
        srv = self.servers.pop(name, None)
        if srv is not None:
            srv.close()
        if self.relay is not None:
            self.relay.revoke(name)

    def close_all(self) -> None:
        for name in list(self.servers):
            self.stop(name)
        if self.relay is not None:
            self.relay.stop()

    # ------------------------------------------------------------ 목록
    def usable(self) -> list[tuple[dict[str, Any], AppMeta, dict[str, Any]]]:
        """(앱 항목, 승인한 meta, 도구 요약) 중 켜져 있고 승인된 도구들. 예약 실행에는 넣지 않는다."""
        if not self.settings.enabled or self.unattended:
            return []
        out = []
        for item in self.store.entries():
            if not item.get("enabled") or item.get("status") == "mismatch":
                continue
            meta = self.store.meta(item["name"])
            if meta is None:
                continue
            for tool in item.get("tools") or []:
                if tool.get("enabled") and not tool.get("unusable"):
                    out.append((item, meta, tool))
        return out


def secret_name(app: str) -> str:
    return f"apps.{app}.xai_api_key"
