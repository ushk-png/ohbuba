"""파일을 찾지 못했을 때 같은 폴더의 비슷한 이름 안내(2F-6b G2).

폴더 목록도 정보이므로 작업 공간 안의 민감하지 않고 보호 대상이 아닌 폴더에서만 하고, 비밀·보호 이름은 후보에서 뺀다.
이름만 보며 파일 내용은 읽지 않는다. 판정 함수는 safety의 것을 불러 쓴다."""

from __future__ import annotations

import difflib
import os
from pathlib import Path

from ohbuba.config import ohbuba_home
from ohbuba.safety.backup import looks_secret
from ohbuba.safety.paths import is_sensitive_path
from ohbuba.safety.scope import under_ohbuba_home
from ohbuba.tools.workspace import Workspace

MAX_HINTS = 3
MAX_ENTRIES = 2000  # 폴더 항목이 이보다 많으면 안내하지 않는다(처리 시간 상한)
CUTOFF = 0.6  # difflib 유사도(0~1)


def _private(path: Path, ws: Workspace) -> bool:
    return is_sensitive_path(str(path), base=str(ws.primary)) or under_ohbuba_home(
        str(path), ohbuba_home=str(ohbuba_home()), home=os.path.expanduser("~"))


def similar_hint(missing: Path, ws: Workspace) -> str:
    """오류에 덧붙일 글. 안내할 수 없거나 비슷한 이름이 없으면 빈 문자열."""
    folder = missing.parent
    if not any(folder == root or root in folder.parents for root in ws.roots) or _private(folder, ws):
        return ""
    names: list[str] = []
    try:
        with os.scandir(folder) as entries:
            for count, entry in enumerate(entries, start=1):
                if count > MAX_ENTRIES:
                    return ""
                if entry.name.isprintable() and entry.is_file(follow_symlinks=False):  # 링크는 후보가 아니다
                    names.append(entry.name)
    except OSError:
        return ""
    by_lower = {name.lower(): name for name in names
                if not looks_secret(name) and not _private(folder / name, ws)}
    close = difflib.get_close_matches(missing.name.lower(), list(by_lower), n=MAX_HINTS, cutoff=CUTOFF)
    if not close:
        return ""
    return (f"\n혹시 이 파일인가요: {', '.join(by_lower[c] for c in close)}"
            "\n(이름이 비슷할 뿐 같은 파일이라는 뜻은 아닙니다.)")
