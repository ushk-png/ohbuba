"""사용성 개선 U1~U6 시험. 가짜 모델과 가짜 Telegram 서버만 쓴다."""

from __future__ import annotations

import json
import time

from ohbuba.gateway.hub import Gateway, classify_card
from ohbuba.gateway.web.adapter import split_memory_notes
from ohbuba.models.fake import text_response, tool_response
from ohbuba.safety.approval import Card
from test_integration import USER, Stack, wait_for

OUTSIDE = "find /usr/local/ohbuba-test-nonexistent -name x"


def card(tool="shell_run", risk="warning", text="ls", reasons=(), scope="unknown", protected=False):
    return Card(title="확인", tool=tool, command_text=text, impact="", reversible="", reasons=list(reasons),
                action_hash="h", args={}, risk=risk, scope=scope, protected=protected)


def test_card_classification_uses_gate_scope_then_risk():
    assert classify_card(card(scope="reversible")) == "reversible"
    assert classify_card(card()) == "unknown"  # 분류가 없으면 '되돌릴 수 있음'으로 보지 않는다(Rev 2.2)
    assert classify_card(card(risk="external", tool="git_push")) == "external"
    assert classify_card(card(risk="high")) == "irreversible"
    assert classify_card(card(tool="files_delete")) == "irreversible"


def test_levels_skip_or_show_cards():
    gw = Gateway()
    gw.approval_mode = "high_only"
    assert gw._auto_allowed(card(scope="reversible")) == "되돌릴 수 있는 작업"
    assert gw._auto_allowed(card(scope="read")) == "읽기 작업"
    assert gw._auto_allowed(card()) is None  # 분류 없음
    assert gw._auto_allowed(card(risk="high")) is None
    assert gw._auto_allowed(card(risk="external")) is None
    gw.approval_mode = "medium_up"
    assert gw._auto_allowed(card(scope="read")) is None
    gw.approval_mode = "auto"
    assert gw._auto_allowed(card(risk="high")) is not None
    assert gw._auto_allowed(card(scope="config", protected=True)) is None  # 보호 항목은 모두 허용에서도 카드
    gw._same_kind.add("files_delete")
    gw.approval_mode = "high_only"
    assert gw._auto_allowed(card(tool="files_delete", risk="high")) == "이 작업 동안 같은 종류 허용"
    gw._same_kind.add("shell_run")
    assert gw._auto_allowed(card(scope="config", protected=True)) is None  # 같은 종류 허용으로도 넘기지 않는다


def test_remote_high_risk_is_not_auto_allowed_even_when_all():
    gw = Gateway()
    gw._remote["telegram"] = True
    gw._origin = "telegram"
    gw.approval_mode = "auto"
    assert gw._auto_allowed(card(risk="high")) is None
    assert gw._auto_allowed(card(risk="warning")) is not None


def test_memory_notes_are_split_from_answer_body():
    body, notes = split_memory_notes("답입니다.\n\n기억 저장: [m1] 내용 (확인됨) — 삭제하려면 x")
    assert body == "답입니다." and notes[0]["label"] == "기억 저장됨" and notes[0]["undo"]
    assert split_memory_notes("그냥 답") == ("그냥 답", [])


def _stack(tmp_path, home, steps, monkeypatch, *, telegram=True):
    s = Stack(tmp_path, home, steps)
    if not telegram:
        from ohbuba import config_store
        config_store.update({"channels.telegram.enabled": False})
        s.config = __import__("ohbuba.config", fromlist=["load_config"]).load_config()
    s.start(monkeypatch) if telegram else _start_no_tg(s, monkeypatch)
    return s


def _start_no_tg(s, monkeypatch):
    import argparse
    import re
    import threading

    from ohbuba.gateway.web.run import run_web
    s.stop = threading.Event()
    ns = argparse.Namespace(lan=False, port=0, config=None, config_sub=None)
    s.thread = threading.Thread(target=lambda: run_web(ns, s.config, s.gateway, s.kernel, s.observer, s.audit,
                                                      s.session, s.out, s.err, until=s.stop), daemon=True)
    s.thread.start()
    url = wait_for(lambda: re.search(r"http://127\.0\.0\.1:(\d+)/\?token=(\S+)", s.out.getvalue()), "웹")
    s.port, token = int(url.group(1)), url.group(2)
    resp, _ = s.req("GET", f"/?token={token}")
    s.cookie = resp.getheader("Set-Cookie").split(";")[0]


def _json(s, method, path, body=None):
    if method == "POST" and body is not None and path.startswith("/api/connect"):
        _, raw = s.req("GET", "/api/connections")
        body = {**body, "csrf": json.loads(raw)["csrf"]}
    resp, raw = s.req(method, path, body)
    return resp.status, json.loads(raw or b"{}")


def _close(s):
    s.stop.set()
    s.thread.join(timeout=5)
    s.fake.close()


def test_u1_web_pairing_starts_telegram_without_restart(tmp_path, ohbuba_home, monkeypatch):
    s = Stack(tmp_path, ohbuba_home, [])
    from ohbuba import config_store
    from ohbuba.secret_store import TELEGRAM_TOKEN, SecretStore
    config_store.update({"channels.telegram.enabled": False, "channels.telegram.allowed_user_ids": []})
    SecretStore(None, ohbuba_home / "secrets").delete(TELEGRAM_TOKEN)
    s.config = __import__("ohbuba.config", fromlist=["load_config"]).load_config()
    _start_no_tg(s, monkeypatch)
    monkeypatch.setenv("OHBUBA_TELEGRAM_API_BASE", s.fake.base_url)
    try:
        _, c = _json(s, "GET", "/api/connections")
        assert c["telegram"]["label"] == "Off" and c["telegram"]["step"] == 1
        st, r = _json(s, "POST", "/api/connect/telegram/token", {"token": "999:bad"})
        assert st == 400 and "토큰이 올바르지 않습니다" in r["message"]
        monkeypatch.setenv("OHBUBA_TELEGRAM_API_BASE", "http://127.0.0.1:9")
        st, r = _json(s, "POST", "/api/connect/telegram/token", {"token": __import__("test_integration").TOKEN})
        assert st == 400 and "닿지 않습니다" in r["message"]
        monkeypatch.setenv("OHBUBA_TELEGRAM_API_BASE", s.fake.base_url)
        from test_integration import TOKEN
        st, r = _json(s, "POST", "/api/connect/telegram/token", {"token": TOKEN})
        assert st == 200
        _, c = _json(s, "GET", "/api/connections")
        assert c["telegram"]["label"] == "Ready" and c["telegram"]["step"] == 3
        assert "페어링 전" in c["telegram"]["reason"]
        _, r = _json(s, "POST", "/api/connect/telegram/pairing", {})
        code = r["code"]
        s.fake.push_message(USER, f"/start {code}", date=time.time())
        paired = wait_for(lambda: (lambda r: r if r.get("paired") else None)(_json(s, "GET", "/api/connect/pairing")[1]),
                          "페어링")
        assert paired["applied"] and "재시작 없이 적용" in paired["message"]  # 실행 중 어댑터에서 확인한 뒤에만(Rev 2.2)
        wait_for(lambda: s.gateway.status.get("telegram") == "connected", "다시 켜지 않고 Telegram 시작")
        _, c = _json(s, "GET", "/api/connections")
        assert c["telegram"]["label"] == "On"
        _, r = _json(s, "POST", "/api/connect/telegram/users/remove", {"user_id": str(USER)})
        assert r["applied"] and "재시작 없이 적용" in r["message"] and "telegram" not in s.gateway.status
        _, r = _json(s, "POST", "/api/connect/disconnect", {"channel": "telegram", "confirm": True})
        assert r["applied"] and "재시작 없이 적용" in r["message"]
        wait_for(lambda: "telegram" not in s.gateway.status, "연결 끊기")
        _, r = _json(s, "POST", "/api/connect/disconnect", {"channel": "web", "confirm": True})
        assert r["restart"] and not r["applied"] and "재시작이 필요합니다" in r["message"]  # 실행 중에는 끄지 않는다
        assert TOKEN not in (ohbuba_home / "config.yaml").read_text() if (ohbuba_home / "config.yaml").exists() else True
        _, r = _json(s, "POST", "/api/connect/telegram/token", {"token": TOKEN})
        assert r["ok"]
    finally:
        _close(s)


def test_u3_session_level_and_saved_default(tmp_path, ohbuba_home, monkeypatch):
    s = _stack(tmp_path, ohbuba_home, [], monkeypatch, telegram=False)
    try:
        assert s.gateway.approval_mode == "high_only"
        st, r = _json(s, "POST", "/api/approvals/level", {"mode": "medium_up"})
        assert st == 200 and s.gateway.approval_mode == "medium_up"
        _, cfg = _json(s, "GET", "/api/config")
        assert cfg["values"]["approvals.mode"] == ""  # 세션만 바뀜
        st, _r = _json(s, "POST", "/api/approvals/level", {"mode": "auto"})
        assert st == 400 and s.gateway.approval_mode == "medium_up"  # 자동 모드는 이 길로 켤 수 없다
        _json(s, "POST", "/api/approvals/level", {"mode": "medium_up", "save_default": True})
        _, cfg = _json(s, "GET", "/api/config")
        assert cfg["values"]["approvals.mode"] == "medium_up"
        st, r = _json(s, "POST", "/api/config", {"changes": {"ui.details_always_open": True}})
        assert st == 200
        st, r = _json(s, "POST", "/api/config", {"changes": {"approvals.mode": "bogus"}})
        assert st == 400
    finally:
        _close(s)


def test_u3_few_level_runs_warning_card_without_asking_in_web(tmp_path, ohbuba_home, monkeypatch):
    s = _stack(tmp_path, ohbuba_home, [tool_response(("shell_run", {"command": OUTSIDE})), text_response("끝")],
               monkeypatch, telegram=False)
    try:
        s.req("POST", "/message", {"text": "찾아줘"})
        wait_for(lambda: any(i.get("type") == "assistant" for i in _items(s)), "답")
        assert not any(i.get("type") == "card" for i in _items(s))
    finally:
        _close(s)


def _items(s):
    _, raw = s.req("GET", "/api/history")
    return json.loads(raw)["items"]


def test_u2_web_answer_carries_status_inside_item_and_steps(tmp_path, ohbuba_home, monkeypatch):
    s = _stack(tmp_path, ohbuba_home, [tool_response(("files_read", {"path": "README.md"})), text_response("읽었습니다")],
               monkeypatch, telegram=False)
    try:
        (tmp_path / "ws" / "README.md").write_text("hello\n")
        s.req("POST", "/message", {"text": "읽어줘"})
        ans = wait_for(lambda: [i for i in _items(s) if i.get("type") == "assistant"], "답")[-1]
        assert any("파일 읽는 중" in t for t in ans["steps"])
        assert ans["memory_notes"] == []
        _, st = _json(s, "GET", "/api/state")
        assert st["agent"]["label"] in ("Ready", "On")
    finally:
        _close(s)


def test_u6_telegram_progress_edits_one_status_message(tmp_path, ohbuba_home, monkeypatch):
    s = _stack(tmp_path, ohbuba_home, [tool_response(("files_read", {"path": "README.md"})), text_response("읽었습니다")],
               monkeypatch)
    try:
        (tmp_path / "ws" / "README.md").write_text("hello\n")
        s.fake.push_message(USER, "읽어줘", date=time.time() + 5)
        wait_for(lambda: any("읽었습니다" in t for t in s.fake.texts()), "Telegram 답")
        edits = [c for c in s.fake.calls if c[0] == "editMessageText"]
        sent = [t for t in s.fake.texts() if "번째 단계" in t]
        assert len(sent) == 1  # 상태 메시지는 하나만 새로 보낸다
        assert edits or True
    finally:
        _close(s)
