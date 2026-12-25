"""2F-5 화면 보강(지시서 Rev 2.22): 항목마다 시험(E8, E9, E7, E4, E5, E6, E3·E2(UI1), E1). 가짜 모델과 격리 환경만 쓴다."""

from __future__ import annotations

import http.client
import json

from fakes import FakeClock
from ohbuba.gateway.web import server as server_mod
from ohbuba.gateway.web.adapter import WebAdapter
from ohbuba.gateway.web.server import COOKIE, WebServer


def web_req(port, method, path, *, cookie=None, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    sent = {"Host": f"127.0.0.1:{port}", **(headers or {})}
    if cookie is not None:
        sent["Cookie"] = f"{COOKIE}={cookie}"
    if method == "POST":
        sent["Origin"] = f"http://127.0.0.1:{port}"
        sent["Content-Type"] = "application/json"
    conn.request(method, path, body=None if body is None else json.dumps(body).encode(), headers=sent)
    resp = conn.getresponse()
    raw = resp.read()
    conn.close()
    return resp, raw


def login(port):
    resp, _ = web_req(port, "GET", "/")
    return resp.getheader("Set-Cookie").split(";")[0].split("=", 1)[1]


# ------------------------------------------------------------------ E8 차단 표 상한과 만료
def test_e8_blocked_table_stays_capped_expires_and_never_releases_a_blocked_address(monkeypatch):
    assert server_mod.BLOCK_AFTER == 5 and server_mod.BLOCK_SEC == 60  # 5회 실패, 60초는 그대로
    monkeypatch.setattr(server_mod, "MAX_BLOCKED", 5, raising=False)  # 상한이 작아도 같은 규칙이 지켜지는지 본다
    clock = FakeClock()
    server = WebServer(WebAdapter(), port=0, clock=clock)

    def block(address):
        for _ in range(server_mod.BLOCK_AFTER):
            server.count_bad_input(address)

    block("10.0.0.1")  # 먼저 막힌 주소(가장 오래된 차단 항목)
    assert server.blocked("10.0.0.1")
    for i in range(40):  # 서로 다른 주소로 상한을 크게 넘긴다
        block(f"10.1.{i // 200}.{i % 200}")
        assert len(server._blocked) <= server_mod.MAX_BLOCKED
    assert server.blocked("10.0.0.1")  # 상한 때문에 풀리지 않는다
    assert server.blocked("10.1.0.39")

    clock.advance(server_mod.BLOCK_SEC + 1)
    assert not server.blocked("10.0.0.1") and not server.blocked("10.1.0.39")  # 차단 시간이 지나면 풀린다
    server.count_bad_input("10.2.0.1")  # 아무 실패나 정리를 부른다
    assert server._blocked == {}  # 만료된 항목은 지워진다

    block("10.3.0.1")  # 상한 안에서는 지금처럼 그 주소만 막는다
    assert server.blocked("10.3.0.1") and not server.blocked("10.3.0.2")


# ------------------------------------------------------------------ E9 웹 중지 응답의 취소 개수
def _web_gateway():
    from ohbuba.gateway.cards import ApprovalPolicy
    from ohbuba.gateway.hub import Gateway
    from ohbuba.gateway.web.adapter import WEB_CAPABILITIES, WEB_SECURITY

    gw = Gateway(clock=FakeClock(), policy=ApprovalPolicy())
    adapter = WebAdapter()
    gw.connect("web", adapter, security=WEB_SECURITY, capabilities=WEB_CAPABILITIES, remote=False)
    return gw, adapter


def _user(text):
    from ohbuba.gateway.events import USER_MESSAGE, Event

    return Event(USER_MESSAGE, "s", "web", "u1", {"text": text})


def test_e9_stop_response_carries_the_cancelled_count_and_the_screen_line():
    from test_ui_rework import APP_JS

    gw, adapter = _web_gateway()
    server = WebServer(adapter, port=0, clock=FakeClock())
    server.start()
    try:
        cookie = login(server.port)
        assert gw.submit(_user("지금 작업")) == "run"
        assert gw.submit(_user("둘")) == "queued" and gw.submit(_user("셋")) == "queued"
        resp, raw = web_req(server.port, "POST", "/stop", cookie=cookie, body={})
        body = json.loads(raw)
        assert resp.status == 200 and body["result"] == "stopping"  # 중지 응답은 이전과 같다
        assert body["cancelled"] == 2 and body["notice"] == "대기 중이던 2개를 취소했습니다."
        assert gw.stop_requested is True and gw.queue.waiting() == 0  # 중지 동작도 이전과 같다
        body = json.loads(web_req(server.port, "POST", "/stop", cookie=cookie, body={})[1])
        assert body["cancelled"] == 0 and body["notice"] == ""  # 0이면 문구가 없다
    finally:
        server.stop()
    stop_js = APP_JS[APP_JS.index('$("btn-stop-now").onclick'):]
    stop_js = stop_js[:stop_js.index("\n")]
    assert "r.notice" in stop_js and "setProgress(r.notice)" in stop_js  # 화면은 서버가 준 문구를 그대로(0이면 빈 문자열) 보인다


# ------------------------------------------------------------------ 화면 부품 시험 도구: node로 static/ui.js를 가짜 DOM 위에서 돌린다
STATIC_DIR = server_mod.static_dir()
DOM_STUB = r"""
const fs = require("fs");
const htmlSets = [];
function El(tag) {
  this.tagName = tag.toUpperCase(); this.children = []; this.className = ""; this.attrs = {}; this.dataset = {};
  this._text = ""; this.disabled = false; this.hidden = false; this.onclick = null; this.style = {};
}
El.prototype.appendChild = function (c) { this.children.push(c); c.parentNode = this; return c; };
El.prototype.setAttribute = function (k, v) { this.attrs[k] = String(v); };
El.prototype.getAttribute = function (k) { return this.attrs[k]; };
El.prototype.addEventListener = function (n, f) { this["on" + n] = f; };
El.prototype.click = function () { if (this.onclick) this.onclick({ target: this }); };
Object.defineProperty(El.prototype, "textContent", {
  get: function () { return this._text + this.children.map(function (c) { return c.textContent; }).join(""); },
  set: function (v) { this._text = String(v); this.children = []; }
});
["innerHTML", "outerHTML"].forEach(function (k) {
  Object.defineProperty(El.prototype, k, { set: function (v) { htmlSets.push(String(v)); }, get: function () { return ""; } });
});
El.prototype.insertAdjacentHTML = function (p, v) { htmlSets.push(String(v)); };
function walk(e, out) { out.push(e); e.children.forEach(function (c) { walk(c, out); }); return out; }
global.window = global;
El.prototype.focus = function () { global.__focused = this; };
global.document = { createElementNS: function (ns, t) { return new El(t); }, createElement: function (t) { return new El(t); }, createTextNode: function (t) { var e = new El("#text"); e.textContent = t; return e; } };
const fetched = [];
global.fetch = function (url) { fetched.push(String(url)); return new Promise(function () {}); };
process.argv.slice(2).forEach(function (f) { eval(fs.readFileSync(f, "utf8")); });
const UI = window.OhbubaUI;
function done(value) { process.stdout.write(JSON.stringify({ value: value, htmlSets: htmlSets, fetched: fetched })); }
"""
EVIL = '<script>alert(1)</script><a href="https://evil.example/">링크</a><img src=x onerror=alert(1)>'


def run_ui(code: str, extra: tuple[str, ...] = (), *, with_fetch: bool = False):
    """static/ui.js(와 extra 파일)를 가짜 DOM에서 실행하고 done(값)으로 넘긴 결과와 innerHTML 계열 사용 기록을 돌려준다."""
    import shutil
    import subprocess

    import pytest

    node = shutil.which("node")
    if node is None:
        pytest.skip("미실시: node가 없어 화면 스크립트를 돌릴 수 없음(정적 확인만)")
    ui = STATIC_DIR / "ui.js"
    assert ui.is_file(), "static/ui.js가 없음"
    files = [str(ui)] + [str(STATIC_DIR / name) for name in extra]
    # 코드는 표준 입력으로 넘긴다: 명령줄에 실으면 Windows 한도(32,767글자)를 넘는다. argv[1]은 "-"다
    out = subprocess.run([node, "-", *files], input=DOM_STUB + code, capture_output=True, text=True,
                         encoding="utf-8", timeout=60)
    assert out.returncode == 0, out.stderr
    result = json.loads(out.stdout)
    if with_fetch:
        return result["value"], result["htmlSets"], result["fetched"]
    return result["value"], result["htmlSets"]


def test_2f56_run_ui_stays_within_the_windows_command_line_limit(monkeypatch):
    """Windows는 명령줄이 32,767글자를 넘으면 프로세스를 못 띄운다(WinError 206). 화면 코드가 길어도 돌아야 한다."""
    import subprocess

    real = subprocess.run

    def checked(args, *a, **kw):
        assert len(subprocess.list2cmdline(args)) <= 32_767
        return real(args, *a, **kw)

    monkeypatch.setattr(subprocess, "run", checked)
    value, _ = run_ui(f'const long = "{"가" * 40_000}"; done(long.length + (typeof UI === "object" ? 1 : 0));')
    assert value == 40_001  # 긴 코드가 그대로 실행되고 ui.js도 읽혔다


# ------------------------------------------------------------------ E7 공용 부품
def test_e7_shared_parts_escape_every_text_and_are_served(tmp_path):
    value, html = run_ui(f"""
      const evil = {json.dumps(EVIL)};
      let picked = 0, clicked = 0;
      const chip = UI.chip(evil, {{ onClick: function () {{ clicked++; }} }});
      const card = UI.optionCard({{ title: evil, desc: evil, badge: evil, selected: true, onPick: function () {{ picked++; }} }});
      const off = UI.optionCard({{ title: "막힘", disabled: true, onPick: function () {{ picked += 100; }} }});
      const head = UI.pageHead({{ title: evil, step: "1 / 3", hint: evil }});
      chip.click(); card.click(); off.click();
      const texts = [chip, card, head].map(function (e) {{ return walk(e, []).map(function (x) {{ return x._text; }}); }});
      done({{ texts: texts, picked: picked, clicked: clicked, tags: walk(head, []).map(function (x) {{ return x.tagName; }}),
              checked: card.getAttribute("aria-checked"), offDisabled: off.disabled, step: head.children[0]._text }});
    """)
    assert html == []  # 부품은 innerHTML·outerHTML·insertAdjacentHTML을 쓰지 않는다
    assert all(EVIL in parts for parts in value["texts"])  # 위험한 글은 글자 그대로(textContent) 들어간다
    assert not any(t in ("A", "SCRIPT", "IMG") for t in value["tags"])  # 글에서 요소가 만들어지지 않는다
    assert value["clicked"] == 1 and value["picked"] == 1 and value["offDisabled"] is True
    assert value["checked"] == "true" and value["step"] == "1 / 3"
    source = (STATIC_DIR / "ui.js").read_text(encoding="utf-8")
    assert "innerHTML" not in source and "insertAdjacentHTML" not in source and "outerHTML" not in source

    html_page = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    assert html_page.index('src="/ui.js"') < html_page.index('src="/app.js"')  # 화면 스크립트보다 먼저 읽는다
    server = WebServer(WebAdapter(), port=0, clock=FakeClock())
    server.start()
    try:
        resp, raw = web_req(server.port, "GET", "/ui.js", cookie=login(server.port))
        assert resp.status == 200 and resp.getheader("Content-Type").startswith("text/javascript") and b"OhbubaUI" in raw
        assert web_req(server.port, "GET", "/ui.js")[0].status == 401  # 다른 정적 파일처럼 세션이 있어야 받는다
    finally:
        server.stop()


# ------------------------------------------------------------------ E4 실행 정보 카드(읽기 전용)
PLANTED = {"env": "planted-env-secret-7Qx", "auth": "planted-auth-secret-9Kd", "acct": "plantedacct7"}


def _run_info_stack(tmp_path, ohbuba_home, monkeypatch):
    from test_integration import Stack

    home = tmp_path  # 작업 폴더(tmp_path/ws)가 HOME 아래에 있게 해 `~/…`로 줄어드는지 본다
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    for name in ("USER", "USERNAME", "LOGNAME"):
        monkeypatch.setenv(name, PLANTED["acct"])  # 가짜 계정 이름
    monkeypatch.setenv("OHBUBA_PLANTED_SECRET", PLANTED["env"])  # 가짜 환경변수 비밀
    ohbuba_home.mkdir(parents=True, exist_ok=True)
    (ohbuba_home / "auth.json").write_text(json.dumps({"access_token": PLANTED["auth"]}), encoding="utf-8")
    s = Stack(tmp_path, ohbuba_home, [])
    s.start(monkeypatch)
    return s


def test_e4_run_info_is_read_only_local_csrf_and_shows_no_secret(tmp_path, ohbuba_home, monkeypatch):
    from ohbuba import __version__
    from test_integration import TOKEN

    s = _run_info_stack(tmp_path, ohbuba_home, monkeypatch)
    try:
        _, raw = s.req("GET", "/api/connections")
        csrf = json.loads(raw)["csrf"]
        resp, raw = s.req("GET", "/api/runinfo", headers={"X-OhBuba-CSRF": csrf})
        assert resp.status == 200, raw
        info = json.loads(raw)
        assert info["version"] == __version__ and info["port"] == s.port
        assert isinstance(info["started_at"], (int, float)) and info["started_at"] > 0
        feats = {f["label"]: f["on"] for f in info["features"]}
        assert feats == {"웹": True, "Telegram": True, "예약": feats["예약"], "도구": feats["도구"], "스킬": feats["스킬"]}
        assert info["workdir"].replace("\\", "/") == "~/ws"  # 경로는 ~/… 로 줄인다
        text = raw.decode("utf-8")
        cookie = s.cookie.split("=", 1)[1]
        for secret in (TOKEN, PLANTED["env"], PLANTED["auth"], PLANTED["acct"], cookie, csrf, str(tmp_path),
                       "auth.json", "secrets", str(ohbuba_home)):
            assert secret not in text, secret  # 토큰·쿠키·환경변수·인증 파일 위치와 내용·계정 이름이 없다

        resp, raw = s.req("GET", "/api/runinfo")  # CSRF 없음
        assert resp.status == 403
        resp, raw = s.req("GET", "/api/runinfo", headers={"X-OhBuba-CSRF": "wrong"})
        assert resp.status == 403
        saved = s.cookie
        s.cookie = None
        resp, _ = s.req("GET", "/api/runinfo", headers={"X-OhBuba-CSRF": csrf})
        assert resp.status == 401  # 세션 쿠키 없음
        s.cookie = saved
        real = server_mod.is_loopback
        monkeypatch.setattr(server_mod, "is_loopback", lambda addr: False)  # 원격(LAN)에서 온 것처럼
        resp, _ = s.req("GET", "/api/runinfo", headers={"X-OhBuba-CSRF": csrf})
        assert resp.status == 403
        monkeypatch.setattr(server_mod, "is_loopback", real)
        resp, _ = s.req("POST", "/api/runinfo", {"csrf": csrf, "port": 1})  # 값을 바꾸는 요청은 없다
        assert resp.status == 404
    finally:
        s.stop.set()
        s.thread.join(timeout=5)
        s.fake.close()

    from test_ui_rework import APP_JS

    block = APP_JS.split("function appendRunInfo", 1)[1].split("\n  function ", 1)[0]
    assert "button" not in block and "innerHTML" not in block and "onclick" not in block  # 바꾸는 버튼이 없다
    assert "X-OhBuba-CSRF" in block and "appendRunInfo(body)" in APP_JS


# ------------------------------------------------------------------ E5 스킬 출처와 사용할 수 없는 이유
def _skill_md(name, desc="회의 메모를 보고서로 정리하는 방법"):
    return f"---\nname: {name}\ndescription: {desc}\nsummary: 보고서 정리\nnot_for: 코드 수정\n---\n1. 제목을 쓴다.\n"


def _skill_kernel(home):
    from types import SimpleNamespace

    from ohbuba.config import Config
    from ohbuba.skills.store import SkillSettings, SkillStore
    from ohbuba.tools.registry import default_registry

    def store():
        return SkillStore(home, SkillSettings.from_raw(Config().raw), builtin=frozenset(default_registry().names))

    return SimpleNamespace(skills_store=store), store


def test_e5_skill_rows_show_origin_and_a_specific_unusable_reason(tmp_path, ohbuba_home):
    from ohbuba.gateway.web.run import skills_api

    kernel, store = _skill_kernel(ohbuba_home)
    s = store()
    s.approve(s.write_draft({"SKILL.md": _skill_md("made-ok")}, mode="new", requested=True).id)  # 직접 만듦, 켜짐
    s.approve(s.write_draft({"SKILL.md": _skill_md("made-off")}, mode="new", requested=True).id)
    s.set_enabled("made-off", False)  # 꺼짐
    folder = tmp_path / "import-me"
    folder.mkdir()
    (folder / "SKILL.md").write_text(_skill_md("imported"), encoding="utf-8")
    s.approve(s.import_path(str(folder)).id)  # 가져옴, 켜짐
    s.approve(s.write_draft({"SKILL.md": _skill_md("changed")}, mode="new", requested=True).id)
    (s.active_dir("changed") / "SKILL.md").write_text(_skill_md("changed", "몰래 바뀐 설명"), encoding="utf-8")
    s.verify("changed")  # 승인한 내용과 다름(꺼짐)
    evil = '<script>alert(1)</script><a href="x">링크</a>'
    s.write_draft({"SKILL.md": _skill_md("pending")}, mode="new", requested=True)  # 승인 전(직접 만듦)
    folder2 = tmp_path / "import-2"
    folder2.mkdir()
    (folder2 / "SKILL.md").write_text(_skill_md("pending-import", evil), encoding="utf-8")
    s.import_path(str(folder2))  # 승인 전(가져옴)

    status, body = skills_api(kernel, "list", {}, True)
    assert status == 200
    rows = {r["name"]: r for r in body["skills"]}
    assert (rows["made-ok"]["origin"], rows["made-ok"]["unusable"]) == ("직접 만듦", "")
    assert (rows["made-off"]["origin"], rows["made-off"]["unusable"]) == ("직접 만듦", "꺼져 있음")
    assert (rows["imported"]["origin"], rows["imported"]["unusable"]) == ("가져옴", "")
    assert rows["changed"]["unusable"] == "승인한 내용과 다름(다시 검토 필요)"
    drafts = {d["name"]: d for d in body["drafts"]}
    assert (drafts["pending"]["origin"], drafts["pending"]["unusable"]) == ("직접 만듦", "승인 전")
    assert (drafts["pending-import"]["origin"], drafts["pending-import"]["unusable"]) == ("가져옴", "승인 전")
    assert {n: r["state"] for n, r in rows.items()} == {"changed": "승인 내용과 다름", "imported": "켜짐", "made-off": "꺼짐",
                                                       "made-ok": "켜짐"}  # 기존 상태 글은 그대로
    from ohbuba.gateway.web.run import _skill_unusable

    assert _skill_unusable({"enabled": True, "status": "ok"}, False) == "스킬 기능이 꺼져 있음"
    assert _skill_unusable({"enabled": False, "status": "ok"}, False) == "스킬 기능이 꺼져 있음 · 꺼져 있음"
    assert skills_api(kernel, "list", {}, False)[1]["skills"] == [{"name": "imported", "state": "켜짐"},
                                                                   {"name": "made-ok", "state": "켜짐"}]  # 원격은 이전처럼 이름만

    from test_ui_rework import APP_JS

    block = APP_JS.split("function appendSkillTools", 1)[1].split("\n  function ", 1)[0]
    assert "sk.origin" in block and "sk.unusable" in block and "d.unusable" in block
    assert "innerHTML" not in block  # 이름과 사유는 textContent로만 들어간다(이스케이프)


def test_e5_skill_reason_tags_are_plain_text_on_screen():
    """스킬 이름·출처·사유 표시(읽기 전용 표시 칩)가 <script>·링크 문구를 글자로만 넣는지 가짜 DOM으로 본다."""
    value, html = run_ui(f"""
      const evil = {json.dumps(EVIL)};
      const t = UI.tag(evil + " · 승인 전", "warn");
      done({{ text: t._text, tag: t.tagName, cls: t.className, kids: t.children.length, click: t.onclick === null }});
    """)
    assert html == [] and value["text"] == EVIL + " · 승인 전" and value["kids"] == 0
    assert value["tag"] == "SPAN" and value["cls"] == "ui-chip warn" and value["click"] is True  # 누르는 동작이 없는 표시


# ------------------------------------------------------------------ E6 예약 작업 목록 검색(화면 쪽 거르기)
def test_e6_schedule_search_filters_by_name_and_schedule_text_on_the_client():
    items = [{"name": "아침 보고", "schedule_text": "평일 09:00"}, {"name": "주간 정리", "schedule_text": "매주 월 10:00"},
             {"name": EVIL, "schedule_text": "2시간마다"}, {"name": "Backup Check", "schedule_text": "매일 21:30"}]
    value, html = run_ui(f"""
      const items = {json.dumps(items, ensure_ascii=False)};
      function pick(q) {{ return items.filter(function (it) {{ return UI.matches(q, [it.name, it.schedule_text]); }}).map(function (it) {{ return it.name; }}); }}
      done({{ all: pick(""), blank: pick("   "), name: pick("보고"), sched: pick("평일"), both: pick("주간 10:00"),
              caseless: pick("backup"), evil: pick("<script>"), none: pick("없는말"), hours: pick("2시간") }});
    """)
    assert html == []
    names = [i["name"] for i in items]
    assert value["all"] == names and value["blank"] == names  # 빈 검색어는 모두 보인다
    assert value["name"] == ["아침 보고"] and value["sched"] == ["아침 보고"]  # 이름과 일정 설명으로 거른다
    assert value["both"] == ["주간 정리"]  # 낱말마다 모두 맞아야 한다(이름 + 일정)
    assert value["caseless"] == ["Backup Check"] and value["evil"] == [EVIL] and value["none"] == []
    assert value["hours"] == [EVIL]

    from test_ui_rework import APP_JS

    html_page = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    assert 'id="sch-search"' in html_page and 'type="search"' in html_page
    view = (STATIC_DIR / "panelview.js").read_text(encoding="utf-8")
    block = view.split("function scheduleItems", 1)[1].split("\n  window.OhbubaPanel", 1)[0]
    assert "fields: [it.name, it.schedule_text]" in block  # 검색은 이름과 일정 설명으로만
    assert "UI.matches(st.q" in view and "input.oninput" in view  # 걸러 보기는 공용 목록 보기가 한다
    assert "innerHTML" not in view  # 검색어와 항목 글은 textContent로만
    assert 'input: $("sch-search")' in APP_JS
    server_src = (STATIC_DIR.parent / "server.py").read_text(encoding="utf-8")
    assert "search" not in server_src.lower()  # 서버에 새 검색 엔드포인트가 없다


# ------------------------------------------------------------------ E3 홈 화면(예시 문장은 채우기만, 상태 알약)
def test_e3_home_examples_only_fill_the_input_and_pills_open_settings():
    value, html, fetched = run_ui(f"""
      const evil = {json.dumps(EVIL)};
      const calls = [];
      const box = document.createElement("section");
      OhbubaHome.render(box, {{ model: evil, tools: 2, skills: 1 }},
                        {{ fill: function (t) {{ calls.push(["fill", t]); }}, open: function (w) {{ calls.push(["open", w]); }} }});
      const all = walk(box, []);
      const chips = all.filter(function (e) {{ return /ui-chip/.test(e.className); }});
      const examples = chips.filter(function (e) {{ return /example/.test(e.className); }});
      const pills = chips.filter(function (e) {{ return /pill/.test(e.className); }});
      examples.forEach(function (e) {{ e.click(); }});
      pills.forEach(function (e) {{ e.click(); }});
      const empty = document.createElement("section");
      OhbubaHome.render(empty, {{ model: "", tools: null, skills: null }}, {{ fill: function () {{}}, open: function () {{}} }});
      done({{ calls: calls, examples: examples.map(function (e) {{ return e._text; }}), pills: pills.map(function (e) {{ return e._text; }}),
              tags: all.map(function (e) {{ return e.tagName; }}), list: OhbubaHome.EXAMPLES,
              waiting: walk(empty, []).filter(function (e) {{ return /ui-chip pill/.test(e.className); }}).map(function (e) {{ return e._text; }}),
              counts: [OhbubaHome.count([{{ enabled: true }}, {{ enabled: false }}, {{ enabled: true, mismatch: true }}, {{ name: "remote-only" }}], true),
                       OhbubaHome.count([{{ enabled: true }}], false), OhbubaHome.count(undefined, true)] }});
    """, ("home.js",), with_fetch=True)
    assert html == [] and fetched == []  # 마크업으로 넣지 않고, 누름이 서버로 아무것도 보내지 않는다(전송 없음)
    assert value["examples"] == value["list"] and len(value["list"]) >= 3
    assert value["calls"][:len(value["list"])] == [["fill", t] for t in value["list"]]  # 예시는 입력창 채우기만 부른다
    assert value["calls"][len(value["list"]):] == [["open", "model"], ["open", "tools"], ["open", "skills"]]
    assert value["pills"] == ["모델: " + EVIL, "도구 2개 켜짐", "스킬 1개 켜짐"]  # 모델 이름도 글자 그대로
    assert not any(t in ("A", "SCRIPT", "IMG") for t in value["tags"])
    assert value["waiting"] == ["모델: 확인 중", "도구: 확인 중", "스킬: 확인 중"]
    assert value["counts"] == [2, 0, 0]  # 켜졌고 해시가 맞는 것만(원격 목록은 이미 그런 것만 옴), 기능이 꺼지면 0

    from test_ui_rework import APP_JS

    page = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    assert 'id="home"' in page and page.index('src="/ui.js"') < page.index('src="/home.js"') < page.index('src="/app.js"')
    fill = APP_JS.split("function fillFromHome", 1)[1].split("\n  }", 1)[0]
    assert "input.value = text" in fill and "send(" not in fill and "api(" not in fill  # 채우기만, 보내지 않는다
    assert "OhbubaHome.render" in APP_JS and "MutationObserver" in APP_JS
    for name in ('"/api/model"', '"/api/tools"', '"/api/skills"'):  # 이미 있는 읽기 엔드포인트로 센다(새 엔드포인트 없음)
        assert name in APP_JS.split("function loadHome", 1)[1].split("\n  }", 1)[0]
    server = WebServer(WebAdapter(), port=0, clock=FakeClock())
    server.start()
    try:
        resp, raw = web_req(server.port, "GET", "/home.js", cookie=login(server.port))
        assert resp.status == 200 and b"OhbubaHome" in raw
    finally:
        server.stop()


# ------------------------------------------------------------------ E2(UI1) 채팅 모델 선택: [적용]을 눌러야 반영, 컨텍스트 창 범위는 서버가 검사
def _two_models(monkeypatch):
    import dataclasses

    from ohbuba.models import provider

    real = provider.model_catalog("xai")
    extra = dataclasses.replace(real[0], name="grok-test-mini")  # 시험용 두 번째 모델(같은 공급자 선언에 있다고 가정)
    monkeypatch.setattr(provider, "model_catalog", lambda p: real + [extra] if p == "xai" else [])
    return real[0].name


def test_e2_model_and_context_apply_only_on_apply_with_server_checks(tmp_path, ohbuba_home, monkeypatch):
    from ohbuba import config_store
    from ohbuba.config import load_config
    from test_integration import Stack

    current = _two_models(monkeypatch)
    s = Stack(tmp_path, ohbuba_home, [])
    s.start(monkeypatch)
    try:
        token = json.loads(s.req("GET", "/api/connections")[1])["csrf"]  # 세션에 묶인 값(이 컴퓨터에서만 받는다)

        def post(body, csrf=True):
            if csrf:
                body = {**body, "csrf": token}
            resp, raw = s.req("POST", "/api/model", body)
            return resp.status, json.loads(raw or b"{}")

        _, view = s.req("GET", "/api/model")
        view = json.loads(view)
        assert [m["name"] for m in view["models"]] == [current, "grok-test-mini"]  # 연결된 공급자(xai)의 모델만
        assert view["model"] == current and view["provider"] == "xai"
        assert view["context"] == 120_000 and view["context_range"] == [4096, 2_000_000]
        assert "다음 메시지부터" in view["scope_note"] and "새 대화" in view["scope_note"] and "예약" in view["scope_note"]
        before_file = config_store.read_raw(config_store.config_file(None))

        assert post({"model": "grok-test-mini", "effort": ""}, csrf=False)[0] == 403  # CSRF 없음
        assert post({"model": "gpt-4o", "effort": ""})[0] == 400  # 연결되지 않은 공급자의 모델(직접 보내도 거부)
        assert post({"model": "claude-x", "effort": ""})[1]["error"] == "이 공급자에서 쓸 수 있는 모델이 아닙니다"
        for bad, why in (("abc", "숫자"), (True, "숫자"), (4096.5, "숫자"), (4095, "4,096"), (2_000_001, "2,000,000"), (None, "숫자")):
            status, body = post({"context": bad})
            assert status == 400 and why in body["error"], (bad, body)
        status, body = post({"model": "grok-test-mini", "effort": "", "context": 1})  # 하나라도 틀리면 아무것도 바꾸지 않는다
        assert status == 400 and s.kernel.model_name == current
        real = server_mod.is_loopback
        monkeypatch.setattr(server_mod, "is_loopback", lambda addr: False)  # 원격(LAN)에서 적용 요청
        assert post({"model": "grok-test-mini", "effort": ""})[0] == 403
        monkeypatch.setattr(server_mod, "is_loopback", real)
        assert s.kernel.model_name == current  # 거부된 요청은 모델을 바꾸지 않는다
        assert config_store.read_raw(config_store.config_file(None)) == before_file  # 설정 파일도 그대로

        status, body = post({"model": "grok-test-mini", "effort": "", "context": 200_000})  # [적용]
        assert status == 200, body
        assert s.kernel.model_name == "grok-test-mini" and body["model"] == "grok-test-mini"
        assert body["context"] == 200_000 and s.kernel.config.context_max_tokens == 200_000
        assert s.kernel._context_cap == 200_000  # 지금 대화의 다음 모델 호출부터
        after_file = config_store.read_raw(config_store.config_file(None))
        assert after_file["context"]["working_set_max_tokens"] == 200_000
        for key in ("budget", "limits", "approvals", "model", "safety", "history", "skills"):  # 예산·한도·보호 설정은 그대로
            assert after_file.get(key) == before_file.get(key), key
        assert load_config().model_name == current  # 기본 모델(model.name, 보호 항목)은 바뀌지 않는다
    finally:
        s.stop.set()
        s.thread.join(timeout=5)
        s.fake.close()

    from test_ui_rework import APP_JS

    onchange = APP_JS.split('$("model-select").onchange', 1)[1].split("\n", 1)[0]
    assert "connectPost" not in onchange and "sendModel" not in onchange and "api(" not in onchange  # 고르기만으로는 보내지 않는다
    apply = APP_JS.split("function applyModel", 1)[1].split("\n  }", 1)[0]
    assert '"/api/model"' in apply and "csrf" in apply
    render = APP_JS.split("function renderModel", 1)[1].split("\n  }", 1)[0]
    assert "사용 중" in render and "disabled = true" in render  # 지금 쓰는 모델은 "사용 중"이고 고를 수 없다
    page = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    assert 'id="model-apply"' in page and 'id="ctx-size"' in page and 'min="4096"' in page and 'max="2000000"' in page


def test_e2_context_window_schema_range_is_checked_on_save(ohbuba_home):
    import pytest

    from ohbuba import config_store
    from ohbuba.errors import ConfigError

    for bad in (4095, 2_000_001):
        with pytest.raises(ConfigError):
            config_store.update({"context.working_set_max_tokens": bad})
    config_store.update({"context.working_set_max_tokens": 4096})
    from ohbuba.config import load_config

    cfg = load_config()
    assert cfg.context_max_tokens == 4096
    assert not [w for w in cfg.warnings if "context" in w]  # context 블록의 다른 키(warn_at 등)를 모른다고 경고하지 않는다


# ------------------------------------------------------------------ E1 첫 실행 안내
def _onboarding(server, cookie, csrf, **kw):
    headers = {} if csrf is None else {"X-OhBuba-CSRF": csrf}
    resp, raw = web_req(server.port, "GET", "/api/onboarding", cookie=cookie, headers=headers)
    return resp.status, raw


def test_e1_onboarding_state_is_computed_from_existing_state_and_protected(ohbuba_home, monkeypatch):
    from ohbuba import auth, config_store

    server = WebServer(WebAdapter(), port=0, clock=FakeClock())
    server.start()
    try:
        cookie = login(server.port)
        csrf = server.csrf_for(cookie)
        status, raw = _onboarding(server, cookie, csrf)
        assert status == 200, raw
        body = json.loads(raw)
        assert body == {"fresh": True, "mode": "high_only",
                        "steps": {"model": False, "telegram": False, "approval": False}}  # 새 설치: 설정 파일도 로그인도 없음

        ohbuba_home.mkdir(parents=True, exist_ok=True)
        secret = "planted-oauth-access-Zq81"
        auth.save_token(auth.Token(access=secret, refresh="planted-refresh-Zq82", expires=2 ** 41, account_id="plantedacct7"))
        status, raw = _onboarding(server, cookie, csrf)
        body = json.loads(raw)
        assert body["fresh"] is False and body["steps"]["model"] is True  # 로그인이 있으면 기존 설치로 본다(갑자기 뜨지 않음)
        for text in (secret, "planted-refresh-Zq82", "plantedacct7", "auth.json", str(ohbuba_home)):
            assert text not in raw.decode("utf-8")  # 토큰·계정·인증 파일 위치를 내보내지 않는다

        auth.token_path().unlink()
        config_store.update({"approvals.mode": "medium_up"})
        body = json.loads(_onboarding(server, cookie, csrf)[1])
        assert body["fresh"] is False and body["steps"] == {"model": False, "telegram": False, "approval": True}
        assert body["mode"] == "medium_up"  # 설정 파일이 있으면 기존 설치

        assert _onboarding(server, cookie, None)[0] == 403  # CSRF 머리글 없음
        assert _onboarding(server, cookie, "wrong")[0] == 403
        assert _onboarding(server, None, csrf)[0] == 401  # 세션 없음
        monkeypatch.setattr(server_mod, "is_loopback", lambda addr: False)
        assert _onboarding(server, cookie, csrf)[0] == 403  # 원격·LAN은 거부
    finally:
        server.stop()


def test_e1_guide_screens_steps_skip_and_no_secret_inputs():
    value, html, fetched = run_ui("""
      const calls = [];
      const hooks = { go: function (n) { calls.push(["go", n]); }, recheck: function () { calls.push(["recheck"]); },
                      openTelegram: function () { calls.push(["telegram"]); }, pickMode: function (m) { calls.push(["mode", m]); },
                      finish: function () { calls.push(["finish"]); } };
      const state = { fresh: true, mode: "high_only", steps: { model: false, telegram: true, approval: false } };
      const pages = [1, 2, 3, 4].map(function (n) { const box = document.createElement("section"); OhbubaGuide.render(box, n, state, hooks); return box; });
      function texts(b) { return walk(b, []).map(function (e) { return e._text; }); }
      function byClass(b, re) { return walk(b, []).filter(function (e) { return re.test(e.className); }); }
      function button(b, label) { return walk(b, []).filter(function (e) { return e.tagName === "BUTTON" && e._text === label; })[0]; }
      button(pages[0], "건너뛰기").click(); button(pages[0], "다시 확인").click();
      button(pages[1], "Telegram 연결 화면 열기").click(); button(pages[1], "다음").click();
      const modes = byClass(pages[2], /(^| )ui-option( |$)/);
      modes.forEach(function (c) { c.click(); });
      button(pages[3], "시작하기").click();
      done({ calls: calls, steps: pages.map(function (b) { const s = byClass(b, /ui-step/)[0]; return s ? s._text : ""; }),
             p1: texts(pages[0]), p2: texts(pages[1]), p3: texts(pages[2]), p4: texts(pages[3]),
             checked: modes.map(function (c) { return c.getAttribute("aria-checked"); }),
             inputs: pages.map(function (b) { return walk(b, []).filter(function (e) { return e.tagName === "INPUT" || e.tagName === "TEXTAREA"; }).length; }),
             show: [OhbubaGuide.startStep(null, true), OhbubaGuide.startStep(null, false), OhbubaGuide.startStep("done", true),
                    OhbubaGuide.startStep("open:2", false), OhbubaGuide.startStep("open:9", true), OhbubaGuide.startStep("x", true),
                    OhbubaGuide.startStep("open:2", true)] });
    """, ("guide.js",), with_fetch=True)
    assert html == [] and fetched == []  # 안내 화면 자체는 아무것도 보내지 않는다(누름은 hooks로만)
    assert value["steps"] == ["1 / 3", "2 / 3", "3 / 3", ""]
    assert value["inputs"] == [0, 0, 0, 0]  # 토큰·키·인증 값을 묻는 입력칸이 없다
    assert "선택 안 됨" in value["p1"] and "Grok 로그인(기본)" in "".join(value["p1"]) and "ohbuba login" in "".join(value["p1"])
    assert "설정됨" in value["p2"]  # 각 단계에 "설정됨"/"선택 안 됨"
    joined3 = "".join(value["p3"])
    assert "고위험만 확인" in joined3 and "중위험까지 확인" in joined3 and "자동 모드" in joined3 and "경고" in joined3
    assert value["checked"] == ["true", "false", "false"]  # 기본값(지금 기본값)이 골라져 있다
    assert value["calls"] == [["go", 2], ["recheck"], ["telegram"], ["go", 3], ["mode", "high_only"], ["mode", "medium_up"],
                              ["mode", "auto"], ["finish"]]
    assert "모델 연결" in value["p4"] and "Telegram 연결" in value["p4"] and "승인 방식" in value["p4"]
    assert value["p4"].count("선택 안 됨") == 2 and value["p4"].count("설정됨") == 1  # 건너뛴 단계는 "선택 안 됨"으로 남는다
    assert value["show"] == [1, 0, 0, 0, 0, 0, 2]  # 기존 설치(fresh 아님)에는 뜨지 않는다(끝내지 않은 안내도 재부팅 뒤 다시 뜨지 않는다). 새 설치에서만 이어 본다

    from test_ui_rework import APP_JS

    source = (STATIC_DIR / "guide.js").read_text(encoding="utf-8")
    assert "innerHTML" not in source and "password" not in source and "localStorage" not in source
    page = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    assert 'id="guide"' in page and page.index('src="/ui.js"') < page.index('src="/guide.js"') < page.index('src="/app.js"')
    pick = APP_JS.split("function guidePickMode", 1)[1].split("\n  }", 1)[0]
    assert '$("approval-level").onchange()' in pick  # 자동 모드는 기존 경고 화면(AUTO_WARNING 확인)을 그대로 거친다
    assert "/api/approvals/auto" not in pick and "setLevel(mode, true)" in pick
    tg = APP_JS.split("function guideTelegram", 1)[1].split("\n  }", 1)[0]
    assert 'currentGroup = "연결"' in tg and "tg-token" not in tg  # Telegram은 기존 3단계 화면으로만
    assert APP_JS.count('"ohbuba.onboarding"') >= 1 and "처음 실행 안내 다시 보기" in APP_JS
    assert "X-OhBuba-CSRF" in APP_JS.split("function loadGuide", 1)[1].split("\n  }", 1)[0]


# ------------------------------------------------------------------ 웹 화면 로그인 API
def test_web_login_api_is_local_only_csrf_protected_and_never_returns_tokens(ohbuba_home, monkeypatch):
    from ohbuba import auth

    class FakeLogin:
        def __init__(self):
            self.started = 0
            self.cancelled = 0

        def start(self):
            self.started += 1
            return "https://auth.x.ai/oauth2/auth?state=S"

        def cancel(self):
            self.cancelled += 1

        def status(self):
            return {"state": "waiting", "error": None}

    server = WebServer(WebAdapter(), port=0, clock=FakeClock())
    server.web_login = fake = FakeLogin()
    server.start()
    try:
        cookie = login(server.port)
        csrf = server.csrf_for(cookie)
        hdr = {"Content-Type": "application/json"}
        resp, _ = web_req(server.port, "POST", "/api/login/start", cookie=cookie, body={}, headers=hdr)
        assert resp.status == 403 and fake.started == 0  # CSRF 없음
        resp, raw = web_req(server.port, "POST", "/api/login/start", cookie=cookie, body={"csrf": csrf}, headers=hdr)
        assert resp.status == 200 and fake.started == 1
        assert json.loads(raw) == {"url": "https://auth.x.ai/oauth2/auth?state=S", "state": "waiting", "error": None}
        resp, _ = web_req(server.port, "POST", "/api/login/start", cookie=cookie, body={"csrf": csrf},
                          headers={**hdr, "X-Forwarded-For": "203.0.113.9"})
        assert resp.status == 403 and fake.started == 1  # 프록시·터널을 거친 요청은 이 컴퓨터가 아니다
        resp, raw = web_req(server.port, "GET", "/api/login/status", cookie=cookie, headers={"X-OhBuba-CSRF": csrf})
        assert resp.status == 200 and json.loads(raw)["state"] == "waiting"
        resp, _ = web_req(server.port, "GET", "/api/login/status", cookie=cookie)
        assert resp.status == 403  # CSRF 머리글 없음
        resp, _ = web_req(server.port, "POST", "/api/login/cancel", cookie=cookie, body={"csrf": csrf}, headers=hdr)
        assert resp.status == 200 and fake.cancelled == 1
        assert auth.load_token() is None
    finally:
        server.stop()
