"""2F-11: 웹 거부 감사 기록 상한, 화면의 반복 요청 멈춤, 측정 이벤트 4종.

임시 폴더와 가짜 시계만 쓴다. 실제 ~/.ohbuba/나 실제 대기(sleep)는 쓰지 않는다.
"""

from __future__ import annotations

import http.client
import json
from pathlib import Path

from fakes import FakeClock
from ohbuba.clock import SystemClock
from ohbuba.gateway.web.adapter import WebAdapter
from ohbuba.gateway.web.denial_log import DenialLog
from ohbuba.gateway.web.server import KNOWN_PATHS, WebServer
from ohbuba.observe import Observer
from ohbuba.safety.audit import AuditLog

STATIC = Path("src/ohbuba/gateway/web/static")


def _log(clock, **kw):
    rows: list[str] = []
    return DenialLog(rows.append, clock.monotonic, **kw), rows


def test_same_reason_is_written_once_per_window_then_summarised_and_other_reasons_stand_alone():
    clock = FakeClock()
    log, rows = _log(clock)
    for _ in range(100):
        log.record(401, "GET", "/api/state", "화면을 새로 고쳐 다시 여세요", KNOWN_PATHS)
    assert len(rows) == 1 and rows[0].startswith("401 GET /api/state")  # 첫 거부는 바로, 나머지는 센다
    log.record(403, "POST", "/api/config", "확인 값이 없거나 맞지 않습니다", KNOWN_PATHS)
    assert len(rows) == 2  # 다른 사유는 따로 한 행
    clock.advance(61)
    log.record(401, "GET", "/api/state", "화면을 새로 고쳐 다시 여세요", KNOWN_PATHS)
    summary = [r for r in rows if "같은 사유 99회 추가" in r]  # 100번 중 첫 번째를 뺀 99번
    assert len(summary) == 1 and len(rows) == 4  # 요약 1행 + 새 창의 첫 행
    log.record(401, "GET", "/api/state", "화면을 새로 고쳐 다시 여세요", KNOWN_PATHS)
    log.flush()  # 서버가 꺼질 때 남은 횟수를 적는다
    assert rows[-1].endswith("같은 사유 1회 추가")


def test_memory_stays_bounded_when_every_request_looks_different():
    clock = FakeClock()
    log, rows = _log(clock, max_keys=20)
    for i in range(1000):
        log.record(401, "GET", "/api/state", f"사유 {i}", KNOWN_PATHS)  # 서로 다른 사유만 계속 온다
    assert len(log._entries) <= 21  # 상한 + "기타" 사유 하나. 메모리가 더 늘지 않는다
    assert len(rows) == 21  # 사유 20개 + "기타 사유" 한 행. 나머지 980번은 센다
    clock.advance(3000)
    log.record(401, "GET", "/api/state", "한참 뒤", KNOWN_PATHS)
    assert len(log._entries) == 1  # 창이 끝난 사유는 정리된다
    assert any("기타 사유" in r and "같은 사유 979회 추가" in r for r in rows)


def test_rows_per_minute_are_capped_and_the_rest_is_merged_into_one_other_row():
    clock = FakeClock()
    log, rows = _log(clock, max_rows_per_min=30)
    for i in range(100):
        log.record(401, "GET", "/api/state", f"사유 {i}", KNOWN_PATHS)
    assert len(rows) == 30  # 이 분의 상한
    clock.advance(61)
    log.record(401, "GET", "/api/state", "다음 분", KNOWN_PATHS)
    assert [r for r in rows if r.startswith("기타 거부 70회")]  # 못 적은 70번이 한 행으로 남는다


def test_no_request_value_reaches_the_audit_row(tmp_path):
    audit = AuditLog(tmp_path / "a.db", "s", SystemClock())
    server = WebServer(WebAdapter(), port=0, audit=audit)
    server.start()
    secret_cookie, secret_path, secret_query = "COOKIE-SECRET-VALUE-123", "TOKEN-IN-PATH-456", "q=" + "x" * 3000 + "QUERYSECRET789"
    try:
        for path in (f"/{secret_path}", f"/api/{secret_path}/deep", f"/api/state?{secret_query}", "/api/state"):
            conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
            conn.request("GET", path, headers={"Host": f"127.0.0.1:{server.port}", "Cookie": f"ohbuba_session={secret_cookie}"})
            assert conn.getresponse().status == 401
            conn.close()
    finally:
        server.stop()
    text = json.dumps([dict(r) for r in audit.rows("denial")], ensure_ascii=False)
    for value in (secret_cookie, secret_path, "QUERYSECRET789", "x" * 50):
        assert value not in text
    assert "/api/state" in text and "기타 경로" in text  # 아는 경로는 그대로, 모르는 경로는 한 종류로 합친다
    assert len(audit.rows("denial")) <= 4  # 같은 사유는 한 번씩만(마지막 줄은 서버 종료 때 남은 횟수 요약)


def test_the_denial_itself_is_unchanged_and_the_first_one_is_written_immediately(tmp_path):
    audit = AuditLog(tmp_path / "a.db", "s", SystemClock())
    server = WebServer(WebAdapter(), port=0, audit=audit)
    server.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
        conn.request("GET", "/api/state", headers={"Host": "evil.example"})
        assert conn.getresponse().status == 403  # 거부 동작은 그대로
        conn.close()
        assert len(audit.rows("denial")) == 1  # 서버가 살아 있는 동안에도 첫 거부가 이미 있다
    finally:
        server.stop()


def test_the_page_stops_its_repeating_requests_after_a_401():
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    history = (STATIC / "history.js").read_text(encoding="utf-8")
    assert "if (window.OhbubaSessionOver) return new Promise(function () {});" in app  # api()가 더는 요청하지 않는다
    assert "window.OhbubaSessionOver = true" in app
    assert history.count("window.OhbubaSessionOver") == 2  # 기록 목록 요청도 멈춘다
    assert "ohbuba-session-ended" in history and "ohbuba-session-ended" in app  # 401은 app.js가 안내를 한 번 보인다


def test_the_four_measurement_events_leave_one_row_each_with_no_content(tmp_path):
    from ohbuba.commands import handle_command
    from ohbuba.models.repeat import NOTE, was_cut

    observer = Observer(tmp_path / "s.db", SystemClock())
    run_id = observer.start_run("s")

    class K:
        last_run_id = run_id

        def tidy(self):
            return "ok"

        def review(self):
            return "ok"

        ledger = None

    kernel = K()
    handle_command("/정리", kernel, observer, "telegram")
    handle_command("/검토", kernel, observer, "web")
    observer.note_event(run_id, "stream_guard_fired", "cuts=1")
    observer.note_event(run_id, "approval_timeout", "")
    rows = observer.rows("events")
    assert [r["kind"] for r in rows] == ["slash_compact", "slash_review", "stream_guard_fired", "approval_timeout"]
    assert [r["detail"] for r in rows] == ["telegram", "web", "cuts=1", ""]  # 번호·채널·횟수뿐, 내용 없음
    assert was_cut("앞 글\n\n" + NOTE) and not was_cut("보통 답")


def test_a_failing_event_write_never_breaks_the_command(tmp_path):
    from ohbuba.commands import handle_command

    observer = Observer(tmp_path / "s.db", SystemClock())
    lines: list[str] = []

    class Log:
        def write(self, text):
            lines.append(text)

        def flush(self):
            pass

    observer.log = Log()

    def boom(*a, **k):
        raise RuntimeError("디스크 가득")

    observer.record_event = boom

    class K:
        last_run_id = None

        def tidy(self):
            return "정리됨"

        ledger = None

    assert handle_command("/정리", K(), observer, "web") == "정리됨"  # 기록 실패는 삼키고 명령은 그대로
    assert len(lines) == 1 and "이벤트 기록 실패" in lines[0] and "디스크 가득" not in lines[0]
