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
global.document = { createElement: function (t) { return new El(t); }, createTextNode: function (t) { var e = new El("#text"); e.textContent = t; return e; } };
eval(fs.readFileSync(process.argv[process.argv.length - 1], "utf8"));
const UI = window.OhbubaUI;
function done(value) { process.stdout.write(JSON.stringify({ value: value, htmlSets: htmlSets })); }
"""
EVIL = '<script>alert(1)</script><a href="https://evil.example/">링크</a><img src=x onerror=alert(1)>'


def run_ui(code: str):
    """static/ui.js를 가짜 DOM에서 실행하고 done(값)으로 넘긴 결과와 innerHTML 계열 사용 기록을 돌려준다."""
    import shutil
    import subprocess

    import pytest

    node = shutil.which("node")
    if node is None:
        pytest.skip("미실시: node가 없어 화면 스크립트를 돌릴 수 없음(정적 확인만)")
    ui = STATIC_DIR / "ui.js"
    assert ui.is_file(), "static/ui.js가 없음"
    out = subprocess.run([node, "-e", DOM_STUB + code, "--", str(ui)], capture_output=True, text=True,
                         encoding="utf-8", timeout=60)
    assert out.returncode == 0, out.stderr
    result = json.loads(out.stdout)
    return result["value"], result["htmlSets"]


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
