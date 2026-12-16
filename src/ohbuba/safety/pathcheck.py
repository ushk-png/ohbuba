"""경로가 어떤 폴더 안인가: 읽기 판정과(2-C에서) 요청 출처 비교가 함께 쓰는 한 곳.

- 심볼릭 링크를 푼 실제 경로로 비교한다. 없는 경로는 가장 가까운 존재하는 상위 경로까지 풀고 나머지를 붙인다.
- 비교는 문자열 앞부분이 아니라 경로 구성요소 단위다(`/a/build`와 `/a/build_old`는 다르다).
- 대소문자는 OS별로 나눈다: Linux는 구분, macOS·Windows는 구분하지 않는다.
- 디스크에 없는 형식(다른 OS의 경로, 예: Linux에서 `C:\\x`)은 문자열로만 정리해 비교한다.
"""

from __future__ import annotations

import os
import posixpath
import re
import sys
from pathlib import Path

_DRIVE = re.compile(r"^[A-Za-z]:")


def default_case_sensitive() -> bool:
    """이 운영체제의 경로가 대소문자를 구분하는가(Linux만 구분)."""
    return sys.platform.startswith("linux")


def _clean(path: str | Path) -> str:
    text = str(path).strip().replace("\\", "/")
    return posixpath.normpath(text) if text else text


def _on_this_disk(text: str) -> bool:
    """이 컴퓨터에서 실제로 풀 수 있는 절대 경로 형식인가."""
    if os.name == "nt":
        return bool(_DRIVE.match(text)) or text.startswith("//")
    return text.startswith("/")


def real_path(path: str | Path) -> str:
    """링크를 푼 실제 경로(`/` 구분 문자열). 풀 수 없는 형식이면 정리만 한 문자열."""
    raw = str(path).strip().replace("\\", "/")
    if not _on_this_disk(raw):
        return _clean(raw)
    text = _clean(raw)  # 실패했을 때 쓸 정리한 글자
    try:
        return _clean(Path(raw).resolve())  # `링크/..`는 링크를 따라간 뒤에 접어야 하므로 정리하기 전의 글자를 푼다  # strict=False: 없는 뒷부분은 그대로 붙는다
    except (OSError, RuntimeError):  # 링크가 순환하는 경우 등: 풀지 못하면 정리한 글자로 비교한다(안쪽으로 보지 않게 아래에서 걸러진다)
        return text


def _parts(text: str, case_sensitive: bool) -> tuple[str, ...]:
    text = text if case_sensitive else text.casefold()
    return tuple(p for p in text.split("/") if p not in ("", "."))


def is_within(path: str | Path, root: str | Path, *, case_sensitive: bool | None = None) -> bool:
    """path가 root 자신이거나 그 안쪽인가. 둘 다 링크를 푼 실제 경로로 비교한다."""
    sensitive = default_case_sensitive() if case_sensitive is None else case_sensitive
    a, b = real_path(path), real_path(root)
    if case_sensitive is None and (_DRIVE.match(a) or _DRIVE.match(b)):
        sensitive = False  # 드라이브 글자가 있는 Windows 경로는 어느 OS에서 비교해도 대소문자를 가리지 않는다
    if a.startswith("/") != b.startswith("/") or _DRIVE.match(a) is None and _DRIVE.match(b) is not None:
        return False  # 한쪽만 절대 경로면 안쪽이라고 볼 수 없다
    pa, pb = _parts(a, sensitive), _parts(b, sensitive)
    return len(pa) >= len(pb) and pa[: len(pb)] == pb
