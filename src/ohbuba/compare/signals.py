"""방법별 신호와 적용 뒤 지켜보기. 모델 호출이 없다.

설정 번호가 다른 작업은 섞지 않고 번호마다 따로 센다. 좋은 신호는 "좋았어요"와 확인됨, 나쁜 신호는 "아쉬워요",
유형 바꿈, 다시 시킴(그 실행의 relation이 정정), 승인 카드 거절이다. 유형은 바뀌지 않는 번호로 센다.
"""

from __future__ import annotations

from typing import Any

from ohbuba.compare import method_lines
from ohbuba.config import ohbuba_home
from ohbuba.kernel import intent, intent_hooks, verify_status
from ohbuba.supervisor import improve_ledger as il

FIELDS = ("total", "good", "verified", "bad", "type_changed", "redo", "denied")
WATCH_RUNS = 10  # 설계서: 적용 뒤 10건까지 "지켜보는 중"


def runs(kernel: Any) -> list[dict[str, Any]]:
    """작업(실행) 하나에 방법 하나마다 한 줄. 오래된 것부터."""
    db = intent_hooks.store(kernel)._db
    verify_status.store(kernel)  # 표가 없는 새 상태 파일
    rows = db.execute(
        "SELECT i.run_id, i.type, i.user_type, i.type_changes, i.gear, r.config_no, r.relation, r.ts "
        "FROM intent_items i JOIN intent_records r ON r.run_id = i.run_id "
        "WHERE i.changed = '' AND r.config_no IS NOT NULL ORDER BY i.run_id, i.no").fetchall()
    good = {(r["run_id"], r["type_id"]) for r in db.execute(
        "SELECT run_id, type_id FROM item_ratings WHERE rating = 'good'").fetchall()}
    bad = {(r["run_id"], r["type_id"]) for r in db.execute(
        "SELECT run_id, type_id FROM item_ratings WHERE rating = 'bad'").fetchall()}
    verified = {(r["run_id"], r["type_id"]) for r in db.execute(
        "SELECT run_id, type_id FROM verify_results WHERE status = ?", (verify_status.VERIFIED,)).fetchall()}
    denied = {r.get("run_id") for r in il.load(il.signals_path(ohbuba_home())) if r.get("kind") == il.CARD_DENIED}
    out: dict[tuple[int, int], dict[str, Any]] = {}
    for row in rows:
        type_id = row["user_type"] or row["type"]
        changed = row["type_changes"] not in ("", "[]")
        for tid, moved in ((type_id, False), (row["type"], True)) if changed else ((type_id, False),):
            if not tid:
                continue
            key = (row["run_id"], tid)
            line = out.setdefault(key, {
                "run_id": row["run_id"], "type_id": tid, "config_no": row["config_no"], "gear": row["gear"],
                "ts": row["ts"], "good": key in good, "bad": key in bad, "verified": key in verified,
                "redo": row["relation"] == "정정", "denied": row["run_id"] in denied, "type_changed": False})
            line["type_changed"] = line["type_changed"] or moved  # 바꿈은 처음 적은 유형의 나쁜 신호다
    return list(out.values())


def _count(lines: list[dict[str, Any]]) -> dict[str, int]:
    return {"total": len(lines), **{f: sum(bool(x[f]) for x in lines) for f in FIELDS[1:]}}


def by_method(kernel: Any, lines: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """방법마다 설정 번호 구간. 최근 번호가 먼저."""
    lines = runs(kernel) if lines is None else lines
    out = []
    for type_id in range(1, len(intent.TYPES)):
        mine = [x for x in lines if x["type_id"] == type_id]
        if not mine:
            continue
        numbers = sorted({x["config_no"] for x in mine},
                         key=lambda n: max(x["run_id"] for x in mine if x["config_no"] == n), reverse=True)
        out.append({"type_id": type_id, "name": intent.TYPES[type_id], "segments": [
            {"config_no": n, **_count([x for x in mine if x["config_no"] == n])} for n in numbers]})
    return out


def watching(kernel: Any, lines: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """적용한 줄마다 그 뒤의 작업. 가장 최근 작업과 설정 번호·기어가 같은 것만 센다. 결론은 내지 않는다."""
    lines = runs(kernel) if lines is None else lines
    out = []
    for version in method_lines.versions(ohbuba_home()):
        if version.get("state") != "applied":
            continue
        after = [x for x in lines if x["type_id"] == version["type_id"] and x["ts"] >= version.get("applied_ts", 0)]
        same: list[dict[str, Any]] = []
        if after:
            last = max(after, key=lambda x: x["run_id"])
            same = [x for x in after
                    if (x["config_no"], x["gear"]) == (last["config_no"], last["gear"])][:WATCH_RUNS]
        out.append({"id": version["id"], "type_id": version["type_id"], "name": intent.TYPES[version["type_id"]],
                    "runs": len(same), "need": WATCH_RUNS,
                    "config_no": same[0]["config_no"] if same else None,
                    "gear": same[0]["gear"] if same else None, **{k: v for k, v in _count(same).items() if k != "total"}})
    return out
