"""후보함(작업 설계서 7단계): 웹 기억 화면 안에서 사용자가 열어 본다. 알림은 보내지 않는다.

후보를 쌓고 보여 줄 때는 모델을 부르지 않는다. [초안 만들기]나 [절차 초안 만들기]를 누를 때만 한 번 부른다.
저장은 이 컴퓨터 화면에서 사용자가 [저장]을 누를 때만 한다. 모델이 부를 수 있는 길은 없다.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from ohbuba.config import ohbuba_home
from ohbuba.dbconn import fetchall
from ohbuba.kernel import intent_hooks, knowhow_link, knowhow_procedure, verify_status
from ohbuba.kernel.intent import TYPES
from ohbuba.knowhow import links, match
from ohbuba.safety.secrets import redact

OPS = ("box_save", "box_dismiss", "box_draft", "box_procedure", "box_widen", "box_widen_no")
_PROMPT = Path(__file__).resolve().parent.parent / "prompts" / "knowhow_draft.md"
PURPOSE = "knowhow_draft"
SHOWN = 20


class Refused(Exception):
    pass


def _promote(kernel: Any) -> None:
    """지켜보던 실행에 "좋았어요"가 눌렸으면 후보로 올린다(어느 채널에서 눌렀든)."""
    waiting = [int(r["run_id"]) for r in links.load_box(ohbuba_home()) if r.get("state") == "seen"]
    if not waiting:
        return
    verify_status.store(kernel)
    marks = ",".join("?" * len(waiting))
    good = {r["run_id"] for r in fetchall(kernel._observer.db,
        f"SELECT run_id FROM item_ratings WHERE rating = ? AND run_id IN ({marks})",
        [verify_status.GOOD, *waiting])}
    if not good:
        return

    def change(items: list[dict[str, Any]]) -> None:
        for row in items:
            if row.get("state") == "seen" and row.get("run_id") in good:
                row["state"] = "open"

    links.edit_box(ohbuba_home(), change)


def _facts(kernel: Any, run_id: int) -> list[Any]:
    intent_hooks.store(kernel)
    return fetchall(kernel._observer.db,
        "SELECT goal, done_when FROM intent_items WHERE run_id = ? AND changed != '뺌' ORDER BY no", (run_id,))


def _key(*ids: str) -> str:
    return hashlib.sha256("|".join(sorted(ids)).encode()).hexdigest()[:12]


def _widen(kernel: Any) -> list[dict[str, Any]]:
    """두 프로젝트에 승인된 비슷한 노하우. 이미 전체에 있거나 거절한 것은 뺀다."""
    home, store = ohbuba_home(), kernel._knowhow.store
    meta = links.load_meta(home)
    everything = [i for i in store.all_projects() if not i.tool]
    shared = [i for i in everything if i.scope == "user"]
    local = [i for i in everything if i.scope == "project"]
    no = {r.get("key") for r in links.load_box(home) if r.get("why") == "widen"}

    def cond(item: Any) -> dict[str, Any]:
        return meta.get(item.id) or {}

    out, used = [], set()
    for n, a in enumerate(local):
        for b in local[n + 1:]:
            if (a.project == b.project or a.id in used or b.id in used
                    or not match.similar(a.text, cond(a), b.text, cond(b))):
                continue
            key = _key(a.id, b.id)
            if key in no or any(match.similar(u.text, cond(u), b.text, cond(b)) for u in shared):
                continue
            used |= {a.id, b.id}
            out.append({"key": key, "text": redact(b.text), "other": redact(a.text), "from": b.id})
    return out


def view(kernel: Any) -> dict[str, Any]:
    _promote(kernel)
    home = ohbuba_home()
    project = kernel._knowhow.store.project
    rows = [r for r in links.load_box(home) if r.get("state") == "open" and r.get("project") == project]
    candidates = [{"id": r["id"], "date": r.get("date", ""), "why": r.get("why", ""), "types": r.get("types") or [],
                   "exts": ", ".join(r.get("exts") or []),
                   "goals": [redact(f["goal"]) for f in _facts(kernel, r["run_id"])]}
                  for r in reversed(rows[-SHOWN:])]
    badges = knowhow_link.badges(kernel)
    tidy = [{"text": redact(p["text"]), "note": badges[p["ref"]], "memo": p["ref"].startswith("memo:")}
            for p in knowhow_link.pool(kernel)
            if p["ref"] in badges and not badges[p["ref"]].startswith("지켜보는")]
    return {"candidates": candidates, "widen": _widen(kernel), "tidy": tidy,
            "types": [{"no": n, "name": name} for n, name in enumerate(TYPES) if n]}


def _row(kernel: Any, number: Any) -> dict[str, Any]:
    project = kernel._knowhow.store.project
    row = next((r for r in links.load_box(ohbuba_home())
                if r.get("id") == number and r.get("state") == "open" and r.get("project") == project), None)
    if row is None:
        raise Refused("그 후보가 없어요(이미 처리했을 수 있어요).")
    return row


def _close(number: Any, state: str) -> None:
    def change(items: list[dict[str, Any]]) -> None:
        for row in items:
            if row.get("id") == number:
                row["state"] = state

    links.edit_box(ohbuba_home(), change)


def _save(kernel: Any, data: dict[str, Any]) -> str:
    row = _row(kernel, data.get("id"))
    if not kernel._memory.settings.enabled:
        raise Refused("기억 사용이 꺼져 있어 저장하지 않았어요(memory.enabled).")
    text = str(data.get("text", "")).strip()
    cond = match.conditions(data.get("types"), str(data.get("exts", "")), str(data.get("words", "")),
                            str(data.get("avoid", "")))
    for part in (text, *([", ".join(cond["words"])] if cond["words"] else []),
                 *([", ".join(cond["avoid"])] if cond["avoid"] else [])):
        if problem := match.line_problem(part):
            raise Refused(f"저장하지 않았어요: {problem}")
    scope = "user" if data.get("scope") == "user" else "project"
    item = kernel._knowhow.store.add(text, scope=scope)
    today = knowhow_link.today(kernel)
    links.edit_meta(ohbuba_home(), item.id,
                    lambda line: line.update(cond, run_id=row.get("run_id"), approved=today))
    _close(row["id"], "done")
    return "노하우로 저장했어요."


def _material(kernel: Any, row: dict[str, Any]) -> list[str]:
    verify_status.store(kernel)
    db = kernel._observer.db
    lines = [f"후보가 된 까닭: {row.get('why', '')}"]
    for fact in _facts(kernel, row["run_id"]):
        lines.append(f"요청: {fact['goal']}" + (f" / 완료 조건: {fact['done_when']}" if fact["done_when"] else ""))
    for r in fetchall(db, "SELECT status, reason FROM verify_results WHERE run_id = ?", (row["run_id"],)):
        lines.append(f"확인: {r['status']} {r['reason']}")
    for r in fetchall(db, "SELECT note FROM item_ratings WHERE run_id = ? AND note != ''", (row["run_id"],)):
        lines.append(f"사용자 말: {r['note']}")
    return lines


def _procedure(kernel: Any, data: dict[str, Any]) -> str:
    row = _row(kernel, data.get("id"))
    try:
        name = knowhow_procedure.draft(kernel, row, _material(kernel, row))
    except knowhow_procedure.Refused as exc:
        raise Refused(str(exc)) from exc
    _close(row["id"], "done")
    return f"스킬 `{name}` 초안을 검토 목록에 올렸어요. 설정의 스킬 검토에서 승인해야 쓸 수 있어요."


def _draft(kernel: Any, data: dict[str, Any]) -> str:
    from ohbuba.kernel import improve_flow

    lines = _material(kernel, _row(kernel, data.get("id")))
    try:
        answer = improve_flow.ask_once(kernel, redact("\n".join(lines)), _PROMPT, PURPOSE)
    except improve_flow.Refused as exc:
        raise Refused(str(exc)) from exc
    draft = next((x.strip() for x in answer.splitlines() if x.strip()), "")
    if problem := match.line_problem(draft):
        raise Refused(f"모델이 쓸 수 있는 초안을 내지 않았어요({problem}).")
    return draft


def _widen_answer(kernel: Any, data: dict[str, Any], yes: bool) -> str:
    offer = next((w for w in _widen(kernel) if w["key"] == data.get("key")), None)
    if offer is None:
        raise Refused("그 제안이 없어요(이미 처리했을 수 있어요).")
    home, today = ohbuba_home(), knowhow_link.today(kernel)
    if yes:
        item = kernel._knowhow.store.add(offer["text"], scope="user")
        source = links.load_meta(home).get(offer["from"]) or {}
        keep = {k: source[k] for k in ("types", "exts", "words", "avoid", "source", "run_id") if k in source}
        links.edit_meta(home, item.id, lambda line: line.update(keep, approved=today))
        return "전체 범위로도 저장했어요. 원래 두 줄은 그대로 있어요."
    links.edit_box(home, lambda items: links.add_candidate(
        items, {"date": today, "why": "widen", "key": offer["key"], "state": "dismissed"}))
    return "다시 묻지 않을게요."


def act(kernel: Any, op: str, data: dict[str, Any], remote: bool) -> dict[str, Any]:
    if remote:
        return {"message": "후보함은 이 컴퓨터에서만 쓸 수 있어요."}
    if not knowhow_link.setting(kernel):
        return {"message": "노하우 연결이 꺼져 있어요(설정 '작업 방식')."}
    try:
        if op == "box_save":
            return {"message": _save(kernel, data)}
        if op == "box_draft":
            return {"draft": _draft(kernel, data), "message": "초안이에요. 고친 뒤 [저장]을 누르세요."}
        if op == "box_procedure":
            return {"message": _procedure(kernel, data)}
        if op == "box_dismiss":
            _close(_row(kernel, data.get("id"))["id"], "dismissed")
            return {"message": "후보를 뺐어요."}
        return {"message": _widen_answer(kernel, data, op == "box_widen")}
    except Refused as exc:
        return {"message": str(exc)}
