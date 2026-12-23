"""실행 단위 출처 꼬리표(카드 감소 A2 5.1).

외부 글을 읽은 실행에 꼬리표를 붙이고, 판정 모듈(A2 규칙)이 그 실행의 외부 행동과 비밀 읽기를 카드나 거부로 올린다.

- 강한 꼬리표: 웹 가져오기·검색 결과, 메신저 전달·첨부(첨부 보관 폴더), 가져온 문서(doc_read), 화면 이미지 속 글,
  외부에서 온 도구 출력(사용자 도구·외부 앱, 셸의 네트워크 명령), 스킬·도구 글.
- 약한 꼬리표: 내려받은 폴더와 이번 세션에 새로 복제한 저장소의 파일, 네트워크 명령이 아닌 셸 출력(초기안).
- 사용자가 직접 쓴 글과 사용자의 프로젝트 파일(작업 공간, 사용자가 지목한 폴더)은 꼬리표 대상이 아니다.

범위가 넓으면 카드가 늘고 좁으면 구멍이 나므로 이 범위는 초기안이며 사용 데이터로 조정한다.
명령 문자열로 네트워크 명령을 알아보는 것은 보안선이 아니라 편의다(스크립트 안의 통신은 잡지 못한다).
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from ohbuba.safety.pathcheck import is_within
from ohbuba.safety.paths import resolve_home

STRONG, WEAK, NONE = "strong", "weak", ""
_RANK = {NONE: 0, WEAK: 1, STRONG: 2}

STRONG_TOOLS = frozenset({"web_fetch", "doc_read", "screen_capture", "skill_load", "skill_find"})
DOWNLOAD_DIRS = ("Downloads", "다운로드")  # 내려받은 폴더(홈 바로 아래)

_NETWORK_SHELL = re.compile(
    r"(?i)(?:^|[\s;&|(])(?:curl|wget|invoke-webrequest|invoke-restmethod|iwr|irm|scp|sftp|rsync|ssh|nc|ncat)(?:\.exe)?(?=\s|$)"
    r"|\bgit\s+(?:clone|fetch|pull)\b|\bgh\s+(?:repo\s+clone|api|release\s+download)\b|\bpip\s+download\b"
)
_RUN_AS = frozenset({"sudo", "doas", "su", "xargs", "runas", "gsudo", "pkexec"})
_CLONE = re.compile(r"\bgit\s+clone\s+(?:-{1,2}[\w-]+(?:[ =]\S+)?\s+)*(?P<url>\S+)(?:\s+(?P<dir>[^\s;&|]+))?")


def stronger(a: str, b: str) -> str:
    return a if _RANK.get(a, 0) >= _RANK.get(b, 0) else b


def is_network_shell(command: str, *, shell: str | None = None) -> bool:
    """명령의 각 토막 머리가 네트워크 명령인가(`echo curl ...`처럼 글자로만 들어 있는 것은 아니다)."""
    from ohbuba.safety.shellrisk import _base, _first_cmd, _split

    try:
        segs = _split(command or "", shell or ("powershell" if os.name == "nt" else "posix"))
    except ValueError:  # 따옴표가 맞지 않는 등 나눌 수 없으면 글자로 찾는다(넓게 본다)
        return bool(_NETWORK_SHELL.search(command or ""))
    for seg in segs:
        i = _first_cmd(seg.words)
        while i < len(seg.words) and (_base(seg.words[i]) in _RUN_AS or seg.words[i].startswith("-")):
            i += 1  # sudo·xargs 같은 앞머리와 그 옵션은 건너뛴다
        if i < len(seg.words) and _NETWORK_SHELL.match(" ".join([_base(seg.words[i]), *seg.words[i + 1:]])):
            return True
    return False


def clone_target(command: str, cwd: str) -> str | None:
    """`git clone <주소> [폴더]`가 만드는 폴더의 실제 경로(약한 꼬리표용). 없으면 None."""
    m = _CLONE.search(command or "")
    if m is None:
        return None
    folder = m.group("dir")
    if not folder:
        name = m.group("url").rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1]
        folder = name[:-4] if name.endswith(".git") else name
    if not folder:
        return None
    path = folder if os.path.isabs(folder) else os.path.join(cwd, folder)
    return os.path.realpath(path)


def _under_downloads(real: str, home: str) -> bool:
    home_real = os.path.realpath(home)
    return any(is_within(real, os.path.join(home_real, d)) for d in DOWNLOAD_DIRS)


def tag_for_tool(tool: Any, args: dict[str, Any], *, home: str, ws_roots: tuple[str, ...], cloned: Iterable[str] = (),
                 upload_root: Path | None = None) -> str:
    """도구 결과를 모델이 읽었을 때 그 실행에 붙일 꼬리표."""
    name = getattr(tool, "name", "")
    if name in STRONG_TOOLS or getattr(tool, "user_tool", False):
        return STRONG
    command = args.get(getattr(tool, "shell_command_param", "") or "command")
    if getattr(tool, "shell_command_param", None) and isinstance(command, str):
        # 네트워크 명령의 출력은 강한 꼬리표. 그 밖의 셸 출력은 무엇을 읽었는지(예: 내려받은 파일 cat) 코드가 알 수 없어
        # 약한 꼬리표로 둔다(2F-27의 '도구 출력을 본 뒤 삭제는 카드 유지'를 지킨다). 초기안이며 사용 데이터로 조정한다.
        return STRONG if is_network_shell(command) else WEAK
    raw = args.get("path")
    if name == "files_read" and isinstance(raw, str) and raw.strip():
        full = resolve_home(raw, home=home)
        real = os.path.realpath(full if os.path.isabs(full) else os.path.join(ws_roots[0], full))
        if upload_root is not None and is_within(real, upload_root):
            return STRONG  # 메신저·웹으로 받은 첨부
        if any(is_within(real, c) for c in cloned):
            return WEAK  # 이번 세션에 새로 복제한 저장소(작업 공간 안이라도)
        if any(is_within(real, r) for r in ws_roots):
            return NONE  # 사용자의 프로젝트 파일
        if _under_downloads(real, home):
            return WEAK
    return NONE
