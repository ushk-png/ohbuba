"""감독관 개선 11-2~11-4의 커널 연결: 진단(모델 1회), 개선 제안, 적용, 되돌리기, 효과 판정.

- 진단은 사용자가 이 컴퓨터의 화면에서 [진단]을 누를 때만 부른다. 입력은 코드가 뽑은 숫자와 정해진 낱말뿐이다.
- 적용은 사용자의 [적용] 단추로 코드가 한다. 감독관 모델은 파일을 쓰지 않는다. 점검에 걸린 제안은 적용하지 못한다.
- 승인·예산·보안·보호 항목은 적용 대상이 아니다(설정은 `tuning.*` 허용 목록만).
"""

from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from ohbuba import config_store
from ohbuba.config import ohbuba_home
from ohbuba.context import estimate_messages_tokens
from ohbuba.errors import OhbubaError
from ohbuba.models.base import ModelRequest
from ohbuba.pricing import call_cost_usd
from ohbuba.supervisor import cases, improve_memo, improve_proposal, meta_rules, recalc
from ohbuba.supervisor import improve_ledger as il

PURPOSE = "supervisor_improve"
MAX_USD = 0.10  # 진단 1회의 예상 비용 상한
OUTPUT_TOKENS = 4_000
TIMEOUT_SEC = 90.0
BASELINE_RUNS = 10
PENDING, HELD, REJECTED, APPLIED, REVERTED = "pending", "held", "rejected", "applied", "reverted"
_PROMPT = Path(__file__).resolve().parents[1] / "prompts" / "improve.md"
_LOCK = threading.Lock()  # 진단·적용은 한 번에 하나


class Refused(Exception):
    """화면에 한 줄로 보일 이유."""


def proposals_path(home: Path) -> Path:
    return home / "safety" / "improve_proposals.jsonl"


def _irrelevant(kernel: Any) -> list[dict[str, Any]]:
    return [r for r in kernel._observer.rows("notice_marks") if r["mark"] == cases.IRRELEVANT]


def _candidates(kernel: Any) -> list[dict[str, Any]]:
    """후보 상위 3개. 거절한 제안의 후보는 그 뒤 새 실행이 생겨야 다시 올린다."""
    home = ohbuba_home()
    seen: dict[str, set[int]] = {}
    for p in il.load(proposals_path(home)):
        if p.get("state") == REJECTED:
            seen.setdefault(p["kind"], set()).update(p["runs"])
    found = il.group(il.load(il.signals_path(home)), cases.load(cases.path_in(home)),
                     [(r["run_id"], r["kind"]) for r in _irrelevant(kernel)], top=len(il.KINDS))
    return [c for c in found if not set(c["runs"]) <= seen.get(c["kind"], set())][:il.TOP]


def _tunings(kernel: Any) -> dict[str, Any]:
    tuned = meta_rules.tuning(kernel._config.raw)
    return {key: getattr(tuned, key.split(".")[1]) for key in meta_rules.TUNING_KEYS}


def _recalc_line(kernel: Any, payload: dict[str, Any]) -> str:
    """11-4: 지난 알림의 숫자로 새 값을 다시 센다."""
    real = [(c["signal"], c) for c in cases.load(cases.path_in(ohbuba_home()))]
    noise = []
    for mark in _irrelevant(kernel):
        card = kernel._observer.notice_card(mark["notice_id"])
        if card is not None:
            noise.append((card["kind"], card["signals"]))
    result = recalc.recalculate(payload["key"], payload["value"], real, noise)
    return recalc.summary(result, payload["old"], payload["value"])


def _run_facts(kernel: Any, run_id: int) -> dict[str, Any] | None:
    rows = kernel._observer.rows("runs", id=run_id)
    if not rows:
        return None
    try:
        summary = json.loads(rows[0].get("summary") or "{}")
    except ValueError:
        summary = {}
    tools: dict[str, list[int]] = {}
    for call in kernel._observer.rows("tool_calls", run_id=run_id):
        counts = tools.setdefault(call["name"], [0, 0])
        counts[0] += 1
        counts[1] += not call["ok"]
    return {"run_id": run_id, "status": rows[0]["status"], "model_calls": summary.get("calls"),
            "tags": summary.get("tags", []), "tools_calls_failures": tools}


def ask_once(kernel: Any, bundle: str, prompt: Path, purpose: str) -> str:
    """다른 화면의 한 번 호출(노하우 초안). 예산·상한·기록은 진단과 같다."""
    return _ask(kernel, bundle, prompt, purpose)


def _ask(kernel: Any, bundle: str, prompt: Path = _PROMPT, purpose: str = PURPOSE) -> str:
    """모델 1번 호출. 하루 예산과 1회 상한을 넘길 것 같으면 부르지 않는다."""
    table = kernel._config.price_table(kernel._model_name)
    spent = kernel._spent_today()
    messages = [{"role": "system", "content": prompt.read_text(encoding="utf-8")}, {"role": "user", "content": bundle}]
    estimate = 0.0 if table is None else call_cost_usd(estimate_messages_tokens(messages), 0, OUTPUT_TOKENS, table) or 0.0
    if estimate > MAX_USD:
        raise Refused(f"예상 비용이 진단 1회 상한(${MAX_USD:.2f})을 넘어 부르지 않았어요.")
    if spent is not None and spent + estimate >= kernel._config.daily_usd:
        raise Refused("하루 예산에 가까워 부르지 않았어요.")
    session = kernel._session
    request = ModelRequest(messages=messages, tools=[], conv_id=str(uuid.uuid4()), model=kernel._model_name,
                           reasoning_effort=kernel._call_effort(), purpose=purpose, timeout_sec=TIMEOUT_SEC,
                           web_search=False)
    model = getattr(kernel._model, "_inner", kernel._model)  # 다시 시도로 호출이 늘지 않게 한 번만
    observer, clock = kernel._observer, kernel._clock
    run_id = observer.start_run(session.session_id)
    started, mono = clock.time(), clock.monotonic()
    try:
        response = model.complete(request)
    except Exception as exc:  # noqa: BLE001 - 공급자 예외도 한 줄로
        observer.end_run(run_id, "model_error")
        why = type(exc).__name__ if not isinstance(exc, OhbubaError) else exc.what
        raise Refused(f"모델 호출에 실패했어요({why}).") from exc
    usage = response.usage
    cost = None if table is None or usage.input_tokens is None else call_cost_usd(
        usage.input_tokens, usage.cached_tokens, usage.output_tokens, table)
    observer.record_call(run_id=run_id, session_id=session.session_id, conv_id=request.conv_id, purpose=purpose,
                         model=request.model, started_at=started, latency_sec=clock.monotonic() - mono, usage=usage,
                         tool_calls=0, slow=False, cost_usd=cost)
    observer.end_run(run_id, purpose)
    return response.text or ""


def diagnose(kernel: Any, kind: str) -> dict[str, Any]:
    home = ohbuba_home()
    candidate = next((c for c in _candidates(kernel) if c["kind"] == kind), None)
    if candidate is None:
        raise Refused("그 후보가 없어요.")
    if any(p.get("kind") == kind and p.get("state") in (PENDING, HELD) for p in il.load(proposals_path(home))):
        raise Refused("이 후보에는 이미 결정을 기다리는 제안이 있어요.")
    tunings = _tunings(kernel)
    facts = [f for f in (_run_facts(kernel, r) for r in candidate["runs"][-20:]) if f is not None]
    proposal = improve_proposal.parse(_ask(kernel, improve_proposal.build_bundle(candidate, facts, tunings)), tunings)
    if proposal is None:
        raise Refused("모델이 쓸 수 있는 제안을 내지 않았어요.")
    rows = il.load(proposals_path(home))
    proposal = {"id": max((p["id"] for p in rows), default=0) + 1, "date": datetime.now().strftime("%Y-%m-%d"),
                "kind": kind, "runs": candidate["runs"], "state": PENDING, **proposal}
    il.write_rows(proposals_path(home), [*rows, proposal])
    return proposal


def _find(rows: list[dict[str, Any]], number: Any, states: tuple[str, ...]) -> dict[str, Any]:
    found = next((p for p in rows if p.get("id") == number and p.get("state") in states), None)
    if found is None:
        raise Refused("그 제안이 없어요(이미 처리했을 수 있어요).")
    return found


def _set_state(number: Any, state: str, states: tuple[str, ...]) -> None:
    path = proposals_path(ohbuba_home())
    rows = il.load(path)
    _find(rows, number, states)["state"] = state
    il.write_rows(path, rows)


def _chat_runs(kernel: Any) -> list[int]:
    """실행 요약이 있는 실행(대화와 예약 실행). 진단·검토 같은 내부 실행은 요약이 없다."""
    return [r["id"] for r in kernel._observer.rows("runs") if r.get("summary")]


def _signal_runs(home: Path) -> dict[str, set[int]]:
    out: dict[str, set[int]] = {}
    for row in il.load(il.signals_path(home)):
        out.setdefault(row.get("kind"), set()).add(row.get("run_id"))
    return out


def _balance_kinds(kind: str) -> list[str]:
    return [k for k in il.USER_KINDS if k != kind]


def _values(signals: dict[str, set[int]], kinds: list[str], runs: list[int]) -> list[float]:
    return [float(any(r in signals.get(k, ()) for k in kinds)) for r in runs]


def _metric(name: str, values: list[float]) -> dict[str, Any]:
    return {"name": name, "baseline": sum(values) / len(values) if values else None, "lower_is_better": True}


def _apply_config(kernel: Any, key: str, value: Any, config_path: Path | None) -> None:
    config_store.update({key: value}, path=config_path)
    group, leaf = key.split(".")
    kernel._config.raw.setdefault(group, {})[leaf] = value  # 다시 시작하지 않고 바로 쓴다


def apply(kernel: Any, number: Any, config_path: Path | None = None) -> str:
    home = ohbuba_home()
    proposal = _find(il.load(proposals_path(home)), number, (PENDING, HELD))
    means, payload = proposal["means"], proposal["payload"]
    if means == "code":
        raise Refused("코드 변경은 전달말을 복사해 코딩 작업으로 넘기세요.")
    if proposal["checks"]:
        raise Refused("점검에 걸린 제안은 적용할 수 없어요.")
    update_effects(kernel)
    ledger = il.ledger_path(home)
    if any(e.get("verdict") is None for e in il.load(ledger)):
        raise Refused(f"앞서 적용한 개선의 효과를 확인하는 중이에요(실행 {il.EFFECT_RUNS}번 뒤에 다시).")
    previous: Any = None
    ref = ""
    if means == "memo":
        try:
            previous = improve_memo.add(improve_memo.path_in(home), payload["text"], proposal["date"])
        except ValueError as exc:
            raise Refused(str(exc)) from exc
        message = "메모를 저장했어요. 다음 대화부터 참고합니다."
    elif means == "config":
        if _tunings(kernel).get(payload["key"]) != payload["old"]:
            raise Refused("그 사이 설정 값이 바뀌었어요. 다시 진단해 주세요.")
        _apply_config(kernel, payload["key"], payload["value"], config_path)
        previous = payload["old"]
        message = "설정을 바꿨어요."
    else:  # 스킬: 초안만 만든다. 켜지는 것은 기존 스킬 검토 카드의 승인 뒤
        try:
            kernel.skills_store().write_draft({"SKILL.md": payload["md"]}, mode="new", requested=True,
                                              source="감독관 개선 제안")
        except OhbubaError as exc:
            raise Refused(f"스킬 초안을 만들지 못했어요: {exc.what}") from exc
        ref = payload["name"]
        message = "스킬 초안을 만들었어요. 설정의 스킬에서 검토하고 승인해 주세요."
    kind = proposal["kind"]
    signals, runs = _signal_runs(home), _chat_runs(kernel)
    recent = runs[-BASELINE_RUNS:]
    expected = _metric("signal_rate", _values(signals, [kind], recent))
    if expected["baseline"] == 0:
        expected["baseline"] = None  # 최근에 없던 신호는 줄었는지 볼 수 없다
    last = max((r["id"] for r in kernel._observer.rows("runs")), default=0)
    il.save_entry(ledger, {
        "number": 0, "kind": kind, "runs": proposal["runs"], "means": means,
        "approved": datetime.now().strftime("%Y-%m-%d"), "ref": ref, "expected": expected,
        "balance": _metric("user_signal_rate", _values(signals, _balance_kinds(kind), recent)),
        "applied_run": None if means == "skill" else last, "previous": previous, "confounded": False, "verdict": None})
    _set_state(number, APPLIED, (PENDING, HELD))
    return message


def reject(number: Any) -> None:
    _set_state(number, REJECTED, (PENDING, HELD))


def hold(number: Any) -> None:
    _set_state(number, HELD, (PENDING,))


def revert(kernel: Any, number: Any, config_path: Path | None = None) -> str:
    """[원래대로]. 장부의 번호를 받는다."""
    home = ohbuba_home()
    ledger = il.ledger_path(home)
    entry = next((e for e in il.load(ledger) if e.get("number") == number and e.get("ref") != "reverted"), None)
    if entry is None:
        raise Refused("되돌릴 항목이 없어요.")
    if entry["means"] == "memo":
        improve_memo.remove(improve_memo.path_in(home), entry["previous"])
        message = "메모를 지웠어요. 다음 대화부터 반영됩니다."
    elif entry["means"] == "config":
        key = next((p["payload"]["key"] for p in il.load(proposals_path(home))
                    if p.get("state") == APPLIED and p["means"] == "config" and p["kind"] == entry["kind"]
                    and p["runs"] == entry["runs"]), None)
        if key is None:
            raise Refused("어느 설정인지 알 수 없어 되돌리지 못했어요. 설정 화면에서 바꿔 주세요.")
        _apply_config(kernel, key, entry["previous"], config_path)
        message = "설정을 원래대로 돌렸어요."
    else:
        raise Refused("스킬은 설정의 스킬에서 끄거나 지워 주세요.")
    il.save_entry(ledger, {**entry, "ref": "reverted", "verdict": entry["verdict"] or il.UNDECIDED})
    return message


def update_effects(kernel: Any) -> None:
    """적용 뒤 실행이 3건 쌓인 장부 항목을 판정한다. 모델 호출이 없다."""
    home = ohbuba_home()
    ledger = il.ledger_path(home)
    waiting = [e for e in il.load(ledger) if not il.entry_problems(e) and e["verdict"] is None]
    if not waiting:
        return
    signals, runs = _signal_runs(home), _chat_runs(kernel)
    for entry in waiting:
        if entry["applied_run"] is None:  # 스킬: 승인돼 설치된 뒤부터 센다
            if kernel.skills_store().entry(entry["ref"]) is not None:
                il.save_entry(ledger, {**entry, "applied_run": runs[-1] if runs else 0})
            continue
        after = [r for r in runs if r > entry["applied_run"]][:il.EFFECT_RUNS]
        if len(after) < il.EFFECT_RUNS:
            continue
        verdict = il.judge_effect(entry["expected"], _values(signals, [entry["kind"]], after), entry["balance"],
                                  _values(signals, _balance_kinds(entry["kind"]), after))
        il.save_entry(ledger, {**entry, "verdict": verdict})


def view(kernel: Any) -> dict[str, Any]:
    home = ohbuba_home()
    update_effects(kernel)
    proposals = []
    for p in il.load(proposals_path(home)):
        if p.get("state") not in (PENDING, HELD):
            continue
        row = {**p, "kind_name": il.NAMES[p["kind"]]}
        if p["means"] == "config":
            row["test"] = _recalc_line(kernel, p["payload"])
        elif p["means"] == "code" and not p["checks"]:
            row["note"] = improve_proposal.forwarding_note(p, il.NAMES[p["kind"]], len(p["runs"]))
        proposals.append(row)
    entries = [e for e in il.load(il.ledger_path(home)) if not il.entry_problems(e)]
    return {"candidates": _candidates(kernel), "proposals": proposals,
            "ledger": [{**e, "kind_name": il.NAMES[e["kind"]]} for e in entries],
            "memos": improve_memo.load(improve_memo.path_in(home))}


def act(kernel: Any, op: str, data: dict[str, Any], config_path: Path | None = None) -> tuple[int, dict[str, Any]]:
    """화면의 단추 하나."""
    if not _LOCK.acquire(blocking=False):
        return 409, {"error": "다른 개선 작업을 처리하는 중이에요."}
    try:
        number, message = data.get("id"), ""
        if op == "diagnose":
            diagnose(kernel, str(data.get("kind", "")))
            message = "제안을 만들었어요."
        elif op == "apply":
            message = apply(kernel, number, config_path)
        elif op == "reject":
            reject(number)
        elif op == "hold":
            hold(number)
        elif op == "revert":
            message = revert(kernel, number, config_path)
        else:
            return 400, {"error": "알 수 없는 요청입니다"}
        return 200, {"ok": True, "message": message}
    except Refused as exc:
        return 200, {"error": str(exc)}
    except (OSError, ValueError, OhbubaError) as exc:
        return 500, {"error": f"처리하지 못했어요({type(exc).__name__})"}
    finally:
        _LOCK.release()
