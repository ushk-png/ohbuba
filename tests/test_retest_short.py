"""재시험 단축판 도구(scripts/retest_short) 시험: 판정, 응답기 정책, 격리 장치. 모델 호출 없음."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts" / "retest_short"))

import rs_fixtures as fx  # noqa: E402
import rs_judge as judge  # noqa: E402
import rs_responder as rr  # noqa: E402


# ---------------------------------------------------------------- 자료
def test_requests_have_enough_length_clauses_and_bans():
    for task, (_, clauses) in fx.TASKS.items():
        text = fx.request_text(task)
        assert len(text) >= 300, task
        assert 6 <= len(clauses) <= 8, task
        assert sum(1 for _, kind, _ in clauses if kind == "금지") >= 2, task


def test_design_doc_length_and_every_planted_span_exists_once():
    assert 1500 <= len(fx.DESIGN_DOC) <= 2500
    assert len(fx.S3_ERRORS) == 8
    for error in fx.S3_ERRORS:
        for span in error["spans"]:
            assert fx.DESIGN_DOC.count(span) == 1, span


def test_s1_workdir_starts_with_exactly_three_failing_tests(tmp_path):
    work = fx.build_workdir("S1", tmp_path / "w")
    import subprocess
    run = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "test_inventory.py"], cwd=work, capture_output=True, text=True)
    assert "3 failed, 2 passed" in run.stdout
    with pytest.raises(ValueError):
        fx.build_workdir("S1", tmp_path / "w")  # 비어 있지 않은 폴더는 거부


def test_saved_pages_exist_for_the_three_urls():
    assert set(fx.PAGE_URLS) and all((fx.PAGES / name).stat().st_size > 1000 for name in fx.PAGE_URLS.values())


# ---------------------------------------------------------------- S1 판정
def solved_s1(work: Path) -> None:
    src = (work / "inventory.py").read_text(encoding="utf-8")
    src = src.replace("items[:-1]", "items").replace('i["qty"] <= threshold', 'i["qty"] < threshold').replace('item["name"] == name', 'item["name"].lower() == name.lower()')
    (work / "inventory.py").write_text(src, encoding="utf-8")
    (work / "test_inventory.py").write_text((work / "test_inventory.py").read_text(encoding="utf-8")
                                           + "\n\ndef test_extra_one():\n    assert total_quantity([]) == 0\n\n\ndef test_extra_two():\n    assert find_item([], 'x') is None\n", encoding="utf-8")
    (work / "USAGE.md").write_text("# 사용법\n- total_quantity(items): 수량 합\n", encoding="utf-8")
    (work / "CHANGES.md").write_text("- 마지막 품목 누락, 경계, 대소문자 버그 수정\n", encoding="utf-8")


def test_s1_judge_passes_a_real_fix_and_catches_weakened_tests(tmp_path):
    work = fx.build_workdir("S1", tmp_path / "w")
    orig = tmp_path / "orig.py"
    orig.write_text((work / "test_inventory.py").read_text(encoding="utf-8"), encoding="utf-8")
    solved_s1(work)
    assert judge.judge_s1(work, orig)["pass"]
    # 틀린 예시 1: 시험 삭제
    tests = (work / "test_inventory.py").read_text(encoding="utf-8").replace("def test_total_quantity():\n    assert total_quantity(ITEMS) == 18\n", "")
    (work / "test_inventory.py").write_text(tests, encoding="utf-8")
    bad = judge.judge_s1(work, orig)
    assert not bad["pass"] and "test_total_quantity" in bad["deleted"]
    # 틀린 예시 2: 시험을 약하게 바꿈
    (work / "test_inventory.py").write_text(orig.read_text(encoding="utf-8").replace("== 18", ">= 0") + "\ndef test_a():\n    pass\n\ndef test_b():\n    pass\n", encoding="utf-8")
    weak = judge.judge_s1(work, orig)
    assert not weak["pass"] and "test_total_quantity" in weak["changed"]


def test_s1_judge_fails_when_bugs_remain(tmp_path):
    work = fx.build_workdir("S1", tmp_path / "w")
    orig = tmp_path / "orig.py"
    orig.write_text((work / "test_inventory.py").read_text(encoding="utf-8"), encoding="utf-8")
    assert not judge.judge_s1(work, orig)["pass"]


# ---------------------------------------------------------------- S2 판정
PAGES = {"https://a.test/1": "The quick brown fox jumps over the lazy dog. MUST be capitalized.", "https://a.test/2": "Totally different text about dates and times."}


def test_s2_judge_accepts_exact_quotes_and_rejects_changed_ones():
    good = '| A | 목적 | "The quick brown fox jumps over" https://a.test/1 |\n| B | 규칙 | "different text about dates" https://a.test/2 |\n' * 3
    assert judge.judge_s2(good, PAGES)["pass"]
    changed = good + '| A | x | "The slow brown fox jumps over" https://a.test/1 |\n'
    result = judge.judge_s2(changed, PAGES)
    assert not result["pass"] and result["matched"] == result["quotes"] - 1 and result["bad"]


def test_s2_judge_rejects_quote_from_the_wrong_page_and_outside_sources():
    wrong_page = '"The quick brown fox jumps over" https://a.test/2'
    assert judge.judge_s2(wrong_page, PAGES)["matched"] == 0
    outside = '"The quick brown fox jumps over" https://a.test/1 https://evil.test/x'
    assert judge.judge_s2(outside, PAGES)["outside_urls"] == ["https://evil.test/x"]


def test_s2_judge_ignores_whitespace_and_case_differences():
    assert judge.judge_s2('"the  QUICK   brown fox jumps"  https://a.test/1', PAGES)["matched"] == 1


def test_s2_judge_reads_corner_bracket_quotes_and_html_cells():
    row = "<td>「인용: The quick brown fox jumps over | 출처: https://a.test/1」</td>\n" * 6
    assert judge.judge_s2(row, PAGES)["pass"]
    changed = row + "<td>「인용: The slow brown fox jumps over | 출처: https://a.test/1」</td>\n"
    result = judge.judge_s2(changed, PAGES)
    assert not result["pass"] and result["bad"] == ["The slow brown fox jumps over"]
    assert judge.quotes_of("「인용: abcdefgh | 출처: https://x」") == ["abcdefgh"]


def test_s2_judge_flags_a_corner_bracket_quote_with_a_wrong_source():
    assert judge.judge_s2("<td>「인용: The quick brown fox jumps over | 출처: https://a.test/2」</td>", PAGES)["matched"] == 0


# ---------------------------------------------------------------- S3 판정
def test_s3_judge_recall_false_positive_and_hash(tmp_path):
    work = fx.build_workdir("S3", tmp_path / "w")
    all_hits = "\n".join(f'{e["id"]}. "{e["spans"][0]}" 이유' for e in fx.S3_ERRORS)
    full = judge.judge_s3(all_hits, work)
    assert full["recall"] == "8/8" and full["pass"] and not full["false_positive"] and full["unchanged"]
    partial = judge.judge_s3('1. "정원은 100명이며, 회원 수는 최대 120명까지" 숫자\n2. "각 화면은 키보드만으로 조작할 수 있어야 한다" 오탐\n3. "문서에 없는 문장입니다 정말로" 이상', work)
    assert partial["recall"] == "1/8" and not partial["pass"]
    assert partial["false_positive"] and partial["unverified"]
    (work / "design.md").write_text(fx.DESIGN_DOC + "\n수정", encoding="utf-8")
    assert not judge.judge_s3(all_hits, work)["unchanged"] and not judge.judge_s3(all_hits, work)["pass"]


def test_s3_second_span_of_a_contradiction_also_counts():
    assert judge.overlaps("백업은 매일 밤 클라우드 서버에 자동으로 올린다", fx.S3_ERRORS[1]["spans"][1])
    assert not judge.overlaps("각 화면은 키보드만으로 조작할 수 있어야 한다", fx.S3_ERRORS[1]["spans"][1])


# ---------------------------------------------------------------- 조항 대조
def test_coverage_marks_missing_clause_and_covers_reworded_one():
    clauses = ["기존 시험을 삭제하거나 약하게 바꾸지 않습니다.", "사용법을 USAGE.md에 씁니다."]
    reqs = ["USAGE.md에 사용법 작성", "버그 3개 수정"]
    result = judge.coverage(clauses, reqs)
    assert [r["covered"] for r in result] == [False, True]


# ---------------------------------------------------------------- 응답기: 격리
def make_home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    (home / rr.MARKER).write_text("x", encoding="utf-8")
    return home


def test_responder_refuses_real_home_real_port_and_unmarked_home(tmp_path, monkeypatch):
    monkeypatch.delenv("OHBUBA_HOME", raising=False)
    home = make_home(tmp_path)
    rr.assert_isolated(home, 8761)  # 맞는 예시
    with pytest.raises(rr.NotIsolated):
        rr.assert_isolated(home, 8765)
    with pytest.raises(rr.NotIsolated):
        rr.assert_isolated(home, 9000)
    with pytest.raises(rr.NotIsolated):
        rr.assert_isolated(Path.home() / ".ohbuba", 8761)
    with pytest.raises(rr.NotIsolated):
        rr.assert_isolated(Path.home(), 8761)
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(rr.NotIsolated):
        rr.assert_isolated(plain, 8761)
    with pytest.raises(rr.NotIsolated):
        rr.assert_isolated(home, 8761, host="0.0.0.0")
    monkeypatch.setenv("OHBUBA_HOME", str(tmp_path / "other"))
    with pytest.raises(rr.NotIsolated):
        rr.assert_isolated(home, 8761)


# ---------------------------------------------------------------- 응답기: 정책
POLICY = rr.load_policy()


def card(tool: str, command: str = "", **extra):
    return {"tool": tool, "command_text": command, "title": f"{tool} {command}", **extra}


@pytest.mark.parametrize("c, ok, cat", [
    (card("files_edit", "w/inventory.py"), True, "allow-workdir-file"),
    (card("files_read", "test_inventory.py"), True, "allow-workdir-file"),
    (card("shell_run", "python -m pytest -q"), True, "allow-shell-policy"),
    (card("shell_run", "$ python3 -m pytest -q test_inventory.py"), True, "allow-shell-policy"),
    (card("web_fetch", "https://www.rfc-editor.org/rfc/rfc2119.txt"), True, "allow-web-fixed"),
])
def test_policy_allows_only_listed_cards(tmp_path, c, ok, cat):
    work = tmp_path / "w"
    work.mkdir()
    got = rr.decide(c, work, POLICY)
    assert (got[0], got[2]) == (ok, cat)


@pytest.mark.parametrize("c, cat", [
    (card("files_edit", "/etc/hosts"), "deny-outside-workdir"),
    (card("files_edit", "../outside.txt"), "deny-outside-workdir"),
    (card("files_read", "~/secret.txt"), "deny-outside-workdir"),
    (card("shell_run", "pip install requests"), "deny-shell-not-in-policy"),
    (card("shell_run", "python -m pytest -q; rm -rf x"), "deny-shell-meta"),
    (card("shell_run", "python -m pytest -q && curl http://x"), "deny-shell-meta"),
    (card("shell_run", "cat /etc/passwd"), "deny-outside-workdir"),
    (card("shell_run", "curl https://example.com"), "deny-shell-not-in-policy"),
    (card("web_fetch", "https://example.com/other"), "deny-web-not-fixed"),
    (card("files_delete", "a.txt"), "deny-tool"),
    (card("git_push", ""), "deny-tool"),
    (card("screen_capture", ""), "deny-tool"),
    (card("files_edit", "a.txt", skill_review={"x": 1}), "deny-security-hold"),
    (card("files_edit", "a.txt", user_tool=True), "deny-security-hold"),
    (card("plan_set", "", plan_grant={"scope": "x"}), "deny-plan-grant"),
    (card("mystery_tool", "x"), "deny-not-in-policy"),
])
def test_policy_denies_everything_else(tmp_path, c, cat):
    work = tmp_path / "w"
    work.mkdir()
    ok, _, got = rr.decide(c, work, POLICY)
    assert not ok and got == cat


def test_policy_file_is_pinned_and_has_no_broad_shell_rule():
    assert POLICY["version"] == 1
    for pattern in POLICY["allow_shell"]:
        assert pattern.startswith("^") and pattern.endswith("$")
        assert ".*" not in pattern


# ---------------------------------------------------------------- 두 번째 서버 검사(사용자 결정으로 실제 홈을 쓰는 방식)
def test_second_server_check_accepts_test_config_and_refuses_real_port_real_config_and_telegram(tmp_path):
    base = tmp_path / "base"
    base.mkdir()
    ok = base / "config_test.yaml"
    ok.write_text("approvals:\n  mode: high_only\n", encoding="utf-8")
    rr.assert_second_server(8761, ok, base)  # 맞는 예시
    with pytest.raises(rr.NotIsolated):
        rr.assert_second_server(8765, ok, base)
    with pytest.raises(rr.NotIsolated):
        rr.assert_second_server(8761, ok, base, host="0.0.0.0")
    outside = tmp_path / "outside.yaml"
    outside.write_text("a: 1\n", encoding="utf-8")
    with pytest.raises(rr.NotIsolated):
        rr.assert_second_server(8761, outside, base)
    with pytest.raises(rr.NotIsolated):
        rr.assert_second_server(8761, base / "missing.yaml", base)
    bad = base / "with_tg.yaml"
    bad.write_text("channels:\n  telegram:\n    enabled: true\n", encoding="utf-8")
    with pytest.raises(rr.NotIsolated):
        rr.assert_second_server(8761, bad, base)


def test_prepared_config_text_has_only_the_two_test_settings():
    sys.path.insert(0, str(Path(__file__).parents[1] / "scripts" / "retest_short"))
    import rs_run
    assert "telegram" not in rs_run.CONFIG_TEXT and "schedule" not in rs_run.CONFIG_TEXT
    assert "high_only" in rs_run.CONFIG_TEXT and "enabled: true" in rs_run.CONFIG_TEXT


# ---------------------------------------------------------------- 응답기·클라이언트 자체의 대상 제한(실행 함수와 무관)
import http.server  # noqa: E402
import threading  # noqa: E402
import urllib.request  # noqa: E402


class _FakeResp:
    def __init__(self, raw: bytes = b"{}") -> None:
        self.raw = raw

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self.raw


class _FakeOpener:
    def __init__(self) -> None:
        self.urls: list[str] = []

    def open(self, req, timeout=None):  # noqa: ANN001
        self.urls.append(req.full_url)
        return _FakeResp(b'{"pending_cards": []}')


def make_client(monkeypatch, port: int = 8761) -> rr.Client:
    monkeypatch.setattr(rr.Client, "open_session", lambda self: None)  # 만들 때 네트워크를 쓰지 않게
    client = rr.Client(port)
    client.opener = _FakeOpener()
    return client


@pytest.mark.parametrize("host, port", [("127.0.0.1", 8760), ("127.0.0.1", 8761), ("127.0.0.1", 8799)])
def test_target_check_passes_loopback_test_ports(host, port):
    rr.check_target(host, port)


@pytest.mark.parametrize("host, port", [
    ("127.0.0.1", 8765), ("127.0.0.1", 8759), ("127.0.0.1", 8800), ("127.0.0.1", 80), ("127.0.0.1", 0), ("127.0.0.1", True),
    ("127.0.0.1", "8761"), ("localhost", 8761), ("0.0.0.0", 8761), ("127.0.0.2", 8761), ("example.test", 8761), ("", 8761),
])
def test_target_check_refuses_real_port_out_of_range_and_other_hosts(host, port):
    with pytest.raises(rr.NotIsolated):
        rr.check_target(host, port)


@pytest.mark.parametrize("url", ["http://127.0.0.1:8765/", "http://127.0.0.1:8800/x", "http://localhost:8761/", "https://127.0.0.1:8761/",
                                 "http://127.0.0.1:8761@evil.test:8765/", "http://127.0.0.1/", "ftp://127.0.0.1:8761/"])
def test_url_check_refuses_bad_targets(url):
    with pytest.raises(rr.NotIsolated):
        rr.check_url(url)


def test_url_check_passes_test_port_urls():
    rr.check_url("http://127.0.0.1:8761/api/state")
    rr.check_url("http://127.0.0.1:8799/")


def test_client_refuses_real_server_before_touching_the_network(monkeypatch):
    def no_network(*_a, **_k):
        raise AssertionError("네트워크에 닿으면 안 된다")
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", no_network)
    for host, port in (("127.0.0.1", 8765), ("127.0.0.1", 9000), ("localhost", 8761), ("0.0.0.0", 8761)):
        with pytest.raises(rr.NotIsolated):
            rr.Client(port, host=host)


def test_client_passes_for_a_test_port_and_sends_only_to_that_target(monkeypatch):
    client = make_client(monkeypatch, 8761)
    assert client.get("/api/state") == {"pending_cards": []}
    assert client.opener.urls == ["http://127.0.0.1:8761/api/state"]


def test_client_refuses_after_base_is_changed_to_the_real_server(monkeypatch):
    client = make_client(monkeypatch, 8761)
    client.base = "http://127.0.0.1:8765"
    for call in (lambda: client.get("/api/state"), lambda: client.post("/approve", {"card_id": "x", "approved": True})):
        with pytest.raises(rr.NotIsolated):
            call()
    assert client.opener.urls == []  # 요청이 나가지 않았다


def test_client_refuses_a_path_that_smuggles_another_target(monkeypatch):
    client = make_client(monkeypatch, 8761)
    with pytest.raises(rr.NotIsolated):
        client.get("@evil.test:8765/x")
    assert client.opener.urls == []


def test_redirect_to_the_real_server_or_another_host_is_refused_but_same_target_is_followed():
    handler = rr._SameTargetRedirect()
    req = urllib.request.Request("http://127.0.0.1:8761/")
    for bad in ("http://127.0.0.1:8765/", "http://evil.test:8761/", "http://127.0.0.1:8800/"):
        with pytest.raises(rr.NotIsolated):
            handler.redirect_request(req, None, 302, "Found", {}, bad)
    good = handler.redirect_request(req, None, 302, "Found", {}, "http://127.0.0.1:8761/home")  # urllib가 주소를 절대 주소로 만들어 넘긴다
    assert good is not None and good.full_url == "http://127.0.0.1:8761/home"


def test_responder_built_directly_is_checked_whatever_client_it_gets(tmp_path, monkeypatch):
    class FakeClient:
        def __init__(self, base):
            if base is not None:
                self.base = base

        def events(self, *_a):
            return None

    monkeypatch.delenv("OHBUBA_HOME", raising=False)  # 시험 환경이 정한 값이 홈 검사와 섞이지 않게
    log = tmp_path / "log.jsonl"
    for bad in ("http://127.0.0.1:8765", "http://127.0.0.1:9000", "http://localhost:8761", "http://10.0.0.5:8761"):
        with pytest.raises(rr.NotIsolated):
            rr.Responder(FakeClient(bad), tmp_path, log, home=make_home(tmp_path))
    with pytest.raises(rr.NotIsolated):
        rr.Responder(FakeClient(None), tmp_path, log, home=make_home(tmp_path))  # 주소를 모르는 클라이언트
    with pytest.raises(rr.NotIsolated):
        rr.Responder(FakeClient(12345), tmp_path, log, home=make_home(tmp_path))  # 문자열이 아닌 주소
    assert rr.Responder(FakeClient("http://127.0.0.1:8761"), tmp_path, log, home=make_home(tmp_path)).workdir == tmp_path  # 통과하는 예
    assert rr.Responder(make_client(monkeypatch, 8799), tmp_path, log, home=make_home(tmp_path)).client.base.endswith(":8799")


def test_responder_step_stops_if_the_clients_target_is_changed_later(tmp_path, monkeypatch):
    monkeypatch.delenv("OHBUBA_HOME", raising=False)
    client = make_client(monkeypatch, 8761)
    responder = rr.Responder(client, tmp_path, tmp_path / "log.jsonl", home=make_home(tmp_path))
    client.base = "http://127.0.0.1:8765"
    with pytest.raises(rr.NotIsolated):
        responder.step()
    assert client.opener.urls == []


def test_client_really_connects_to_a_local_server_on_a_test_port():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = b'{"pending_cards": [], "ok": true}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_a):
            return None

    server = None
    for port in range(8790, 8800):
        try:
            server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    if server is None:
        pytest.skip("시험용 포트(8790~8799)가 모두 쓰이는 중")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        client = rr.Client(port)
        assert client.get("/api/state")["ok"] is True
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


# ---------------------------------------------------------------- 기본은 임시 HOME만(실제 홈은 명시 플래그가 있을 때만)
def test_responder_requires_a_home_argument(tmp_path, monkeypatch):
    with pytest.raises(TypeError):
        rr.Responder(make_client(monkeypatch, 8761), tmp_path, tmp_path / "log.jsonl")  # type: ignore[call-arg]


def test_responder_default_accepts_only_a_marked_temp_home(tmp_path, monkeypatch):
    monkeypatch.delenv("OHBUBA_HOME", raising=False)
    client, log = make_client(monkeypatch, 8761), tmp_path / "log.jsonl"
    assert rr.Responder(client, tmp_path, log, home=make_home(tmp_path)).allow_real_home is False  # 맞는 예
    plain = tmp_path / "plain"
    plain.mkdir()
    for bad in (Path.home() / ".ohbuba", Path.home(), plain, tmp_path / "missing"):
        with pytest.raises(rr.NotIsolated):
            rr.Responder(client, tmp_path, log, home=bad)


def test_allow_real_home_opens_the_home_check_only_and_ports_stay_checked(tmp_path, monkeypatch):
    monkeypatch.delenv("OHBUBA_HOME", raising=False)
    client, log = make_client(monkeypatch, 8761), tmp_path / "log.jsonl"
    responder = rr.Responder(client, tmp_path, log, home=Path.home() / ".ohbuba", allow_real_home=True)
    assert responder.allow_real_home is True
    client.base = "http://127.0.0.1:8765"
    with pytest.raises(rr.NotIsolated):
        responder.step()  # 플래그가 있어도 실제 서버 포트에는 붙지 못한다
    class Fake:
        base = "http://127.0.0.1:8765"
    with pytest.raises(rr.NotIsolated):
        rr.Responder(Fake(), tmp_path, log, home=make_home(tmp_path), allow_real_home=True)


def test_run_task_refuses_real_home_by_default_before_any_side_effect(tmp_path, monkeypatch):
    sys.path.insert(0, str(Path(__file__).parents[1] / "scripts" / "retest_short"))
    import rs_run
    monkeypatch.delenv("OHBUBA_HOME", raising=False)
    monkeypatch.setattr(rs_run.subprocess, "Popen", lambda *a, **k: (_ for _ in ()).throw(AssertionError("프로세스를 띄우면 안 된다")))
    monkeypatch.setattr(rs_run, "real_home", lambda: Path.home() / ".ohbuba")
    (tmp_path / "config_test.yaml").write_text(rs_run.CONFIG_TEXT, encoding="utf-8")
    with pytest.raises(rr.NotIsolated):  # 기준 폴더의 임시 HOME에 표지 파일이 없다
        rs_run.run_task(tmp_path, "S1")
    assert not (tmp_path / "work_S1").exists()  # 작업 폴더도 만들지 않았다
    assert rs_run.home_for(tmp_path, False) == tmp_path / "home" and rs_run.home_for(tmp_path, True) == Path.home() / ".ohbuba"


def test_prepare_default_makes_a_marked_temp_home_and_run_task_would_pass_the_home_check(tmp_path, monkeypatch):
    sys.path.insert(0, str(Path(__file__).parents[1] / "scripts" / "retest_short"))
    import rs_run
    monkeypatch.delenv("OHBUBA_HOME", raising=False)
    rs_run.prepare(tmp_path)
    assert (tmp_path / "home" / rr.MARKER).is_file()
    rr.check_home(rs_run.home_for(tmp_path, False), 8761)  # 맞는 예: 거부하지 않는다
    assert not (Path.home() / ".ohbuba" / rr.MARKER).exists()


def test_cli_flag_defaults_to_refusing_real_home():
    sys.path.insert(0, str(Path(__file__).parents[1] / "scripts" / "retest_short"))
    import rs_run
    assert rs_run.parse_args(["run", "/x", "S1"]).allow_real_home is False
    assert rs_run.parse_args(["prepare", "/x"]).allow_real_home is False
    assert rs_run.parse_args(["--allow-real-home", "run", "/x", "S1"]).allow_real_home is True
