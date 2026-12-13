"""미리 붙이기: 요청에 파일명이나 오류 문구가 있으면 첫 모델 호출 전에 코드가 그 조각을 붙인다.

파일명이 없는 요청에는 아무것도 붙이지 않는다. 한도 안에서만 붙이고, 비밀 파일은 붙이지 않는다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from ohbuba.errors import ToolError
from ohbuba.tools.files_read import read_text_lines, render_numbered
from ohbuba.tools.truncate import truncate_text
from ohbuba.tools.workspace import Workspace

MAX_FILES = 3
HEAD_LINES = 60
ERROR_CONTEXT = 10

# 파일명 후보: 확장자가 있는 토큰. 실제로 작업 공간 안에 있는 파일만 남긴다.
_NAME = r"(?:[\w.\-]+[\\/])*[\w.\-]+\.[A-Za-z0-9]{1,8}"
# 경계는 ASCII 기준: 한국어 조사가 바로 붙은 "app.py의"도 찾아야 한다
_BARE = re.compile(rf"(?<![A-Za-z0-9_\\/.\-]){_NAME}(?![A-Za-z0-9_])")
# 오류 위치: File "x.py", line 42 / x.py:42 / x.py:42:7 / x.py(42)
_AT = [
    re.compile(rf'File "(?P<p>{_NAME})", line (?P<n>\d+)'),
    re.compile(rf"(?<![A-Za-z0-9_\\/.\-])(?P<p>{_NAME}):(?P<n>\d+)(?::\d+)?"),
    re.compile(rf"(?<![A-Za-z0-9_\\/.\-])(?P<p>{_NAME})\((?P<n>\d+)\)"),
]
_SECRET_NAME = re.compile(
    r"(^\.env($|\.)|\.pem$|\.key$|\.p12$|\.pfx$|id_(rsa|dsa|ecdsa|ed25519)|auth\.json$|"
    r"credential|secret|\.netrc$)", re.IGNORECASE)


@dataclass(frozen=True)
class Snippet:
    display: str
    path: Path
    start: int
    end: int
    total: int
    body: str
    complete: bool  # 파일 전체가 들어갔는가


def find_candidates(request: str) -> list[tuple[str, int | None]]:
    """요청에서 (파일명, 오류 줄) 후보를 나타난 순서로. 줄이 있는 것이 우선한다."""
    found: dict[str, int | None] = {}
    for pattern in _AT:
        for match in pattern.finditer(request):
            found[match.group("p")] = int(match.group("n"))
    for match in _BARE.finditer(request):
        found.setdefault(match.group(0), None)
    return list(found.items())


def collect(request: str, workspace: Workspace, *, max_chars: int) -> list[Snippet]:
    snippets: list[Snippet] = []
    budget = max_chars
    for name, line_no in find_candidates(request):
        if len(snippets) >= MAX_FILES or budget <= 0:
            break
        if _SECRET_NAME.search(Path(name).name):
            continue
        try:
            path = workspace.resolve(name)
        except ToolError:
            continue
        if not workspace.fs.is_file(path):
            continue
        try:
            lines = read_text_lines(workspace.fs.read_bytes(path), name)
        except ToolError:
            continue
        total = len(lines)
        if total == 0:
            continue
        if line_no is not None:
            start, end = max(1, line_no - ERROR_CONTEXT), min(total, line_no + ERROR_CONTEXT)
            if start > total:
                start, end = 1, min(total, HEAD_LINES)
        else:
            start, end = 1, min(total, HEAD_LINES)
        body = render_numbered(lines, start, end)
        cut = truncate_text(body, max_chars=budget, max_lines=HEAD_LINES * 2)
        budget -= len(cut.text)
        complete = start == 1 and end == total and not cut.truncated
        snippets.append(Snippet(workspace.display(path), path, start, end, total, cut.text, complete))
    return snippets


def render(snippets: list[Snippet]) -> str:
    parts = [
        f"[코드가 미리 붙인 조각: {s.display} {s.start}-{s.end}줄 (전체 {s.total}줄)]\n{s.body}"
        for s in snippets
    ]
    return "\n\n".join(parts)
