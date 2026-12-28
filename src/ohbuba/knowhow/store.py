"""노하우 저장소: `~/.ohbuba/safety/knowhow.jsonl`(600). 한 줄이 한 항목이다.

쓰는 길은 승인 카드를 거친 도구와 웹 삭제뿐이다. 읽을 때마다 저장 검사를 다시 해서, 손으로 끼워 넣은 금지 문장은 붙지 않는다.
"""

from __future__ import annotations

import json
import secrets
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from ohbuba.fileio import write_private
from ohbuba.memory import rules

MAX_CHARS = 200
_LOCK = threading.RLock()


@dataclass(frozen=True)
class Item:
    id: str
    ts: str
    scope: str  # project | user
    project: str
    text: str
    tool: str = ""  # 비면 대화 시작 때 붙는 요령, 있으면 그 도구의 함정
    program: str = ""
    code: str = ""
    shape: str = ""


def reject_reason(text: str) -> str | None:
    if len(text.strip().splitlines()) > 1:
        return "노하우는 한 줄입니다. 여러 단계 절차면 스킬로 만드세요."
    return rules.reject_reason(text, max_chars=MAX_CHARS, allow_risky_words=True)


class KnowhowStore:
    def __init__(self, home: Path, project: str) -> None:
        self.path = home / "safety" / "knowhow.jsonl"
        self.project = project

    def _read(self) -> list[Item]:
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            return []
        items = []
        for line in lines:
            try:
                item = Item(**json.loads(line))
            except (ValueError, TypeError):
                continue
            if all(isinstance(v, str) for v in asdict(item).values()):
                items.append(item)
        return items

    def all_projects(self) -> list[Item]:
        """모든 프로젝트의 항목("전체로 넓힐까요?" 판정용)."""
        return [i for i in self._read() if reject_reason(i.text) is None]

    def items(self) -> list[Item]:
        """지금 프로젝트에서 쓰는 항목(프로젝트 범위는 만든 프로젝트만). 오래된 것이 앞."""
        return [i for i in self._read()
                if (i.scope == "user" or i.project == self.project) and reject_reason(i.text) is None]

    def add(self, text: str, *, scope: str, tool: str = "", program: str = "", code: str = "", shape: str = "") -> Item:
        item = Item("k-" + secrets.token_hex(3), time.strftime("%Y-%m-%d %H:%M"), scope, self.project,
                    text.strip(), tool, program, code, shape)
        with _LOCK:
            self._write([*self._read(), item])
        return item

    def remove(self, item_id: str) -> bool:
        with _LOCK:
            old = self._read()
            new = [i for i in old if i.id != item_id]
            if len(new) == len(old):
                return False
            self._write(new)
        return True

    def _write(self, items: list[Item]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        write_private(self.path, "".join(json.dumps(asdict(i), ensure_ascii=False) + "\n" for i in items))
