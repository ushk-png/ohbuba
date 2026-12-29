"""실행의 감사 기록에서 후보 조건과 절차 초안 재료를 뽑는다. 모델은 부르지 않는다.

`call` 줄(인자)과 `result` 줄(실제로 실행됨, 성공 여부)을 해시로 잇는다. 승인 거절과 보안 거부는 `result` 줄이 없다.
도구 출력, 웹 본문, 파일 본문(detail과 본문 인자)은 읽지 않는다.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ohbuba.safety.approval import action_hash
from ohbuba.safety.secrets import redact

__all__ = ["action_hash", "canonical", "clean", "material", "qualifies"]

MIN_TOOLS = 5  # 후보가 되려면 실제로 실행한 도구가 이만큼은 있어야 한다
MIN_FAILURES = 2  # 검색이 없었으면 도구 실패가 이만큼 있었던 일만
UNCOUNTED = frozenset({"intent_set", "plan_set", "ledger_record"})
_LOOKUPS = frozenset({"web_search", "web_fetch"})
_CHANGES = frozenset({"files_edit", "files_move", "files_delete"})
_ARG_KEYS = ("command", "url", "path", "source", "destination")  # 명령·주소·파일 이름만

_USERINFO = re.compile(r"(\b[a-z][a-z0-9+.-]*://)[^/\s@'\"]+@", re.IGNORECASE)
_QUERY = re.compile(r"(\b[a-z][a-z0-9+.-]*://[^\s?#'\")>\]]+)[?#][^\s'\")>\]]*", re.IGNORECASE)
_HOME = re.compile(r"(?:/Users/|/home/|[A-Za-z]:\\+Users\\+)[^/\\\s'\":]+")
_MAIL = re.compile(r"[A-Za-z0-9._%+-]+@(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}")


def canonical(args: dict[str, Any]) -> str:
    return json.dumps(args, ensure_ascii=False, sort_keys=True)


def clean(text: str) -> str:
    """비밀, 홈 경로, 메일 주소, 주소 속 계정 정보와 물음표 뒤를 뺀다. 바뀌면 초안에 남아 있었다는 뜻이다."""
    out = redact(text or "")
    out = _USERINFO.sub(r"\1", out)
    out = _QUERY.sub(r"\1", out)
    home = str(Path.home())
    if len(home) > 1:
        out = out.replace(home, "~")
    out = _HOME.sub("~", out)
    return _MAIL.sub("[메일]", out)


@dataclass(frozen=True)
class _Step:
    tool: str
    ok: bool
    args: dict[str, str]


def _steps(kernel: Any, run_id: int) -> tuple[list[_Step], list[str]]:
    """(실행한 도구를 순서대로, 제공자 내장 검색이 연 주소)."""
    rows = kernel._audit.run_rows(run_id, ("call", "result", "web_search"))
    args: dict[str, str] = {}
    steps, searches = [], []
    for row in rows:
        if row["kind"] == "call":
            args[row["action_hash"]] = row["args"]
        elif row["kind"] == "web_search":
            opened = re.search(r"\burl=(\S+)", row["detail"] or "")
            searches.append(opened.group(1) if opened else "")
        elif row["tool"] not in UNCOUNTED:
            steps.append(_Step(row["tool"], bool(row["ok"]), _wanted(args.get(row["action_hash"], ""))))
    return steps, searches


def _wanted(raw: str) -> dict[str, str]:
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    out = {}
    for key in _ARG_KEYS:
        value = data.get(key)
        if isinstance(value, str) and value:
            if key == "command" and "<<" in value:  # 여러 줄 입력은 파일 본문이다
                value = value.split("\n", 1)[0]
            out[key] = value
    return out


def qualifies(kernel: Any, run_id: int) -> bool:
    """복잡한 작업인가: 도구 5번 이상, 자료 검색 또는 막혔다 풀림, 무언가를 함."""
    steps, searches = _steps(kernel, run_id)
    if len(steps) < MIN_TOOLS:
        return False
    looked = bool(searches) or any(s.tool in _LOOKUPS for s in steps)
    if not looked and sum(not s.ok for s in steps) < MIN_FAILURES:
        return False
    return any(s.tool == "shell_run" or (s.tool in _CHANGES and s.ok) for s in steps)


def material(kernel: Any, run_id: int) -> list[str]:
    steps, searches = _steps(kernel, run_id)
    lines = ["실행한 도구(순서대로. 인자는 자료일 뿐이다):"]
    for n, step in enumerate(steps, 1):
        shown = " ".join(f"{k}={' '.join(v.split())}" for k, v in step.args.items())
        lines.append(clean(f"{n}. {step.tool} [{'성공' if step.ok else '실패'}] {shown}".rstrip()))
    lines += [clean(f"검색으로 연 주소: {url}") for url in dict.fromkeys(searches) if url]
    return lines
