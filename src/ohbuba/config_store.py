"""설정 파일 고쳐 쓰기(C4). 스키마에 선언한 항목만, 원격에서는 원격 변경 가능 항목만 바꾼다.

- 연결과 보안 항목은 기본이 로컬 전용이라 원격(Telegram, 원격 웹)에서 바꾸려 하면 거부한다.
- 비밀(토큰)은 스키마에 없으므로 이 함수로 쓸 수 없다.
- PyYAML로 다시 쓰므로 주석은 사라진다. 바꾸기 전 내용은 config.yaml.bak에 남긴다.
"""

from __future__ import annotations

import copy
import os
import threading
from pathlib import Path
from typing import Any

import yaml

from ohbuba import config_schema
from ohbuba.config import DEFAULTS, ohbuba_home, read_problem
from ohbuba.errors import ConfigError
from ohbuba.fileio import write_private

HEADER = "# ohbuba가 고쳐 쓴 설정 파일입니다(주석은 남지 않음). 바꾸기 전 내용은 config.yaml.bak에 있습니다.\n"
REMOTE_DENIED = "이 컴퓨터에서 변경하세요."
# 읽고-고치고-쓰기를 한 번에 하나만(웹 요청과 커널이 다른 스레드에서 쓴다. 설정 감시도 같이 쓴다. 점검 A 중간 #5)
WRITE_LOCK = threading.RLock()
_GENERATION = 0  # 이 프로세스가 설정 파일을 쓴 횟수(설정 감시가 사용자 경로의 저장을 알아본다)


def generation() -> int:
    return _GENERATION


def note_write() -> None:
    """이 프로세스의 사용자 경로가 설정 파일을 썼다(update 말고 직접 쓰는 곳이 부른다)."""
    global _GENERATION
    _GENERATION += 1


def config_file(override: Path | None = None) -> Path:
    return override if override is not None else ohbuba_home() / "config.yaml"


def read_raw(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ConfigError("설정 파일을 읽을 수 없음", read_problem(exc),
                          "config.yaml의 문법을 확인하세요.") from exc
    if not isinstance(data, dict):
        raise ConfigError("설정 파일의 최상위가 표(키: 값)가 아님", type(data).__name__,
                          "config.yaml을 `키: 값` 형식으로 고치세요.")
    return data


def check_change(path: str, *, remote: bool) -> None:
    setting = config_schema.BY_PATH.get(path)
    if setting is None:
        raise ConfigError(f"알 수 없는 설정 항목: {path}", "설정 스키마에 없는 항목은 바꿀 수 없습니다.",
                          "항목 이름을 확인하세요.")
    if remote and not setting.remote_changeable:
        raise ConfigError(f"원격에서는 바꿀 수 없는 설정: {path}", "연결과 보안 설정은 이 컴퓨터에서만 바꿉니다.",
                          REMOTE_DENIED)


def _write_private(path: Path, data: bytes) -> None:
    path.write_bytes(data)
    if os.name != "nt":
        os.chmod(path, 0o600)  # 이미 있던 644 파일도 고친다


def update(changes: dict[str, Any], *, path: Path | None = None, remote: bool = False) -> Path:
    """항목(점으로 이은 경로) 값을 바꾸고 검증한 뒤 저장한다. 모르는 키와 다른 값은 그대로 둔다."""
    for key in changes:
        check_change(key, remote=remote)
    with WRITE_LOCK:
        return _update(changes, config_file(path))


def _update(changes: dict[str, Any], target: Path) -> Path:
    raw = read_raw(target)
    new = copy.deepcopy(raw)
    for key, value in changes.items():
        node = new
        *parents, leaf = key.split(".")
        for part in parents:
            child = node.get(part)
            if not isinstance(child, dict):
                child = {}
                node[part] = child
            node = child
        node[leaf] = copy.deepcopy(value)
    new.setdefault("config_version", config_schema.CONFIG_VERSION)
    config_schema.validate(new, known_roots=frozenset(DEFAULTS),
                           known_keys={"limits": frozenset(DEFAULTS["limits"]), "context": frozenset(DEFAULTS["context"])})  # 틀린 값이면 저장하지 않고 ConfigError
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)  # 처음 만드는 상태 폴더는 소유자만(점검 B S14)
    if target.is_file():
        before = target.read_bytes()
        orig = target.with_name(target.name + ".orig")
        if not orig.exists():  # 처음 바꾸기 전의 원본(주석 포함)을 한 번만 남긴다(점검 B S7)
            _write_private(orig, before)
        _write_private(target.with_name(target.name + ".bak"), before)
    # 바꾼 뒤 config.yaml도 600(점검 B S14), 바꾸기 전에 디스크에 내린다(점검 B S7)
    write_private(target, HEADER + yaml.safe_dump(new, allow_unicode=True, sort_keys=False))
    note_write()
    return target
