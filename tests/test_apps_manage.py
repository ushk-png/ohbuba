"""외부 앱 관리 화면, 삭제 정리, 설치 직후 안내. 가짜 MCP 서버와 임시 홈만 쓰고 모델은 부르지 않는다."""

from __future__ import annotations

import json
import venv

import pytest

from ohbuba.apps import commands as app_commands
from ohbuba.apps.names import COMMAND, TOOL_PREFIX
from ohbuba.gateway.web.run import apps_api, apps_write
from test_2f5_ui_polish import STATIC_DIR, run_ui
from test_external_apps import FakeKernel, good_yaml, installed_ctx
from test_web import Rig


class Secrets:
    def __init__(self):
        self.deleted = []

    def delete(self, name):
        self.deleted.append(name)


@pytest.fixture
def ctx():
    c = installed_ctx()
    yield c
    c.close_all()


def _set(ctx, **values):
    ctx.store.update("fake", lambda i: i.update(values))


# ------------------------------------------------------------------ 쓰기 경로
@pytest.fixture
def web(ctx):
    rig = Rig()
    rig.login()
    rig.sent = []
    rig.adapter.apps_write_fn = lambda op, data, local: apps_write(FakeKernel(ctx), op, data, local)
    rig.adapter.post_message = lambda line, **kw: rig.sent.append(line) or "queued"
    rig.csrf = json.loads(rig.req("GET", "/api/connections")[1])["csrf"]
    yield rig
    rig.close()


def test_web_write_path_needs_this_computer_cookie_origin_and_token(web):
    body = {"op": "off", "name": "fake", "csrf": web.csrf}
    assert web.req("POST", "/api/apps", body, cookie=None)[0].status == 401
    assert web.req("POST", "/api/apps", body, origin="http://evil.example")[0].status == 403
    assert web.req("POST", "/api/apps", {"op": "off", "name": "fake"})[0].status == 403  # 토큰 누락
    assert web.req("POST", "/api/apps", {**body, "csrf": "wrong"})[0].status == 403
    assert web.req("POST", "/api/apps", body, headers={"X-Forwarded-For": "192.168.0.9"})[0].status == 403  # LAN·원격
    assert web.sent == []
    resp, raw = web.req("POST", "/api/apps", body)
    assert resp.status == 200 and json.loads(raw) == {"result": "queued"} and web.sent == [f"{COMMAND} 끄기 fake"]


def test_web_write_path_maps_buttons_to_commands_and_refuses_the_rest(ctx):
    kernel = FakeKernel(ctx)
    lines = {op: apps_write(kernel, op, {"name": "fake", "confirm": True}, True)[1]["line"] for op in ("on", "off", "review", "delete")}
    assert lines == {"on": f"{COMMAND} 켜기 fake", "off": f"{COMMAND} 끄기 fake", "review": f"{COMMAND} 검토 fake",
                     "delete": f"{COMMAND} 삭제 fake 확인"}
    for op, data in (("delete", {"name": "fake"}), ("delete", {"name": "fake", "confirm": "yes"}), ("on", {"name": "none"}),
                     ("on", {"name": "fake 확인"}), ("install", {"name": "fake"})):
        status, body = apps_write(kernel, op, data, True)
        assert status == 400 and "line" not in body, (op, data)
    assert apps_write(kernel, "off", {"name": "fake"}, False)[0] == 403
    # 모델이 말 명령으로 같은 줄을 내도 거절한다
    assert app_commands.handle("삭제 fake 확인", kernel, remote=False, by_model=True) == app_commands.MODEL_REFUSED
    assert ctx.store.entry("fake")


# ------------------------------------------------------------------ 삭제 정리
def _second_app(ctx):
    venv.EnvBuilder(with_pip=False).create(ctx.store.venv_dir("other"))
    ctx.store.put({**ctx.store.entry("fake"), "name": "other"})


def test_delete_removes_only_this_apps_folder_rules_key_draft_and_usage(ctx, tmp_path):
    _set(ctx, meta_text=good_yaml().replace("model: ollama", "model: xai_key"))
    _second_app(ctx)
    ctx.secrets = Secrets()
    drafts = ctx.store.draft_dir()
    drafts.mkdir(parents=True, exist_ok=True)
    for name in ("fake", "other"):
        (drafts / f"{name}.yaml").write_text(name, encoding="utf-8")
        ctx.store.add_usage(name, requests=2, tokens=5)
    kernel = FakeKernel(ctx)
    warning = app_commands.handle("삭제 fake", kernel, remote=False)  # 확인 말 없이는 지우지 않는다
    assert "남을 수 있습니다" in warning and ctx.store.entry("fake") and (drafts / "fake.yaml").is_file()
    assert ctx.store.usage_today("fake")["requests"] == 2 and kernel.dropped == []
    assert "남을 수 있습니다" in app_commands.handle("삭제 fake 확인", kernel, remote=False)
    assert ctx.store.entry("fake") is None and not ctx.store.app_dir("fake").exists()
    assert not (drafts / "fake.yaml").exists() and ctx.store.usage_today("fake") == {"requests": 0, "tokens": 0}
    assert f"{TOOL_PREFIX}fake_echo" in kernel.dropped and len(ctx.secrets.deleted) == 1 and "fake" in ctx.secrets.deleted[0]
    assert ctx.store.entry("other") and ctx.store.venv_dir("other").is_dir() and (drafts / "other.yaml").is_file()
    assert ctx.store.usage_today("other") == {"requests": 2, "tokens": 5}


def test_delete_does_not_follow_a_draft_link_out_of_the_folder(ctx, tmp_path):
    outside = tmp_path / "mine.yaml"
    outside.write_text("내 파일", encoding="utf-8")
    ctx.store.draft_dir().mkdir(parents=True, exist_ok=True)
    try:
        (ctx.store.draft_dir() / "fake.yaml").symlink_to(outside)
    except OSError:
        pytest.skip("이 OS 계정은 바로가기를 만들 수 없음")
    app_commands.handle("삭제 fake 확인", FakeKernel(ctx), remote=False)
    assert outside.read_text(encoding="utf-8") == "내 파일"
    assert (ctx.store.draft_dir() / "fake.yaml").is_symlink()  # 폴더 밖을 가리키는 경로는 손대지 않는다


# ------------------------------------------------------------------ 켜기 규칙과 안내
def test_turn_on_needs_a_review_and_an_unchanged_approval(ctx):
    def run(line):
        return app_commands.handle(line, FakeKernel(ctx), remote=False)

    assert "켰습니다" in run("켜기 fake") and ctx.store.entry("fake")["enabled"]  # 이미 켜짐
    run("끄기 fake")
    assert "껐습니다" in run("끄기 fake") and not ctx.store.entry("fake")["enabled"]  # 이미 꺼짐
    _set(ctx, tools_approved_at="")
    assert "도구 검토 전" in run("켜기 fake") and not ctx.store.entry("fake")["enabled"]
    _set(ctx, tools_approved_at="now", status="mismatch", mismatch_reason="도구 목록이 바뀜")
    assert "도구 목록이 바뀜" in run("켜기 fake") and not ctx.store.entry("fake")["enabled"]


def test_review_result_ends_with_the_new_conversation_line_and_the_web_offers_a_button(ctx):
    out = app_commands.handle("검토 fake", FakeKernel(ctx), remote=False)
    assert out.endswith(app_commands.NEW_CHAT)
    js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    assert app_commands.NEW_CHAT.split("(")[0] in js and "window.OhbubaHistory.newChat()" in js
    assert "newChat: newChat" in (STATIC_DIR / "history.js").read_text(encoding="utf-8")


# ------------------------------------------------------------------ 화면
class K:
    def __init__(self, ctx):
        self.ctx = ctx

    def apps(self):
        return self.ctx


def test_list_gives_counts_to_this_computer_and_only_names_elsewhere(ctx):
    _set(ctx, use_count=3, fail_count=1, last_used="2026-01-02T00:00:00Z")
    local, remote = apps_api(K(ctx), True)["apps"][0], apps_api(K(ctx), False)["apps"][0]
    assert (local["use_count"], local["fail_count"], local["last_used"], local["approved"]) == (3, 1, "2026-01-02T00:00:00Z", True)
    assert set(remote) == {"name", "state", "enabled", "mismatch"}


def _view(data, confirm="true"):
    value, html = run_ui(f"""
      const box = document.createElement("div"), acts = [], asked = [];
      let added = 0;
      OhbubaApps.render(box, {json.dumps(data)}, {{ act: function (d) {{ acts.push(d); }},
        confirm: function (t) {{ asked.push(t); return Promise.resolve({confirm}); }}, add: function () {{ added += 1; }} }});
      const rows = walk(box, []).filter(function (e) {{ return e.className === "skill-row"; }}).map(function (r) {{
        const buttons = walk(r, []).filter(function (e) {{ return e.tagName === "BUTTON"; }});
        const off = buttons.map(function (b) {{ return [b.textContent, b.disabled]; }});
        buttons.filter(function (b) {{ return !b.disabled; }}).forEach(function (b) {{ b.click(); }});
        return {{ text: r.textContent, buttons: off }};
      }});
      walk(box, []).filter(function (e) {{ return e.tagName === "BUTTON" && e.textContent === "외부 앱 추가"; }}).forEach(function (b) {{ b.click(); }});
      setTimeout(function () {{ done({{ rows: rows, acts: acts, asked: asked, added: added, text: box.textContent }}); }}, 0);
    """, ("appsview.js",))
    assert html == []
    return value


def _app(name, **kw):
    return {"name": name, "version": "1.0", "state": "켜짐", "enabled": True, "mismatch": False, "approved": True,
            "tools": [f"app_{name}_x"], "use_count": 2, "fail_count": 1, "last_used": "", "mismatch_reason": "", **kw}


def test_screen_shows_state_and_allows_only_what_the_commands_allow():
    apps = [_app("on"), _app("off", enabled=False), _app("new", enabled=False, approved=False),
            _app("bad", enabled=False, mismatch=True, mismatch_reason="바뀜")]
    v = _view({"local": True, "enabled": True, "apps": apps})
    buttons = [dict(r["buttons"]) for r in v["rows"]]
    assert buttons[0] == {"끄기": False, "도구 다시 검토": False, "묻지 않기 켜기": False, "삭제": False}
    assert buttons[1] == {"켜기": False, "도구 다시 검토": False, "묻지 않기 켜기": False, "삭제": False}
    assert buttons[2] == {"켜기": True, "도구 다시 검토": False, "묻지 않기 켜기": True, "삭제": False}
    assert buttons[3] == {"켜기": True, "도구 다시 검토": True, "묻지 않기 켜기": True, "삭제": False}
    for row, word in zip(v["rows"], ("켜짐", "꺼짐", "도구 검토 전", "승인과 다름"), strict=True):
        assert word in row["text"] and "사용 2회(그중 실패 1회)" in row["text"]
    assert "바뀜" in v["rows"][3]["text"] and v["added"] == 1
    assert any("지웁니다" in t and "남을 수 있습니다" in t for t in v["asked"]) and {"op": "delete", "name": "on", "confirm": True} in v["acts"]


def test_screen_does_not_delete_without_the_confirmation_and_has_no_buttons_remotely():
    v = _view({"local": True, "enabled": True, "apps": [_app("a")]}, confirm="false")
    assert v["asked"] and [a["op"] for a in v["acts"]] == ["off", "review"]
    remote = _view({"local": False, "enabled": True, "apps": [{"name": "a", "state": "켜짐"}]})
    assert remote["rows"][0]["buttons"] == [] and remote["rows"][0]["text"] == "a · 켜짐" and remote["added"] == 0


def test_empty_settings_group_is_removed_only_after_the_extra_blocks_are_appended():
    js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")  # 앞서 지우면 연결·승인·예산·스킬 화면이 통째로 안 보였다
    appended = max(js.index(f"{name}(box)") for name in ("appendSkillTools", "appendUserTools", "appendExternalApps"))
    assert js.index("box.parentNode.remove()") > appended and js.count("box.parentNode.remove()") == 1
