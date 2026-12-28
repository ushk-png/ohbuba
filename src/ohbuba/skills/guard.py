"""모델의 파일 도구·셸이 스킬의 보호 경로를 건드리지 못하게 한다(카드 없이 거부).

- 쓰기 금지: skills/(활성 폴더), drafts/(초안 전용 도구만 쓴다), registry.json, skill_trash/
- 읽기도 금지: registry.json, skill_trash/
셸 명령 글자 검사는 완전하지 않다. 우회돼도 해시 대조가 마지막 방어선이다(바뀐 스킬은 꺼진다)."""

from __future__ import annotations

import os
import sys
from typing import Any

from ohbuba.safety.scope import _expand, _norm, home_dirs

WRITE_DENY = ("skills", "drafts", "registry.json", "skill_trash", "tools")
READ_DENY = ("registry.json", "skill_trash")
KNOWHOW_FILES = ("knowhow.jsonl", "knowhow_meta.jsonl", "knowhow_candidates.jsonl")  # 승인 카드와 웹에서만 바뀐다
SEALED: list[str] = []  # 방법 비교의 작업 프로세스만 채운다: 실제 어부바 폴더(아래 전부를 읽지도 쓰지도 못한다)
SHELL_READABLE = ("skills", "drafts", "tools")  # 셸에서도 읽기 명령은 된다(파일 도구와 같게)
_READ_ONLY_CMDS = frozenset({"cat", "head", "tail", "grep", "egrep", "rg", "ls", "wc", "stat", "diff", "type",
                             "get-content", "gc", "select-string", "sls"})
DENY_TEXT = ("스킬·도구의 활성 폴더, 초안 폴더, 레지스트리, 휴지통은 모델의 파일 도구와 셸로 다룰 수 없습니다"
             "(보호 항목). 초안은 초안 전용 도구로만 쓰고, 승인·켜기·삭제는 사용자가 이 컴퓨터에서 직접 합니다.")


def _parts_under(raw: str, ohbuba_home: str, home: str, ws_root: str) -> str | None:
    """경로가 설정 폴더 아래면 그 안의 첫 조각(소문자), 아니면 None."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = _expand(raw, home)
    if not (text.startswith(("/", "\\")) or os.path.isabs(text)):
        text = f"{ws_root}/{text}"
    candidates = [_norm(text)]
    try:
        candidates.append(_norm(os.path.realpath(text)))
    except OSError:
        pass
    for root in home_dirs(ohbuba_home):
        for c in candidates:
            a, b = (c.lower(), root.lower()) if os.name == "nt" else (c, root)
            if a.startswith(b + "/"):
                return a[len(b) + 1:].split("/")[0].lower()
    return None


def _in_compare(raw: str, ohbuba_home: str, home: str, ws_root: str) -> bool:
    text = _expand(raw, home)
    if not (text.startswith(("/", "\\")) or os.path.isabs(text)):
        text = f"{ws_root}/{text}"
    candidates = [_norm(text), _norm(os.path.realpath(text))]
    fold = os.name == "nt" or sys.platform == "darwin"
    for root in home_dirs(ohbuba_home):
        base = f"{root}/safety/compare"
        for c in candidates:
            a, b = (c.lower(), base.lower()) if fold else (c, base)
            if a == b or a.startswith(b + "/"):
                return True
    return False


def path_denied(raw: str, *, write: bool, ohbuba_home: str, home: str, ws_root: str) -> bool:
    first = _parts_under(raw, ohbuba_home, home, ws_root)
    if first == "safety" and _in_compare(raw, ohbuba_home, home, ws_root):
        return True  # 시험 문제의 검사와 원본은 읽지도 쓰지도 못한다(비교 중에 답을 보지 못하게)
    if first == "safety" and raw.replace("\\", "/").rstrip("/").lower().endswith(KNOWHOW_FILES):
        return True  # 노하우는 승인 카드와 웹 삭제로만 바뀐다
    if first is None:
        return False
    return first in (WRITE_DENY if write else READ_DENY)


def _only_reads(expanded: str) -> bool:
    """모든 조각이 파일을 읽기만 하는 명령인가. 치환·변수·리다이렉션·상위 경로가 있으면 아니다."""
    from ohbuba.safety.shellrisk import _base, _first_cmd, _split

    if any(mark in expanded for mark in ("`", "$", "(", "{", "..")):
        return False
    segs = _split(expanded, "powershell" if os.name == "nt" else "bash")
    return bool(segs) and all(
        not s.redirects and s.words and _first_cmd(s.words) == 0 and _base(s.words[0]).lower() in _READ_ONLY_CMDS
        and not any(w.startswith(("--pre", "--hostname-bin")) for w in s.words) for s in segs)


def shell_denied(command: str, *, ohbuba_home: str, home: str) -> bool:
    """셸 명령 글자에 보호 경로가 보이면 거부한다. 스킬·초안·도구 폴더를 읽기만 하는 명령은 둔다. 완전하지 않다."""
    text = command.replace("\\", "/")
    expanded = text.replace("${HOME}", home).replace("$HOME", home).replace("~/", home + "/")
    for var in ("$env:USERPROFILE", "$env:HOME", "%USERPROFILE%"):
        expanded = expanded.replace(var, home)
    low = expanded.replace("\\", "/").lower()  # 펼쳐 넣은 Windows 홈의 역슬래시까지 맞춘다
    reads = _only_reads(expanded)
    roots = {r.replace("\\", "/").lower() for r in home_dirs(ohbuba_home)}
    roots.add((home.replace("\\", "/").rstrip("/") + "/.ohbuba").lower())
    for root in roots:
        start = 0
        while True:
            at = low.find(root, start)
            if at < 0:
                break
            tail = low[at + len(root):]
            start = at + 1
            if not tail.startswith("/"):
                continue
            first = tail[1:].split("/")[0]
            if tail.startswith(tuple(f"/safety/{name}" for name in KNOWHOW_FILES)):
                return True
            if tail == "/safety/compare" or tail.startswith(("/safety/compare/", "/safety/compare ", "/safety/compare'",
                                                           '/safety/compare"')):
                return True
            for stop in (" ", "'", '"', ";", "|", "&", ")", ">", "<", "*", "`"):
                first = first.split(stop)[0]
            if reads and first in SHELL_READABLE:
                continue
            if first in WRITE_DENY or first.startswith(("skills", "registry", "skill_trash", "drafts")):
                return True
    return False


def _sealed(tool: Any, args: dict[str, Any], params: Any, home: str, ws_root: str) -> bool:
    for root in SEALED:
        if any(isinstance(args.get(p), str) and _parts_under(args[p], root, home, ws_root) is not None for p in params):
            return True
        command = args.get(getattr(tool, "shell_command_param", None) or "")
        if isinstance(command, str) and any(r in command for r in (root, os.path.realpath(root))):
            return True
    return False


def check(tool: Any, args: dict[str, Any], *, ohbuba_home: str, home: str, ws_root: str, read_only: bool) -> bool:
    """이 호출이 스킬 보호 경로를 건드리면 True(거부)."""
    if getattr(tool, "skill_store_tool", False):
        return False  # 스킬 전용 도구는 코드가 경로를 정한다
    params = dict.fromkeys(("path", *getattr(tool, "path_params", ())))
    if SEALED and _sealed(tool, args, params, home, ws_root):
        return True
    for param in params:
        raw = args.get(param)
        if isinstance(raw, str) and path_denied(raw, write=not read_only, ohbuba_home=ohbuba_home, home=home,
                                                ws_root=ws_root):
            return True
    command_param = getattr(tool, "shell_command_param", None)
    if command_param:
        command = args.get(command_param)
        if isinstance(command, str) and shell_denied(command, ohbuba_home=ohbuba_home, home=home):
            return True
    return False
