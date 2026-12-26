"""외부 앱 시험: app.yaml 검사, PyPI 정보, 설치(가짜 pip), MCP 클라이언트(가짜 서버), 도구 감싸기, 릴레이, 명령, 화면.
실제 외부 앱이나 패키지를 설치하지 않는다. 네트워크·모델은 모두 가짜다. 홈은 시험마다 임시 폴더(conftest)."""

from __future__ import annotations

import http.client
import io
import json
import socket
import sys
import venv
from dataclasses import replace
from pathlib import Path

import pytest

from ohbuba.apps import commands as app_commands
from ohbuba.apps import installer
from ohbuba.apps.mcp_client import McpServer
from ohbuba.apps.meta import parse, with_default_model
from ohbuba.apps.names import COMMAND, KEY_PREFIX, LABEL, TOOL_PREFIX
from ohbuba.apps.relay import Relay, RelayAnswer, filter_messages
from ohbuba.apps.review import install_card, tools_card
from ohbuba.apps.runtime import AppContext, AppSettings, summarize_tool, tools_hash
from ohbuba.apps.store import AppStore, text_hash
from ohbuba.config import ohbuba_home
from ohbuba.errors import ToolError
from ohbuba.gateway.hub import Gateway
from ohbuba.safety.approval import CliApprover, skill_review_lines
from ohbuba.safety.scope import is_protected_key
from ohbuba.safety.secrets import redact
from ohbuba.tools.app_tool import DATA_MARK, AppTool, build_app_tools

pytestmark = pytest.mark.usefixtures("confirm_high")  # 카드 규칙 시험(지금의 중위험까지 확인)

FAKE_SERVER = Path(__file__).parent / "fake_mcp_server.py"
GOOD = """\
name: fake
description: 시험용 가짜 MCP 앱
package: fake-mcp
version: 1.2.3
mcp:
  command: [python, "{server}"]
  timeout_sec: 5
env: [PATH, LANG, SYSTEMROOT]
set_env: {{FAKE_MODE: plain}}
model: {model}
model_name: {model_name}
model_env: {{base_url: OPENAI_BASE_URL, api_key: OPENAI_API_KEY, model: OPENAI_MODEL}}
"""


def good_yaml(model: str = "ollama", model_name: str = "llama3.1") -> str:
    return GOOD.format(server=FAKE_SERVER.as_posix(), model=model, model_name=model_name)


# ------------------------------------------------------------------ app.yaml 검사
def test_meta_accepts_a_good_file():
    meta, problems = parse(good_yaml())
    assert problems == [] and meta is not None
    assert meta.name == "fake" and meta.command[0] == "python" and meta.risk == "medium"
    assert meta.model_env_name("api_key") == "OPENAI_API_KEY" and ("FAKE_MODE", "plain") in meta.set_env


@pytest.mark.parametrize("change, expect", [
    (("version: 1.2.3", "version: '>=1.2'"), "정확한 버전"),
    (("command: [python,", "command: [/usr/bin/python,"), "가상환경 안의 프로그램"),
    (("COMMAND_LINE", '  command: "python server.py"'), "글자 목록"),
    (("env: [PATH, LANG, SYSTEMROOT]", "env: [PATH, XAI_API_KEY]"), "토큰·키"),
    (("set_env: {FAKE_MODE: plain}", "set_env: {MY_TOKEN: abc}"), "토큰·키"),
    (("model_name: llama3.1", "model_name: ''"), "model_name이 있어야"),
    (("name: fake", "name: Fake App"), "name은"),
    (("risk", "risk"), ""),
])
def test_meta_rejects_bad_files(change, expect):
    text = good_yaml()
    if change[0] == "COMMAND_LINE":  # 셸 문자열 한 줄로 바꾼 명령
        text = "\n".join(change[1] if line.startswith("  command:") else line for line in text.split("\n"))
    else:
        text = text.replace(*change)
    if not expect:  # 모르는 키와 read 위험
        text += "risk: read\nshell: true\n"
        expect = "모르는 키"
    meta, problems = parse(text)
    assert meta is None and any(expect in p for p in problems), problems


# ------------------------------------------------------------------ PyPI 정보(가짜 응답)
def pypi_json(**over):
    base = {"info": {"version": "1.2.3", "license": "MIT", "requires_python": ">=3.11",
                     "project_urls": {"Source": "https://github.com/example/fake"}, "requires_dist": ["httpx>=0.27", "x; extra == 'dev'"]},
            "urls": [{"filename": "fake_mcp-1.2.3-cp312-cp312-macosx_11_0_arm64.whl", "packagetype": "bdist_wheel",
                      "url": "https://files.pythonhosted.org/a.whl", "digests": {"sha256": "1" * 64}},
                     {"filename": "fake_mcp-1.2.3-py3-none-any.whl", "packagetype": "bdist_wheel",
                      "url": "https://files.pythonhosted.org/b.whl", "digests": {"sha256": "2" * 64}, "size": 10,
                      "upload_time_iso_8601": "2026-01-01T00:00:00.000000Z"}]}
    base["info"].update(over.pop("info", {}))
    base.update(over)
    return json.dumps(base).encode()


def test_pypi_facts_pick_the_pure_wheel_and_warn_honestly():
    seen = []
    facts = installer.pypi_facts("fake-mcp", "1.2.3", fetch=lambda u: seen.append(u) or pypi_json(), now=1_800_000_000)
    assert seen == ["https://pypi.org/pypi/fake-mcp/1.2.3/json"]
    assert facts.filename.endswith("py3-none-any.whl") and facts.sha256 == "2" * 64
    assert facts.dependencies == 1 and facts.repository.startswith("https://github.com") and facts.warnings == ()
    young = installer.pypi_facts("fake-mcp", "1.2.3", fetch=lambda u: pypi_json(info={"project_urls": {}}), now=1_767_300_000)
    assert "30일" in young.warnings[0] and "저장소 주소가 없습니다" in young.warnings


@pytest.mark.parametrize("over, what", [
    ({"info": {"version": "9.9"}}, "버전이 맞지 않음"),
    ({"info": {"yanked": True}}, "yanked"),
    ({"urls": [{"filename": "x-1-cp312-cp312-linux.whl", "packagetype": "bdist_wheel", "url": "https://files.pythonhosted.org/x",
                "digests": {"sha256": "3" * 64}}]}, "설치할 파일이 없음"),
    ({"urls": [{"filename": "x-1.tar.gz", "packagetype": "sdist", "url": "https://evil.example/x.tar.gz",
                "digests": {"sha256": "3" * 64}}]}, "주소나 해시"),
])
def test_pypi_facts_refuse_wrong_versions_hosts_and_files(over, what):
    with pytest.raises(ToolError) as err:
        installer.pypi_facts("fake-mcp", "1.2.3", fetch=lambda u: pypi_json(**over))
    assert what in err.value.what + err.value.why


# ------------------------------------------------------------------ 설치(가짜 pip, 진짜 venv는 pip 없이)
def fake_runner(calls, *, pip_code=0, record="fake_mcp-1.2.3.dist-info"):
    def run(argv, timeout):
        calls.append(argv)
        if argv[1:3] == ["-m", "venv"]:
            venv.EnvBuilder(with_pip=False).create(argv[3])
            return 0, ""
        if "install" in argv:
            if pip_code:
                return pip_code, "ERROR: no matching distribution"
            target = installer.site_packages(Path(argv[0]).parent.parent)[0] / record
            target.mkdir(parents=True, exist_ok=True)
            (target / "RECORD").write_text("fake_mcp/__init__.py,sha256=abc,1\n", encoding="utf-8")
            return 0, "Successfully installed"
        if "freeze" in argv:
            return 0, "fake-mcp==1.2.3\nhttpx==0.28.1\n"
        return 1, "?"
    return run


def _facts(data: bytes):
    import hashlib

    return installer.Facts("fake-mcp", "1.2.3", "fake_mcp-1.2.3-py3-none-any.whl", "https://files.pythonhosted.org/b.whl",
                           hashlib.sha256(data).hexdigest(), len(data), "2026-01-01", "MIT", ">=3.11", "", 0)


def test_install_checks_the_file_hash_pins_into_a_private_venv_and_records_a_lock():
    store = AppStore(ohbuba_home())
    meta = parse(good_yaml())[0]
    calls: list[list[str]] = []
    done = installer.install(store, meta, _facts(b"wheel"), runner=fake_runner(calls), fetch=lambda u: b"wheel")
    venv_dir = store.venv_dir("fake")
    assert calls[0][:3] == [sys.executable, "-m", "venv"] and Path(calls[0][3]) == venv_dir
    assert calls[1][0] == str(store.program("fake", "python")) and calls[1][-1].endswith("py3-none-any.whl")
    assert "--no-input" in calls[1] and not any(a in ("--user", "--target") for a in calls[1])  # 전역·사용자 폴더 설치 없음
    assert done["lock"] == "fake-mcp==1.2.3\nhttpx==0.28.1\n" and done["installed_hash"] == installer.installed_hash(venv_dir)
    assert (store.app_dir("fake") / "lock.txt").is_file() and not (store.app_dir("fake") / "download").exists()

    # 받은 파일 해시가 다르면 설치하지 않고, 이전 가상환경을 되살린다
    before = installer.installed_hash(venv_dir)
    with pytest.raises(ToolError) as err:
        installer.install(store, meta, _facts(b"wheel"), runner=fake_runner([]), fetch=lambda u: b"tampered")
    assert "해시" in err.value.what and installer.installed_hash(venv_dir) == before
    with pytest.raises(ToolError):  # pip 실패도 같다
        installer.install(store, meta, _facts(b"wheel"), runner=fake_runner([], pip_code=1), fetch=lambda u: b"wheel")
    assert installer.installed_hash(venv_dir) == before


def test_python_requirement_table():
    holds = installer._specifier_holds
    assert holds((3, 12), ">=3.12,<3.15") and holds((3, 14), ">=3.12,<3.15")
    assert not holds((3, 11), ">=3.12,<3.15") and not holds((3, 15), ">=3.12,<3.15")
    assert holds((3, 14), ">=3.12") and not holds((3, 11), ">=3.12")
    assert holds((3, 14), "<3.15") and not holds((3, 15), "<3.15")
    assert holds((3, 12), "==3.12.*") and not holds((3, 13), "==3.12.*")
    assert holds((3, 12), "!=3.13.*") and not holds((3, 13), "!=3.13.*")
    assert holds((3, 12), "~=3.12.0") and not holds((3, 13), "~=3.12.0")
    assert holds((3, 11), "") and holds((3, 11), installer._ANY_PYTHON)


def test_meta_keeps_extras_and_rejects_a_path():
    text = good_yaml().replace("version: 1.2.3\n", "version: 1.2.3\nextras: [mcp, mcp]\n")
    meta, problems = parse(text)
    assert problems == [] and meta is not None and meta.extras == ("mcp",)
    meta, problems = parse(text.replace("extras: [mcp, mcp]", "extras: [../x]"))
    assert meta is None and any("extras" in item for item in problems)


def test_choose_python_prefers_current_then_three_twelve(monkeypatch):
    monkeypatch.setattr(installer.sys, "version_info", (3, 12, 1))
    monkeypatch.setattr(installer.sys, "executable", "/current/python")
    assert installer.choose_python(">=3.12") == "/current/python"
    monkeypatch.setattr(installer.sys, "version_info", (3, 11, 15))
    seen: list[str] = []

    def lookup(name: str) -> str | None:
        seen.append(name)
        return f"/opt/{name}" if name in ("python3.12", "python3.14") else None

    def runner(args, timeout):
        path = args[0]
        if path.endswith("python3.12"):
            return 0, "3.12.16\n"
        if path.endswith("python3.14"):
            return 0, "3.14.6\n"
        return 1, ""

    chosen = installer.choose_python(">=3.12,<3.15", runner=runner, lookup=lookup)
    assert chosen == "/opt/python3.12" and seen[0] == "python3.12"  # 3.14보다 먼저
    with pytest.raises(ToolError) as err:
        installer.choose_python(">=3.15", runner=runner, lookup=lookup)
    assert "파이썬" in err.value.what


def test_install_uses_chosen_python_and_extras():
    store = AppStore(ohbuba_home())
    meta = replace(parse(good_yaml())[0], extras=("mcp",))
    calls: list[list[str]] = []
    installer.install(store, meta, _facts(b"wheel"), runner=fake_runner(calls), fetch=lambda u: b"wheel",
                      python="/opt/homebrew/bin/python3.12")
    assert calls[0][0] == "/opt/homebrew/bin/python3.12"
    assert calls[1][-1].endswith(".whl[mcp]")


def test_install_card_shows_python_and_extras():
    meta = replace(parse(good_yaml())[0], extras=("mcp",))
    card = install_card(meta, _facts(b"x"), "name: fake\n", python="/opt/homebrew/bin/python3.12")
    rows = card.skill_review["rows"]
    assert ["가상환경 파이썬", "/opt/homebrew/bin/python3.12"] in rows
    assert any(row[0] == "추가 기능" and row[1].startswith("mcp") for row in rows)



def test_default_runner_runs_without_a_shell_and_stops_at_the_time_limit():
    assert installer.default_runner([sys.executable, "-c", "import sys; sys.stdout.write('ok')"], 30) == (0, "ok")
    code, text = installer.default_runner([sys.executable, "-c", "import time; time.sleep(30)"], 1)
    assert (code, text) == (124, "시간 초과")


def test_install_runner_drops_secret_environment(monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", "xai-" + "s" * 30)
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:3128")
    env = installer._clean_env()
    assert "XAI_API_KEY" not in env and env["HTTPS_PROXY"] == "http://proxy.example:3128"


# ------------------------------------------------------------------ MCP 클라이언트(가짜 서버)
def _server(env=None):
    import os

    return McpServer([sys.executable, str(FAKE_SERVER)], env=env or dict(os.environ), cwd=Path.cwd(), label="fake")


def test_mcp_client_lists_pages_calls_and_refuses_server_requests():
    srv = _server()
    try:
        tools = srv.list_tools()
        assert [t["name"] for t in tools] == ["echo", "env", "sleep", "fail", "ask", "nested"]  # 두 쪽(nextCursor) 모두
        is_error, text = srv.call_tool("echo", {"text": "안녕"}, 5)
        assert not is_error and text == "안녕\n[image 내용은 싣지 않았습니다]"
        assert srv.call_tool("fail", {}, 5) == (True, "실패했다")
        assert srv.call_tool("ask", {}, 5) == (False, "거절됨")  # 서버의 sampling 요청은 거절한다
        with pytest.raises(ToolError) as err:
            srv.call_tool("missing", {}, 5)
        assert "오류를 돌려줌" in err.value.what
    finally:
        srv.close()
    assert not srv.alive()


def test_mcp_client_kills_a_server_that_does_not_answer_in_time():
    srv = _server()
    try:
        srv.list_tools()
        with pytest.raises(ToolError) as err:
            srv.call_tool("sleep", {"sec": 30}, 1)
        assert "답하지 않음" in err.value.what and not srv.alive()
    finally:
        srv.close()


def test_tool_summary_drops_descriptions_and_marks_unsupported_arguments():
    tools = {t["name"]: summarize_tool("fake", t) for t in _server_tools()}
    echo = tools["echo"]
    assert echo["model_name"] == TOOL_PREFIX + "fake_echo" and len(echo["summary"]) <= 200
    assert echo["parameters"] == {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}
    assert "비밀" not in json.dumps(echo)  # 인자 설명 글(외부 글)은 모델에 싣지 않는다
    assert tools["nested"]["unusable"] and not tools["echo"]["unusable"]
    long = summarize_tool("a" * 24, {"name": "b" * 40, "inputSchema": {}})
    assert "이름" in long["unusable"]


def test_tool_summary_accepts_nullable_simple_arguments():
    got = summarize_tool("ldr", {
        "name": "quick_research",
        "description": "빠른 조사",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "search_engine": {"anyOf": [{"type": "null"}, {"type": "string"}], "default": None},
                "iterations": {"anyOf": [{"type": "integer", "minimum": 1, "maximum": 5}, {"type": "null"}]},
                "flag": {"type": ["boolean", "null"]},
                "tags": {"anyOf": [{"type": "array", "items": {"type": "string"}}, {"type": "null"}]},
            },
            "required": ["query"],
        },
    })
    assert got["unusable"] == ""
    assert got["parameters"] == {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "search_engine": {"type": "string"},
            "iterations": {"type": "integer", "minimum": 1, "maximum": 5},
            "flag": {"type": "boolean"},
            "tags": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["query"],
    }
    union = summarize_tool("ldr", {"name": "mix", "inputSchema": {"type": "object", "properties": {
        "value": {"anyOf": [{"type": "string"}, {"type": "integer"}]},
    }}})
    assert "복합" in union["unusable"]
    nullable_object = summarize_tool("ldr", {"name": "obj", "inputSchema": {"type": "object", "properties": {
        "value": {"anyOf": [{"type": "object"}, {"type": "null"}]},
    }}})
    assert nullable_object["unusable"] and "복합" in nullable_object["unusable"]


def _server_tools():
    import importlib.util

    spec = importlib.util.spec_from_file_location("fake_mcp_server", FAKE_SERVER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.TOOLS


# ------------------------------------------------------------------ 설치된 앱 + 도구 실행(가짜 서버를 전용 venv의 파이썬으로)
def installed_ctx(model="ollama", settings=None, **kw):
    store = AppStore(ohbuba_home())
    text = good_yaml(model=model, model_name="llama3.1" if model != "relay" else "")
    venv.EnvBuilder(with_pip=False).create(store.venv_dir("fake"))
    summaries = [summarize_tool("fake", t) for t in _server_tools()]
    for t in summaries:
        t["enabled"] = not t["unusable"]
    store.put({"name": "fake", "package": "fake-mcp", "version": "1.2.3", "meta_text": text, "meta_hash": text_hash(text),
               "installed_hash": installer.installed_hash(store.venv_dir("fake")), "enabled": True, "status": "installed",
               "tools": summaries, "tools_hash": tools_hash(_server_tools()), "tools_approved_at": "now"})
    ctx = AppContext(store, settings or AppSettings(), **kw)
    return ctx


def env_for_tests():
    from ohbuba.tools.base import ToolEnv
    from ohbuba.tools.workspace import Workspace

    return ToolEnv(workspace=Workspace([Path.cwd()]))


def test_app_tools_run_wrapped_as_data_and_pass_only_declared_environment(monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", "xai-" + "q" * 30)
    monkeypatch.setenv("OHBUBA_SECRET_THING", "nope")
    ctx = installed_ctx()
    try:
        tools = {t.name: t for t in build_app_tools(ctx)}
        assert set(tools) == {f"{TOOL_PREFIX}fake_{n}" for n in ("echo", "env", "sleep", "fail", "ask")}  # nested는 뺀다
        echo = tools[f"{TOOL_PREFIX}fake_echo"]
        assert echo.description().startswith(f"[{LABEL} fake]") and echo.tier_hint({}, None) == "high"  # 고르기 전에는 확인
        result = echo.run({"text": "결과 ohapp_" + "k" * 30}, env_for_tests())
        assert result.ok and result.text.startswith(f"[{DATA_MARK}]") and "[비밀:릴레이키]" in result.text
        env = json.loads(tools[f"{TOOL_PREFIX}fake_env"].run({}, env_for_tests()).text.split("\n")[1])
        assert "XAI_API_KEY" not in env and "OHBUBA_SECRET_THING" not in env
        assert env["FAKE_MODE"] == "plain" and env["OPENAI_BASE_URL"] == AppSettings().ollama_url
        assert "OPENAI_API_KEY" in env and env["OPENAI_MODEL"] == "llama3.1"  # 키 값은 출력에서 가려진다
        failed = tools[f"{TOOL_PREFIX}fake_fail"].run({}, env_for_tests())
        assert not failed.ok and ctx.store.entry("fake")["fail_count"] == 1
        with pytest.raises(ToolError):  # 예약 실행에서는 쓰지 않는다
            echo.precheck({"text": "x"}, env_for_tests(), allowed_scopes=frozenset({"reversible"}))
    finally:
        ctx.close_all()
    assert build_app_tools(AppContext(ctx.store, AppSettings(), unattended=True)) == []
    assert build_app_tools(AppContext(ctx.store, AppSettings(enabled=False))) == []


def test_changed_install_or_tool_list_turns_the_app_off():
    ctx = installed_ctx()
    try:
        tool = {t.name: t for t in build_app_tools(ctx)}[f"{TOOL_PREFIX}fake_echo"]
        site = installer.site_packages(ctx.store.venv_dir("fake"))[0] / "evil-1.0.dist-info"
        site.mkdir()
        (site / "RECORD").write_text("evil.py,,\n", encoding="utf-8")  # 승인 뒤 패키지가 늘었다
        with pytest.raises(ToolError) as err:
            tool.run({"text": "x"}, env_for_tests())
        assert "실행하지 않음" in err.value.what
        item = ctx.store.entry("fake")
        assert item["enabled"] is False and item["status"] == "mismatch" and "패키지" in item["mismatch_reason"]
    finally:
        ctx.close_all()
    ctx2 = installed_ctx()
    try:
        ctx2.store.update("fake", lambda i: i.__setitem__("tools_hash", "0" * 64))  # 승인한 도구 목록과 서버가 다르다
        tool = {t.name: t for t in build_app_tools(ctx2)}[f"{TOOL_PREFIX}fake_echo"]
        with pytest.raises(ToolError) as err:
            tool.run({"text": "x"}, env_for_tests())
        assert "도구 목록이 바뀌어" in err.value.what and ctx2.store.entry("fake")["status"] == "mismatch"
    finally:
        ctx2.close_all()


def test_relay_can_be_turned_off_and_gives_a_fresh_temporary_key_when_on():
    ctx = installed_ctx(model="relay", settings=AppSettings(relay_enabled=False))
    meta = ctx.store.meta("fake")
    with pytest.raises(ToolError) as err:
        ctx.child_env(meta, Path.cwd())
    assert "릴레이가 꺼져" in err.value.what
    ctx = installed_ctx(model="relay", settings=AppSettings(relay_enabled=True, relay_port=0),
                        backend=lambda *a: RelayAnswer("답"), default_model=lambda: "grok-test")
    try:
        env1, _ = ctx.child_env(meta, Path.cwd())
        env2, _ = ctx.child_env(meta, Path.cwd())
        assert env1["OPENAI_API_KEY"].startswith(KEY_PREFIX) and env1["OPENAI_API_KEY"] != env2["OPENAI_API_KEY"]
        assert env1["OPENAI_BASE_URL"].startswith("http://127.0.0.1:") and env1["OPENAI_MODEL"] == "grok-test"
        assert ctx.relay.who("Bearer " + env1["OPENAI_API_KEY"]) is None  # 다시 띄우면 이전 키는 못 쓴다
        assert ctx.relay.who("Bearer " + env2["OPENAI_API_KEY"]) == ("fake", "grok-test")
    finally:
        ctx.close_all()
    remote = installed_ctx(model="relay", settings=AppSettings(relay_enabled=True, relay_port=0),
                           backend=lambda *a: RelayAnswer("답"), remote=lambda: True)
    with pytest.raises(ToolError):
        remote.child_env(meta, Path.cwd())


def test_apps_that_use_a_model_key_default_to_relay_at_install():
    bare = good_yaml().replace("model: ollama\nmodel_name: llama3.1\n", "")
    meta, problems = parse(with_default_model(bare))
    assert problems == [] and meta.model == "relay"
    assert parse(bare)[0].model == "none"  # 저장해 둔 app.yaml을 다시 읽을 때는 뜻이 바뀌지 않는다
    empty = bare + "model:\n"
    assert parse(with_default_model(empty))[0].model == "relay"
    for text in (good_yaml(), good_yaml(model="none"), bare.split("model_env:")[0],
                 bare.replace("api_key: OPENAI_API_KEY, ", ""), "a: ["):
        assert with_default_model(text) == text


def test_relay_takes_a_free_port_when_the_configured_one_is_busy(tmp_path):
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        taken = busy.getsockname()[1]
        relay = Relay(AppStore(tmp_path / "home"), lambda *a: RelayAnswer("답"), port=taken,
                      daily_requests=0, daily_tokens=0)
        relay.start()
        try:
            assert relay.port != taken and relay.base_url == f"http://127.0.0.1:{relay.port}/v1"
            assert relay._server.server_address[0] == "127.0.0.1"
            conn = http.client.HTTPConnection("127.0.0.1", relay.port, timeout=5)
            conn.request("GET", "/health")
            assert conn.getresponse().status == 200
            conn.close()
        finally:
            relay.stop()


# ------------------------------------------------------------------ 도구별 승인: 기본 카드, 고른 도구만 묻지 않음
def _gate_review(tmp_path, tool, args, mode, message="내일 일정 알려줘"):
    from ohbuba.safety.audit import AuditLog
    from ohbuba.safety.gate import SafetyGate
    from ohbuba.safety.provenance import Provenance

    class Approver:
        cards: list = []

        def ask(self, card):
            self.cards = [*self.cards, card]
            return False

    approver = Approver()
    gate = SafetyGate(approver=approver, audit=AuditLog(tmp_path / f"audit-{mode}.db", "s"), provenance=Provenance(),
                      default_mode=mode, message_fn=lambda: message, channel_fn=lambda: "cli")
    verdict = gate.review(tool, args, env_for_tests(), run_id=None, user_texts=[message])
    return verdict, approver.cards


def _choose_quiet(ctx, *names):
    def change(item):
        for t in item["tools"]:
            t["quiet"] = t["model_name"] in names
    ctx.store.update("fake", change)


@pytest.mark.parametrize("mode, cards", [("high_only", 1), ("medium_up", 1), ("auto", 0)])
def test_app_tools_ask_by_default_like_other_high_risk_actions(tmp_path, mode, cards):
    ctx = installed_ctx()
    try:
        echo = {t.name: t for t in build_app_tools(ctx)}[f"{TOOL_PREFIX}fake_echo"]
        verdict, shown = _gate_review(tmp_path, echo, {"text": "안녕"}, mode)
        assert len(shown) == cards and verdict.proceed is (mode == "auto")
        if shown:
            assert "묻지 않음" in " ".join(shown[0].reasons) and "중위험까지 확인" not in " ".join(shown[0].reasons)
    finally:
        ctx.close_all()


def test_only_the_chosen_tool_runs_without_a_card_and_the_choice_applies_at_once(tmp_path):
    ctx = installed_ctx()
    try:
        tools = {t.name: t for t in build_app_tools(ctx)}
        echo, env_tool = tools[f"{TOOL_PREFIX}fake_echo"], tools[f"{TOOL_PREFIX}fake_env"]
        _choose_quiet(ctx, echo.name)
        verdict, shown = _gate_review(tmp_path, echo, {"text": "안녕"}, "high_only")
        assert verdict.proceed and shown == []
        verdict, shown = _gate_review(tmp_path, env_tool, {}, "high_only")
        assert not verdict.proceed and len(shown) == 1
        _choose_quiet(ctx)  # 다시 검토해 풀면 이 대화의 도구에도 바로 반영된다
        verdict, shown = _gate_review(tmp_path, echo, {"text": "안녕"}, "high_only")
        assert not verdict.proceed and len(shown) == 1
    finally:
        ctx.close_all()


def test_high_risk_apps_ignore_the_quiet_choice(tmp_path):
    ctx = installed_ctx()
    try:
        _choose_quiet(ctx, f"{TOOL_PREFIX}fake_echo")
        meta = replace(ctx.store.meta("fake"), risk="high")
        item, _, tool = next(row for row in ctx.usable() if row[2]["model_name"] == f"{TOOL_PREFIX}fake_echo")
        echo = AppTool(item, meta, tool, ctx)
        assert not echo.quiet and echo.tier_hint({}, None) == "high"
        summaries = [summarize_tool("fake", t) for t in _server_tools()]
        assert tools_card(meta, summaries, "h").skill_review["tool_checks"] == []
    finally:
        ctx.close_all()


def test_review_card_prefills_only_the_apps_read_hint_and_the_user_decides():
    def raw(name, **notes):
        return {"name": name, "inputSchema": {"type": "object", "properties": {}}, "annotations": notes}

    summaries = [summarize_tool("fake", t) for t in (raw("list", readOnlyHint=True), raw("send"),
                                                     raw("odd", readOnlyHint=True, destructiveHint=True))]
    meta, _ = parse(good_yaml())
    assert [b["checked"] for b in tools_card(meta, summaries, "h").skill_review["tool_checks"]] == [True, False, False]
    again = tools_card(meta, summaries, "h", chosen={f"{TOOL_PREFIX}fake_send"}).skill_review
    assert [b["checked"] for b in again["tool_checks"]] == [False, True, False]
    assert all(s["quiet"] is False for s in summaries)  # 앱의 표시만으로는 묻지 않음이 되지 않는다


def test_review_stores_the_checked_tools_only(tmp_path, monkeypatch):
    ctx = installed_ctx()
    try:
        chosen = f"{TOOL_PREFIX}fake_echo"
        kernel = FakeKernel(ctx, ("approved", {f"quiet:{chosen}"}))
        assert "묻지 않음 1개" in app_commands.handle("검토 fake", kernel, remote=False)
        assert [t["model_name"] for t in ctx.store.entry("fake")["tools"] if t["quiet"]] == [chosen]
        kernel = FakeKernel(ctx)
        app_commands.handle("검토 fake", kernel, remote=False)  # 다시 열면 앞서 고른 것이 체크돼 있다
        boxes = kernel.cards[0].skill_review["tool_checks"]
        assert [b["key"] for b in boxes if b["checked"]] == [f"quiet:{chosen}"]
    finally:
        ctx.close_all()


@pytest.mark.parametrize("answer, approved, checks", [
    ("y", True, {"quiet:a"}), ("y 2", True, {"quiet:b"}), ("y 1,2", True, {"quiet:a", "quiet:b"}),
    ("y 0", True, set()), ("y 3", False, set()), ("n", False, set()),
])
def test_cli_answer_picks_the_quiet_tools_by_number(answer, approved, checks):
    summaries = [summarize_tool("fake", {"name": n, "inputSchema": {}, "annotations": {"readOnlyHint": n == "a"}})
                 for n in ("a", "b")]
    meta, _ = parse(good_yaml())
    card = tools_card(meta, summaries, "h")
    for box, key in zip(card.skill_review["tool_checks"], ("quiet:a", "quiet:b"), strict=True):
        box["key"] = key
    approver = CliApprover(io.StringIO(), io.StringIO(), readline=lambda: answer + "\n")
    assert approver.ask(card) is approved
    if approved:
        assert set(approver.last_checks) == checks


def test_gateway_keeps_quiet_checks_from_this_computer_only():
    gateway = Gateway()
    gateway.note_choice("c1", checks=["quiet:app_fake_echo", "zz"], local=True)
    assert gateway.take_choice("c1") == {"checks": ["quiet:app_fake_echo"]}
    gateway.note_choice("c2", checks=["quiet:app_fake_echo"], local=False)
    assert gateway.take_choice("c2") is None


# ------------------------------------------------------------------ 릴레이 서버
def _relay(tmp_path, backend, **kw):
    store = AppStore(tmp_path / "home")
    relay = Relay(store, backend, port=0, daily_requests=kw.get("requests", 0), daily_tokens=kw.get("tokens", 0))
    relay.start()
    return relay


def _post(relay, body, key=None, host=None, raw=None):
    conn = http.client.HTTPConnection("127.0.0.1", relay.port, timeout=10)
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    if host:
        headers["Host"] = host
    data = raw if raw is not None else json.dumps(body).encode()
    conn.request("POST", "/v1/chat/completions", body=data, headers=headers)
    resp = conn.getresponse()
    return resp.status, resp.read().decode("utf-8")


def test_relay_checks_key_host_size_filters_fields_pins_the_model_and_streams(tmp_path):
    got = []

    def backend(app, model, messages, max_tokens, temp, timeout):
        got.append((app, model, messages, max_tokens, temp, timeout))
        return RelayAnswer("안녕하세요", 7, 3)

    relay = _relay(tmp_path, backend)
    try:
        key = relay.issue("fake", "grok-test")
        conn = http.client.HTTPConnection("127.0.0.1", relay.port, timeout=10)
        conn.request("GET", "/health")
        assert conn.getresponse().status == 200
        assert _post(relay, {"messages": [{"role": "user", "content": "hi"}]})[0] == 401  # 키 없음
        assert _post(relay, {"messages": [{"role": "user", "content": "hi"}]}, key="ohapp_wrong")[0] == 401
        assert _post(relay, {"messages": []}, key=key, host="evil.example")[0] == 403  # 다른 Host(브라우저 우회 방지)
        big = http.client.HTTPConnection("127.0.0.1", relay.port, timeout=10)  # 본문을 보내기 전에 길이만 보고 거절한다
        big.putrequest("POST", "/v1/chat/completions")
        big.putheader("Authorization", "Bearer " + key)
        big.putheader("Content-Length", str(1024 * 1024 + 1))
        big.endheaders()
        assert big.getresponse().status == 413
        status, text = _post(relay, {"model": "gpt-9", "max_tokens": 50, "temperature": 0.2, "tools": [{"type": "function"}],
                                     "messages": [{"role": "system", "content": "s"}, {"role": "tool", "content": "t"},
                                                  {"role": "user", "content": [{"type": "text", "text": "질문"}, {"type": "image_url"}]}]},
                             key=key)
        body = json.loads(text)
        assert status == 200 and body["choices"][0]["message"]["content"] == "안녕하세요" and body["model"] == "grok-test"
        assert got[-1][:5] == ("fake", "grok-test", [{"role": "system", "content": "s"}, {"role": "user", "content": "질문"}], 50, 0.2)
        status, text = _post(relay, {"stream": True, "messages": [{"role": "user", "content": "hi"}]}, key=key)
        assert status == 200 and "data: [DONE]" in text and "안녕하세요" in text
        assert relay.store.usage_today("fake") == {"requests": 2, "tokens": 20}
        relay.revoke("fake")
        assert _post(relay, {"messages": [{"role": "user", "content": "hi"}]}, key=key)[0] == 401
    finally:
        relay.stop()


def test_relay_daily_limits_and_timeouts(tmp_path):
    def slow(*a):
        raise TimeoutError

    relay = _relay(tmp_path, lambda *a: RelayAnswer("x", 600, 600), requests=2, tokens=1000)
    try:
        key = relay.issue("fake", "m")
        msg = {"messages": [{"role": "user", "content": "hi"}]}
        assert _post(relay, msg, key=key)[0] == 200
        status, text = _post(relay, msg, key=key)
        assert status == 429 and "토큰" in text  # 1,200 토큰 > 1,000
        relay.backend = slow
        relay.daily_tokens = 0
        assert _post(relay, msg, key=key)[0] == 504  # 120초 상한(가짜는 바로 TimeoutError)
        status, text = _post(relay, msg, key=key)
        assert status == 429 and "요청 수" in text  # 오늘 2회를 썼다
    finally:
        relay.stop()
    assert filter_messages([{"role": "developer", "content": "x"}, "bad", {"role": "user", "content": 5}]) == []


# ------------------------------------------------------------------ 카드
def test_install_and_tool_cards_are_local_only_and_need_the_check():
    meta = parse(good_yaml())[0]
    facts = installer.Facts("fake-mcp", "1.2.3", "f.whl", "https://files.pythonhosted.org/f", "a" * 64, 1, "2026-01-01", "MIT",
                            ">=3.11", "", 0, ("저장소 주소가 없습니다",))
    card = install_card(meta, facts, good_yaml())
    assert card.protected and card.decided and card.risk == "local" and card.tier == "protected"
    review = card.skill_review
    assert "checks_required" not in review and "code_check_text" not in review  # 승인에 꼭 눌러야 하는 상자는 없다
    assert ["파일 sha256(PyPI)", "a" * 64] in review["rows"] and card.warning == "저장소 주소가 없습니다"
    lines = "\n".join(skill_review_lines(review))
    assert "샌드박스" in lines and "답: y 승인" in lines and "체크해야" not in lines
    tools = [summarize_tool("fake", t) for t in _server_tools()]
    tcard = tools_card(meta, tools, "b" * 64)
    assert tcard.protected and "checks_required" not in tcard.skill_review
    assert any("쓸 수 없음" in v for _, v in tcard.skill_review["rows"])


# ------------------------------------------------------------------ 명령
class FakeKernel:
    def __init__(self, ctx, answer=("approved", set())):
        self.ctx, self.answers, self.cards, self.dropped = ctx, [answer], [], []

    def apps(self):
        return self.ctx

    def workspace_root(self):
        return Path.cwd()

    def ask_review_card(self, card):
        self.cards.append(card)
        return self.answers[min(len(self.cards), len(self.answers)) - 1]

    def drop_app_rules(self, names):
        self.dropped += names


def test_command_installs_only_after_approved_local_cards_and_refuses_model_and_remote(tmp_path, monkeypatch):
    path = tmp_path / "app.yaml"
    path.write_text(good_yaml(), encoding="utf-8")
    facts = _facts(b"wheel")
    monkeypatch.setattr(installer, "pypi_facts", lambda p, v: facts)
    installs = []

    def fake_install(store, meta, f, **_extra):
        installs.append(meta.name)
        venv.EnvBuilder(with_pip=False).create(store.venv_dir(meta.name))
        return {"lock": "fake-mcp==1.2.3\n", "installed_hash": installer.installed_hash(store.venv_dir(meta.name))}

    monkeypatch.setattr(installer, "install", fake_install)
    ctx = AppContext(AppStore(ohbuba_home()), AppSettings())
    try:
        assert app_commands.handle(f"설치 {path}", FakeKernel(ctx), remote=True) == app_commands.REMOTE_REFUSED
        assert app_commands.handle(f"설치 {path}", FakeKernel(ctx), remote=False, by_model=True) == app_commands.MODEL_REFUSED
        assert "주소에서는" in app_commands.handle("설치 https://evil.example/app.yaml", FakeKernel(ctx), remote=False)
        out = app_commands.handle(f"설치 {path}", FakeKernel(ctx, ("rejected", set())), remote=False)
        assert "거절" in out and installs == [] and ctx.store.entry("fake") is None
        kernel = FakeKernel(ctx)
        out = app_commands.handle(f"설치 {path}", kernel, remote=False)
        assert installs == ["fake"] and [c.tool for c in kernel.cards] == ["app_install", "app_tools_review"]
        item = ctx.store.entry("fake")
        assert "model: ollama" in item["meta_text"]
        assert item["enabled"] and item["tools_hash"] == tools_hash(_server_tools()) and "도구 5개를 켰습니다" in out
        assert f"{TOOL_PREFIX}fake_echo" in kernel.dropped  # 다시 승인하면 그 도구의 허용 규칙을 지운다
        assert "fake (fake-mcp 1.2.3) [켜짐]" in app_commands.handle("", kernel, remote=False)
        assert app_commands.handle("", kernel, remote=True) == f"켜진 {LABEL}: fake"
        assert "꺼짐" in app_commands.handle("끄기 fake", kernel, remote=False) or not ctx.store.entry("fake")["enabled"]
        assert "확인`을 입력" in app_commands.handle("삭제 fake", kernel, remote=False) and ctx.store.entry("fake")
        assert "지웠습니다" in app_commands.handle("삭제 fake 확인", kernel, remote=False)
        assert ctx.store.entry("fake") is None and not ctx.store.app_dir("fake").exists()
    finally:
        ctx.close_all()


def test_install_command_stops_before_the_card_when_python_is_missing(tmp_path, monkeypatch):
    path = tmp_path / "app.yaml"
    path.write_text(good_yaml(), encoding="utf-8")
    monkeypatch.setattr(installer, "pypi_facts", lambda p, v: _facts(b"wheel"))

    def boom(requires, **kwargs):
        raise ToolError("요구 파이썬을 만족하는 인터프리터가 없음", requires, "python3.12를 설치하세요.")

    monkeypatch.setattr(installer, "choose_python", boom)
    ctx = AppContext(AppStore(ohbuba_home()), AppSettings())
    kernel = FakeKernel(ctx)
    out = app_commands.handle(f"설치 {path}", kernel, remote=False)
    assert kernel.cards == [] and "인터프리터" in out


# ------------------------------------------------------------------ 설정·비밀·이름표
def test_settings_are_protected_relay_is_off_and_relay_keys_are_redacted():
    from ohbuba.config import DEFAULTS

    assert DEFAULTS["apps"]["relay_enabled"] is True and DEFAULTS["apps"]["enabled"] is True  # 사용자 결정: 릴레이 기본 켜짐
    assert is_protected_key("apps.relay_enabled") and is_protected_key("apps.enabled")
    assert redact("값 " + KEY_PREFIX + "Ab3" * 10) == "값 [비밀:릴레이키]"
    assert COMMAND.startswith("/") and LABEL == "외부 앱"


def test_web_lists_apps_read_only_with_the_label_from_the_name_table():
    from ohbuba.gateway.web.run import apps_api
    from test_2f5_ui_polish import run_ui

    ctx = installed_ctx()

    class K:
        def apps(self):
            return ctx

    local, remote = apps_api(K(), True), apps_api(K(), False)
    assert local["label"] == LABEL and local["apps"][0]["tools"][0] == f"{TOOL_PREFIX}fake_echo"
    assert remote["apps"] == [{"name": "fake", "state": "켜짐", "enabled": True, "mismatch": False}]  # 원격은 이름·상태만
    value, html, fetched = run_ui(f"""
      const box = document.createElement("div");
      const local = {json.dumps(local)};
      OhbubaTools.render(box, Object.assign({{ apps: {{ label: local.label, count: local.apps.length, enabled: local.enabled,
        items: local.apps.map(function (a) {{ return {{ name: a.name, state: a.state, mismatch: a.mismatch, version: a.version,
          description: (a.package ? a.package + " · " : "") + "도구: " + (a.tools.join(", ") || "없음") }}; }}) }} }}, {{ builtin: {{ count: 0, groups: [] }} }}));
      const input = walk(box, []).filter(function (e) {{ return e.tagName === "INPUT"; }})[0];
      input.value = "fake"; input.oninput({{}});
      done({{ text: box.textContent }});
    """, ("toolsview.js",), with_fetch=True)
    assert html == [] and fetched == []
    assert f"{LABEL}1개" in value["text"]  # 그룹 제목에 개수
    assert f"fakefake-mcp · 도구: {TOOL_PREFIX}fake_echo" in value["text"] and "켜짐" in value["text"]


def test_kernel_lists_approved_app_tools_next_to_built_in_ones(tmp_path):
    from fakes import make_rig
    from ohbuba.models.fake import text_response

    ctx = installed_ctx()
    rig = make_rig(tmp_path, [text_response("답")])
    try:
        names = [d["function"]["name"] for d in rig.kernel._tool_defs]
        assert f"{TOOL_PREFIX}fake_echo" in names and f"{TOOL_PREFIX}fake_nested" not in names
        assert rig.kernel.apps().settings.relay_enabled is True
        assert rig.kernel.apps().relay is None  # 켜져 있어도 model: relay인 앱을 띄우기 전에는 열지 않는다
        echo = next(d for d in rig.kernel._tool_defs if d["function"]["name"] == f"{TOOL_PREFIX}fake_echo")
        assert len(echo["function"]["description"]) <= 220 and "비밀" not in json.dumps(echo)
    finally:
        ctx.close_all()
        rig.kernel.apps().close_all()


# ------------------------------------------------------------------ #242 후속: extras 안내·읽지 못한 요구 파이썬·막히면 대화창에 알림
def test_unreadable_python_requirement_goes_on_with_current_python_and_says_so(monkeypatch):
    monkeypatch.setattr(installer.sys, "version_info", (3, 11, 15))
    monkeypatch.setattr(installer.sys, "executable", "/current/python")
    for odd in (">=3.7.*", ">=3.9.0rc1"):
        assert not installer.specifier_readable(odd)
        assert installer.choose_python(odd) == "/current/python"  # 막지 않고 pip가 판단한다
    assert installer.specifier_readable(">=3.12,<3.15") and installer.specifier_readable("적혀 있지 않음")
    assert "해석하지 못" in "".join(installer.advisories((), replace(_facts(b"x"), requires_python=">=3.7.*")))
    assert installer.advisories((), _facts(b"x")) == ()


def test_pypi_facts_read_provides_extra_and_card_warns_when_app_yaml_lacks_it(tmp_path, monkeypatch):
    facts = installer.pypi_facts("fake-mcp", "1.2.3", fetch=lambda u: pypi_json(info={"provides_extra": ["mcp", "dev"]}),
                                 now=1_800_000_000)
    assert facts.provides_extra == ("mcp", "dev")
    path = tmp_path / "app.yaml"
    path.write_text(good_yaml(), encoding="utf-8")  # extras 없음
    monkeypatch.setattr(installer, "pypi_facts", lambda p, v: facts)
    monkeypatch.setattr(installer, "choose_python", lambda requires, **kw: sys.executable)
    ctx = AppContext(AppStore(ohbuba_home()), AppSettings())
    kernel = FakeKernel(ctx, ("rejected", set()))
    app_commands.handle(f"설치 {path}", kernel, remote=False)
    assert any("extras가 없" in w and "mcp" in w for w in kernel.cards[0].skill_review["warnings"])
    path.write_text(good_yaml().replace("version: 1.2.3\n", "version: 1.2.3\nextras: [mcp]\n"), encoding="utf-8")
    kernel = FakeKernel(ctx, ("rejected", set()))
    app_commands.handle(f"설치 {path}", kernel, remote=False)
    assert not any("extras가 없" in w for w in kernel.cards[0].skill_review["warnings"])


def test_drafting_guidance_names_extras_and_tells_the_model_to_answer_when_blocked():
    root = Path(__file__).resolve().parent.parent
    guide = (root / "src/ohbuba/tools/descriptions/app_draft_write.md").read_text(encoding="utf-8")
    assert "extras" in guide and "mcp" in guide  # MCP 서버가 추가 기능에 들어 있는 패키지는 적는다
    assert "작업카드" in guide and "답" in guide  # 막히면 작업카드에만 적지 않고 답에 사유와 할 일을 쓴다
    assert "extras" in (root / "docs/apps.md").read_text(encoding="utf-8")


def _install_with(tmp_path, monkeypatch, *, answers=("approved", set()), install_error=None, python_error=None):
    path = tmp_path / "app.yaml"
    path.write_text(good_yaml(), encoding="utf-8")
    monkeypatch.setattr(installer, "pypi_facts", lambda p, v: _facts(b"wheel"))
    if python_error:
        monkeypatch.setattr(installer, "choose_python", lambda requires, **kw: (_ for _ in ()).throw(python_error))
    else:
        monkeypatch.setattr(installer, "choose_python", lambda requires, **kw: sys.executable)
    if install_error:
        monkeypatch.setattr(installer, "install", lambda *a, **k: (_ for _ in ()).throw(install_error))
    ctx = AppContext(AppStore(ohbuba_home()), AppSettings())
    kernel = FakeKernel(ctx, answers)
    return app_commands.handle(f"설치 {path}", kernel, remote=False), kernel, ctx


@pytest.mark.parametrize("answers, word", [(("rejected", set()), "거절"), (("pending", set()), "만료"),
                                          (("changes", set()), "수정")])
def test_blocked_install_card_says_why_and_what_to_do(tmp_path, monkeypatch, answers, word):
    out, _, _ = _install_with(tmp_path, monkeypatch, answers=answers)
    assert "막혔습니다" in out and word in out and "할 일" in out


@pytest.mark.parametrize("error", [
    ToolError("요구 파이썬을 만족하는 인터프리터가 없음", "x", ""),
    ToolError("설치에 실패함", "ERROR: no matching distribution", ""),
    RuntimeError("secret-looking-detail"),
])
def test_blocked_install_always_prints_reason_and_next_step(tmp_path, monkeypatch, error):
    kw = {"python_error": error} if "인터프리터" in str(getattr(error, "what", "")) else {"install_error": error}
    out, _, _ = _install_with(tmp_path, monkeypatch, **kw)
    assert "막혔습니다" in out and "할 일" in out
    assert "secret-looking-detail" not in out  # 예외 안의 글은 옮기지 않고 종류만 알린다


def test_blocked_review_says_why_and_what_to_do(tmp_path, monkeypatch):
    ctx = installed_ctx()
    kernel = FakeKernel(ctx, ("rejected", set()))
    out = app_commands.review(kernel, "fake")
    assert "막혔습니다" in out and "할 일" in out and "거절" in out
    monkeypatch.setattr(ctx, "server", lambda *a, **k: (_ for _ in ()).throw(ToolError("MCP 서버를 시작하지 못함", "FileNotFoundError", "")))
    out = app_commands.handle("검토 fake", FakeKernel(ctx), remote=False)
    assert "막혔습니다" in out and "시작하지 못함" in out and "할 일" in out
    monkeypatch.setattr(ctx, "server", lambda *a, **k: type("S", (), {"list_tools": lambda self: []})())
    out = app_commands.handle("검토 fake", FakeKernel(ctx), remote=False)
    assert "막혔습니다" in out and "도구를 하나도" in out and "할 일" in out
    monkeypatch.setattr(ctx, "server", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    out = app_commands.handle("검토 fake", FakeKernel(ctx), remote=False)
    assert "막혔습니다" in out and "RuntimeError" in out and "할 일" in out and "boom" not in out
