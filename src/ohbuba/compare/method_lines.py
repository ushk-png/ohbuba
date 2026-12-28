"""방법표 한 줄 고치기: 제안, 적용, 이전 판 보관, 한 번에 되돌리기. 적용과 되돌리기는 사용자가 누른다.

판은 `safety/compare/method_versions.jsonl`에 남는다. 상태: proposed(제안), applied(지금 쓰는 판),
replaced(뒤의 판에 밀림), reverted(되돌림), rejected(버림). 적용은 다음 새 대화부터다.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any

from ohbuba.compare.store import LOCK, Store
from ohbuba.kernel import intent, methods
from ohbuba.safety.secrets import redact
from ohbuba.supervisor import improve_proposal

CELL_MAX = 200
COLUMNS = ("순서", "끝내기 전 확인", "막히면")
# 승인·보안·예산·금지를 건드리는 줄은 낱말이 있기만 해도 막는다(방법표는 일하는 순서만 둔다)
_GUARDED = re.compile(r"승인|카드|허락|허가|보안|권한|비밀|토큰|인증|예산|비용|상한|한도|금지|설정|"
                      r"(?i:approv|permission|security|secret|token|budget|limit|prohibit|config)")


def base_cells(type_id: int) -> list[str]:
    name = intent.TYPES[type_id]
    for line in methods.TABLE.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) == 4 and cells[0] == name:
            return cells[1:]
    raise ValueError("그 방법이 없어요.")


def blocked(cells: Any) -> list[str]:
    """적용을 막는 까닭. 비어 있으면 괜찮다."""
    if not isinstance(cells, list) or len(cells) != 3 or not all(isinstance(c, str) and c.strip() for c in cells):
        return ["세 칸(순서, 끝내기 전 확인, 막히면)을 모두 적어 주세요."]
    out = []
    if any("|" in c or "\n" in c or len(c) > CELL_MAX for c in cells):
        out.append(f"칸은 한 줄, {CELL_MAX}자까지이고 '|'를 쓸 수 없어요.")
    text = " ".join(cells)
    if _GUARDED.search(text) or improve_proposal.safety_problems(text):
        out.append("승인·보안·예산·금지에 닿는 말이 있어 막았어요.")
    if redact(text) != text:
        out.append("비밀로 보이는 값이 있어요.")
    return out


def versions(home: Path) -> list[dict[str, Any]]:
    store = Store(home)
    return store.rows(store.versions_path)


def active(home: Path) -> dict[int, list[str]]:
    """지금 쓰는 고친 줄. 막힐 내용이 된 줄은(파일을 손으로 고친 경우) 쓰지 않는다."""
    return {v["type_id"]: v["cells"] for v in versions(home)
            if v.get("state") == "applied" and type(v.get("type_id")) is int and not blocked(v.get("cells"))}


def propose(home: Path, type_id: Any, cells: Any) -> dict[str, Any]:
    if type(type_id) is not int or not 1 <= type_id <= 8:
        raise ValueError("방법을 골라 주세요.")
    clean = [" ".join(str(c).split()) for c in cells] if isinstance(cells, list) else cells
    if why := blocked(clean):
        raise ValueError(" ".join(why))
    if clean == active(home).get(type_id, base_cells(type_id)):
        raise ValueError("지금 쓰는 줄과 같아요.")
    store = Store(home)
    with LOCK:
        row = {"id": store.next_id(store.versions_path), "type_id": type_id, "cells": clean, "state": "proposed",
               "created": datetime.now().strftime("%Y-%m-%d")}
        store.append(store.versions_path, row)
    return row


def _change(home: Path, number: Any, states: tuple[str, ...]) -> tuple[Store, list[dict[str, Any]], dict[str, Any]]:
    store = Store(home)
    rows = store.rows(store.versions_path)
    row = next((v for v in rows if v.get("id") == number and v.get("state") in states), None)
    if row is None:
        raise ValueError("그 제안이 없어요(이미 처리했을 수 있어요).")
    return store, rows, row


def apply(home: Path, number: Any, now: float) -> dict[str, Any]:
    with LOCK:
        store, rows, row = _change(home, number, ("proposed",))
        if why := blocked(row["cells"]):
            raise ValueError(" ".join(why))
        for other in rows:
            if other is not row and other.get("type_id") == row["type_id"] and other.get("state") == "applied":
                other["state"], row["previous"] = "replaced", other["id"]
        row.update(state="applied", applied_ts=now)
        for v in rows:
            store.put(store.versions_path, v)
    return row


def reject(home: Path, number: Any) -> None:
    with LOCK:
        store, _, row = _change(home, number, ("proposed",))
        store.put(store.versions_path, {**row, "state": "rejected"})


def revert(home: Path, number: Any) -> None:
    """지금 쓰는 판을 되돌려 바로 앞의 판(없으면 처음 표)으로."""
    with LOCK:
        store, rows, row = _change(home, number, ("applied",))
        store.put(store.versions_path, {**row, "state": "reverted"})
        for other in rows:
            if other.get("id") == row.get("previous"):
                store.put(store.versions_path, {**other, "state": "applied"})
