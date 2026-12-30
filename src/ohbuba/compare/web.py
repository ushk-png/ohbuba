"""웹 개선 화면의 "방법 비교"(`/api/compare`). server.py가 이 컴퓨터와 CSRF를 확인한 뒤에만 부른다.

비교를 시작하는 길은 여기의 `run` 하나다. 도구, 명령, 예약, 원격, 감독관에는 연결하지 않는다.
"""

from __future__ import annotations

from typing import Any

from ohbuba.compare import checks, collect, method_lines, runner, signals, verdict
from ohbuba.compare.store import Store
from ohbuba.config import ohbuba_home
from ohbuba.errors import OhbubaError
from ohbuba.kernel import intent, knowhow_effect
from ohbuba.knowhow import links
from ohbuba.knowhow.store import KnowhowStore

RUNS_SHOWN = 5


def enabled(kernel: Any) -> bool:
    return runner.settings(kernel._config.raw)[0]


def _suspects(kernel: Any) -> list[dict[str, str]]:
    """7단계에서 의심 표시가 붙은 노하우. 끄거나 지우지 않고 넣고 뺀 비교만 할 수 있다."""
    home = ohbuba_home()
    meta = links.load_meta(home)
    return [{"ref": i.id, "text": i.text} for i in KnowhowStore(home, "").all_projects()
            if i.id in meta and knowhow_effect.stats(kernel, meta[i.id])["suspect"]]


def _run_row(record: dict[str, Any]) -> dict[str, Any]:
    def rows(key: str) -> list[dict[str, Any]]:
        return [{"title": e["title"], "before": sum(t is True for t in e["before"]), "before_n": len(e["before"]),
                 "after": sum(t is True for t in e["after"]), "after_n": len(e["after"]),
                 "reused": e["reused"], "skipped": e["skipped"], "notes": list(dict.fromkeys(e["notes"]))[:3]}
                for e in record.get(key, [])]

    return {**{k: record.get(k) for k in ("id", "kind", "ref", "date", "model", "state", "note", "verdict", "cost_usd")},
            "type": intent.TYPES[record["type_id"]], "problems": rows("problems"), "others": rows("others"),
            "notice": verdict.NOTICE}


def view(kernel: Any, job: runner.Runner) -> dict[str, Any]:
    if not enabled(kernel):
        return {"enabled": False}
    home = ohbuba_home()
    store = Store(home)
    alive = job.running()  # 읽는 사이에 끝난 비교를 꺼진 것으로 덮지 않게 먼저 본다
    records = store.rows(store.runs_path)
    alive = job.running() or alive
    for record in records:  # 서버가 꺼져 끝나지 못한 비교는 판정하지 않는다
        if record.get("state") == "running" and not alive:
            record.update(state="stopped", note="끝나기 전에 꺼졌어요. 판정하지 않아요.")
            store.put(store.runs_path, record)
    problems = store.problems()
    active = method_lines.active(home)
    lines = signals.runs(kernel)
    _, run_limit, month_limit = runner.settings(kernel._config.raw)
    return {
        "enabled": True, "blocked": runner.supported(), "running": alive,
        "limits": {"run_usd": run_limit, "month_usd": month_limit,
                   "month_spent_usd": round(runner.month_spent(kernel), 4)},
        "types": [{"type_id": i, "name": intent.TYPES[i], "cells": active.get(i, method_lines.base_cells(i)),
                   "problems": sum(p["type_id"] == i for p in problems)} for i in range(1, len(intent.TYPES))],
        "columns": list(method_lines.COLUMNS),
        "problems": [{k: p[k] for k in ("id", "edition", "type_id", "title", "text", "checks", "files", "added")}
                     for p in problems],
        "candidates": collect.candidates(kernel, {p["source_run"] for p in problems}),
        "versions": [v for v in method_lines.versions(home) if v.get("state") in ("proposed", "applied")],
        "watching": signals.watching(kernel, lines),
        "suspects": _suspects(kernel),
        "runs": [_run_row(r) for r in records[-RUNS_SHOWN:][::-1]],
    }


def _edit(number: Any, data: dict[str, Any]) -> None:
    changes: dict[str, Any] = {}
    if "text" in data:
        changes["text"] = collect.mask(str(data["text"]).strip())[:collect.TEXT_MAX]
        if not changes["text"]:
            raise collect.Refused("문제 글이 비었어요.")
    if "title" in data:
        changes["title"] = " ".join(collect.mask(str(data["title"])).split())[:80]
    if "type_id" in data:
        if type(data["type_id"]) is not int or not 1 <= data["type_id"] <= 8:
            raise collect.Refused("유형을 골라 주세요.")
        changes["type_id"] = data["type_id"]
    if "checks" in data:
        if bad := checks.problems(data["checks"]):
            raise collect.Refused(" ".join(bad))
        changes["checks"] = data["checks"]
    Store(ohbuba_home()).update(number, changes)


def act(kernel: Any, job: runner.Runner, op: str, data: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """화면의 단추 하나."""
    if op == "list":
        return 200, view(kernel, job)
    if op == "stop":
        job.stop()
        return 200, {"ok": True, "message": "멈추는 중이에요. 남은 실행은 시작하지 않아요."}
    if not enabled(kernel):
        return 200, {"error": "방법 비교가 꺼져 있어요."}
    home = ohbuba_home()
    number, message = data.get("id"), ""
    try:
        if op == "draft":
            return 200, {"draft": collect.draft(kernel, data.get("run_id"), home)}
        if op == "preview":
            return 200, {"preview": runner.preview(kernel, str(data.get("kind", "")), data.get("ref"))}
        if op == "add":
            row, files, pages = collect.build(kernel, data, home)
            Store(home).add(row, files, pages)
            message = "시험 문제로 담았어요."
        elif op == "edit":
            _edit(number, data)
            message = "고쳤어요. 문제 판 번호가 올랐어요."
        elif op == "delete":
            Store(home).remove(number)
            message = "문제를 지웠어요."
        elif op == "propose":
            method_lines.propose(home, data.get("type_id"), data.get("cells"))
            message = "제안으로 올렸어요. 비교한 뒤에 적용을 누르세요."
        elif op == "apply":
            method_lines.apply(home, number, kernel._clock.time())
            message = "적용했어요. 다음 새 대화부터예요."
        elif op == "reject":
            method_lines.reject(home, number)
        elif op == "revert":
            method_lines.revert(home, number)
            message = "되돌렸어요. 다음 새 대화부터예요."
        elif op == "run":
            job.start(kernel, str(data.get("kind", "")), data.get("ref"))
            message = "비교를 시작했어요."
        else:
            return 400, {"error": "알 수 없는 요청입니다"}
    except (collect.Refused, runner.Refused) as exc:
        return 200, {"error": str(exc)}
    except ValueError as exc:  # store·method_lines가 사용자에게 보일 글로 낸다
        return 200, {"error": str(exc)}
    except (OSError, OhbubaError) as exc:
        return 500, {"error": f"처리하지 못했어요({type(exc).__name__})"}
    return 200, {"ok": True, "message": message}
