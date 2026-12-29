"""한도 재검토의 흐름(Rev 2.3 W1~W5): kernel이 한도(시간·비용·단계 수)에 닿았을 때 부르는 곳.

계산은 limitreview.py(순수 함수)가 하고, 여기서는 모델 호출, 확인 카드, 기록, 알림을 맡는다.
연장 결정은 항상 코드가 한다. 모델의 말(extend)만으로는 한도가 풀리지 않는다.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ohbuba.config import ohbuba_home
from ohbuba.context import estimate_messages_tokens
from ohbuba.errors import ModelError
from ohbuba.fileio import append_jsonl
from ohbuba.kernel import limitreview as lr
from ohbuba.kernel import stall_notice
from ohbuba.models.base import ModelRequest
from ohbuba.models.recovery import ProviderPause
from ohbuba.pricing import call_cost_usd
from ohbuba.safety.approval import Card, action_hash

if TYPE_CHECKING:
    from ohbuba.kernel.loop import Kernel, _RunState

LOG_NAME = "limit_reviews.jsonl"
LOG_KEEP_LINES = 300
NEAR_RATIO = 0.8
REVIEW_OUTPUT_TOKENS = 250  # 재검토 비용 사전 추정에 쓰는 출력 크기


@dataclass(frozen=True)
class Hit:
    kind: str  # time / cost / steps
    used: float
    cap: float


def fmt(kind: str, value: float) -> str:
    if kind == "time":
        return f"{value / 60:.1f}분"
    if kind == "cost":
        return f"${value:.2f}"
    return f"{int(value)}단계"


def log_path():
    return ohbuba_home() / LOG_NAME


def read_log(limit: int = 50) -> list[dict[str, Any]]:
    """설정 화면의 "한도 재검토 기록". 가장 최근 것이 앞에 온다."""
    try:
        lines = log_path().read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    for line in reversed(lines[-limit:]):
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def _caps(run: Any) -> tuple[float, float] | None:
    """기어 3이면 시작할 때 잡은 상한."""
    method = getattr(run, "method", None)
    return None if method is None else method.caps


class LimitControl:
    def __init__(self, kernel: Kernel) -> None:
        self.k = kernel

    @property
    def grace(self) -> lr.Grace:
        """지금 설정에서 읽은 유예 정책(설정 화면에서 저장한 값이 다음 한도 도달부터 바로 쓰인다)."""
        k = self.k
        return lr.grace_from_config(k._config.raw, scheduled=k._unattended is not None,
                                    override=getattr(k._unattended, "grace_level", None))

    # ------------------------------------------------------------ 기본 한도와 지금 한도
    @property
    def scheduled(self) -> bool:
        return self.k._unattended is not None

    def base(self, kind: str) -> float | None:
        """기본 한도(연장 전). 없으면 None: 지켜보는 실행에는 비용·단계 수 한도가 없다."""
        ua = self.k._unattended
        if kind == "time":
            return self.k._config.run_time_limit_min * 60
        if kind == "cost" and ua is None:  # 지켜보는 실행의 1회 비용 상한(Rev 2.4 결정): 폭주 한 번이 하루 예산을 다 쓰지 않게. 연장 없음
            limits = self.k._config.raw.get("limits")
            value = limits.get("interactive_cost_usd", 5) if isinstance(limits, dict) else 5
            return None if isinstance(value, bool) or not isinstance(value, (int, float)) else float(value)
        value = getattr(ua, "max_cost_usd" if kind == "cost" else "max_steps", None) if ua is not None else None
        return None if isinstance(value, bool) or not isinstance(value, (int, float)) else float(value)

    def ceiling(self, kind: str) -> float | None:
        if kind != "cost":
            return None
        value = getattr(self.k._unattended, "max_cost_ceiling_usd", None)
        return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else self.base("cost")

    def _gear3(self, run: _RunState, kind: str) -> float | None:
        """기어 3의 상한(설계서 6단계). 시작할 때의 값이고, 실행 시간 최대 한도와 1회 비용 상한을 넘지 못한다."""
        method = getattr(run, "method", None)
        if _caps(run) is None or kind not in ("time", "cost"):
            return None
        if kind == "time":
            cap, top = method.start_elapsed + method.caps[0], self.grace.hard_max_sec or None
        else:
            cap, top = method.start_cost + method.caps[1], self.base("cost")
        return cap if top is None else min(cap, top)

    def limit(self, run: _RunState, kind: str) -> float | None:
        gear3 = self._gear3(run, kind)
        if gear3 is not None:
            return gear3  # 자동 연장 없음
        base = self.base(kind)
        return None if base is None else base + run.granted.amount(kind)

    def used(self, run: _RunState, kind: str) -> float:
        if kind == "time":
            return self.k._elapsed(run)
        if kind == "cost":
            return self.k._observer.spend_usd_for_run(run.run_id)
        return float(run.tool_uses)

    def in_turn_cutoff_sec(self, run: _RunState) -> float:
        """도구 호출 도중에 끊는 시각. 턴 경계(도구 호출이 모두 끝난 지점)에서 멈추도록 연장 여지가 있으면 hard 쪽에 둔다."""
        soft = self.limit(run, "time") or 0.0
        if _caps(run) is not None:
            return soft  # 기어 3의 상한은 도구 호출 도중에도 넘기지 않는다
        return max(soft, self.grace.hard_max_sec) if self.grace.enabled else soft

    def hit(self, run: _RunState) -> Hit | None:
        wall_fn = getattr(self.k, "_wall_elapsed", None)
        if callable(wall_fn) and self.grace.hard_max_sec > 0:
            wall = float(wall_fn(run))
            if wall >= self.grace.hard_max_sec:
                return Hit("time", wall, self.grace.hard_max_sec)
        for kind in lr.KINDS:
            cap = self.limit(run, kind)
            if cap is None:
                continue
            used = self.used(run, kind)
            if used >= cap or (kind == "cost" and used + self._next_cost(run) >= cap):
                return Hit(kind, used, cap)
        return None

    def _next_cost(self, run: _RunState) -> float:
        """기어 3만: 다음 호출이 상한을 넘기지 않게 직전 호출의 크기로 본 예상 비용."""
        table = self.k._config.price_table(self.k._model_name)
        if _caps(run) is None or table is None or not run.last_input_tokens:
            return 0.0
        return call_cost_usd(run.last_input_tokens, 0, REVIEW_OUTPUT_TOKENS, table) or 0.0

    def over_in_turn(self, run: _RunState) -> Any:
        """도구 호출 도중에 시간 한도를 넘은 끝. 기어 3은 이어 할 수 있게 저장한다."""
        if _caps(run) is None:
            return self.k._time_limit(run)
        return self.on_limit(run, Hit("time", self.used(run, "time"), self.limit(run, "time") or 0.0), [])

    # ------------------------------------------------------------ W1: 한도 80% 알림
    def warn_near(self, run: _RunState) -> None:
        for kind in lr.KINDS:
            cap = self.limit(run, kind)
            if cap is None or cap <= 0 or kind in run.near_warned:
                continue
            if self.used(run, kind) >= cap * NEAR_RATIO:
                run.near_warned.add(kind)
                text = f"한도에 가까워지고 있습니다({lr.KIND_NAMES[kind]} {NEAR_RATIO:.0%}: {fmt(kind, self.used(run, kind))}/{fmt(kind, cap)})"
                run.warn(text)
                self.k._progress("limit_near", text)

    # ------------------------------------------------------------ 기록 단계(W2의 재료)
    def note_step(self, run: _RunState, name: str, raw_args: str, prepared: Any, result: Any, text: str) -> None:
        k = self.k
        key = lr.args_key(name, raw_args)
        progress: str | None = None
        detail = ""
        args = getattr(prepared, "args", None) or {}
        if result.ok and getattr(getattr(prepared, "tool", None), "writes_files", False):
            progress, detail = "file_changed", str(args.get("path", name))
        elif name == "plan_set":
            plan = k._session.plan
            done = plan.completed if plan is not None else 0
            if done > run.plan_done:
                progress, detail = "plan_done", " / ".join(plan.steps[run.plan_done:done])[:200]
            run.plan_done = max(run.plan_done, done)
        elif result.ok:
            count = lr.passed_count(text) if name == "shell_run" else None
            if count is not None and count > run.max_passed:
                progress, detail = "tests_passed", f"{count} passed"
                run.max_passed = count
            else:
                digest = lr.result_key(text)
                if digest not in run.seen_results:
                    run.seen_results.add(digest)
                    progress, detail = "new_info", k._source_label(args) if args else name
        run.history.append(lr.Step(
            name, key, bool(result.ok), None if result.ok else lr.error_key(text),
            progress, detail, ts=k._clock.monotonic(), result_digest=lr.result_key(text),
        ))

    def facts(self, run: _RunState) -> lr.Facts:
        plan = self.k._session.plan
        plan_info = None if plan is None else (plan.completed, len(plan.steps), plan.steps[:plan.completed])
        used = {kind: round(self.used(run, kind), 4) for kind in lr.KINDS if self.limit(run, kind) is not None}
        limits = {kind: round(self.limit(run, kind) or 0.0, 4) for kind in used}
        return lr.collect(run.history, self.grace, used=used, limits=limits, plan=plan_info)

    # ------------------------------------------------------------ W3~W5: 한도에 닿았을 때
    def on_limit(self, run: _RunState, hit: Hit, messages: list[dict[str, Any]]) -> Any:
        """None이면 연장했으니 이어 간다. 아니면 멈추는 끝(_Ending)을 돌려준다."""
        k, grace, kind = self.k, self.grace, hit.kind
        if _caps(run) is not None and kind in ("time", "cost"):  # 기어 3: 연장하지 않고 저장해 둔다
            log = {"ts": k._clock.time(), "run_id": run.run_id, "session": k._session.session_id, "kind": kind,
                   "used": round(hit.used, 4), "limit": round(hit.cap, 4)}
            resumable = not self._budget_gone() and not 0 < grace.hard_max_sec <= k._elapsed(run)
            return self._stop(run, kind, log, "gear3_cap", "기어 3 상한에 닿았습니다", resumable)
        if not grace.enabled:
            return k._limit_ending(run, kind, None, resumable=False)
        if kind == "time" and grace.time_extension_mode == "rule":
            return self._on_time_limit_by_rule(run, hit)
        base = self.base(kind) or 0.0
        facts = self.facts(run)
        log: dict[str, Any] = {"ts": k._clock.time(), "run_id": run.run_id, "session": k._session.session_id,
                               "kind": kind, "used": round(hit.used, 4), "limit": round(hit.cap, 4),
                               "level": grace.level, "scheduled": self.scheduled,
                               "facts": facts.for_model(), "extensions_before": run.granted.extensions}
        # 사용자가 늘리면 이어 갈 수 있는가: hard 한도와 하루 예산이 남아 있어야 한다
        can_grow = lr.hard_room(kind, grace, base, run.granted, self.ceiling(kind)) > 0 and not self._budget_gone()
        resumable = (not self.scheduled) and can_grow
        if facts.loop_suspect:
            return self._stop(run, kind, log, "loop", facts.loop_reason(grace), resumable)
        if not can_grow:
            reason = (f"상위 시간 한도({grace.hard_max_sec / 60:g}분)에 닿았습니다" if kind == "time"
                      else "비용 상한이나 하루 예산에 닿았습니다")
            return self._stop(run, kind, log, "hard_limit", reason, False)
        review, why = self._review(run, messages, facts, kind, log)
        if review is None:
            return self._stop(run, kind, log, "bad_review", why + "이라 연장하지 않았습니다", resumable)
        log["model"] = {"verdict": review.verdict, "remaining_work": review.remaining_work, "steps": review.steps,
                        "minutes": review.minutes, "cost": review.cost, "evidence": list(review.evidence)}
        if review.verdict == "stop":
            return self._stop(run, kind, log, "model_stop", f"더 진행해도 끝나기 어렵다고 판단했습니다({review.remaining_work})",
                              resumable)
        if review.verdict == "extend" and not lr.evidence_ok(review, facts):
            return self._stop(run, kind, log, "evidence_failed", "연장 근거를 기록에서 확인하지 못해 연장하지 않았습니다", resumable)
        decision = lr.decide(kind, review, grace, base, run.granted, used=hit.used, ceiling=self.ceiling(kind),
                             spent_today=self.k._spent_today(), daily_usd=k._config.daily_usd)
        if review.verdict == "ask_user" and decision.action == "extend":
            decision = lr.Decision("ask", amount=decision.amount, reason="모델이 사용자 확인을 요청했습니다")
        log["decision"] = {"action": decision.action, "amount": round(decision.amount, 4), "reason": decision.reason}
        if decision.action == "stop":
            return self._stop(run, kind, log, "decided_stop", decision.reason, resumable)
        if decision.action == "ask":
            if self.scheduled or not self._ask_user(run, kind, review, decision):
                why_stop = ("예약 실행은 확인할 사람이 없어 멈춥니다: " if self.scheduled
                            else "자동 방식이라 묻지 않고 늘리지 않았습니다: " if getattr(k._approver, "last_skip", "") == "auto"
                            else "연장 확인을 받지 못했습니다: ") + decision.reason
                return self._stop(run, kind, log, "ask_declined", why_stop, resumable)
        self._grant(run, kind, decision.amount, review, log, how="자동" if decision.action == "extend" else "사용자 확인")
        return None

    def _budget_gone(self) -> bool:
        spent = self.k._spent_today()
        return spent is not None and spent >= self.k._config.daily_usd

    def _pending_approval_wait_sec(self) -> float:
        """응답 없는 승인 대기 중 가장 오래된 대기 시간(초). 없으면 0."""
        approver = self.k._approver
        fn = getattr(approver, "longest_pending_wait_sec", None)
        if callable(fn):
            try:
                return max(0.0, float(fn()))
            except Exception:
                return 0.0
        val = getattr(approver, "pending_wait_sec", 0.0)
        return float(val) if isinstance(val, (int, float)) and not isinstance(val, bool) else 0.0

    def _card_ttl_sec(self) -> float:
        """승인 카드 만료(초). 카드를 만드는 게이트웨이의 정책을 먼저 보고, 없으면 설정 approvals.card_ttl_min을 쓴다."""
        policy = getattr(self.k._approver, "policy", None) or self.k._config.approval_policy()
        return float(policy.card_ttl_min) * 60.0

    def _on_time_limit_by_rule(self, run: _RunState, hit: Hit) -> Any:
        """2F-13 §2-1: 재검토 모델 호출 없이 코드 규칙으로 시간 한도 연장을 판단한다."""
        k, grace = self.k, self.grace
        base = self.base("time") or 0.0
        wall_fn = getattr(k, "_wall_elapsed", None)
        wall_elapsed = float(wall_fn(run)) if callable(wall_fn) else self.used(run, "time")
        res = lr.evaluate_time_extension_rules(
            run.history,
            now_mono=k._clock.monotonic(),
            run_cost=self.used(run, "cost"),
            run_cost_cap=self.base("cost"),
            spent_today=k._spent_today(),
            daily_usd=k._config.daily_usd,
            stream_repeat_triggered=bool(getattr(run, "stream_guard_fired", False)),
            pending_approval_wait_sec=self._pending_approval_wait_sec(),
            base_sec=base,
            granted_sec=run.granted.time_sec,
            wall_elapsed_sec=wall_elapsed,
            hard_max_sec=grace.hard_max_sec,
            pending_wait_max_sec=self._card_ttl_sec(),
        )
        log: dict[str, Any] = {
            "ts": k._clock.time(), "run_id": run.run_id, "session": k._session.session_id,
            "kind": "time", "mode": "rule", "used": round(hit.used, 4), "limit": round(hit.cap, 4),
            "scheduled": self.scheduled, "extensions_before": run.granted.extensions, "metrics": res.metrics,
        }
        if res.allowed:
            run.granted.add("time", res.extend_sec)
            run.granted.extensions += 1
            k._observer.record_event(run.run_id, "limit_extended_by_rule", json.dumps(res.metrics, ensure_ascii=False))
            note = f"한도 연장(코드 규칙): 시간 +{res.extend_sec / 60:.1f}분 (누적 한도 {(base + run.granted.time_sec) / 60:.1f}분 / 최대 {grace.hard_max_sec / 60:g}분)"
            run.limit_notes.append(note)
            run.warn(note)
            k._progress("limit_extend", note)
            log.update({"result": "extended", "granted": {"kind": "time", "amount": round(res.extend_sec, 4)}})
            self._write_log(log)
            return None
        reason = "시간 한도 코드 규칙 미충족 — " + "; ".join(res.failed_reasons)
        can_grow = (grace.hard_max_sec - (base + run.granted.time_sec) > 0) and (grace.hard_max_sec - wall_elapsed > 0) and not self._budget_gone()
        resumable = (not self.scheduled) and can_grow
        run.stop_reason_detail = reason
        return self._stop(run, "time", log, "rule_stop", reason, resumable)

    def _review(self, run: _RunState, messages: list[dict[str, Any]], facts: lr.Facts, kind: str,
                log: dict[str, Any]) -> tuple[lr.Review | None, str]:
        k = self.k
        text = lr.REVIEW_INSTRUCTION + "\n\n사실(코드가 기록에서 센 값):\n" + json.dumps(
            {**facts.for_model(), "limit_kind": lr.KIND_NAMES[kind]}, ensure_ascii=False)
        request = ModelRequest(
            messages=[*messages, {"role": "user", "content": text}], tools=k._tool_defs, conv_id=k._session.conv_id,
            model=k._model_name, reasoning_effort=run.effort, purpose="limit_review", timeout_sec=60.0, web_search=False)
        table = k._config.price_table(k._model_name)
        spent = k._spent_today()
        if table is not None:
            tokens = estimate_messages_tokens(request.messages)
            estimate = call_cost_usd(tokens, tokens, REVIEW_OUTPUT_TOKENS, table)  # 앞부분이 모두 캐시에 있다고 본 최소 추정
            log["review_estimate_usd"] = round(estimate, 4)
            if estimate > self.grace.review_max_usd:
                return None, f"재검토 호출이 비용 상한(${self.grace.review_max_usd:.2f})을 넘을 것 같아 하지 않았음(예상 ${estimate:.3f})"
            if spent is not None and spent + estimate >= k._config.daily_usd:
                return None, "하루 예산에 가까워 재검토를 하지 않았음"
        started = k._clock.monotonic()
        wall = k._clock.time()
        try:
            with stall_notice.watch_model_call(k, run):  # 감독 4단계: 180초 무응답 알림
                response = k._model.complete(request)
        except (ModelError, ProviderPause) as exc:
            return None, f"재검토 호출 실패({type(exc).__name__})"
        latency = k._clock.monotonic() - started
        cost = None if table is None else call_cost_usd(
            response.usage.input_tokens, response.usage.cached_tokens, response.usage.output_tokens, table)
        k._observer.record_call(
            run_id=run.run_id, session_id=k._session.session_id, conv_id=k._session.conv_id, purpose="limit_review",
            model=request.model, started_at=wall, latency_sec=latency, usage=response.usage,
            tool_calls=len(response.tool_calls), slow=False, cost_usd=cost)
        log["review_cost_usd"] = None if cost is None else round(cost, 6)
        if cost is not None and cost > self.grace.review_max_usd:
            log["review_over_cap"] = True
        if response.tool_calls:
            return None, "재검토 답에 도구 호출이 섞임"
        review, why = lr.parse_review(response.text)
        return review, why

    def _ask_user(self, run: _RunState, kind: str, review: lr.Review, decision: lr.Decision) -> bool:
        k = self.k
        plan = k._session.plan
        progress = f"{plan.completed}/{len(plan.steps)}" if plan is not None else "계획 없음"
        args = {"kind": kind, "amount": round(decision.amount, 4), "extensions": run.granted.extensions}
        minutes = f"{review.minutes:g}분"
        card = Card(
            title="한도에 닿았지만 거의 끝난 것 같습니다. 연장할까요?",
            tool="limit_extend",
            command_text=f"진행 {progress}, 추가 약 ${review.cost:.2f}와 {minutes} 예상. 남은 일: {review.remaining_work}",
            impact=f"{lr.KIND_NAMES[kind]} 한도를 {fmt(kind, decision.amount)} 늘려 이어 갑니다(이 실행 안에서만).",
            reversible="연장한 만큼은 되돌릴 수 없습니다. 거절하면 지금 멈추고 `/계속`으로 이어 갈 수 있습니다.",
            reasons=[decision.reason, *[f"근거: {e}" for e in review.evidence]],
            action_hash=action_hash("limit_extend", args), args=args, spends=True,
        )
        return bool(k._approver.ask(card))

    def _grant(self, run: _RunState, kind: str, amount: float, review: lr.Review, log: dict[str, Any], *, how: str) -> None:
        run.granted.add(kind, amount)
        run.granted.extensions += 1
        n, m = run.granted.extensions, self.grace.rule.max_extensions
        count = f"{n}/{m}회" if n <= m else f"{n}회째, 수준의 {m}회를 넘어 사용자가 허락"
        extra = {"time": f"시간 +{amount / 60:.1f}분", "cost": f"비용 +${amount:.2f}", "steps": f"단계 +{int(amount)}"}[kind]
        note = (f"한도 연장({how}): 한도에 도달했지만 거의 끝나 연장했습니다({count}, {extra}). "
                f"이유: {review.remaining_work}")
        run.limit_notes.append(note)
        run.warn(note)
        self.k._progress("limit_extend", note)
        log.update({"result": "extended", "granted": {"kind": kind, "amount": round(amount, 4)}})
        self._write_log(log)

    def _stop(self, run: _RunState, kind: str, log: dict[str, Any], code: str, reason: str, resumable: bool) -> Any:
        log.update({"result": "stopped", "code": code, "reason": reason})
        self._write_log(log)
        note = f"한도 재검토: {reason}"
        run.limit_notes.append(note)
        return self.k._limit_ending(run, kind, reason, resumable=resumable, cause=code)

    def _write_log(self, entry: dict[str, Any]) -> None:
        try:
            append_jsonl(log_path(), entry, keep_lines=LOG_KEEP_LINES)  # 작업 내용이 든 기록이라 소유자만(점검 B S14)
        except OSError:
            pass  # 기록을 못 남겨도 본 작업은 계속한다(fail-open)
