"""릴레이 코딩 에이전트 모드(PR1): 도구 호출 전달, 키로 모드 구분, 전용 상한, 외부 앱 모드 불변."""

from __future__ import annotations

import http.client
import importlib.util
import json
import socket
import sys
from pathlib import Path

import pytest

from ohbuba.apps.relay import (
    CODING_BODY_MAX,
    DailyBudgetStop,
    Relay,
    RelayAnswer,
    filter_coding_messages,
    filter_tools,
)
from ohbuba.apps.store import AppStore
from ohbuba.errors import ToolError
from ohbuba.models.base import ModelResponse, ToolCall, Usage

ROOT = Path(__file__).resolve().parents[1]
TOOLS = [{"type": "function", "function": {"name": "read_file", "description": "읽기",
                                           "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}}}]
REASON = ({"type": "reasoning", "encrypted_content": "opaque-1"},)


class Rig:
    def __init__(self, tmp_path):
        self.coding_calls: list[tuple] = []
        self.text_calls: list[tuple] = []
        self.answers: list[RelayAnswer] = []

        def coding(*a):
            self.coding_calls.append(a)
            return self.answers.pop(0) if self.answers else RelayAnswer("끝", 5, 2)

        def text(*a):
            self.text_calls.append(a)
            return RelayAnswer("글", 3, 1)

        self.relay = Relay(AppStore(tmp_path / "home"), text, port=0, daily_requests=0, daily_tokens=0, coding_backend=coding)
        self.relay.start()

    def post(self, key, body, *, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.relay.port, timeout=10)
        data = raw if raw is not None else json.dumps(body).encode("utf-8")
        try:
            conn.request("POST", "/v1/chat/completions", body=data,
                         headers={"Content-Type": "application/json", "Authorization": "Bearer " + key})
            resp = conn.getresponse()
            return resp.status, resp.read().decode("utf-8")
        finally:
            conn.close()


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path)
    yield r
    r.relay.stop()


def call(cid="call_1", name="read_file", args='{"path":"a.py"}'):
    return ToolCall(id=cid, name=name, arguments=args)


# ------------------------------------------------------------ 정리 함수
def test_coding_messages_keep_tool_calls_and_results_and_drop_the_rest():
    raw = [
        {"role": "developer", "content": "규칙"},
        {"role": "system", "content": [{"type": "text", "text": "시스템"}, {"type": "image_url", "image_url": {"url": "x"}}]},
        {"role": "user", "content": "고쳐줘"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"a"}'}},
            {"id": "", "type": "function", "function": {"name": "x", "arguments": "{}"}},  # id가 비면 버린다
            {"id": "c2", "type": "function", "function": {"name": "grep"}}]},  # 인자가 없으면 {}
        {"role": "tool", "tool_call_id": "c1", "content": "본문"},
        {"role": "tool", "tool_call_id": "c2", "content": ""},  # 빈 결과도 결과다
        {"role": "tool", "content": "id 없음"},
        {"role": "function", "content": "옛 역할"},
        {"role": "assistant", "content": ""},
        "문자열", None,
    ]
    out = filter_coding_messages(raw)
    assert [m["role"] for m in out] == ["system", "system", "user", "assistant", "tool", "tool"]
    assert out[0]["content"] == "규칙" and out[1]["content"] == "시스템"
    calls = out[3]["tool_calls"]
    assert [c["id"] for c in calls] == ["c1", "c2"] and calls[1]["function"]["arguments"] == "{}"
    assert out[4] == {"role": "tool", "tool_call_id": "c1", "content": "본문"}
    assert out[5]["content"] == ""


def test_filter_tools_keeps_only_function_definitions():
    raw = TOOLS + [{"type": "web_search"}, {"type": "function", "function": {"description": "이름 없음"}}, "x",
                   {"type": "function", "function": {"name": "n", "parameters": "깨짐"}}]
    out = filter_tools(raw)
    assert [t["function"]["name"] for t in out] == ["read_file", "n"]
    assert out[1]["function"]["parameters"] == {"type": "object", "properties": {}}
    assert filter_tools(None) == []


# ------------------------------------------------------------ 코딩 키: 도구 호출 전달
def test_coding_key_passes_tools_and_returns_tool_calls_non_stream(rig):
    key = rig.relay.issue_coding("pilot", "grok-test")
    rig.answers.append(RelayAnswer("", 10, 4, tool_calls=(call(),)))
    msgs = [{"role": "user", "content": "읽어"}]
    status, text = rig.post(key, {"model": "gpt-9", "messages": msgs, "tools": TOOLS + [{"type": "web_search"}]})
    assert status == 200
    body = json.loads(text)
    choice = body["choices"][0]
    assert choice["finish_reason"] == "tool_calls" and choice["message"]["content"] is None
    assert choice["message"]["tool_calls"] == [{"id": "call_1", "type": "function",
                                               "function": {"name": "read_file", "arguments": '{"path":"a.py"}'}}]
    app, model, sent, tools, *_ = rig.coding_calls[0]
    assert (app, model) == ("coding:pilot", "grok-test") and sent == msgs  # 요청의 model 값은 쓰지 않는다
    assert [t["function"]["name"] for t in tools] == ["read_file"]  # 내장 검색 같은 것은 넘기지 않는다
    assert rig.text_calls == []


def test_coding_key_stream_uses_openai_chunk_format_for_tool_calls(rig):
    key = rig.relay.issue_coding("pilot", "m")
    rig.answers.append(RelayAnswer("먼저 읽습니다", 1, 1, tool_calls=(call("a"), call("b", args="{}"))))
    status, text = rig.post(key, {"stream": True, "messages": [{"role": "user", "content": "x"}], "tools": TOOLS})
    assert status == 200 and text.rstrip().endswith("data: [DONE]")
    chunks = [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: {")]
    deltas = [c["choices"][0]["delta"] for c in chunks]
    assert deltas[0]["role"] == "assistant" and deltas[1] == {"content": "먼저 읽습니다"}
    tool_deltas = [d["tool_calls"] for d in deltas if "tool_calls" in d]
    assert [t[0]["index"] for t in tool_deltas] == [0, 1]
    assert tool_deltas[0][0]["id"] == "a" and tool_deltas[0][0]["function"] == {"name": "read_file", "arguments": '{"path":"a.py"}'}
    assert chunks[-1]["choices"][0]["finish_reason"] == "tool_calls"


def test_coding_key_plain_answer_finishes_with_stop(rig):
    key = rig.relay.issue_coding("pilot", "m")
    status, text = rig.post(key, {"messages": [{"role": "user", "content": "x"}]})
    choice = json.loads(text)["choices"][0]
    assert status == 200 and choice["finish_reason"] == "stop" and choice["message"] == {"role": "assistant", "content": "끝"}


def test_tool_result_messages_reach_the_backend(rig):
    key = rig.relay.issue_coding("pilot", "m")
    msgs = [{"role": "user", "content": "x"},
            {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function",
                                                                  "function": {"name": "read_file", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "content": "결과"}]
    assert rig.post(key, {"messages": msgs, "tools": TOOLS})[0] == 200
    sent = rig.coding_calls[0][2]
    assert sent[1]["tool_calls"][0]["id"] == "c1" and sent[2] == {"role": "tool", "tool_call_id": "c1", "content": "결과"}


# ------------------------------------------------------------ 외부 앱 모드는 그대로
def test_external_app_key_still_drops_tools_and_tool_messages(rig):
    key = rig.relay.issue("fake", "m")
    msgs = [{"role": "user", "content": "x"}, {"role": "tool", "tool_call_id": "c1", "content": "버려짐"},
            {"role": "assistant", "content": "답", "tool_calls": [{"id": "c1"}]}]
    status, text = rig.post(key, {"messages": msgs, "tools": TOOLS})
    choice = json.loads(text)["choices"][0]
    assert status == 200 and "tool_calls" not in choice["message"] and choice["finish_reason"] == "stop"
    assert rig.text_calls[0][2] == [{"role": "user", "content": "x"}, {"role": "assistant", "content": "답"}]
    assert rig.coding_calls == []


def test_external_app_never_gets_tool_calls_even_if_backend_returns_them(rig):
    rig.relay.backend = lambda *a: RelayAnswer("글", 1, 1, tool_calls=(call(),))
    key = rig.relay.issue("fake", "m")
    for stream in (False, True):
        status, text = rig.post(key, {"stream": stream, "messages": [{"role": "user", "content": "x"}], "tools": TOOLS})
        assert status == 200 and "tool_calls" not in text and "글" in text


def test_external_app_body_limit_is_still_1mb_but_coding_allows_more(rig):
    ext, cod = rig.relay.issue("fake", "m"), rig.relay.issue_coding("pilot", "m")
    big = json.dumps({"messages": [{"role": "user", "content": "a" * (2 * 1024 * 1024)}]}).encode("utf-8")
    assert len(big) < CODING_BODY_MAX
    conn = http.client.HTTPConnection("127.0.0.1", rig.relay.port, timeout=10)  # 본문을 보내기 전에 길이만 보고 거절한다
    conn.putrequest("POST", "/v1/chat/completions")
    conn.putheader("Authorization", "Bearer " + ext)
    conn.putheader("Content-Length", str(len(big)))
    conn.endheaders()
    assert conn.getresponse().status == 413
    conn.close()
    assert rig.post(cod, None, raw=big)[0] == 200


# ------------------------------------------------------------ 키 관리
def test_revoking_a_coding_key_leaves_other_keys_and_the_server(rig):
    ext = rig.relay.issue("fake", "m")
    other = rig.relay.issue_coding("other", "m")
    key = rig.relay.issue_coding("pilot", "m")
    rig.relay.revoke_coding("pilot")
    assert rig.relay.who("Bearer " + key) is None
    assert rig.relay.who("Bearer " + ext) == ("fake", "m") and rig.relay.who("Bearer " + other) == ("coding:other", "m")
    assert rig.relay.running() and rig.post(ext, {"messages": [{"role": "user", "content": "x"}]})[0] == 200
    assert rig.post(key, {"messages": [{"role": "user", "content": "x"}]})[0] == 401


def test_external_revoke_and_issue_do_not_touch_a_coding_key_and_names_do_not_mix(rig):
    cod = rig.relay.issue_coding("fake", "m")  # 외부 앱 fake와 같은 이름
    rig.relay.issue("fake", "m")
    rig.relay.revoke("fake")
    assert rig.relay.who("Bearer " + cod) == ("coding:fake", "m") and rig.relay.is_coding("coding:fake")
    assert not rig.relay.is_coding("fake")


def test_each_coding_run_gets_a_new_key_and_the_old_one_stops_working(rig):
    first = rig.relay.issue_coding("pilot", "m")
    second = rig.relay.issue_coding("pilot", "m")
    assert first != second and rig.relay.who("Bearer " + first) is None and rig.relay.who("Bearer " + second) is not None


def test_coding_key_needs_a_coding_backend_and_stop_clears_everything(tmp_path):
    relay = Relay(AppStore(tmp_path / "h"), lambda *a: RelayAnswer("x"), port=0, daily_requests=0, daily_tokens=0)
    with pytest.raises(RuntimeError):
        relay.issue_coding("pilot", "m")
    relay.coding_backend = lambda *a: RelayAnswer("x")
    key = relay.issue_coding("pilot", "m")
    relay.stop()
    assert relay.who("Bearer " + key) is None and not relay.is_coding("coding:pilot")


# ------------------------------------------------------------ 전용 상한
def test_coding_has_its_own_daily_limits_and_usage_is_counted_apart(rig):
    rig.relay.coding_daily_requests = 2
    rig.relay.daily_requests = 1
    ext, cod = rig.relay.issue("fake", "m"), rig.relay.issue_coding("fake", "m")
    msg = {"messages": [{"role": "user", "content": "x"}]}
    assert rig.post(ext, msg)[0] == 200 and rig.post(ext, msg)[0] == 429  # 외부 앱 상한 1회
    assert rig.post(cod, msg)[0] == 200 and rig.post(cod, msg)[0] == 200  # 코딩은 따로 2회
    status, text = rig.post(cod, msg)
    assert status == 429 and "코딩" in text
    store = rig.relay.store
    assert store.usage_today("fake")["requests"] == 1 and store.usage_today("coding:fake") == {"requests": 2, "tokens": 14}
    rig.relay.coding_daily_requests, rig.relay.coding_daily_tokens = 1000, 10
    assert rig.post(cod, msg)[0] == 429  # 토큰 상한(14 ≥ 10)


def test_coding_backend_errors_become_504_and_502_without_content(rig):
    key = rig.relay.issue_coding("pilot", "m")

    def timeout(*a):
        raise TimeoutError("느림")

    def boom(*a):
        raise ValueError("비밀 SECRET-XYZ")

    msg = {"messages": [{"role": "user", "content": "x"}]}
    rig.relay.coding_backend = timeout
    assert rig.post(key, msg)[0] == 504
    rig.relay.coding_backend = boom
    status, text = rig.post(key, msg)
    assert status == 502 and "SECRET-XYZ" not in text and "ValueError" in text


# ------------------------------------------------------------ 추론 상태(store=False)
def test_reasoning_state_is_kept_per_call_id_in_memory_and_replayed(rig):
    key = rig.relay.issue_coding("pilot", "m")
    rig.answers.append(RelayAnswer("", 1, 1, tool_calls=(call("c1"), call("c2")), reasoning=REASON))
    rig.post(key, {"messages": [{"role": "user", "content": "x"}], "tools": TOOLS})
    follow = [{"role": "user", "content": "x"},
              {"role": "assistant", "content": None, "tool_calls": [
                  {"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": "{}"}},
                  {"id": "c2", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]},
              {"role": "tool", "tool_call_id": "c1", "content": "a"}, {"role": "tool", "tool_call_id": "c2", "content": "b"},
              {"role": "assistant", "content": None, "tool_calls": [
                  {"id": "zzz", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]},
              {"role": "tool", "tool_call_id": "zzz", "content": "c"}]
    assert rig.post(key, {"messages": follow, "tools": TOOLS})[0] == 200
    sent = rig.coding_calls[1][2]
    assert sent[1]["x_reasoning"] == list(REASON) and "x_reasoning" not in sent[4]  # 모르는 id에는 붙이지 않는다
    rig.relay.revoke_coding("pilot")  # 폐기하면 지운다
    key2 = rig.relay.issue_coding("pilot", "m")
    rig.post(key2, {"messages": follow, "tools": TOOLS})
    assert "x_reasoning" not in rig.coding_calls[2][2][1]


def test_reasoning_book_is_bounded(rig):
    key = rig.relay.issue_coding("pilot", "m")
    for i in range(300):
        rig.answers.append(RelayAnswer("", 1, 1, tool_calls=(call(f"id{i}"),), reasoning=REASON))
        rig.relay.handle_chat("coding:pilot", "m", {"messages": [{"role": "user", "content": "x"}]})
    assert len(rig.relay._reasoning["coding:pilot"]) <= 256 and key


# ------------------------------------------------------------ AppContext와 커널 연결
def test_app_context_refuses_remote_channels_and_hands_out_a_key(tmp_path):
    from ohbuba.apps.runtime import AppContext, AppSettings

    backend = lambda *a: RelayAnswer("x")  # noqa: E731
    remote = AppContext(AppStore(tmp_path / "r"), AppSettings(relay_port=0), backend=backend, coding_backend=backend,
                        remote=lambda: True)
    with pytest.raises(ToolError):
        remote.coding_key("pilot")
    local = AppContext(AppStore(tmp_path / "l"), AppSettings(relay_port=0), backend=backend, coding_backend=backend,
                       default_model=lambda: "grok-test")
    try:
        url, key = local.coding_key("pilot")
        assert url.startswith("http://127.0.0.1:") and local.relay.who("Bearer " + key) == ("coding:pilot", "grok-test")
        local.close_coding("pilot")
        assert local.relay.who("Bearer " + key) is None and local.relay.running()
    finally:
        local.close_all()
    no_backend = AppContext(AppStore(tmp_path / "n"), AppSettings(relay_port=0), backend=backend)
    with pytest.raises(ToolError):
        no_backend.coding_key("pilot")
    no_backend.close_all()


def test_pilot_script_runs_a_child_through_the_kernel_backend(tmp_path, monkeypatch):
    """시범 스크립트 → 커널의 코딩 백엔드 → 가짜 모델. 도구 정의가 모델 요청까지 가고, 도구 호출과 추론 상태가 되돌아온다."""
    from ohbuba.models.fake import FakeModel

    monkeypatch.syspath_prepend(str(ROOT / "evals" / "phase1"))
    spec = importlib.util.spec_from_file_location("pilot_run_relay", ROOT / "reports" / "opencode-pilot" / "run_relay.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    work = tmp_path / "work"
    work.mkdir()
    first = ModelResponse(text=None, tool_calls=(call("c1"),), usage=Usage(50, 5, 0), finish_reason="tool_calls",
                          reasoning_items=REASON)
    second = ModelResponse(text="다 했습니다", usage=Usage(60, 6, 0), finish_reason="stop")
    model = FakeModel([first, second])
    child = work / "child.py"
    child.write_text(
        "import http.client, json, os, sys\n"
        "from urllib.parse import urlparse\n"
        "u = urlparse(os.environ['OHBUBA_RELAY_URL'])\n"
        "def post(body):\n"
        "    c = http.client.HTTPConnection(u.hostname, u.port, timeout=20)\n"
        "    c.request('POST', '/v1/chat/completions', json.dumps(body), {'Authorization': 'Bearer ' + os.environ['OHBUBA_RELAY_KEY']})\n"
        "    return json.loads(c.getresponse().read())\n"
        f"tools = {json.dumps(TOOLS)}\n"
        "m = [{'role': 'user', 'content': '읽어'}]\n"
        "a = post({'messages': m, 'tools': tools})['choices'][0]\n"
        "m += [a['message'], {'role': 'tool', 'tool_call_id': a['message']['tool_calls'][0]['id'], 'content': '파일 본문'}]\n"
        "b = post({'messages': m, 'tools': tools})['choices'][0]\n"
        "open('out.json', 'w').write(json.dumps([a['finish_reason'], b['finish_reason'], b['message']['content']]))\n"
        "open('env.json', 'w').write(json.dumps(sorted(os.environ)))\n",
        encoding="utf-8")
    monkeypatch.setenv("XAI_API_KEY", "xai-" + "z" * 30)
    monkeypatch.setenv("PILOT_EXTRA_OK", "1")
    monkeypatch.setenv("PILOT_NOT_PASSED", "1")
    with socket.socket() as sock:  # 비어 있는 포트(설정 최솟값 1024 이상)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    code = mod.run(["--workdir", str(work), "--cost-limit", "1", "--timeout", "60", "--port", str(port), "--pass-env", "PILOT_EXTRA_OK", "--", sys.executable,
                    str(child)], model=model)
    assert code == 0
    assert json.loads((work / "out.json").read_text(encoding="utf-8")) == ["tool_calls", "stop", "다 했습니다"]
    names = set(json.loads((work / "env.json").read_text(encoding="utf-8")))
    assert {"OHBUBA_RELAY_URL", "OHBUBA_RELAY_KEY", "OHBUBA_RELAY_MODEL", "PILOT_EXTRA_OK"} <= names  # 허용 목록과 고른 것
    assert not names & {"XAI_API_KEY", "PILOT_NOT_PASSED", "OHBUBA_HOME", "HOME"}  # 나머지(HOME 포함)는 넘기지 않는다
    one, two = model.requests
    assert one.tools[0]["function"]["name"] == "read_file" and one.web_search is False and one.purpose == "relay"
    assert two.messages[1]["x_reasoning"] == list(REASON) and two.messages[2]["role"] == "tool"


# ------------------------------------------------------------ 하루 비용 상한
def test_daily_budget_stop_becomes_429_for_coding_keys_only(rig):
    def stop(*a):
        raise DailyBudgetStop("오늘 환산 비용 $1.00이 하루 상한 $1.00 이상입니다(budget.daily_usd)")

    rig.relay.coding_backend = stop
    status, text = rig.post(rig.relay.issue_coding("pilot", "m"), {"messages": [{"role": "user", "content": "x"}]})
    assert status == 429 and "budget.daily_usd" in text


def _budget_env(tmp_path, monkeypatch, extra):
    from ohbuba.models.fake import FakeModel

    monkeypatch.syspath_prepend(str(ROOT / "evals" / "phase1"))
    import harness as h

    heavy = ModelResponse(text="답", usage=Usage(2_000_000, 100_000, 0), finish_reason="stop")
    work = tmp_path / "w"
    work.mkdir()
    fake = FakeModel([heavy, heavy, heavy])
    return h.Env(base=tmp_path / "b", workspace=work, model=fake, config_extra=extra, cost_limit=1000.0, total_limit=1000.0), fake


def test_kernel_coding_backend_checks_the_daily_cost_cap_before_calling_the_model(tmp_path, monkeypatch):
    env, fake = _budget_env(tmp_path, monkeypatch, "budget:\n  daily_usd: 0.5\n")
    try:
        k = env.kernel
        msgs = [{"role": "user", "content": "x"}]
        assert k._relay_coding_backend("coding:p", "m", msgs, [], None, None, 30.0).text == "답"  # 처음에는 0
        assert env.spent() > 0.5
        with pytest.raises(DailyBudgetStop):
            k._relay_coding_backend("coding:p", "m", msgs, [], None, None, 30.0)
        assert len(fake.requests) == 1  # 막은 호출은 모델까지 가지 않았다
        # 외부 앱 경로는 이 PR에서 바꾸지 않았다(같은 문제가 있다): 상한을 넘어도 모델을 부른다
        assert k._relay_backend("fake", "m", msgs, None, None, 30.0).text == "답" and len(fake.requests) == 2
    finally:
        env.close()


def test_kernel_coding_backend_does_not_enforce_the_cap_without_a_price_table(tmp_path, monkeypatch):
    env, _ = _budget_env(tmp_path, monkeypatch, "budget:\n  daily_usd: 0.5\n")
    try:
        env.kernel._config.raw["budget"]["prices_usd_per_mtok"] = None  # 본체와 같게: 가격표가 없으면 상한을 적용하지 않는다
        assert env.kernel._config.price_table() is None
        msgs = [{"role": "user", "content": "x"}]
        env.kernel._relay_coding_backend("coding:p", "m", msgs, [], None, None, 30.0)
        assert env.kernel._relay_coding_backend("coding:p", "m", msgs, [], None, None, 30.0).text == "답"
    finally:
        env.close()
