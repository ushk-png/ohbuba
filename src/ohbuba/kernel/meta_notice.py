"""하네스 묶음 1-1a의 커널 연결: 고정 문구 알림, 반응 기록, 압축 전후 비교, 실행 요약. 판정은 supervisor/meta_rules.py.

- 알림은 모델 호출 사이(도구 결과를 모두 붙인 뒤)에만 대화 끝에 붙인다. 종류별로 실행당 1회. 모델 호출은 더하지 않는다.
- 사용자 화면에는 같은 호출·같은 오류·계획 항목 정체·압축 품질 의심만 한 줄. 기존 진행 줄과 답 끝 "주의"를 쓴다.
- 아무것도 멈추거나 막지 않는다. 여기서 난 오류는 작업에 영향을 주지 않는다.
"""

from __future__ import annotations

import contextlib
import json
from dataclasses import dataclass, field
from typing import Any

from ohbuba.kernel import contract_hooks, limitreview, notice_cards, stall_notice, supervisor_hooks
from ohbuba.kernel.work_contract import NOTICE_HEAD
from ohbuba.models.provider import has_model_aids
from ohbuba.supervisor import evidence_rules
from ohbuba.supervisor import meta_rules as rules

HINT = " 원인 가설 2~3개를 적고 가장 싼 확인부터 하세요."
UNKNOWN_TOOL = "알 수 없는 도구"
MAX_REQ_IDS = 10

USER_TEXTS = {
    rules.SAME_CALL: "같은 호출이 같은 결과로 {n}번 반복되고 있어요. 작업은 계속해요.",
    rules.SAME_ERROR: "같은 오류가 {n}번 반복되고 있어요. 작업은 계속해요.",
    rules.PLAN_STALL: "계획 항목이 모델 호출 {n}번 동안 그대로예요. 작업은 계속해요.",
    rules.COMPACTION: "대화를 줄인 뒤 같은 시도나 막힘이 늘었어요(압축 품질 의심). 작업은 계속해요.",
}
COUNT_NAMES = {rules.SAME_CALL: "같은 호출", rules.SAME_ERROR: "같은 오류", "blocked": "막힌 동작"}
NOTICE_KIND_PREFIX = "meta_"


@dataclass
class State:
    """실행 하나의 상태(_RunState가 들고 있다)."""

    steps: list[rules.Step] = field(default_factory=list)
    inputs: dict[int, int | None] = field(default_factory=dict)  # 모델 호출 번호 → 보고된 입력 토큰
    seen: set[str] = field(default_factory=set)  # 이 실행에서 한 번이라도 참이던 종류(실패 유형 태그)
    sent: dict[str, tuple[int, Any]] = field(default_factory=dict)  # 종류 → (알림을 본 호출 번호, 그때의 상태 표지)
    judged: set[str] = field(default_factory=set)
    compactions: list[int] = field(default_factory=list)  # 아직 비교하지 않은 압축(그때까지의 호출 수)
    suspects: list[dict[str, Any]] = field(default_factory=list)  # 압축 품질 의심: 문구용 사실, 압축 전 수, 늘어난 항목
    last_compaction: tuple[dict[str, int], dict[str, int]] | None = None  # 마지막으로 비교한 (직전, 직후) 수


def enabled(config: Any, kind: str) -> bool:
    """설정 `supervisor.meta.notice.<종류>`(기본 켬). 분명히 false일 때만 끈다."""
    node: Any = config.raw
    for key in ("supervisor", "meta", "notice"):
        node = node.get(key) if isinstance(node, dict) else None
    return not (isinstance(node, dict) and node.get(kind) is False)


def add_step(kernel: Any, run: Any, *, tool: str, args_key: str, result_text: str, ok: bool,
             blocked: bool, wrote: bool, test_run: bool) -> None:
    run.meta.steps.append(rules.Step(
        call=run.calls, tool=tool, args_key=args_key, result_key=limitreview.result_key(result_text), ok=ok,
        error_key=None if ok else limitreview.error_key(result_text), blocked=blocked, wrote=wrote, test_run=test_run))


def on_compaction(run: Any) -> None:
    run.meta.compactions.append(run.calls)


def _progress_counts(kernel: Any) -> tuple[int, int]:
    """(항목 수, 완료 수). 요구사항이 있으면 요구사항, 없으면 계획. 목록이 없으면 (0, 0)."""
    reqs = kernel._session.general_requirements
    if reqs:
        return len(reqs), sum(r.status == "done" for r in reqs)
    plan = kernel._session.plan
    return (0, 0) if plan is None else (len(plan.steps), plan.completed)


def _mark(kernel: Any) -> tuple[Any, ...]:
    plan = kernel._session.plan
    steps = None if plan is None else (plan.goal, tuple(plan.steps), plan.completed)
    return (steps, tuple((r.id, r.status) for r in kernel._session.general_requirements))


def _mismatched(kernel: Any) -> list[int]:
    checks = contract_hooks.evidence_checks(kernel, kernel._session.general_requirements)
    return [i for i, v in checks.items() if v == evidence_rules.MISMATCH]


def _conditions(kernel: Any, run: Any) -> dict[str, dict[str, Any]]:
    """지금 참인 신호와 그 사실."""
    found: dict[str, dict[str, Any]] = {}
    steps = run.meta.steps
    tuned = rules.tuning(kernel._config.raw)
    call = rules.same_call(steps, tuned.same_call_repeats)
    if call is not None:
        found[rules.SAME_CALL] = {"tool": call[0], "n": call[1]}
    error = rules.same_error(steps, kernel._limits.grace.repeat_errors)
    if error is not None:
        found[rules.SAME_ERROR] = {"tool": error[0], "n": error[1]}
    items, done = _progress_counts(kernel)
    stalled = stall_notice.stalled_calls(run)
    if stalled is not None and done < items:
        found[rules.PLAN_STALL] = {"n": stalled}
    limits = kernel._limits
    if rules.progress_stalled(limits.used(run, "time"), limits.limit(run, "time"), items, done,
                              tuned.no_progress_time_ratio):
        found[rules.NO_PROGRESS] = {"pct": int(tuned.no_progress_time_ratio * 100)}
    if run.meta.suspects:
        found[rules.COMPACTION] = run.meta.suspects[0]
    wrong = _mismatched(kernel)
    if wrong:
        found[rules.EVIDENCE] = {"ids": ", ".join(str(i) for i in wrong[:MAX_REQ_IDS])}
    return found


def _requirement_note(kernel: Any) -> str:
    ids = [str(r.id) for r in kernel._session.general_requirements if r.status != "done"]
    if not ids:
        return ""
    more = f" 외 {len(ids) - MAX_REQ_IDS}개" if len(ids) > MAX_REQ_IDS else ""
    return f" 남은 요구사항: {', '.join(ids[:MAX_REQ_IDS])}번{more}."


def notice_text(kind: str, facts: dict[str, Any], requirements: str = "") -> str:
    """고정 틀: 유형 이름 + 코드가 뽑은 사실 + 남은 요구사항 번호. 모델이 쓴 문장은 넣지 않는다."""
    if kind == rules.SAME_CALL:
        body = f"같은 호출 반복: `{facts['tool']}`를 같은 인자로 불러 같은 결과를 {facts['n']}번 받았습니다."
    elif kind == rules.SAME_ERROR:
        body = f"같은 오류 반복: 같은 오류가 {facts['n']}번 났습니다(마지막 도구: `{facts['tool']}`)."
    elif kind == rules.PLAN_STALL:
        body = f"계획 항목 정체: 모델 호출 {facts['n']}번 동안 계획 항목 상태가 바뀌지 않았습니다."
    elif kind == rules.NO_PROGRESS:
        body = f"진척 부진: 시간 한도의 {facts['pct']}%가 지났는데 이번 실행에서 완료된 항목이 0개입니다."
    elif kind == rules.EVIDENCE:
        body = (f"근거 불일치: 완료로 적은 요구사항 {facts['ids']}번의 근거에 있는 값(파일, 통과한 시험 수, 주소)이 "
                "도구 기록과 맞지 않습니다. 실제로 확인해 근거를 고치거나 상태를 바꾸세요.")
    else:
        body = f"압축 품질 의심: 대화 압축 직후 5번의 호출에서 직전보다 늘었습니다({facts['parts']})."
    hint = HINT if kind in (rules.SAME_CALL, rules.SAME_ERROR, rules.PLAN_STALL) else ""
    return f"{NOTICE_HEAD} {body}{requirements}{hint}"


def _event(kernel: Any, run: Any, kind: str, data: dict[str, Any]) -> None:
    kernel._observer.note_event(run.run_id, kind, json.dumps(data, ensure_ascii=False))


def _compare_compactions(kernel: Any, run: Any, *, final: bool) -> None:
    meta = run.meta
    for at in list(meta.compactions):
        result = rules.compare_compaction(meta.steps, at, run.calls)
        if result is None and at >= rules.COMPACT_WINDOW and not final:
            continue  # 직후 5호출을 아직 기다린다
        meta.compactions.remove(at)
        data: dict[str, Any] = {"at_call": at, "input_before": meta.inputs.get(at), "input_after": meta.inputs.get(at + 1),
                                "compared": result is not None}
        if result is not None:
            before, after = result
            up = rules.worse(before, after)
            meta.last_compaction = (before, after)
            data.update(before=before, after=after, suspect=bool(up))
            if up:
                parts = ", ".join(f"{COUNT_NAMES[k]} {before[k]}→{after[k]}" for k in up)
                meta.suspects.append({"parts": parts, "before": before, "risen": up})
        _event(kernel, run, "meta_compaction", data)


def _judge_reactions(kernel: Any, run: Any, *, final: bool) -> None:
    meta = run.meta
    for kind, (sent_call, mark) in meta.sent.items():
        if kind in meta.judged:
            continue
        if kind in (rules.SAME_CALL, rules.SAME_ERROR):
            again = rules.recurred(kind, meta.steps, sent_call, kernel._limits.grace.repeat_errors,
                                   rules.tuning(kernel._config.raw).same_call_repeats)
            result = rules.reaction(run.calls, sent_call, again)
        elif kind == rules.COMPACTION:
            result = rules.compaction_reaction(meta.steps, run.calls, sent_call, mark["before"], mark["risen"])
        elif kind == rules.PLAN_STALL:
            result = rules.state_reaction(run.calls, sent_call, _mark(kernel) != mark)
        elif kind == rules.EVIDENCE:
            result = rules.state_reaction(run.calls, sent_call, not _mismatched(kernel))
        else:
            result = rules.state_reaction(run.calls, sent_call, _progress_counts(kernel)[1] > 0)
        if result is None:
            if not final:
                continue
            result = rules.UNKNOWN
        meta.judged.add(kind)
        _event(kernel, run, "meta_reaction", {"kind": kind, "result": result})


def _send(kernel: Any, run: Any, kind: str, facts: dict[str, Any]) -> None:
    # 근거 불일치는 문구에 해당 번호가 있어 남은 요구사항 줄을 붙이지 않는다
    text = notice_text(kind, facts, "" if kind == rules.EVIDENCE else _requirement_note(kernel))
    if has_model_aids(kernel._provider):  # 보강을 끈 공급자: 모델에게는 붙이지 않고 화면 안내와 카드는 그대로 둔다
        supervisor_hooks.inject_notice(kernel, NOTICE_KIND_PREFIX + kind, text)
    mark: Any = facts if kind == rules.COMPACTION else _mark(kernel)
    run.meta.sent[kind] = (run.calls + 1, mark)  # 다음 모델 호출이 이 알림을 처음 본다
    _event(kernel, run, "meta_notice", {"kind": kind, "call": run.calls + 1})
    line = USER_TEXTS.get(kind)
    if line is not None:
        line = line.format(**facts)
        stall_notice.notify_user(kernel, run, line)
        notice_cards.open_card(kernel, run, kind, line,
                               repeats=facts["n"] if kind in (rules.SAME_CALL, rules.SAME_ERROR) else None)


def _mismatch_card(kernel: Any, run: Any, wrong: list[int]) -> None:
    """답의 표에 "근거 불일치"가 남으면 [실제 문제였음] 카드. 같은 근거 글은 한 번만."""
    reqs = {(r.id, r.evidence) for r in kernel._session.general_requirements if r.id in wrong}
    shown = getattr(kernel, "_carded_evidence", set())
    if reqs <= shown:
        return
    kernel._carded_evidence = shown | reqs
    ids = ", ".join(str(i) for i in wrong[:MAX_REQ_IDS])
    notice_cards.open_card(kernel, run, rules.EVIDENCE, f"완료 근거가 도구 기록과 맞지 않아요(요구사항 {ids}번).",
                           buttons=notice_cards.REAL_ONLY)


def check(kernel: Any, run: Any, choose: Any = None) -> set[str]:
    """모델 호출 전(대화가 도구 결과까지 온전한 지점)에 부른다. 지금 참인 신호 종류를 돌려준다."""
    try:
        _compare_compactions(kernel, run, final=False)
        _judge_reactions(kernel, run, final=False)
        found = _conditions(kernel, run)
        ready: list[str] = []
        for kind in found:
            if kind not in run.meta.seen:
                run.meta.seen.add(kind)
                _event(kernel, run, "meta_signal", {"kind": kind, "call": run.calls})
            if (kind not in run.meta.sent
                    and not rules.is_short_run(run.calls + 1, rules.tuning(kernel._config.raw).short_run_calls)
                    and enabled(kernel._config, kind)):
                ready.append(kind)
        if choose is not None:  # 5단계(나): 신호 순서표에 따라 하나만. 밀린 것은 다음 호출에 다시 본다
            ready = choose(ready)
        for kind in ready:
            _send(kernel, run, kind, found[kind])
        return set(found)
    except Exception as exc:  # noqa: BLE001 - 알림 실패가 작업을 막지 않는다
        with contextlib.suppress(Exception):
            kernel._observer.note_event(run.run_id, "meta_error", type(exc).__name__)
        return set()


def finish_run(kernel: Any, run: Any) -> None:
    """실행이 끝날 때: 남은 비교·반응을 마무리하고 실행 요약 한 줄을 남긴다."""
    try:
        _compare_compactions(kernel, run, final=True)
        _judge_reactions(kernel, run, final=True)
        run.meta.seen.update(_conditions(kernel, run))
        verdicts = list(contract_hooks.evidence_checks(kernel, kernel._session.general_requirements).values())
        wrong = _mismatched(kernel)
        if wrong and enabled(kernel._config, rules.EVIDENCE):
            _mismatch_card(kernel, run, wrong)
        observer = kernel._observer
        data: dict[str, Any] = {
            "calls": run.calls,
            "short": rules.is_short_run(run.calls, rules.tuning(kernel._config.raw).short_run_calls),
            "tags": rules.failure_tags(run.meta.seen),
            "reasoning_tokens": observer.run_reasoning_tokens(run.run_id),  # None = 알 수 없음
            "long_input_cost_share": observer.run_long_input_cost_share(run.run_id),  # None = 비용 기록 없음
            "evidence": {v: verdicts.count(v) for v in (evidence_rules.CONFIRMED, evidence_rules.MISMATCH,
                                                        evidence_rules.UNKNOWN)},  # 완료 항목의 근거 대조 수
        }
        if kernel._session.plan is not None:
            data["tests_after_edit"] = rules.tests_after_edit(run.meta.steps)
        observer.set_run_summary(run.run_id, json.dumps(data, ensure_ascii=False))
    except Exception as exc:  # noqa: BLE001
        with contextlib.suppress(Exception):
            kernel._observer.note_event(run.run_id, "meta_error", type(exc).__name__)
