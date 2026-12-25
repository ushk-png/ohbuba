"""사용자 도구 정의 파일(`tool.yaml`) 검사(2-E 도구).

정의의 선언(risk, network, schedule_ok, remote_ok)은 코드가 믿지 않는다. 위험은 skills.toolrisk가 계산한다.
여기서는 형식만 본다: 이름, 설명, 쓰지 말 상황(필수), 인자(경로 인자는 kind: path와 access 필수), 목록 형식의 command."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any

import yaml

from ohbuba.skills.meta import DESC_MAX, NAME_MAX, NAME_RE, NOT_FOR_MAX

TOOL_FILE = "tool.yaml"
TOOL_PREFIX = "user_"
RISKS = ("read", "medium", "high")
RISK_LABELS = {"read": "읽기", "medium": "중위험", "high": "고위험"}
ACCESS = ("read", "write", "delete")
ACCESS_LABELS = {"read": "읽기", "write": "쓰기", "delete": "삭제"}
TYPES = ("string", "integer", "number", "boolean", "choice")
DEFAULT_ENV = ("PATH", "LANG")
TIMEOUT_DEFAULT = 60
TIMEOUT_MAX = 25 * 60  # 1회 실행 한도(25분)를 넘을 수 없다
PARAM_RE = re.compile(r"^[a-z_][a-z0-9_]{0,39}$")
ENV_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
PROGRAM_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")
PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
TOOL_DIR = "tool_dir"
KEYS = ("name", "description", "not_for", "parameters", "command", "risk", "timeout_sec", "env", "network",
        "schedule_ok", "remote_ok", "sandbox", "allow_leading_dash", "runner")
RUNNER_OPENCODE = "opencode"  # 코딩 에이전트 실행기(D6): 임시 키와 릴레이 주소는 코드가 자식 환경에만 넣는다
RUNNER_MODEL = "ohbuba/relay"
RUNNER_PARAMS = ("task", "workdir")  # 모델이 줄 수 있는 인자는 이 둘뿐이다(옵션은 받지 않는다)
WINDOWS_ENV_NAMES = ("SYSTEMROOT", "WINDIR", "PATHEXT", "COMSPEC")
RUNNER_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
SECRET_ENV = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|AUTH", re.I)


@dataclass(frozen=True)
class Param:
    name: str
    type: str
    description: str = ""
    required: bool = True
    choices: tuple[str, ...] = ()
    path: bool = False
    access: str = ""  # 경로 인자: read / write / delete


@dataclass(frozen=True)
class ToolMeta:
    name: str
    description: str
    not_for: str
    params: tuple[Param, ...]
    command: tuple[str, ...]
    risk: str = "high"
    timeout_sec: int = TIMEOUT_DEFAULT
    env: tuple[str, ...] = DEFAULT_ENV
    network: str = "unknown"  # yes / no / unknown(안내용, 강제하지 못한다)
    schedule_ok: bool = False
    remote_ok: bool = False
    sandbox: str = "none"
    allow_leading_dash: bool = False
    runner: dict[str, str] = field(default_factory=dict, compare=False)  # 비어 있지 않으면 코딩 에이전트 실행기
    raw: dict[str, Any] = field(default_factory=dict, compare=False)

    @property
    def model_name(self) -> str:
        return TOOL_PREFIX + self.name

    @property
    def body(self) -> str:
        """비슷한 도구 찾기에 쓰는 글."""
        return " ".join([self.not_for, " ".join(self.command), " ".join(p.name for p in self.params)])

    @property
    def path_params(self) -> tuple[Param, ...]:
        return tuple(p for p in self.params if p.path)

    def model_description(self) -> str:
        """모델에게 가는 설명: description + "쓰지 말 것: …". 위험 판정은 코드가 한다(이 글은 고르는 데만 쓴다)."""
        return f"{self.description}\n쓰지 말 것: {self.not_for}"

    def schema(self) -> dict[str, Any]:
        props: dict[str, Any] = {}
        for p in self.params:
            if p.type == "choice":
                spec: dict[str, Any] = {"type": "string", "enum": list(p.choices)}
            else:
                spec = {"type": p.type}
            desc = p.description
            if p.path:
                desc = (desc + " " if desc else "") + f"(경로, {ACCESS_LABELS[p.access]})"
            if desc:
                spec["description"] = desc
            props[p.name] = spec
        return {"type": "object", "properties": props, "required": [p.name for p in self.params if p.required]}

    def env_warnings(self) -> list[str]:
        return [n for n in self.env if SECRET_ENV.search(n)]


def _text(raw: dict[str, Any], key: str) -> str:
    value = raw.get(key)
    return " ".join(value.split()) if isinstance(value, str) else ""


def _parse_params(value: Any, problems: list[str]) -> tuple[Param, ...]:
    if value is None:
        return ()
    items: list[tuple[str, Any]] = []
    if isinstance(value, dict):
        items = [(str(k), v) for k, v in value.items()]
    elif isinstance(value, list):
        for entry in value:
            if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
                problems.append("parameters의 각 항목에는 name이 있어야 합니다")
                return ()
            items.append((entry["name"], entry))
    else:
        problems.append("parameters는 목록이어야 합니다")
        return ()
    out: list[Param] = []
    seen: set[str] = set()
    for name, spec in items:
        if not isinstance(spec, dict):
            problems.append(f"인자 `{name}`의 정의가 올바르지 않습니다")
            continue
        if not PARAM_RE.match(name) or name == TOOL_DIR:
            problems.append(f"인자 이름 `{name}`은(는) 영문 소문자·숫자·밑줄 40자 이하여야 합니다(tool_dir 제외)")
            continue
        if name in seen:
            problems.append(f"인자 `{name}`이(가) 두 번 나옵니다")
            continue
        seen.add(name)
        kind = spec.get("kind")
        is_path = kind == "path"
        if kind not in (None, "path"):
            problems.append(f"인자 `{name}`: kind는 path만 쓸 수 있습니다")
        ptype = spec.get("type", "string")
        if ptype not in TYPES:
            problems.append(f"인자 `{name}`: 형식은 {', '.join(TYPES)} 중 하나여야 합니다")
            continue
        access = spec.get("access")
        if is_path:
            if ptype != "string":
                problems.append(f"경로 인자 `{name}`의 형식은 string이어야 합니다")
            if access not in ACCESS:
                problems.append(f"경로 인자 `{name}`에 access: read|write|delete가 없습니다")
                continue
        elif access is not None:
            problems.append(f"인자 `{name}`: access는 경로 인자(kind: path)에만 씁니다")
        elif _looks_like_path(name):
            problems.append(f"인자 `{name}`은(는) 경로처럼 보입니다. 경로 인자라면 kind: path와 access를 적으세요")
        choices: tuple[str, ...] = ()
        if ptype == "choice":
            raw_choices = spec.get("choices")
            if not isinstance(raw_choices, list) or not raw_choices or not all(isinstance(c, str) for c in raw_choices):
                problems.append(f"선택값 인자 `{name}`에는 choices(글자 목록)가 있어야 합니다")
                continue
            choices = tuple(raw_choices)
        required = spec.get("required", True)
        desc = spec.get("description", "")
        out.append(Param(name, ptype, " ".join(str(desc).split())[:200] if isinstance(desc, str) else "",
                         bool(required) if isinstance(required, bool) else True, choices, is_path,
                         str(access) if is_path else ""))
    return tuple(out)


def _looks_like_path(name: str) -> bool:
    return bool(re.search(r"(^|_)(path|file|dir|folder|filename)s?($|_)", name))


def _parse_runner(value: Any, params: tuple[Param, ...], raw: dict[str, Any], problems: list[str]) -> tuple[dict[str, str], tuple[str, ...]]:
    """`runner: {kind: opencode, program: 절대 경로, version: x.y.z}`. 명령줄은 코드가 정한다(모델 인자로는 옵션을 못 준다)."""
    if not isinstance(value, dict) or set(value) != {"kind", "program", "version"}:
        problems.append("runner는 kind, program, version 세 항목이 있는 묶음이어야 합니다")
        return {}, ()
    kind, program, version = value["kind"], value["program"], value["version"]
    ok = True
    if kind != RUNNER_OPENCODE:
        problems.append(f"runner.kind는 {RUNNER_OPENCODE}만 됩니다")
        ok = False
    if (not isinstance(program, str) or not program or "\x00" in program or "\n" in program
            or not (PurePosixPath(program).is_absolute() or PureWindowsPath(program).is_absolute())
            or re.split(r"[\\/]", program)[-1].lower() not in ("opencode", "opencode.exe")):
        problems.append("runner.program은 사용자가 설치한 opencode 실행 파일의 절대 경로여야 합니다")
        ok = False
    if not isinstance(version, str) or not RUNNER_VERSION_RE.match(version):
        problems.append("runner.version은 x.y.z 형식의 글자여야 합니다(매 실행 전에 설치된 버전과 대조합니다)")
        ok = False
    if "command" in raw:
        problems.append("runner와 command는 함께 쓸 수 없습니다(명령줄은 코드가 정합니다)")
        ok = False
    by_name = {p.name: p for p in params}
    if tuple(by_name) != RUNNER_PARAMS or by_name["task"].type != "string" or by_name["task"].path or not by_name["task"].required \
            or not by_name["workdir"].path or by_name["workdir"].access != "write" or not by_name["workdir"].required:
        problems.append("runner 도구의 인자는 task(글)와 workdir(kind: path, access: write) 둘뿐이어야 합니다")
        ok = False
    if raw.get("risk", "high") == "read":
        problems.append("runner 도구는 risk: read로 선언할 수 없습니다")
        ok = False
    if not ok:
        return {}, ()
    return ({"kind": kind, "program": program, "version": version},
            (program, "--standalone", "run", "--model", RUNNER_MODEL, "{task}"))


def _flag(raw: dict[str, Any], key: str, problems: list[str]) -> bool:
    value = raw.get(key, False)
    if not isinstance(value, bool):
        problems.append(f"{key}는 true 또는 false여야 합니다")
        return False
    return value


def parse(text: str, builtin: frozenset[str] | set[str] = frozenset()) -> tuple[ToolMeta | None, list[str]]:
    """(정의, 문제 목록). 문제가 하나라도 있으면 승인할 수 없다."""
    problems: list[str] = []
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        return None, [f"tool.yaml을 읽을 수 없습니다({type(exc).__name__})"]
    if not isinstance(raw, dict):
        return None, ["tool.yaml은 키: 값 형식이어야 합니다"]
    unknown = [str(k) for k in raw if k not in KEYS]
    if unknown:
        problems.append("알 수 없는 키: " + ", ".join(unknown[:5]))
    name = raw.get("name")
    if not isinstance(name, str) or not NAME_RE.match(name) or len(name) > NAME_MAX:
        problems.append("name은 영문 소문자·숫자·하이픈 40자 이하여야 합니다")
        name = name if isinstance(name, str) else ""
    elif name in builtin or TOOL_PREFIX + name in builtin:
        problems.append(f"`{name}`은(는) 내장 도구 이름과 겹칩니다")
    description = _text(raw, "description")
    if not description:
        problems.append("description(언제 쓰는지)이 없습니다")
    elif len(description) > DESC_MAX:
        problems.append("description은 200자 이하여야 합니다")
    not_for = _text(raw, "not_for")
    if not not_for:
        problems.append("not_for(언제 쓰지 말아야 하는지)가 비어 있습니다")
    elif len(not_for) > NOT_FOR_MAX:
        problems.append("not_for는 200자 이하여야 합니다")
    params = _parse_params(raw.get("parameters"), problems)
    command_raw = raw.get("command")
    command: tuple[str, ...] = ()
    runner: dict[str, str] = {}
    if "runner" in raw:
        runner, command = _parse_runner(raw["runner"], params, raw, problems)
    elif isinstance(command_raw, str):
        problems.append("command는 쉘 문자열이 아니라 목록이어야 합니다(예: [python, \"{tool_dir}/main.py\", \"{path}\"])")
    elif not isinstance(command_raw, list) or not command_raw or not all(isinstance(c, str) and c for c in command_raw):
        problems.append("command는 비어 있지 않은 글자 목록이어야 합니다")
    else:
        command = tuple(command_raw)
        known = {p.name for p in params} | {TOOL_DIR}
        for part in command:
            for found in PLACEHOLDER.findall(part):
                if found not in known:
                    problems.append(f"command의 자리표시자 {{{found}}}에 맞는 인자가 없습니다")
            if "\x00" in part or "\n" in part:
                problems.append("command 항목에 NUL 문자나 줄바꿈이 있습니다")
        if not PROGRAM_RE.match(command[0]):
            problems.append("command의 첫 항목은 실행할 프로그램 이름이어야 합니다(python, node, bash 등. 경로·자리표시자 없이)")
    risk = raw.get("risk", "high")
    if risk not in RISKS:
        problems.append("risk는 read, medium, high 중 하나여야 합니다")
        risk = "high"
    timeout = raw.get("timeout_sec", TIMEOUT_DEFAULT)
    if not isinstance(timeout, int) or isinstance(timeout, bool) or not 1 <= timeout <= TIMEOUT_MAX:
        problems.append(f"timeout_sec은 1~{TIMEOUT_MAX} 사이의 정수여야 합니다(1회 실행 한도 25분)")
        timeout = TIMEOUT_DEFAULT
    env_raw = raw.get("env", list(DEFAULT_ENV))
    env: tuple[str, ...] = DEFAULT_ENV
    if not isinstance(env_raw, list) or not all(isinstance(e, str) and ENV_RE.match(e) for e in env_raw):
        problems.append("env는 환경변수 이름 목록이어야 합니다")
    else:
        env = tuple(dict.fromkeys(env_raw))
    network = raw.get("network", "unknown")
    network = {True: "yes", False: "no"}.get(network, network) if isinstance(network, bool) else network
    if network not in ("yes", "no", "unknown"):
        problems.append("network는 true, false 중 하나여야 합니다(안내용)")
        network = "unknown"
    if risk == "read" and any(p.access in ("write", "delete") for p in params):
        problems.append("risk: read로 선언한 도구에는 쓰기·삭제 경로 인자를 둘 수 없습니다")
    sandbox = raw.get("sandbox", "none")
    if sandbox != "none":
        problems.append("sandbox는 아직 none만 됩니다(나중 단계용 자리)")
    meta = ToolMeta(
        name=name, description=description, not_for=not_for, params=params, command=command, risk=str(risk),
        timeout_sec=int(timeout), env=env, network=str(network), schedule_ok=_flag(raw, "schedule_ok", problems),
        remote_ok=_flag(raw, "remote_ok", problems), sandbox="none",
        allow_leading_dash=_flag(raw, "allow_leading_dash", problems), runner=runner, raw=raw,
    )
    return meta, problems
