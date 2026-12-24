"""사이드바 '연결된 도구' 전체 목록(2F-10B): 내장·사용자 도구·스킬 구역, 비밀 값 없음, 설명은 글자 그대로. 임시 홈에서만 돈다."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

from fakes import FakeClock
from ohbuba.gateway.web.adapter import WebAdapter
from ohbuba.gateway.web.run import connected_api
from ohbuba.gateway.web.server import WebServer
from test_2f5_ui_polish import login, run_ui, web_req

sys.path.insert(0, str(Path(__file__).resolve().parent))
from skills_2e.skills2e_helpers import install as install_skill  # noqa: E402
from skills_2e.skills2e_helpers import skill_md  # noqa: E402
from skills_2e.skills2e_helpers import store_now as skill_store
from tools_2e.tools2e_helpers import install as install_tool  # noqa: E402
from tools_2e.tools2e_helpers import spec, tools_config  # noqa: E402
from tools_2e.tools2e_helpers import store_now as tool_store

SECRET = "ghp_" + "Q" * 36
EVIL_DESC = "<script>alert(1)</script> 설명 <a href=x>링크</a>"


def _kernel():
    config = tools_config()
    apps = SimpleNamespace(store=SimpleNamespace(entries=lambda: []), settings=SimpleNamespace(enabled=False))
    return SimpleNamespace(user_tools=lambda: SimpleNamespace(store=tool_store(config)), skills_store=skill_store,
                           apps=lambda: apps)


def test_connected_tools_api_lists_builtin_user_tools_and_skills_without_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_SECRET_TOKEN", SECRET)
    install_tool(spec("echo-tool"), config=tools_config())
    install_skill("meeting-notes")
    kernel = _kernel()

    server = WebServer(WebAdapter(), port=0, clock=FakeClock())
    server.adapter.connected_fn = lambda local: connected_api(kernel, local)
    server.start()
    try:
        assert web_req(server.port, "GET", "/api/connected-tools")[0].status == 401  # 세션 없이는 못 읽는다
        resp, raw = web_req(server.port, "GET", "/api/connected-tools?op=delete", cookie=login(server.port))
    finally:
        server.stop()
    assert resp.status == 200
    body = json.loads(raw)
    names = [t["name"] for g in body["builtin"]["groups"] for t in g["tools"]]
    assert "files_read" in names and body["builtin"]["count"] == len(names) > 0
    assert [t["name"] for t in body["tools"]["items"]] == ["echo-tool"] and body["tools"]["count"] == 1
    assert [s["name"] for s in body["skills"]["items"]] == ["meeting-notes"] and body["skills"]["count"] == 1
    assert body["tools"]["items"][0]["state"] == "사용 중" and body["skills"]["items"][0]["origin"] == "직접 만듦"
    text = raw.decode("utf-8")
    assert SECRET not in text and "echo.py" not in text and "tool_dir" not in text  # 비밀 값·실행 파일 없음
    assert str(tmp_path) not in text  # 경로 없음
    assert [t["name"] for t in tool_store(tools_config()).entries()] == ["echo-tool"]  # 질의 값으로 바뀌지 않음


def test_skill_description_with_script_is_shown_as_literal_text():
    store = skill_store()
    store.approve(store.write_draft({"SKILL.md": skill_md("evil-skill", EVIL_DESC)}, mode="new", requested=True).id)
    body = connected_api(_kernel(), True)
    row = next(s for s in body["skills"]["items"] if s["name"] == "evil-skill")
    assert row["description"] == EVIL_DESC  # 응답에서도 글자 그대로(해석하지 않음)

    value, html, fetched = run_ui(f"""
      const box = document.createElement("div");
      OhbubaTools.render(box, {json.dumps(body, ensure_ascii=False)});
      const input = walk(box, []).filter(function (e) {{ return e.tagName === "INPUT"; }})[0];
      input.value = "설명"; input.oninput({{}});
      const all = walk(box, []);
      done({{ text: box.textContent, tags: all.map(function (e) {{ return e.tagName; }}),
              kinds: all.filter(function (e) {{ return e.className === "tv-kind-count"; }}).map(function (e) {{ return e._text; }}) }});
    """, ("toolsview.js",), with_fetch=True)
    assert html == [] and fetched == []  # 마크업으로 넣지 않는다(글자로만)
    assert EVIL_DESC in value["text"]
    assert not any(t in ("SCRIPT", "A", "IMG") for t in value["tags"])
    assert value["kinds"][2] == "1"  # 종류 단추의 스킬 개수
