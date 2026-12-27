"""하네스 묶음 3 K의 커널 연결: 알림 카드를 열고, 그때의 판정 입력 숫자를 함께 적어 둔다.

카드는 이 컴퓨터의 웹 화면에만 간다(승인자에 notice_card가 없으면 기록만). 여기서 난 오류는 작업에 영향을 주지 않는다.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Sequence
from typing import Any

from ohbuba.supervisor import cases, meta_rules

BOTH = (cases.IRRELEVANT, cases.REAL)
REAL_ONLY = (cases.REAL,)


def snapshot(kernel: Any, run: Any, repeats: int | None) -> dict[str, Any]:
    """판정 입력 숫자만. 글은 넣지 않는다."""
    used, limit = kernel._limits.used(run, "time"), kernel._limits.limit(run, "time")
    reqs = kernel._session.general_requirements
    compaction = None
    if run.meta.last_compaction is not None:
        before, after = run.meta.last_compaction
        compaction = {f"{side}_{name}": value for side, counts in (("before", before), ("after", after))
                      for name, value in (("repeats", counts[meta_rules.SAME_CALL] + counts[meta_rules.SAME_ERROR]),
                                          ("blocked", counts["blocked"]))}
    return {
        "model_calls": run.calls,
        "cost_usd": round(kernel._observer.spend_usd_for_run(run.run_id), 4),
        "time_ratio": round(used / limit, 3) if limit else None,
        "repeats": repeats,
        "requirements_done": sum(r.status == "done" for r in reqs),
        "requirements_total": len(reqs),
        "input_band": meta_rules.input_band(kernel._session.last_input_tokens),
        "compaction": compaction,
        "has_plan": kernel._session.plan is not None,
    }


def open_card(kernel: Any, run: Any, kind: str, text: str, *, buttons: Sequence[str] = BOTH,
              repeats: int | None = None) -> None:
    with contextlib.suppress(Exception):
        show = getattr(kernel._approver, "notice_card", None)
        data = {"kind": kind, "buttons": list(buttons), "signals": snapshot(kernel, run, repeats)}
        notice_id = kernel._observer.note_event(run.run_id, "meta_card", json.dumps(data, ensure_ascii=False))
        if callable(show) and notice_id:
            show({"notice_id": notice_id, "kind": kind, "text": text, "buttons": list(buttons)})
