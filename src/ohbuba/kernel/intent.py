"""이해 기록(작업 설계서 2단계): 유형·관계·완료 조건을 적고 저장한다. 일하는 순서와 승인·보안 판정에는 쓰지 않는다.

여기에는 값 정의, 숨은 줄 떼기, 입력 읽기, 대화의 항목 목록, 저장만 둔다. 커널과 잇는 일은 intent_hooks.py가 한다.
"""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass, field
from typing import Any

from ohbuba.dbconn import fetchall, fetchone
from ohbuba.safety.secrets import redact

# 저장은 번호로 한다. 번호의 뜻은 바꾸지 않고, 새 유형은 뒤에 더한다
TYPES = ("미정", "바로 답", "조사·비교", "판단·검토", "원인 찾기", "글 가공", "만들기", "고치기", "실행·정리")
RELATIONS = ("새 일", "이어가기", "정정")
DONE_SOURCES = ("사용자", "기존 시험", "모델")
RISKS = ("읽기", "되돌릴 수 있음", "되돌리기 어려움")

MARK = "@@intent"
MAX_ITEMS = 12
MAX_TEXT = 200
MAX_GUESSES = 5
LIST_ITEMS = 3  # 항목이 이 수 이상이거나 위험한 일이 있으면 화면에 목록을 보인다
CHANGED, REMOVED, MERGED = "바뀜", "뺌", "합침"

PROMPT = """이해 기록(사용자에게 보이지 않습니다):
- 도구를 쓰는 작업은 첫 도구 호출과 같은 응답에서 intent_set을 함께 부릅니다.
- 도구 없이 답할 때는 답의 마지막 줄에만 적습니다: @@intent {"relation":"새 일","items":[{"goal":"…","type":"바로 답"},…],"guesses":[]}
- relation은 새 일, 이어가기, 정정. 정정이면 고칠 항목에 "fix_item": 번호. type은 바로 답, 조사·비교, 판단·검토, 원인 찾기, 글 가공, 만들기, 고치기, 실행·정리.
- 하나만 끝내도 쓸모가 있는 일은 다른 항목입니다. 따로 된 일은 짧거나 읽기만 해도 items에 따로 적습니다(두 가지만 섞여도 2개, 도구 없이 답할 때도 같습니다).
- 앞의 결과로 뒤를 만드는 이어지는 일은 항목 하나입니다. 한 일에 붙은 조건(언어, 모양 등)은 나누지 않고 done_when에 적습니다."""


def split_hidden(text: str) -> tuple[str, str | None]:
    """(보일 글, 숨은 줄의 JSON 글). 마지막 줄이 표시로 시작할 때만 뗀다. 없으면 (원문, None)."""
    body = (text or "").rstrip()
    head, newline, last = body.rpartition("\n")
    last = last.strip()
    if last != MARK and not last.startswith(MARK + " "):
        return text, None
    return (head.rstrip() if newline else ""), last[len(MARK):].strip()


def _clean(value: Any, limit: int = MAX_TEXT) -> str:
    return redact(" ".join(value.split()))[:limit] if isinstance(value, str) else ""


def parse(raw: Any) -> dict[str, Any] | None:
    """모델이 적은 기록(JSON 글 또는 dict)을 읽는다. 읽을 수 없으면 None("기록 없음"). 모르는 값은 미정·빈 값으로 둔다."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    if not isinstance(raw, dict) or raw.get("relation") not in RELATIONS:
        return None
    items = []
    for item in raw.get("items") if isinstance(raw.get("items"), list) else []:
        if not isinstance(item, dict) or not _clean(item.get("goal")):
            continue
        fix = item.get("fix_item")
        items.append({
            "goal": _clean(item.get("goal")),
            "type": TYPES.index(item["type"]) if item.get("type") in TYPES else 0,
            "research_first": item.get("research_first") is True,
            "done_when": _clean(item.get("done_when")),
            "done_source": item["done_source"] if item.get("done_source") in DONE_SOURCES else "",
            "fix_item": fix if isinstance(fix, int) and not isinstance(fix, bool) else None,
        })
    guesses = raw.get("guesses") if isinstance(raw.get("guesses"), list) else []
    return {"relation": raw["relation"], "items": items[:MAX_ITEMS],
            "guesses": [g for g in (_clean(x) for x in guesses) if g][:MAX_GUESSES]}


@dataclass
class Item:
    no: int
    goal: str
    type: int = 0
    research_first: bool = False
    done_when: str = ""
    done_source: str = ""
    risk: int = 0
    changed: str = ""  # "" | 바뀜 | 뺌 | 합침
    user_type: int | None = None  # 사용자가 고른 유형: 모델이 덮어쓰지 못한다
    type_changes: list[list[int]] = field(default_factory=list)  # [바꾸기 전, 바꾼 뒤]
    row_id: int = 0
    gear: int = 0  # 이 항목을 푼 가장 높은 기어(0, 1)

    @property
    def shown_type(self) -> int:
        return self.type if self.user_type is None else self.user_type


class Items:
    """대화 하나의 지금 항목. 웹 스레드(사용자 손)와 작업 스레드(모델)가 함께 써서 잠근다."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.all: list[Item] = []
        self.notices: list[str] = []  # 다음 모델 호출 때 대화 끝에 붙일 사용자 손의 변경
        self.risk = 0  # 지금(마지막) 실행의 위험

    def active(self) -> list[Item]:
        with self.lock:
            return [i for i in self.all if not i.changed]

    def _add(self, data: dict[str, Any], no: int | None = None) -> Item:
        item = Item(no=no or max((i.no for i in self.all), default=0) + 1, **{k: v for k, v in data.items() if k != "fix_item"})
        self.all.append(item)
        return item

    def apply(self, record: dict[str, Any]) -> list[Item]:
        """기록을 항목에 반영하고, 새로 생기거나 바뀐 항목을 돌려준다(저장할 것)."""
        with self.lock:
            if record["relation"] == "새 일":
                self.all, self.notices = [], []
            touched: list[Item] = []
            for data in record["items"]:
                live = self.active()
                old = None
                if record["relation"] == "정정":
                    old = next((i for i in live if i.no == data["fix_item"]), None)
                    if old is None and data["fix_item"] is None and len(live) == 1 and len(record["items"]) == 1:
                        old = live[0]  # 항목이 하나뿐인 정정은 번호가 없어도 그 항목이다
                same = next((i for i in self.all if i.goal == data["goal"] and i.changed != CHANGED), None)
                if old is not None and old.goal != data["goal"]:
                    old.changed = CHANGED
                    new = self._add(data, old.no)
                    new.user_type, new.type_changes = old.user_type, list(old.type_changes)
                    touched += [old, new]
                elif old is not None or same is not None:
                    item = old or same
                    if item.changed:  # 사용자가 빼거나 합친 항목은 모델이 다시 넣지 못한다
                        continue
                    item.type, item.research_first = data["type"] or item.type, data["research_first"]
                    item.done_when = data["done_when"] or item.done_when
                    item.done_source = data["done_source"] or item.done_source
                    touched.append(item)
                elif len(self.active()) < MAX_ITEMS:
                    touched.append(self._add(data))
            return touched

    def set_type(self, row_id: int, type_no: int) -> Item | None:
        with self.lock:
            item = next((i for i in self.active() if i.row_id == row_id), None)
            if item is None or not 0 <= type_no < len(TYPES):
                return None
            item.type_changes.append([item.shown_type, type_no])
            item.user_type = type_no
            return item

    def remove(self, row_id: int) -> list[Item]:
        with self.lock:
            item = next((i for i in self.active() if i.row_id == row_id), None)
            if item is None:
                return []
            item.changed = REMOVED
            return [item]

    def merge(self, row_ids: list[int]) -> list[Item]:
        with self.lock:
            chosen = [i for i in self.active() if i.row_id in set(row_ids)]
            if len(chosen) < 2:
                return []
            head, rest = chosen[0], chosen[1:]
            head.goal = " / ".join(i.goal for i in chosen)[:MAX_TEXT]
            for item in rest:
                item.changed = MERGED
            return chosen


SCHEMA = """
CREATE TABLE IF NOT EXISTS intent_records (
    run_id INTEGER PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    ts REAL NOT NULL,
    relation TEXT NOT NULL DEFAULT '',
    path TEXT NOT NULL DEFAULT 'none',   -- tool, line, none(기록 없음)
    guesses TEXT NOT NULL DEFAULT '[]',
    reminded INTEGER NOT NULL DEFAULT 0, -- 첫 쓰기 전에 한 번 되돌렸다
    start_kind TEXT NOT NULL DEFAULT '', -- 대화, 예약
    procedure TEXT NOT NULL DEFAULT '',  -- 임시, 스킬·작업카드
    risk INTEGER NOT NULL DEFAULT 0,
    clarity TEXT NOT NULL DEFAULT '',
    scale TEXT NOT NULL DEFAULT '',
    config_no INTEGER,
    knowhow TEXT NOT NULL DEFAULT '[]',
    skills TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS intent_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL,
    conversation_id TEXT NOT NULL,
    no INTEGER NOT NULL,
    goal TEXT NOT NULL,
    type INTEGER NOT NULL DEFAULT 0,
    research_first INTEGER NOT NULL DEFAULT 0,
    done_when TEXT NOT NULL DEFAULT '',
    done_source TEXT NOT NULL DEFAULT '',
    risk INTEGER NOT NULL DEFAULT 0,
    changed TEXT NOT NULL DEFAULT '',
    user_type INTEGER,
    type_changes TEXT NOT NULL DEFAULT '[]',
    gear INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS intent_configs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    hash TEXT NOT NULL UNIQUE,
    parts TEXT NOT NULL,
    ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS intent_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL,
    conversation_id TEXT NOT NULL,
    seq INTEGER NOT NULL,               -- 작업 중에 온 말의 번호(실행마다 1부터)
    item_id INTEGER NOT NULL DEFAULT 0  -- intent_items.id. 0은 이어진 항목 없음
);
"""

_ITEM_COLUMNS = ("goal", "type", "research_first", "done_when", "done_source", "risk", "changed", "user_type", "gear")


class Store:
    """기존 기록 DB(state.db)의 새 표 넷. 글은 저장 전에 가린다."""

    def __init__(self, db: Any) -> None:
        self._db = db
        db.executescript(SCHEMA)
        if "gear" not in {row[1] for row in fetchall(db, "PRAGMA table_info(intent_items)")}:  # 2~4단계의 DB
            with db:
                db.execute("ALTER TABLE intent_items ADD COLUMN gear INTEGER NOT NULL DEFAULT 0")

    def record(self, run_id: int, conversation_id: str, ts: float, **values: Any) -> None:
        """실행 하나에 한 줄. 있으면 준 칸만 고친다."""
        for key in ("guesses", "knowhow", "skills"):
            if key in values:
                values[key] = redact(json.dumps(values[key], ensure_ascii=False))
        with self._db:
            self._db.execute("INSERT OR IGNORE INTO intent_records (run_id, conversation_id, ts) VALUES (?,?,?)",
                             (run_id, conversation_id, ts))
            if values:
                sets = ", ".join(f"{k} = ?" for k in values)
                self._db.execute(f"UPDATE intent_records SET {sets} WHERE run_id = ?", (*values.values(), run_id))

    def save_items(self, run_id: int, conversation_id: str, items: list[Item]) -> None:
        with self._db:
            for item in items:
                values = [getattr(item, c) for c in _ITEM_COLUMNS]
                values[0], values[3] = redact(item.goal), redact(item.done_when)
                values.append(json.dumps(item.type_changes))
                columns = (*_ITEM_COLUMNS, "type_changes")
                if item.row_id:
                    sets = ", ".join(f"{c} = ?" for c in columns)
                    self._db.execute(f"UPDATE intent_items SET {sets} WHERE id = ?", (*values, item.row_id))
                else:
                    marks = ",".join("?" * (len(columns) + 3))
                    cur = self._db.execute(
                        f"INSERT INTO intent_items (run_id, conversation_id, no, {', '.join(columns)}) VALUES ({marks})",
                        (run_id, conversation_id, item.no, *values))
                    item.row_id = int(cur.lastrowid or 0)

    def link(self, run_id: int, conversation_id: str, seqs: list[int], item_ids: list[int]) -> None:
        with self._db:
            for seq in seqs:
                for item in item_ids or [0]:
                    self._db.execute("INSERT INTO intent_messages (run_id, conversation_id, seq, item_id) VALUES (?,?,?,?)",
                                     (run_id, conversation_id, seq, item))

    def config_no(self, parts: dict[str, Any], ts: float) -> int:
        """지시문·방법표·모델·감독관 설정·신호 기준의 조합마다 번호 하나."""
        text = redact(json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str))
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        with self._db:
            self._db.execute("INSERT OR IGNORE INTO intent_configs (hash, parts, ts) VALUES (?,?,?)", (digest, text, ts))
            return int(fetchone(self._db, "SELECT id FROM intent_configs WHERE hash = ?", (digest,))["id"])

    def rows(self, table: str) -> list[dict[str, Any]]:
        """읽기용(시험)."""
        if table not in {"intent_records", "intent_items", "intent_configs", "intent_messages"}:
            raise ValueError(table)
        order = "run_id" if table == "intent_records" else "id"
        return [dict(r) for r in fetchall(self._db, f"SELECT * FROM {table} ORDER BY {order}")]
