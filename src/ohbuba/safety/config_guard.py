"""설정 파일 감시(Rev 2.2). 모델이 도구로 보호 설정을 몰래 바꾸면 되돌린다.

게이트는 OhBuba 설정 폴더를 건드리는 명령에 항상 카드를 띄우지만, 셸 명령은 문자열로 판단하므로 놓칠 수 있다.
그래서 도구를 실행하기 전과 뒤의 config.yaml을 비교한다. 이 프로세스의 사용자 경로(웹 설정 화면, CLI 명령,
Telegram 명령)는 config_store를 거치며 세대 번호를 올리므로, 세대가 그대로인데 보호 항목이 바뀌었다면
도구(다른 프로세스)가 바꾼 것이다. 그때 보호 항목만 이전 값으로 되돌리고 알린다.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from ohbuba import config_store
from ohbuba.fileio import write_private
from ohbuba.safety.scope import is_protected_key


@dataclass(frozen=True)
class Snapshot:
    path: Path
    data: bytes | None  # None이면 파일이 없었음
    generation: int


def _flatten(node: Any, prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    if isinstance(node, dict):
        for key, value in node.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            if isinstance(value, dict) and value:
                out.update(_flatten(value, path))
            else:
                out[path] = value
    return out


def _protected(raw: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in _flatten(raw).items() if is_protected_key(k)}


def _parse(data: bytes | None) -> dict[str, Any] | None:
    if data is None:
        return {}
    try:
        loaded = yaml.safe_load(data.decode("utf-8")) or {}
    except (UnicodeDecodeError, yaml.YAMLError):
        return None
    return loaded if isinstance(loaded, dict) else None


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except OSError:
        return None


def _set(raw: dict[str, Any], dotted: str, value: Any) -> None:
    node = raw
    *parents, leaf = dotted.split(".")
    for part in parents:
        child = node.get(part)
        if not isinstance(child, dict):
            child = {}
            node[part] = child
        node = child
    node[leaf] = value


def _delete(raw: dict[str, Any], dotted: str) -> None:
    node: Any = raw
    *parents, leaf = dotted.split(".")
    for part in parents:
        node = node.get(part) if isinstance(node, dict) else None
        if node is None:
            return
    if isinstance(node, dict):
        node.pop(leaf, None)


class ConfigGuard:
    def __init__(self, path: Path) -> None:
        self.path = path

    def snapshot(self) -> Snapshot:
        return Snapshot(self.path, _read(self.path), config_store.generation())

    def restore_if_changed(self, snap: Snapshot) -> list[str]:
        """도구가 보호 항목을 바꿨으면 되돌리고 바뀐 키 목록을 돌려준다. 바뀐 게 없으면 빈 목록."""
        with config_store.WRITE_LOCK:  # 판단과 되돌리기 사이에 사용자 경로가 저장하지 못하게
            return self._restore(snap)

    def _restore(self, snap: Snapshot) -> list[str]:
        now = _read(snap.path)
        if now == snap.data or config_store.generation() != snap.generation:
            return []  # 그대로이거나, 이 프로세스의 사용자 경로가 저장했다
        before = _parse(snap.data)
        after = _parse(now)
        if before is None:
            return []  # 원래도 읽을 수 없던 파일은 건드리지 않는다
        if after is None or now is None:  # 깨지거나 지워짐: 원래 파일로 되돌린다
            self._write_bytes(snap.data)
            return ["(설정 파일 전체)"]
        old, new = _protected(before), _protected(after)
        changed = sorted(k for k in set(old) | set(new) if old.get(k, _MISSING) != new.get(k, _MISSING))
        if new.get("channels.telegram.locked") is True:  # 잠그는 쪽 변경(다른 터미널의 잠금 명령)은 되돌리지 않는다
            changed = [k for k in changed if k != "channels.telegram.locked"]
        if not changed:
            return []
        fixed = dict(after)
        for key in changed:
            if key in old:
                _set(fixed, key, old[key])
            else:
                _delete(fixed, key)
        self._write_bytes((config_store.HEADER + yaml.safe_dump(fixed, allow_unicode=True, sort_keys=False)).encode())
        return changed

    def _write_bytes(self, data: bytes | None) -> None:
        if data is None:
            try:
                self.path.unlink()
            except OSError:
                pass
            return
        write_private(self.path, data)


_MISSING = object()
