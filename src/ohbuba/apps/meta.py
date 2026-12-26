"""외부 앱 설명 파일(`app.yaml`) 검사. 형식만 본다. 선언(risk)은 낮출 수만 없고, 코드가 최소 중위험으로 다룬다.

예:
    name: ldr
    description: 여러 출처를 찾아 읽고 보고서를 쓰는 딥 리서치
    package: local-deep-research
    version: 2.0.8
    extras: [mcp]
    mcp:
      command: [ldr-mcp]
      timeout_sec: 900
    model: relay
    model_env: {base_url: OPENAI_BASE_URL, api_key: OPENAI_API_KEY, model: OPENAI_MODEL}
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

import yaml

from ohbuba.apps.names import META_FILE
from ohbuba.skills.meta import DESC_MAX, NAME_RE
from ohbuba.skills.toolmeta import DEFAULT_ENV, ENV_RE, PROGRAM_RE, SECRET_ENV, TIMEOUT_MAX

NAME_LEN = 24  # app_<앱>_<도구>가 공급자 도구 이름 한도(64자) 안에 들어가게
PACKAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
VERSION_RE = re.compile(r"^[0-9][0-9A-Za-z.+!-]{0,40}$")  # 정확한 버전만(==, >= 같은 범위는 받지 않는다)
EXTRA_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,40}$")  # pip 추가 기능 이름. 경로·옵션은 받지 않는다
LATEST = "latest"  # 설치할 때 PyPI의 최신 버전으로 바꿔 적고, 카드에는 정한 버전을 보인다
MODELS = ("none", "ollama", "relay", "xai_key")
MODEL_LABELS = {"none": "쓰지 않음", "ollama": "이 컴퓨터의 Ollama", "relay": "어부바 릴레이(어부바 구독 로그인)",
                "xai_key": "xAI API 키(별도 요금)"}
RISKS = ("medium", "high")
TIMEOUT_DEFAULT = 600
KEYS = ("name", "description", "package", "version", "extras", "mcp", "env", "set_env", "model", "model_name", "model_env", "risk", "alias", "use_when")
MCP_KEYS = ("command", "timeout_sec")
MODEL_ENV_KEYS = ("base_url", "api_key", "model")
ALIAS_RE = re.compile(r"^[가-힣A-Za-z0-9-]{2,12}$")  # 사용자가 앱을 부르는 다른 이름
ALIAS_MAX = 3
USE_WHEN_MAX = 80


@dataclass(frozen=True)
class AppMeta:
    name: str
    description: str
    package: str
    version: str
    command: tuple[str, ...]
    timeout_sec: int = TIMEOUT_DEFAULT
    env: tuple[str, ...] = DEFAULT_ENV
    set_env: tuple[tuple[str, str], ...] = ()
    model: str = "none"
    model_name: str = ""
    model_env: tuple[tuple[str, str], ...] = ()  # (역할, 환경변수 이름): base_url, api_key, model
    extras: tuple[str, ...] = ()
    risk: str = "medium"
    alias: tuple[str, ...] = ()
    use_when: str = ""
    raw: dict[str, Any] = field(default_factory=dict, compare=False)

    def model_env_name(self, role: str) -> str:
        return dict(self.model_env).get(role, "")


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _extra_names(raw: Any, problems: list[str]) -> tuple[str, ...]:
    """extras 목록. 이름은 추가 기능 하나이고, 없거나 null이면 빈 목록. 잘못되면 문제를 보태고 빈 튜플."""
    if raw is None:
        raw = []
    if (not isinstance(raw, list) or len(raw) > 8
            or not all(isinstance(item, str) and EXTRA_RE.fullmatch(item) for item in raw)):
        problems.append("extras는 추가 기능 이름 목록이어야 합니다(예: [mcp], 8개 이하)")
        return ()
    names: list[str] = []
    for item in raw:
        if item not in names:
            names.append(item)
    return tuple(names)


def _aliases(raw: Any, problems: list[str]) -> tuple[str, ...]:
    """alias 목록(1~3개, 각 2~12자). NFC로 맞추고, 대소문자만 다른 것은 같은 것으로 본다."""
    if raw is None:
        return ()
    names = [unicodedata.normalize("NFC", a) for a in raw if isinstance(a, str)] if isinstance(raw, list) else []
    if not isinstance(raw, list) or not 1 <= len(raw) <= ALIAS_MAX or len(names) != len(raw) \
            or not all(ALIAS_RE.fullmatch(a) for a in names):
        problems.append(f"alias는 2~12자(한글·영문·숫자·-) 낱말 {ALIAS_MAX}개 이하의 목록이어야 합니다")
        return ()
    return tuple({a.casefold(): a for a in names}.values())


def with_default_model(text: str) -> str:
    """model을 적지 않았는데 model_env에 base_url·api_key가 있으면(모델 키를 쓰는 앱) `model: relay`를 적어 넣는다.
    설치·초안 때만 부른다. 이미 승인해 저장한 app.yaml은 다시 읽어도 뜻이 바뀌지 않는다."""
    try:
        data = yaml.safe_load(text)
        if not isinstance(data, dict) or data.get("model") is not None:
            return text
        env = data.get("model_env")
        if not isinstance(env, dict) or not {"base_url", "api_key"} <= set(env):
            return text
        added = text.rstrip("\n") + "\nmodel: relay\n"
        check = yaml.safe_load(added)
    except yaml.YAMLError:
        return text
    return added if isinstance(check, dict) and check.get("model") == "relay" else text


def parse(text: str) -> tuple[AppMeta | None, list[str]]:
    """app.yaml 글을 검사한다. 문제가 있으면 (None, 문제 목록)."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        return None, [f"{META_FILE}을(를) 읽지 못함: {type(exc).__name__}"]
    if not isinstance(data, dict):
        return None, [f"{META_FILE}은(는) 키: 값 형식이어야 합니다"]
    problems: list[str] = []
    extra = sorted(str(k) for k in data if k not in KEYS)
    if extra:
        problems.append("모르는 키: " + ", ".join(extra))
    name = _text(data.get("name"))
    if not NAME_RE.match(name) or len(name) > NAME_LEN:
        problems.append(f"name은 소문자·숫자·-로 {NAME_LEN}자 이하여야 합니다")
    desc = _text(data.get("description"))
    if not desc or len(desc) > DESC_MAX or "\n" in desc:
        problems.append(f"description은 한 줄, {DESC_MAX}자 이하로 꼭 적어야 합니다")
    package = _text(data.get("package"))
    if not PACKAGE_RE.match(package):
        problems.append("package는 PyPI 패키지 이름이어야 합니다")
    version = str(data.get("version") if data.get("version") is not None else "").strip()
    if not VERSION_RE.match(version) and version != LATEST:
        problems.append("version은 정확한 버전 하나(예: 2.0.8)나 latest여야 합니다. 범위(>=, ~=)는 받지 않습니다")
    extras = _extra_names(data.get("extras", []), problems)
    mcp = data.get("mcp")
    command: tuple[str, ...] = ()
    timeout = TIMEOUT_DEFAULT
    if not isinstance(mcp, dict):
        problems.append("mcp: command 목록이 있어야 합니다")
    else:
        bad = sorted(str(k) for k in mcp if k not in MCP_KEYS)
        if bad:
            problems.append("mcp의 모르는 키: " + ", ".join(bad))
        cmd = mcp.get("command")
        if not isinstance(cmd, list) or not cmd or len(cmd) > 20 or not all(isinstance(c, str) and c and "\n" not in c for c in cmd):
            problems.append("mcp.command는 글자 목록이어야 합니다(셸 문자열이 아님, 20개 이하)")
        else:
            command = tuple(cmd)
            if not PROGRAM_RE.match(command[0]):
                problems.append("mcp.command의 첫 항목은 전용 가상환경 안의 프로그램 이름이어야 합니다(경로 아님)")
        raw_timeout = mcp.get("timeout_sec", TIMEOUT_DEFAULT)
        if isinstance(raw_timeout, bool) or not isinstance(raw_timeout, int) or not 1 <= raw_timeout <= TIMEOUT_MAX:
            problems.append(f"mcp.timeout_sec는 1~{TIMEOUT_MAX} 사이 정수여야 합니다")
        else:
            timeout = raw_timeout
    env_raw = data.get("env", list(DEFAULT_ENV))
    if not isinstance(env_raw, list) or not all(isinstance(e, str) and ENV_RE.match(e) for e in env_raw):
        problems.append("env는 넘길 환경변수 이름 목록이어야 합니다")
        env_raw = list(DEFAULT_ENV)
    secret_env = [e for e in env_raw if SECRET_ENV.search(e)]
    if secret_env:
        problems.append("env에 토큰·키 같은 이름은 넣을 수 없습니다(어부바의 비밀이 넘어갑니다): " + ", ".join(secret_env))
    set_raw = data.get("set_env", {}) or {}
    set_env: list[tuple[str, str]] = []
    if not isinstance(set_raw, dict):
        problems.append("set_env는 이름: 값 형식이어야 합니다")
    else:
        for key, value in set_raw.items():
            if not isinstance(key, str) or not ENV_RE.match(key) or not isinstance(value, (str, int, float, bool)):
                problems.append(f"set_env의 `{key}`이(가) 올바르지 않습니다")
            elif SECRET_ENV.search(key):
                problems.append(f"set_env에 토큰·키 같은 이름 `{key}`은(는) 넣을 수 없습니다(비밀은 파일에 적지 않습니다)")
            elif len(str(value)) > 500 or "\n" in str(value):
                problems.append(f"set_env `{key}`의 값은 한 줄, 500자 이하여야 합니다")
            else:
                set_env.append((key, str(value).lower() if isinstance(value, bool) else str(value)))
    model = _text(data.get("model")) or "none"
    if model not in MODELS:
        problems.append("model은 " + ", ".join(MODELS) + " 중 하나여야 합니다")
    model_name = _text(data.get("model_name"))
    if model in ("ollama", "xai_key") and not model_name:
        problems.append(f"model이 {model}이면 model_name이 있어야 합니다")
    if len(model_name) > 100 or "\n" in model_name:
        problems.append("model_name은 한 줄, 100자 이하여야 합니다")
    menv_raw = data.get("model_env", {}) or {}
    model_env: list[tuple[str, str]] = []
    if not isinstance(menv_raw, dict):
        problems.append("model_env는 base_url·api_key·model: 환경변수 이름 형식이어야 합니다")
    else:
        for role, env_name in menv_raw.items():
            if role not in MODEL_ENV_KEYS or not isinstance(env_name, str) or not ENV_RE.match(env_name):
                problems.append(f"model_env의 `{role}`이(가) 올바르지 않습니다")
            else:
                model_env.append((role, env_name))
        roles = {r for r, _ in model_env}
        if model != "none" and not {"base_url", "api_key"} <= roles:
            problems.append("model을 쓰면 model_env에 base_url과 api_key 환경변수 이름이 있어야 합니다")
    risk = _text(data.get("risk")) or "medium"
    if risk not in RISKS:
        problems.append("risk는 medium 또는 high여야 합니다(외부 앱은 읽기 전용으로 다루지 않습니다)")
    alias = _aliases(data.get("alias"), problems)
    use_when_raw = data.get("use_when")
    use_when = _text(use_when_raw)
    if use_when_raw is not None and (not isinstance(use_when_raw, str) or len(use_when) > USE_WHEN_MAX or "\n" in use_when):
        problems.append(f"use_when은 한 줄, {USE_WHEN_MAX}자 이하여야 합니다")
    if problems:
        return None, problems
    return AppMeta(name=name, description=desc, package=package, version=version, command=command, timeout_sec=timeout,
                   env=tuple(env_raw), set_env=tuple(set_env), model=model, model_name=model_name,
                   model_env=tuple(model_env), extras=extras, risk=risk, alias=alias, use_when=use_when, raw=data), []
