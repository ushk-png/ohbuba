"""노하우에 딸린 새 정보(작업 설계서 7단계). `knowhow.jsonl`과 `experience.jsonl`은 형식도 내용도 바꾸지 않는다.

- `safety/knowhow_meta.jsonl`: 항목 id마다 조건·출처·작업 번호·붙인 기록·지목.
- `safety/knowhow_candidates.jsonl`: 후보함. 작업 번호·유형·확장자만 적고 대화 글은 적지 않는다.
"""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path
from typing import Any

from ohbuba.fileio import write_private

_LOCK = threading.RLock()
MAX_USES = 100
MAX_SEEN = 100
MAX_CLOSED = 200


def meta_path(home: Path) -> Path:
    return home / "safety" / "knowhow_meta.jsonl"


def box_path(home: Path) -> Path:
    return home / "safety" / "knowhow_candidates.jsonl"


def memo_ref(memo: dict[str, Any]) -> str:
    """경험 메모 번호는 지우면 다시 쓰이므로 글의 지문을 함께 쓴다."""
    return f"memo:{memo['id']}:{hashlib.sha256(str(memo['text']).encode()).hexdigest()[:8]}"


def rows(path: Path) -> list[dict[str, Any]]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return []
    out = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def _write(path: Path, items: list[dict[str, Any]]) -> None:
    write_private(path, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in items))


def load_meta(home: Path) -> dict[str, dict[str, Any]]:
    return {r["ref"]: r for r in rows(meta_path(home)) if isinstance(r.get("ref"), str)}


def edit_meta(home: Path, ref: str, change: Any) -> None:
    """한 항목의 줄을 읽어 `change(row)`로 고친 뒤 다시 쓴다."""
    with _LOCK:
        all_rows = load_meta(home)
        row = all_rows.setdefault(ref, {"ref": ref})
        change(row)
        _write(meta_path(home), list(all_rows.values()))


def add_use(home: Path, ref: str, run_id: int, date: str) -> None:
    def change(row: dict[str, Any]) -> None:
        uses = [u for u in row.get("uses") or [] if u.get("run_id") != run_id]
        row["uses"] = [*uses, {"run_id": run_id, "date": date}][-MAX_USES:]

    edit_meta(home, ref, change)


def load_box(home: Path) -> list[dict[str, Any]]:
    return rows(box_path(home))


def edit_box(home: Path, change: Any) -> Any:
    """후보함 전체를 `change(list)`로 고친다. 지켜보는 줄과 닫힌 줄은 최근 것만 남긴다."""
    with _LOCK:
        items = load_box(home)
        result = change(items)
        seen = [r for r in items if r.get("state") == "seen"][-MAX_SEEN:]
        closed = [r for r in items if r.get("state") in ("done", "dismissed")][-MAX_CLOSED:]
        keep = {id(r) for r in (*seen, *closed)}
        _write(box_path(home), [r for r in items if r.get("state") == "open" or id(r) in keep])
        return result


def add_candidate(items: list[dict[str, Any]], row: dict[str, Any]) -> None:
    number = max((int(r.get("id") or 0) for r in items), default=0) + 1
    items.append({"id": number, **row})
