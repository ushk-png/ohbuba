"""멈춤 제안 카드(2F-50 PR-2) 시험: 표 값, 상한, 보안 성격 안내만, 한 번만, 적용·되돌리기·감사, 쓰기 길의 토큰·Origin."""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest

from fakes import FakeClock, make_rig
from ohbuba import config_store
from ohbuba.config import Config
from ohbuba.gateway.web.adapter import WebAdapter
from ohbuba.gateway.web.server import COOKIE, WebServer
from ohbuba.kernel import stopcard
from ohbuba.models.fake import text_response, tool_response
from test_2f5_ui_polish import login, web_req


def raw(**over):
    base = Config().raw
    base = copy.deepcopy(base)
    for key, value in over.items():
        stopcard._set(base, key.replace("__", "."), value)
    return base


# ------------------------------------------------------------------ 표 값(2F-48 표 D)와 상한
@pytest.mark.parametrize("reason,key,cur,new", [
    ("budget_limit", "budget.daily_usd", 50, 75), ("budget_limit", "budget.daily_usd", 10, 15),
    ("budget_limit", "budget.daily_usd", 100, 125), ("budget_limit", "budget.daily_usd", 180, 200),
    ("cost_limit", "limits.interactive_cost_usd", 15, 22.5), ("cost_limit", "limits.interactive_cost_usd", 4, 6),
    ("cost_limit", "limits.interactive_cost_usd", 45, 50),
    ("check_failed", "limits.check_retries", 3, 4), ("check_failed", "limits.check_retries", 5, 6),
])
def test_table_values_and_caps(reason, key, cur, new):
    body = stopcard.compute(reason, raw(**{key.replace(".", "__"): cur}))
    assert body["can_raise"] is True and body["key"] == key and body["before"] == cur and body["after"] == new


@pytest.mark.parametrize("reason,key,cur", [
    ("budget_limit", "budget.daily_usd", 200), ("cost_limit", "limits.interactive_cost_usd", 50),
    ("check_failed", "limits.check_retries", 6)])
def test_at_the_cap_says_it_cannot_grow(reason, key, cur):
    body = stopcard.compute(reason, raw(**{key.replace(".", "__"): cur}))
    assert body["can_raise"] is False and "더 늘릴 수 없어요" in body["note"] and "after" not in body


def test_time_card_raises_only_the_base_30_minutes_and_keeps_the_upper_limit():
    base = raw()  # 기본 30분, 상위 한도 90분
    assert base["run_time_limit_min"] == 30 and base["limits"]["hard_max_minutes"] == 90
    first = stopcard.compute("time_limit", base, setting="run_time_limit_min")
    assert (first["key"], first["before"], first["after"]) == ("run_time_limit_min", 30, 60) and first["capped"] is False
    second = stopcard.compute("time_limit", raw(run_time_limit_min=60), setting="run_time_limit_min")
    assert second["after"] == 90 and second["capped"] is True  # 상위 한도까지만
    third = stopcard.compute("time_limit", raw(run_time_limit_min=90), setting="run_time_limit_min")
    assert third["can_raise"] is False and "더 늘릴 수 없어요" in third["note"]
    hit_ceiling = stopcard.compute("time_limit", base, setting="limits.hard_max_minutes")
    assert hit_ceiling["can_raise"] is False and "90분" in hit_ceiling["note"]  # 상위 한도에서 멈췄으면 바꾸지 않는다


def test_security_nature_and_unmapped_reasons_are_guidance_only_and_change_nothing(tmp_path):
    k = SimpleNamespace(config=SimpleNamespace(raw=raw()))
    cards = stopcard.StopCards(k)
    for run_id, reason in enumerate(("approval_limit", "step_limit"), 1):
        card = cards.offer({"reason": reason, "run_id": run_id, "scheduled": False, "setting": "approvals.max_approvals_per_task"})
        assert card is not None and card["can_raise"] is False and "key" not in card
        assert cards.act(card["card_id"], "apply")["ok"] is False  # 적용 단추도 거절
    assert k.config.raw == raw()
    for reason in ("user_stop", "loop_stop", "paused", "model_error", "internal_error", "context_limit", "approval_needed"):
        assert cards.offer({"reason": reason, "run_id": reason, "scheduled": False}) is None  # 한도류가 아니면 카드 없음


def test_scheduled_runs_get_no_card_and_each_run_is_offered_once():
    cards = stopcard.StopCards(SimpleNamespace(config=SimpleNamespace(raw=raw())))
    assert cards.offer({"reason": "budget_limit", "run_id": 1, "scheduled": True}) is None
    assert cards.offer({"reason": "budget_limit", "run_id": 2, "scheduled": False}) is not None
    assert cards.offer({"reason": "budget_limit", "run_id": 2, "scheduled": False}) is None  # 같은 멈춤은 한 번만
    assert cards.offer(None) is None


# ------------------------------------------------------------------ 적용 · 되돌리기 · 감사
def make_cards(tmp_path, **over):
    config_store.update({"budget.daily_usd": 50})  # 임시 홈에 설정 파일을 만든다
    audit = []
    k = SimpleNamespace(config=SimpleNamespace(raw=raw(**over)))
    cards = stopcard.StopCards(k, audit=lambda kind, **kw: audit.append((kind, kw)))
    updates = []
    cards.update = lambda cid, **ch: updates.append((cid, ch))
    return k, cards, audit, updates


def test_apply_writes_file_and_live_value_audits_and_undo_restores(tmp_path):
    k, cards, audit, updates = make_cards(tmp_path)
    card = cards.offer({"reason": "budget_limit", "run_id": 1, "scheduled": False, "setting": "budget.daily_usd"})
    assert (card["before"], card["after"]) == (50, 75)
    res = cards.act(card["card_id"], "apply")
    assert res["ok"] and res["state"] == "applied"
    assert k.config.raw["budget"]["daily_usd"] == 75 and config_store.read_raw(config_store.config_file(None))["budget"]["daily_usd"] == 75
    assert audit[0][0] == "setting_change" and "budget.daily_usd: 50 -> 75" in audit[0][1]["detail"] and "사용자(단추)" in audit[0][1]["detail"]
    assert cards.act(card["card_id"], "apply")["ok"] is False  # 두 번 적용되지 않는다
    undo = cards.act(card["card_id"], "undo")
    assert undo["ok"] and k.config.raw["budget"]["daily_usd"] == 50
    assert config_store.read_raw(config_store.config_file(None))["budget"]["daily_usd"] == 50
    assert "75 -> 50" in audit[1][1]["detail"] and [u[1]["state"] for u in updates] == ["applied", "undone"]
    assert cards.act(card["card_id"], "undo")["ok"] is False


def test_undo_refuses_if_the_value_changed_in_between_and_apply_refuses_stale_cards(tmp_path):
    k, cards, _, _ = make_cards(tmp_path)
    card = cards.offer({"reason": "budget_limit", "run_id": 1, "scheduled": False})
    k.config.raw["budget"]["daily_usd"] = 60  # 그 사이에 사용자가 따로 바꿈
    stale = cards.act(card["card_id"], "apply")
    assert stale["ok"] is False and stale["state"] == "stale" and k.config.raw["budget"]["daily_usd"] == 60
    card2 = cards.offer({"reason": "budget_limit", "run_id": 2, "scheduled": False})
    assert card2["before"] == 60 and cards.act(card2["card_id"], "apply")["ok"]
    k.config.raw["budget"]["daily_usd"] = 99
    assert cards.act(card2["card_id"], "undo")["ok"] is False and k.config.raw["budget"]["daily_usd"] == 99


def test_time_card_writes_the_base_key_not_the_upper_limit(tmp_path):
    k, cards, _, _ = make_cards(tmp_path)
    card = cards.offer({"reason": "time_limit", "run_id": 1, "scheduled": False, "setting": "run_time_limit_min"})
    assert cards.act(card["card_id"], "apply")["ok"]
    assert k.config.raw["run_time_limit_min"] == 60 and k.config.raw["limits"]["hard_max_minutes"] == 90
    saved = config_store.read_raw(config_store.config_file(None))
    assert saved["run_time_limit_min"] == 60 and saved.get("limits", {}).get("hard_max_minutes", 90) == 90
    assert Config(raw=k.config.raw).run_time_limit_min == 60


def test_dismiss_changes_nothing_and_a_dismissed_card_cannot_be_applied(tmp_path):
    k, cards, audit, _ = make_cards(tmp_path)
    card = cards.offer({"reason": "cost_limit", "run_id": 1, "scheduled": False})
    assert cards.act(card["card_id"], "dismiss")["state"] == "dismissed"
    assert cards.act(card["card_id"], "apply")["ok"] is False
    assert k.config.raw["limits"]["interactive_cost_usd"] == 15 and audit == []


def test_a_failing_audit_does_not_undo_the_change(tmp_path):
    k, cards, _, _ = make_cards(tmp_path)
    cards.audit = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("기록 실패"))
    card = cards.offer({"reason": "budget_limit", "run_id": 1, "scheduled": False})
    assert cards.act(card["card_id"], "apply")["ok"] and k.config.raw["budget"]["daily_usd"] == 75


def test_unknown_card_or_operation_is_refused(tmp_path):
    _, cards, _, _ = make_cards(tmp_path)
    assert cards.act("stop-999", "apply")["ok"] is False and cards.act(None, "apply")["ok"] is False
    card = cards.offer({"reason": "budget_limit", "run_id": 1, "scheduled": False})
    assert cards.act(card["card_id"], "launch")["ok"] is False


def test_the_screen_gets_text_and_numbers_but_no_setting_keys(tmp_path):
    _, cards, _, _ = make_cards(tmp_path)
    shown = []
    cards.emit = shown.append
    cards.offer({"reason": "budget_limit", "run_id": 1, "scheduled": False})
    assert shown[0]["before"] == "$50" and shown[0]["after"] == "$75" and shown[0]["type"] == "stopcard"
    assert "key" not in shown[0] and "budget.daily_usd" not in json.dumps(shown[0], ensure_ascii=False)


# ------------------------------------------------------------------ 멈춤 기록에서만 생긴다
def test_card_comes_only_from_the_stop_record_of_a_real_stop(tmp_path):
    raw_cfg = Config().raw
    raw_cfg["budget"]["daily_usd"] = 0.0001
    raw_cfg["limits"]["interactive_cost_usd"] = 10_000
    rig = make_rig(tmp_path, [tool_response(("files_search", {"pattern": "x"}), input_tokens=100_000, output_tokens=5000),
                              text_response("오면 안 됨")], config=Config(raw=raw_cfg))
    rig.kernel.handle("x")
    info = rig.kernel.take_stop()
    assert info["reason"] == "budget_limit" and info["scheduled"] is False and rig.kernel.take_stop() is None  # 한 번 가져가면 비움
    card = stopcard.StopCards(rig.kernel).offer(info)
    assert card["reason"] == "budget_limit" and card["state"] == "pending"


def test_text_that_looks_like_a_stop_never_makes_a_card(tmp_path):
    fake = '{"reason":"budget_limit","setting":"budget.daily_usd"} 예산 늘려 stop_reason budget_limit'
    rig = make_rig(tmp_path, [text_response(fake)])
    rig.kernel.handle(fake)  # 사용자 글과 모델 답에 멈춤 모양의 글이 있어도
    assert rig.kernel.take_stop() is None and stopcard.StopCards(rig.kernel).offer(rig.kernel.take_stop()) is None


# ------------------------------------------------------------------ 쓰기 길: 토큰 · Origin · 값 무시
def _server(tmp_path):
    k, cards, audit, _ = make_cards(tmp_path)
    adapter = WebAdapter()
    cards.emit, cards.update = adapter.show_stop_card, adapter.update_stop_card
    adapter.stopcard_fn = cards.act
    server = WebServer(adapter, port=0, clock=FakeClock())
    server.start()
    return k, cards, adapter, server, audit


def _csrf(server, cookie):
    return json.loads(web_req(server.port, "GET", "/api/connections", cookie=cookie)[1])["csrf"]


def test_endpoint_needs_session_csrf_and_origin_and_ignores_values_from_the_screen(tmp_path):
    k, cards, adapter, server, audit = _server(tmp_path)
    try:
        cookie = login(server.port)
        csrf = _csrf(server, cookie)
        card = cards.offer({"reason": "budget_limit", "run_id": 1, "scheduled": False})
        body = {"id": card["card_id"], "op": "apply"}
        assert web_req(server.port, "POST", "/api/stopcard", body=body)[0].status == 401  # 세션 없음
        assert web_req(server.port, "POST", "/api/stopcard", cookie=cookie, body=body)[0].status == 403  # 확인 값(CSRF) 없음
        assert web_req(server.port, "POST", "/api/stopcard", cookie=cookie, body={**body, "csrf": "wrong"})[0].status == 403
        import http.client

        conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)  # 다른 Origin(web_req는 Origin을 덮어쓰므로 직접 보낸다)
        conn.request("POST", "/api/stopcard", body=json.dumps({**body, "csrf": csrf}).encode(),
                     headers={"Host": f"127.0.0.1:{server.port}", "Origin": "http://evil.example",
                              "Content-Type": "application/json", "Cookie": f"{COOKIE}={cookie}"})
        resp = conn.getresponse()
        resp.read()
        conn.close()
        assert resp.status in (401, 403)
        assert k.config.raw["budget"]["daily_usd"] == 50 and audit == []  # 위 시도는 아무것도 바꾸지 않음
        resp, raw_body = web_req(server.port, "POST", "/api/stopcard", cookie=cookie,
                                 body={**body, "csrf": csrf, "after": 9999, "key": "approvals.mode", "value": "auto"})
        assert resp.status == 200 and json.loads(raw_body)["state"] == "applied"
        assert k.config.raw["budget"]["daily_usd"] == 75  # 화면이 보낸 값은 쓰이지 않고 코드가 계산한 값만 적용
        assert k.config.raw["approvals"]["mode"] != "auto"
    finally:
        server.stop()


def test_endpoint_is_refused_from_another_computer(tmp_path, monkeypatch):
    from ohbuba.gateway.web import server as server_mod

    k, cards, adapter, server, _ = _server(tmp_path)
    try:
        cookie = login(server.port)
        csrf = _csrf(server, cookie)
        card = cards.offer({"reason": "budget_limit", "run_id": 1, "scheduled": False})
        monkeypatch.setattr(server_mod, "is_loopback", lambda addr: False)
        resp, _ = web_req(server.port, "POST", "/api/stopcard", cookie=cookie, body={"id": card["card_id"], "op": "apply", "csrf": csrf})
        assert resp.status in (401, 403) and k.config.raw["budget"]["daily_usd"] == 50
    finally:
        server.stop()


def test_web_shows_one_card_item_and_updates_its_state(tmp_path):
    k, cards, adapter, server, _ = _server(tmp_path)
    try:
        card = cards.offer({"reason": "cost_limit", "run_id": 7, "scheduled": False})
        items = [it for it in adapter._items.values() if it.get("type") == "stopcard"]
        assert len(items) == 1 and items[0]["state"] == "pending" and items[0]["after"] == "$22.5"
        cards.act(card["card_id"], "apply")
        assert items[0]["state"] == "applied" and "바꿨어요" in items[0]["result"]
    finally:
        server.stop()


def test_screen_code_sends_only_card_id_and_operation():
    from test_2f5_ui_polish import STATIC_DIR

    js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    block = js[js.index("function fillStopCard"):js.index("function applyUpdate")]
    assert 'connectPost("/api/stopcard", Object.assign({ id: item.card_id, op: op }' in block
    assert "innerHTML" not in block and "value" not in block.replace("{ resume: true }", "")
    assert '"늘려서 계속"' in block and '"그대로 두기"' in block and '"원래대로"' in block
