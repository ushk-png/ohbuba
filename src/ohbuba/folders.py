"""접근 폴더: 작업 폴더 밖에서 파일 도구가 다룰 수 있게 사용자가 설정에 더한 폴더.

- 설정 `policy.folders`(`[{path, write}]`). `policy.`는 보호 설정이라 도구가 바꾸면 설정 감시가 되돌린다.
- 더하기·빼기는 이 컴퓨터의 웹 화면에서만 한다. 실행 중인 값은 메모리에 두고 시작할 때와 그 화면에서만 바꾼다
  (도구가 설정 파일을 고쳐도 실행 중인 범위는 넓어지지 않는다).
- 기본은 읽기만이고 쓰기는 폴더마다 켠다. 파일 도구(files_read, files_search, doc_read, files_edit, files_delete)만 따른다.
  셸은 샌드박스가 없어 읽기 전용이 강제되지 않는다(승인 방식은 작업 폴더 밖과 같다).
"""

from __future__ import annotations

import os
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ohbuba import config_store
from ohbuba.config import ohbuba_home
from ohbuba.safety.pathcheck import is_within
from ohbuba.safety.paths import is_sensitive_path, short_home

KEY = "policy.folders"
MAX_FOLDERS = 20
SHELL_WARNING = "셸 명령에는 읽기 전용이 강제되지 않습니다. 명령 실행은 지금처럼 작업 폴더 밖 규칙(위험하면 승인 카드)을 따릅니다."

# 로그인·토큰 파일이 있는 곳. 이 폴더, 그 안, 그 위 폴더는 더할 수 없다(홈 기준)
_HOME_SECRETS = (
    ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".config", ".codex", ".claude", ".grok", ".ohbuba",
    ".local/share/keyrings", ".local/share/opencode", "AppData",
    "Library/Keychains", "Library/Cookies", "Library/Safari",
    "Library/Application Support/Google/Chrome", "Library/Application Support/Chromium",
    "Library/Application Support/Firefox", "Library/Application Support/BraveSoftware",
    "Library/Application Support/Microsoft Edge",
)
# /System: macOS에서 홈을 가리키는 다른 경로(/System/Volumes/Data/…)로 위 목록을 비켜 가지 못하게
_SYSTEM_SECRETS = ("/etc", "/private/etc", "/proc", "/sys", "/dev", "/System", "/Library/Keychains")


class FolderError(ValueError):
    """더할 수 없는 이유(화면에 그대로 보인다)."""


@dataclass(frozen=True)
class Folder:
    path: str  # 링크와 `..`를 푼 실제 경로
    write: bool = False


def _home() -> str:
    return os.path.expanduser("~")


def install_root() -> Path:
    """실행 중인 어부바 코드의 위치(저장소에서 돌면 저장소 폴더). 쓰기를 허용하면 승인 코드를 스스로 고칠 수 있다."""
    package = Path(__file__).resolve().parent
    repo = package.parent.parent
    return repo if (repo / "pyproject.toml").is_file() else package


def refusal(raw: str, *, write: bool = False) -> str | None:
    """이 폴더를 더할 수 없는 이유. 더할 수 있으면 None."""
    if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
        return "폴더 경로를 적어 주세요."
    expanded = os.path.expanduser(raw.strip())
    if not os.path.isabs(expanded):
        return "전체 경로를 적어 주세요(`/`나 `~/`로 시작)."
    try:
        real = Path(expanded).resolve()
        if not real.is_dir():
            return "있는 폴더가 아닙니다."
    except (OSError, RuntimeError):
        return "열 수 없는 경로입니다."
    home = _home()
    if real == Path(real.anchor) or is_within(home, real):
        return "파일 시스템 전체, 홈 폴더 전체, 그 상위 폴더는 더할 수 없습니다."
    secrets = [os.path.join(home, p) for p in _HOME_SECRETS] + [str(ohbuba_home()), *_SYSTEM_SECRETS]
    if is_sensitive_path(str(real) + "/") or is_sensitive_path(str(real)) or any(
            is_within(p, real) or is_within(real, p) for p in secrets):
        return "로그인·토큰·키 파일이 있는 곳이나 그 상위 폴더는 더할 수 없습니다."
    if write:
        install = install_root()
        if is_within(install, real) or is_within(real, install):
            return "어부바가 실행 중인 코드 폴더에는 쓰기를 켤 수 없습니다(읽기만 가능)."
    return None


def secret_files(folder: str, limit: int = 3) -> list[str]:
    """폴더 바로 아래의 비밀값 모양 파일 이름(화면 경고용. 읽을 때는 어차피 카드로 묻는다)."""
    try:
        names = sorted(p.name for p in Path(folder).iterdir() if p.is_file())
    except OSError:
        return []
    return [n for n in names if is_sensitive_path(n)][:limit]


def parse(items: Any) -> tuple[Folder, ...]:
    """설정 값에서 쓸 수 있는 항목만. 손으로 고친 값이 거절 목록에 걸리면 버린다."""
    out: dict[str, Folder] = {}
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            continue
        write = item.get("write") is True
        raw = item["path"]
        if refusal(raw) is not None:
            continue
        real = str(Path(os.path.expanduser(raw)).resolve())
        out[real] = Folder(real, write and refusal(raw, write=True) is None)
    return tuple(out.values())[:MAX_FOLDERS]


_LOCK = threading.RLock()
_ACTIVE: tuple[Folder, ...] = ()


def active() -> tuple[Folder, ...]:
    return _ACTIVE


def activate(folders: Iterable[Folder]) -> None:
    global _ACTIVE
    with _LOCK:
        _ACTIVE = tuple(folders)


def load(config: Any) -> None:
    """시작할 때 설정 값을 실행 중인 값으로 올린다."""
    activate(parse((config.raw.get("policy") or {}).get("folders")))


def change(op: str, raw: str, *, write: bool = False, config_path: Path | None = None) -> tuple[Folder, ...]:
    """add | write(쓰기 켜고 끄기) | remove. 저장한 뒤 실행 중인 값에 바로 반영한다."""
    with _LOCK:
        items = {f.path: f for f in _ACTIVE}
        if op in ("add", "write"):
            why = refusal(raw, write=write)
            if why is not None:
                raise FolderError(why)
            real = str(Path(os.path.expanduser(raw.strip())).resolve())
            if op == "write" and real not in items:
                raise FolderError("목록에 없는 폴더입니다.")
            if real not in items and len(items) >= MAX_FOLDERS:
                raise FolderError(f"접근 폴더는 {MAX_FOLDERS}개까지 둘 수 있습니다.")
            items[real] = Folder(real, write)
        elif op == "remove":
            if items.pop(raw, None) is None:
                raise FolderError("목록에 없는 폴더입니다.")
        else:
            raise FolderError("알 수 없는 요청입니다.")
        config_store.update({KEY: [{"path": f.path, "write": f.write} for f in items.values()]},
                            path=config_path, unlisted=frozenset({KEY}))
        activate(items.values())
        return _ACTIVE


def view() -> dict[str, Any]:
    """설정 화면에 보일 값."""
    home = _home()
    return {"warning": SHELL_WARNING, "folders": [
        {"path": f.path, "shown": short_home(f.path, home=home), "write": f.write,
         "missing": not Path(f.path).is_dir(), "secrets": secret_files(f.path)} for f in _ACTIVE]}


def prompt_block() -> str:
    """모델에게 알리는 글(시스템 지시 뒤). 폴더가 없으면 빈 글."""
    if not _ACTIVE:
        return ""
    home = _home()
    lines = [f"- {short_home(f.path, home=home)} ({'읽기와 쓰기' if f.write else '읽기만'})" for f in _ACTIVE]
    return ("## 추가 접근 폴더\n사용자가 설정에서 더한 폴더입니다. 파일 도구에 전체 경로(`~/…`)를 주면 작업 폴더처럼 다룹니다. "
            "'읽기만' 폴더의 파일은 고치거나 지우지 마세요(셸 명령으로도).\n" + "\n".join(lines))
