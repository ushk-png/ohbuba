"""비밀 값 저장(C4). OS 보안 저장소를 먼저 쓰고, 없으면 ~/.ohbuba/secrets 파일(소유자만 읽기, 600)에 둔다.

- OS 보안 저장소는 keyring 라이브러리를 통해 쓴다(macOS 키체인, Windows 자격 증명 관리자, Linux Secret Service).
  keyring이 없거나 쓸 수 있는 저장소가 없으면 파일로 대신한다. 어느 쪽인지는 ohbuba doctor가 알려 준다.
- config.yaml에는 비밀을 쓰지 않는다. 화면과 기록에는 앞 몇 글자만(mask) 보인다.
- Windows에서는 파일 권한(600)을 POSIX처럼 확인할 수 없다(사용자 프로필 폴더의 기본 권한을 따른다).
"""

from __future__ import annotations

import contextlib
import json
import os
import stat
from pathlib import Path
from typing import Any

from ohbuba.config import ohbuba_home

SERVICE = "ohbuba"
TELEGRAM_TOKEN = "telegram_bot_token"
KEYCHAIN = "keychain"
FILE = "file"
LABELS = {KEYCHAIN: "OS 보안 저장소", FILE: "비밀 파일(~/.ohbuba/secrets)"}
STORE_VERSION = 1


def mask(value: str | None) -> str:
    """앞 4자만 보인다. 짧은 값은 아무것도 보이지 않는다."""
    if not value or len(value) <= 8:
        return "…"
    return value[:4] + "…"


class FileBackend:
    def __init__(self, path: Path) -> None:
        self.path = path

    def _read(self) -> dict[str, str]:
        if not self.path.is_file():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        values = data.get("secrets") if isinstance(data, dict) else None
        return {str(k): str(v) for k, v in values.items()} if isinstance(values, dict) else {}

    def _write(self, values: dict[str, str]) -> None:
        if not values:
            self.path.unlink(missing_ok=True)
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            os.chmod(self.path.parent, 0o700)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.unlink(missing_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump({"version": STORE_VERSION, "secrets": values}, out)
        os.replace(tmp, self.path)
        if os.name != "nt":
            os.chmod(self.path, 0o600)

    def get(self, name: str) -> str | None:
        return self._read().get(name)

    def set(self, name: str, value: str) -> None:
        values = self._read()
        values[name] = value
        self._write(values)

    def delete(self, name: str) -> bool:
        values = self._read()
        if name not in values:
            return False
        del values[name]
        self._write(values)
        return True

    def mode_ok(self) -> bool | None:
        """소유자만 읽고 쓸 수 있는가. 파일이 없거나 Windows면 None(확인하지 않음)."""
        if not self.path.exists() or os.name == "nt":
            return None
        return stat.S_IMODE(self.path.stat().st_mode) & 0o077 == 0


class KeyringBackend:
    """keyring 모듈(또는 같은 함수를 가진 대역)을 감싼다."""

    def __init__(self, module: Any) -> None:
        self._k = module

    def get(self, name: str) -> str | None:
        return self._k.get_password(SERVICE, name)

    def set(self, name: str, value: str) -> None:
        self._k.set_password(SERVICE, name, value)

    def delete(self, name: str) -> bool:
        try:
            self._k.delete_password(SERVICE, name)
        except Exception:  # 없는 값이면 keyring이 PasswordDeleteError를 낸다
            return False
        return True


def system_keyring() -> KeyringBackend | None:
    """쓸 수 있는 OS 보안 저장소. keyring이 없거나 저장소가 없으면(우선순위 0 이하) None."""
    try:
        import keyring
    except ImportError:
        return None
    try:
        backend = keyring.get_keyring()
        if float(getattr(backend, "priority", 0)) <= 0:
            return None
    except Exception:
        return None
    return KeyringBackend(keyring)


_AUTO: Any = object()


class SecretStore:
    def __init__(self, keychain: KeyringBackend | None = _AUTO, file_path: Path | None = None) -> None:
        self.keychain = system_keyring() if keychain is _AUTO else keychain
        self.file = FileBackend(file_path or ohbuba_home() / "secrets")

    def save(self, name: str, value: str) -> str:
        """저장하고 저장한 곳(keychain/file)을 돌려준다. 다른 곳에 남은 옛 값은 지운다."""
        if self.keychain is not None:
            try:
                self.keychain.set(name, value)
            except Exception:
                pass
            else:
                self.file.delete(name)
                return KEYCHAIN
        self.file.set(name, value)
        return FILE

    def load(self, name: str) -> tuple[str | None, str | None]:
        if self.keychain is not None:
            with contextlib.suppress(Exception):
                value = self.keychain.get(name)
                if value:
                    return value, KEYCHAIN
        value = self.file.get(name)
        return (value, FILE) if value else (None, None)

    def delete(self, name: str) -> list[str]:
        removed = []
        if self.keychain is not None:
            with contextlib.suppress(Exception):
                if self.keychain.delete(name):
                    removed.append(KEYCHAIN)
        if self.file.delete(name):
            removed.append(FILE)
        return removed
