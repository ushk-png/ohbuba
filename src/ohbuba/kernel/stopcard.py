"""멈춤 제안 카드(2F-50 PR-2): 한도 때문에 작업이 멈췄을 때 "얼마로 늘릴까요?"를 코드가 계산해 한 번 묻는다.

- 근거는 코드가 남긴 멈춤 기록(`Kernel.take_stop()`, PR-1의 `stop_reason`)뿐이다. 모델의 말, 도구 결과, 외부 글은 쓰지 않는다.
- 어느 설정을 얼마나 바꿀지는 아래 표(RULES)가 정한다. 화면이 보낸 값은 받지 않는다(카드 번호와 동작 이름만 받는다).
- 적용은 사용자가 단추를 눌렀을 때만, 바로 반영하고 감사 기록에 남기며 [원래대로]로 되돌릴 수 있다(되돌림에는 시간 제한이 없다).
- 승인 장치와 보안 성격의 한도(승인 대기·건수 상한 등)는 바꾸지 않고 안내만 한다.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ohbuba import config_store

PENDING, APPLIED, UNDONE, DISMISSED, STALE = "pending", "applied", "undone", "dismissed", "stale"


@dataclass(frozen=True)
class Rule:
    key: str
    unit: str  # usd | min | count
    step: Callable[[float], float]  # 지금 값 → 한 번에 늘린 값(상한 적용 전)
    cap: float | None  # 절대 상한(None이면 cap_of가 정한다)
    title: str  # 멈춘 이유를 알리는 문장(카드 맨 윗줄)
    unlisted: bool = False  # 설정 스키마에 없는(기본값 표에만 있는) 키


# 폭과 절대 상한은 설정 전수 조사 보고서(2F-48)의 표 D 값이다. 시간은 사용자가 "기본 30분만 늘린다"로 정했다(상위 한도 그대로).
RULES: dict[str, Rule] = {
    "budget_limit": Rule("budget.daily_usd", "usd", lambda v: min(v * 1.5, v + 25), 200, "오늘 쓸 수 있는 예산에 닿아 멈췄어요."),
    "time_limit": Rule("run_time_limit_min", "min", lambda v: v + 30, None, "한 번에 작업하는 시간 한도에 닿아 멈췄어요.", True),
    "cost_limit": Rule("limits.interactive_cost_usd", "usd", lambda v: min(v * 1.5, v + 10), 50, "한 번 작업의 비용 한도에 닿아 멈췄어요."),
    "check_failed": Rule("limits.check_retries", "count", lambda v: v + 1, 6, "완료 검사를 정해진 횟수까지 다시 해 봤지만 통과하지 못해 멈췄어요."),
}
HARD_MAX_KEY = "limits.hard_max_minutes"
# 바꾸지 않고 안내만 하는 이유(보안 성격이거나, 지금은 바로 적용되지 않는 설정이라서)
GUIDANCE: dict[str, str] = {
    "approval_limit": "승인을 기다린 시간이나 건수의 상한에 닿아 멈췄어요. 이 상한은 승인 장치의 일부라서 여기서 바로 바꾸지 않아요. 바꾸려면 설정 화면의 '승인'에서 직접 바꾸세요.",
    "step_limit": "예약 작업의 단계 수 한도에 닿아 멈췄어요. 예약 설정에서 한도를 확인하세요.",
}


def _get(raw: dict[str, Any], key: str) -> Any:
    node: Any = raw
    for part in key.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def _set(raw: dict[str, Any], key: str, value: Any) -> None:
    node = raw
    *parents, leaf = key.split(".")
    for part in parents:
        child = node.get(part)
        if not isinstance(child, dict):
            child = {}
            node[part] = child
        node = child
    node[leaf] = value


def _num(value: Any) -> float | None:
    return None if isinstance(value, bool) or not isinstance(value, (int, float)) else float(value)


def plain(value: float) -> str:
    return f"{value:g}"


def show(unit: str, value: float) -> str:
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return {"usd": f"${text}", "min": f"{text}분", "count": f"{text}회"}[unit]


def compute(reason: str, raw: dict[str, Any], *, setting: str | None = None) -> dict[str, Any]:
    """제안 한 건(카드의 숫자 부분). can_raise가 False면 이유(note)만 있다. 같은 입력이면 항상 같은 값이 나온다."""
    if reason in GUIDANCE:
        return {"can_raise": False, "note": GUIDANCE[reason]}
    rule = RULES[reason]
    cur = _num(_get(raw, rule.key))
    if cur is None:
        return {"can_raise": False, "note": "지금 값을 읽지 못해 제안하지 않아요. 설정 화면에서 확인하세요."}
    cap = rule.cap
    if reason == "time_limit":
        hard = _num(_get(raw, HARD_MAX_KEY))
        cap = hard if hard is not None else 90.0  # 연장해도 넘지 못하는 상위 한도는 그대로 둔다
        if setting == HARD_MAX_KEY:
            return {"can_raise": False, "key": rule.key, "unit": rule.unit, "before": cur,
                    "note": f"연장할 수 있는 시간의 상위 한도({show('min', cap)})까지 썼어요. 더 늘릴 수 없어요."}
    assert cap is not None
    new = min(rule.step(cur), cap)
    new = float(round(new)) if rule.unit == "count" else round(new, 2)
    if new <= cur:
        return {"can_raise": False, "key": rule.key, "unit": rule.unit, "before": cur,
                "note": f"더 늘릴 수 없어요. 이미 상한({show(rule.unit, cap)})이에요."}
    return {"can_raise": True, "key": rule.key, "unit": rule.unit, "before": cur, "after": new, "cap": cap,
            "capped": new >= cap}


class StopCards:
    """카드 목록과 적용·되돌리기. 웹 쪽과는 emit(card), update(card_id, **changes)로만 이어진다."""

    def __init__(self, kernel: Any, *, audit: Callable[..., Any] | None = None) -> None:
        self.kernel = kernel
        self.audit = audit
        self.cards: dict[str, dict[str, Any]] = {}
        self.offered_runs: set[Any] = set()
        self.emit: Callable[[dict[str, Any]], Any] | None = None
        self.update: Callable[..., Any] | None = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------ 제안
    def offer(self, info: dict[str, Any] | None) -> dict[str, Any] | None:
        """멈춤 기록 하나로 카드를 만든다. 실행당 한 번만, 지켜보는 실행의 한도류 이유일 때만."""
        if not info or info.get("scheduled"):
            return None
        reason = str(info.get("reason") or "")
        if reason not in RULES and reason not in GUIDANCE:
            return None
        run_id = info.get("run_id")
        with self._lock:
            if run_id in self.offered_runs:
                return None
            self.offered_runs.add(run_id)
            body = compute(reason, self.kernel.config.raw, setting=info.get("setting"))
            title = RULES[reason].title if reason in RULES else ""
            card = {"type": "stopcard", "card_id": f"stop-{run_id}", "reason": reason, "title": title, "state": PENDING,
                    **body}
            if reason in GUIDANCE:
                card["title"] = body["note"]
                card.pop("note", None)
            self.cards[card["card_id"]] = dict(card)
        if self.emit is not None:
            self.emit(self._public(card))
        return card

    @staticmethod
    def _public(card: dict[str, Any]) -> dict[str, Any]:
        """화면에 보내는 모양: 보일 글과 숫자만(계산에 쓴 설정 키 이름도 화면에는 주지 않는다)."""
        out = {k: card[k] for k in ("type", "card_id", "reason", "title", "state", "can_raise", "note") if k in card}
        if card.get("can_raise"):
            unit = card["unit"]
            out.update(before=show(unit, card["before"]), after=show(unit, card["after"]), capped=bool(card.get("capped")))
        return out

    # ------------------------------------------------------------ 단추
    def act(self, card_id: Any, op: Any) -> dict[str, Any]:
        """화면의 단추. 값은 화면이 아니라 카드에 저장된, 코드가 계산한 것만 쓴다."""
        with self._lock:
            card = self.cards.get(card_id) if isinstance(card_id, str) else None
            if card is None:
                return {"ok": False, "message": "없는 카드예요."}
            if op == "apply":
                return self._apply(card)
            if op == "undo":
                return self._undo(card)
            if op == "dismiss":
                if card["state"] != PENDING:
                    return {"ok": False, "message": "이미 처리한 카드예요."}
                return self._finish(card, DISMISSED, "그대로 두었어요.")
        return {"ok": False, "message": "알 수 없는 동작이에요."}

    def _live(self, key: str) -> float | None:
        return _num(_get(self.kernel.config.raw, key))

    def _write(self, card: dict[str, Any], value: float) -> bool:
        key = card["key"]
        value = int(value) if card["unit"] == "count" else value
        config_store.update({key: value}, unlisted=frozenset({key}) if RULES[card["reason"]].unlisted else frozenset())
        _set(self.kernel.config.raw, key, value)  # 실행 중인 설정에도 바로 넣는다(다음 한도 검사부터)
        return self._live(key) == float(value)

    def _apply(self, card: dict[str, Any]) -> dict[str, Any]:
        if card["state"] != PENDING or not card.get("can_raise"):
            return {"ok": False, "message": "지금은 적용할 수 없는 카드예요."}
        if self._live(card["key"]) != card["before"]:
            return self._finish(card, STALE, "그 사이에 값이 바뀌어서 적용하지 않았어요. 설정 화면에서 확인하세요.", ok=False)
        if not self._write(card, card["after"]):
            return {"ok": False, "message": "적용을 확인하지 못했어요. 설정 화면에서 확인하세요."}
        self._record(card, f"{card['key']}: {plain(card['before'])} -> {plain(card['after'])} | 채널: web | 누른 사람: 사용자(단추)")
        unit = card["unit"]
        return self._finish(card, APPLIED, f"{show(unit, card['before'])} → {show(unit, card['after'])}로 바꿨어요. 바로 적용돼요.")

    def _undo(self, card: dict[str, Any]) -> dict[str, Any]:
        if card["state"] != APPLIED:
            return {"ok": False, "message": "되돌릴 변경이 없어요."}
        if self._live(card["key"]) != card["after"]:
            return {"ok": False, "message": "그 사이에 값이 또 바뀌어서 되돌리지 않았어요. 설정 화면에서 확인하세요."}
        if not self._write(card, card["before"]):
            return {"ok": False, "message": "되돌림을 확인하지 못했어요. 설정 화면에서 확인하세요."}
        self._record(card, f"{card['key']}: {plain(card['after'])} -> {plain(card['before'])} | 채널: web | 되돌리기(사용자 단추)")
        return self._finish(card, UNDONE, f"{show(card['unit'], card['before'])}로 되돌렸어요.")

    def _finish(self, card: dict[str, Any], state: str, message: str, *, ok: bool = True) -> dict[str, Any]:
        card["state"] = state
        card["result"] = message
        if self.update is not None:
            self.update(card["card_id"], state=state, result=message)
        return {"ok": ok, "state": state, "message": message}

    def _record(self, card: dict[str, Any], detail: str) -> None:
        """감사 기록에 한 줄(누가, 무엇을, 이전/이후 값). 못 남겨도 이미 끝난 변경을 되돌리지는 않고 한 줄 알린다."""
        try:
            if self.audit is not None:
                self.audit("setting_change", tool="stopcard", ok=True, detail=detail)
        except Exception:  # noqa: BLE001
            card["audit_failed"] = True
