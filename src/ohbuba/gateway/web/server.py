"""웹 화면 HTTP 서버(표준 라이브러리). 접속 보안은 모든 요청에서 같은 순서로 검사한다.

1) Host 허용 목록(이름 재바인딩 방어)  2) 토큰 → 쿠키(HttpOnly, SameSite=Strict)  3) POST는 같은 출처 Origin과 쿠키.
연결 설정은 127.0.0.1에서 온 요청만 허용한다. 서버에서 화면으로는 SSE 하나, 화면에서 서버로는 POST를 쓴다.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import socket
import threading
from collections.abc import Callable
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from ohbuba import folders, provider_select, telegram_lock
from ohbuba.attachments.names import clean_name, extension
from ohbuba.attachments.store import BLOCKED_EXT
from ohbuba.clock import Clock, SystemClock
from ohbuba.connect_flow import LAN_DENIED, ConnectError, ConnectFlow, FlowResult
from ohbuba.errors import OhbubaError
from ohbuba.fileio import write_private
from ohbuba.gateway.web.adapter import WebAdapter
from ohbuba.gateway.web.denial_log import DenialLog
from ohbuba.models import claude_cli
from ohbuba.safety import portshare
from ohbuba.safety.audit import AuditLog
from ohbuba.safety.paths import short_home
from ohbuba.safety.scope import register_server_port, unregister_server_port
from ohbuba.safety.secrets import add_known, forget_known

COOKIE = "ohbuba_session"
MAX_BODY = 1_000_000
MAX_TEXT = 100_000
CHUNK = 64 * 1024
MAX_PERSISTED = 20
MAX_CSRF = 2 * MAX_PERSISTED  # 이번 실행의 쿠키(20)와 해시로 이어진 쿠키(20)만큼
REMOTE_IDLE_SEC = 12 * 3600  # 다른 기기(원격) 세션은 이만큼 요청이 없으면 끝난다(점검 A S6). 이 컴퓨터 세션은 끝나지 않는다
SEEN_WRITE_SEC = 60  # 원격 세션의 마지막 사용 시각을 파일에 다시 쓰는 최소 간격(요청마다 파일을 쓰지 않게)
MAX_FAILS = 1000  # 실패 횟수를 기억하는 접속 주소 수. 넘으면 가장 오래된 것부터 버린다
FAIL_TTL_SEC = 600  # 마지막 실패 뒤 이만큼 지나면 그 주소의 실패 횟수는 없던 것으로 한다
BLOCK_AFTER = 5
BLOCK_SEC = 60
MAX_BLOCKED = 1000  # 차단 표에 두는 주소 수. 넘으면 가장 오래된 것을 버리되, 그 주소가 풀리지 않게 넘침 차단을 건다(2F-5 E8)
PORT_TRIES = 20
STATIC = {"/": ("index.html", "text/html; charset=utf-8"), "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/app.css": ("app.css", "text/css; charset=utf-8"), "/history.js": ("history.js", "text/javascript; charset=utf-8"),
          "/home.js": ("home.js", "text/javascript; charset=utf-8"),
          "/toolsview.js": ("toolsview.js", "text/javascript; charset=utf-8"),
          "/appsview.js": ("appsview.js", "text/javascript; charset=utf-8"),
          "/improveview.js": ("improveview.js", "text/javascript; charset=utf-8"),
          "/compareview.js": ("compareview.js", "text/javascript; charset=utf-8"),
          "/panelview.js": ("panelview.js", "text/javascript; charset=utf-8"),
          "/guide.js": ("guide.js", "text/javascript; charset=utf-8"),
          "/ui.js": ("ui.js", "text/javascript; charset=utf-8"),
          "/workbench.js": ("workbench.js", "text/javascript; charset=utf-8"),
          "/workcard_logic.js": ("workcard_logic.js", "text/javascript; charset=utf-8"),
          "/fonts/PretendardVariable.woff2": ("fonts/PretendardVariable.woff2", "font/woff2"),
          "/steplabel.js": ("steplabel.js", "text/javascript; charset=utf-8")}
KNOWN_PATHS = frozenset(STATIC) | {"/events"}  # 거부 기록에 경로를 그대로 남기는 곳(그 밖은 "기타 경로")
FORWARD_HEADERS = ("X-Forwarded-For", "X-Real-IP", "Forwarded")  # 있으면 이 컴퓨터가 아니라 다른 기기로 본다(점검 A S4)
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; font-src 'self'; "
       "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")


def _hostname_addresses(limit: float = 1.0) -> list[str]:
    """호스트 이름으로 얻는 주소. 이름 조회가 오래 걸리는 네트워크(일부 맥)에서 화면이 멈추지 않게 시간을 제한한다."""
    result: list[str] = []

    def lookup() -> None:
        try:
            result.extend(socket.gethostbyname_ex(socket.gethostname())[2])
        except OSError:
            pass

    worker = threading.Thread(target=lookup, daemon=True)
    worker.start()
    worker.join(limit)
    return list(result)


def lan_addresses() -> list[str]:
    """이 컴퓨터의 LAN 주소(--lan일 때 Host 허용 목록과 안내 주소에 쓴다). 실패하면 빈 목록."""
    found: set[str] = set()
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # 패킷은 나가지 않는다(경로 선택만)
            found.add(s.getsockname()[0])
    except OSError:
        pass
    found.update(_hostname_addresses())
    return sorted(a for a in found if not a.startswith("127."))


def same_secret(given: str, expected: str) -> bool:
    """상수 시간 비교. 둘 다 UTF-8 바이트로 바꿔 비교한다(비ASCII 문자열에서 TypeError로 연결이 끊기지 않게)."""
    return secrets.compare_digest(given.encode("utf-8", "replace"), expected.encode("utf-8", "replace"))


def is_loopback(address: str) -> bool:
    return address in ("127.0.0.1", "::1") or address.startswith("127.") or address == "::ffff:127.0.0.1"


def _idle_expired(seen: float | None, now: float) -> bool:
    """원격 세션(마지막 사용 시각이 있음)이 REMOTE_IDLE_SEC 넘게 쓰이지 않았는가. 이 컴퓨터 세션(None)은 끝나지 않는다."""
    return seen is not None and now - seen > REMOTE_IDLE_SEC


class _Httpd(ThreadingHTTPServer):
    # Windows에서는 SO_REUSEADDR이 이미 쓰이는 포트에도 또 묶이게 해서 "다음 빈 포트" 선택이 깨진다.
    allow_reuse_address = os.name != "nt"
    daemon_threads = True


class WebServer:
    def __init__(self, adapter: WebAdapter, *, host: str = "127.0.0.1", port: int = 8765, lan: bool = False,
                 clock: Clock | None = None, audit: AuditLog | None = None,
                 extra_hosts: tuple[str, ...] = (), session_id: str = "", session_file: Path | None = None,
                 login_file: Path | None = None) -> None:
        self.adapter = adapter
        self.lan = lan
        self.host = "0.0.0.0" if lan and host == "127.0.0.1" else host
        self._want_port = port
        self.port = 0
        self.session_id = session_id
        self._clock = clock or SystemClock()
        self._audit = audit
        self.token = secrets.token_urlsafe(32)  # 256비트, 시작할 때마다 새로 만든다
        add_known(self.token)  # 로그·도구 출력·화면에 섞여도 가려지게(2F-1 A7)
        self._token_used = False
        self._spent: dict[str, str] = {}  # 더 쓸 수 없는 토큰의 해시 → "used"(이미 씀) 또는 "replaced"(새 주소로 바뀜)
        # 쿠키 값 → 마지막 사용 시각(원격) 또는 None(이 컴퓨터, 만료 없음). 쓴 순서(가장 최근에 쓴 것이 맨 뒤). 상한을 넘으면 앞에서부터 밀어낸다
        self._sessions: dict[str, float | None] = {}
        # 개발 실행·서비스에서는 재시작해도 이미 로그인한 브라우저가 이어지게 쿠키의 해시만 파일에 둔다(원본 값은 저장하지 않는다)
        self._session_file = session_file
        self._login_file = login_file
        self._persisted: dict[str, float | None] = self._load_hashes()  # 해시 → 마지막 사용 시각(원격) 또는 None
        self._restored: dict[str, str] = {}  # 해시로 이어진 쿠키(해시 → 값). 가림 목록을 맞추는 데만 쓴다
        self._masked: set[str] = set()  # 가림 목록에 올려 둔 쿠키 값
        self._csrf: dict[str, str] = {}
        self.web_login: Any = None  # 웹 화면에서 하는 xAI 로그인(auth.WebLogin). 처음 누를 때 만든다
        self.claude_login: Any = None  # Claude 로그인(claude_cli.ClaudeWebLogin)
        self._fails: dict[str, tuple[int, float]] = {}  # 주소 → (연속 실패 수, 마지막 실패 시각). 오래된 것이 앞
        self._blocked: dict[str, float] = {}  # 주소 → 차단이 풀리는 시각. 차단 시간이 모두 같아 앞쪽이 먼저 풀린다
        self._overflow_until = 0.0  # 차단 표가 상한을 넘어 차단 중인 주소를 버렸을 때, 그 주소가 풀릴 시각까지 모든 주소를 막는다
        self._lock = threading.Lock()
        self._denials = DenialLog(self._record, self._clock.monotonic)
        self._extra_hosts = extra_hosts
        self.lan_ips = lan_addresses() if lan else []
        self.closing = threading.Event()
        self._httpd: _Httpd | None = None
        self._thread: threading.Thread | None = None
        self._port_entry: Path | None = None  # 공유 폴더에 쓴 이 서버의 포트 항목(2F-28)
        self.connect_flow = ConnectFlow(clock=self._clock)
        self.connect_flow.ctx.api_factory = self._connect_api
        self.telegram_runtime: Any = None
        self.live_appliers: dict[str, Any] = {}  # 설정 저장 뒤 실행 중인 서버에 바로 넣는 함수(config_apply)
        self.settings_audit: Callable[..., Any] | None = None  # 설정 변경을 감사 기록에 남기는 함수(run.py가 연결한다)
        self._settings_changes: Any = None
        self.config_path: Any = None
        self.started_at = 0.0
        self.connect_flow.on_change = self._telegram_changed

    def allow_remote_rules(self) -> bool:
        """설정 approvals.remote.allow_rule_creation(기본 꺼짐): 원격에서 누른 규칙 버튼을 받는가."""
        try:
            from ohbuba.config import load_config
            return bool(((load_config(self.config_path).raw.get("approvals") or {}).get("remote") or {}).get("allow_rule_creation"))
        except Exception:
            return False

    # ------------------------------------------------------------ 시작과 종료
    def start(self) -> None:
        handler = _make_handler(self)
        last: OSError | None = None
        for offset in range(PORT_TRIES if self._want_port else 1):  # 이미 쓰이면 다음 빈 포트
            try:
                self._httpd = _Httpd((self.host, self._want_port + offset), handler)
                break
            except OSError as exc:
                last = exc
        if self._httpd is None:
            raise last or OSError("포트를 열 수 없습니다")
        self._httpd.daemon_threads = True
        self.port = self._httpd.server_address[1]
        register_server_port(self, self.port)  # 관문이 이 포트만 OhBuba 서버로 보고 막는다(2F-26)
        from ohbuba.config import ohbuba_home
        home = ohbuba_home()
        portshare.prune_stale(home)  # 확실히 죽은 어부바의 낡은 항목만 정리
        self._port_entry = portshare.publish(home, self.port)  # 다른 어부바도 이 포트를 막게(2F-28)
        self.started_at = self._clock.time()  # 실행 정보 카드(E4)의 시작 시각
        self._thread = threading.Thread(target=self._httpd.serve_forever, kwargs={"poll_interval": 0.1},
                                        daemon=True, name="ohbuba-web")
        self._thread.start()

    def stop(self) -> None:
        self.closing.set()
        unregister_server_port(self)
        portshare.withdraw(self._port_entry)
        self._port_entry = None
        self.adapter.cleanup_stage()
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
        if self._thread is not None:
            self._thread.join(5)
        self._denials.flush()  # 세어 둔 거부 횟수를 마지막으로 남긴다

    def open_url(self) -> str:
        """이 컴퓨터에서 여는 주소. 토큰이 필요 없다."""
        return f"http://127.0.0.1:{self.port}/"

    def login_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/?token={self.token}"

    def lan_urls(self) -> list[str]:
        return [f"http://{ip}:{self.port}/?token={self.token}" for ip in self.lan_ips]

    # ------------------------------------------------------------ 검사
    def allowed_hosts(self) -> set[str]:
        names = {"localhost", "127.0.0.1", "[::1]", *self._extra_hosts}
        if self.lan:  # LAN 주소는 --lan일 때만 허용한다
            names.update(self.lan_ips)
        return {f"{n}:{self.port}" for n in names}

    def host_ok(self, host_header: str | None) -> bool:
        return bool(host_header) and host_header.lower() in self.allowed_hosts()

    def origin_ok(self, origin: str | None, host_header: str | None) -> bool:
        """같은 출처만. Origin이 없으면 거부한다(브라우저는 POST에 항상 보낸다)."""
        if not origin or not host_header:
            return False
        parts = urlsplit(origin)
        return parts.scheme == "http" and (parts.netloc or "").lower() == host_header.lower()

    def blocked(self, client: str) -> bool:
        with self._lock:
            now = self._clock.monotonic()
            if now < self._overflow_until:  # 상한 때문에 버린 주소도 차단 시간 동안은 막혀 있어야 한다
                return True
            until = self._blocked.get(client)
            if until is not None and now < until:
                return True
            if until is not None:
                del self._blocked[client]
                self._fails.pop(client, None)
            return False

    def new_session(self) -> str:
        """이 컴퓨터(loopback)에서 화면을 열면 토큰 없이 쿠키를 준다. 쿠키 수는 상한을 둔다."""
        with self._lock:
            value = secrets.token_urlsafe(32)
            self._add_session(value, None)
            return value

    def _add_session(self, value: str, seen: float | None) -> None:  # 잠금 안에서 부른다
        while len(self._sessions) >= MAX_PERSISTED:  # 가장 오래 쓰지 않은 쿠키부터 밀어낸다(지금 쓰는 화면은 맨 뒤에 있다)
            del self._sessions[next(iter(self._sessions))]
        self._sessions[value] = seen
        self._persist(value, seen)
        self._sync_masked()

    def try_token(self, client: str, token: str, *, remote: bool | None = None) -> str | None:
        """토큰이 맞으면 새 쿠키 값을 돌려준다(토큰은 한 번만 쓸 수 있다). 틀리면 None, 5번 연속이면 1분 차단.
        다른 기기(remote, 기본은 접속 주소로 판단)에서 받은 쿠키는 REMOTE_IDLE_SEC 동안 요청이 없으면 끝난다."""
        with self._lock:
            if not self._token_used and same_secret(token, self.token):
                self._token_used = True
                self._retire(self.token, "used")
                self._fails.pop(client, None)
                value = secrets.token_urlsafe(32)
                remote = not is_loopback(client) if remote is None else remote
                self._add_session(value, self._clock.time() if remote else None)
                if self._login_file is not None:  # 한 번 쓴 접속 주소는 파일에서 지운다
                    self._login_file.unlink(missing_ok=True)
                return value
            self._count_failure(client)
            return None

    def _retire(self, token: str, why: str) -> None:  # 잠금 안에서 부른다. 거부 안내에만 쓰고 원문은 두지 않는다
        self._spent[hashlib.sha256(token.encode()).hexdigest()] = why
        while len(self._spent) > MAX_PERSISTED:
            del self._spent[next(iter(self._spent))]

    def token_problem(self, token: str) -> str:
        """맞지 않은 토큰이 왜 안 되는지: used(이미 씀), replaced(새 주소를 만들어 바뀜), wrong(그 밖)."""
        digest = hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()
        with self._lock:
            return next((why for h, why in self._spent.items() if same_secret(digest, h)), "wrong")

    def new_phone_token(self) -> str:
        """이 컴퓨터 화면의 [폰에서 열기]: 같은 일회용 토큰을 새로 만든다. 이전 토큰(터미널 주소 포함)은 더 쓸 수 없다."""
        with self._lock:
            if not self._token_used:
                self._retire(self.token, "replaced")
            self.token = secrets.token_urlsafe(32)
            add_known(self.token)
            self._token_used = False
            return self.token

    def phone_link(self) -> FlowResult:
        """폰에서 열 일회용 주소(와 qrcode 꾸러미가 있으면 QR SVG). 이 서버가 같은 와이파이로 떠 있을 때만 만든다."""
        if not self.lan:
            if self.lan_locked():
                return FlowResult(False, "같은 와이파이 접속은 켜 두었지만 아직 적용되지 않았습니다. "
                                         "[지금 재시작]으로 다시 켠 뒤 [폰에서 열기]를 다시 누르세요.", {"restart": True})
            return FlowResult(False, "먼저 아래의 '같은 와이파이에서 접속'을 켜고 다시 켠 뒤 [폰에서 열기]를 누르세요.", {})
        if not self.lan_ips:
            return FlowResult(False, "이 컴퓨터의 와이파이 주소를 찾지 못했습니다. 와이파이 연결을 확인한 뒤 다시 누르세요.", {})
        self.new_phone_token()
        urls = self.lan_urls()
        data: dict[str, Any] = {"phone_urls": urls}
        svg = _qr_svg(urls[0])
        if svg is not None:
            data["qr_svg"] = svg
        return FlowResult(True, "폰에서 아래 주소를 여세요. 한 번만 쓸 수 있고, 새로 만들면 이전 주소는 더 쓸 수 없습니다.", data)

    def count_bad_input(self, client: str) -> None:
        """비ASCII 쿠키·CSRF 같은 잘못된 값으로 거부한 요청도 실패 횟수에 넣는다(5번이면 1분 차단)."""
        with self._lock:
            self._count_failure(client)

    def _count_failure(self, client: str) -> None:  # 잠금 안에서 부른다
        now = self._clock.monotonic()
        count, last = self._fails.pop(client, (0, now))
        count = 1 if now - last > FAIL_TTL_SEC else count + 1  # 오래된 실패 횟수는 만료된다
        self._fails[client] = (count, now)  # 맨 뒤로: 앞쪽이 가장 오래전에 실패한 주소다
        while self._fails and (len(self._fails) > MAX_FAILS
                               or now - next(iter(self._fails.values()))[1] > FAIL_TTL_SEC):
            del self._fails[next(iter(self._fails))]
        if count >= BLOCK_AFTER:
            self._blocked.pop(client, None)
            self._blocked[client] = now + BLOCK_SEC  # 맨 뒤로: 앞쪽이 먼저 풀린다
            self._record(f"틀린 토큰·잘못된 값의 요청 {BLOCK_AFTER}번 연속: 그 주소를 {BLOCK_SEC}초 막음 ({client})")
        self._trim_blocked(now)

    def _trim_blocked(self, now: float) -> None:  # 잠금 안에서 부른다
        """차단 시간이 지난 항목은 지운다. 그래도 상한을 넘으면 가장 오래된 항목을 버리고, 그 항목이 풀릴 시각까지
        모든 주소를 막는다(넘침 차단). 그래서 상한이 작아도 차단 중인 주소가 상한 때문에 먼저 풀리지 않는다."""
        while self._blocked and next(iter(self._blocked.values())) <= now:
            del self._blocked[next(iter(self._blocked))]
        while len(self._blocked) > MAX_BLOCKED:
            oldest = next(iter(self._blocked))
            if self._overflow_until <= now:
                self._record(f"차단 표가 상한({MAX_BLOCKED})을 넘음: 가장 오래된 차단이 풀릴 때까지 모든 주소를 막음")
            self._overflow_until = max(self._overflow_until, self._blocked.pop(oldest))

    def has_session(self, cookie_value: str | None) -> bool:
        with self._lock:
            if not cookie_value:
                return False
            digest = hashlib.sha256(cookie_value.encode("utf-8", "replace")).hexdigest()
            now = self._clock.time()
            match = next((s for s in self._sessions if same_secret(cookie_value, s)), None)
            if match is not None:
                seen = self._sessions.pop(match)  # 지금 쓰는 쿠키는 맨 뒤로: 상한으로 밀어낼 때 남는다
                if _idle_expired(seen, now):  # 오래 쓰지 않은 원격 쿠키는 없는 쿠키와 같다
                    self._drop_persisted(digest)
                    self._sync_masked()
                    return False
                self._sessions[match] = None if seen is None else now
                self._touch_persisted(digest, self._sessions[match])
                return True
            if not any(same_secret(digest, h) for h in self._persisted):
                return False
            if _idle_expired(self._persisted[digest], now):
                self._drop_persisted(digest)
                self._sync_masked()
                return False
            self._touch_persisted(digest, None if self._persisted[digest] is None else now)
            self._restored[digest] = cookie_value
            self._sync_masked()
            return True

    def _sync_masked(self) -> None:  # 잠금 안에서 부른다. 지금 유효한 쿠키 값만 가림 목록에 둔다
        self._restored = {h: v for h, v in self._restored.items() if h in self._persisted}
        live = set(self._sessions) | set(self._restored.values())
        for session in [k for k in self._csrf if k not in live]:  # 밀려난 쿠키의 CSRF도 함께 지운다
            del self._csrf[session]
        for value in self._masked - live:
            forget_known(value)
        for value in live - self._masked:
            add_known(value)
        self._masked = live

    def _load_hashes(self) -> dict[str, float | None]:
        """파일 형식: [{"hash": 해시, "seen": 마지막 사용 시각 또는 null(이 컴퓨터 세션)}]. 만료된 원격 세션은 되살리지 않는다.
        시각이 없던 옛 형식(해시 문자열)은 원격으로 보고 지금부터 REMOTE_IDLE_SEC를 센다(바로 새 형식으로 다시 쓴다)."""
        if self._session_file is None:
            return {}
        try:
            data = json.loads(self._session_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        now = self._clock.time()
        found: dict[str, float | None] = {}
        legacy = False
        for item in data if isinstance(data, list) else []:
            if isinstance(item, str) and len(item) == 64:
                found[item], legacy = now, True
            elif isinstance(item, dict) and isinstance(item.get("hash"), str) and len(item["hash"]) == 64:
                seen = item.get("seen")
                if seen is None:
                    found[item["hash"]] = None
                elif isinstance(seen, (int, float)) and not isinstance(seen, bool) and not _idle_expired(float(seen), now):
                    found[item["hash"]] = float(seen)
        found = dict(list(found.items())[-MAX_PERSISTED:])
        if legacy:
            self._persisted = found
            self._write_persisted()
        return found

    def _persist(self, value: str, seen: float | None) -> None:
        if self._session_file is None:
            return
        self._persisted[hashlib.sha256(value.encode()).hexdigest()] = seen
        while len(self._persisted) > MAX_PERSISTED:
            del self._persisted[next(iter(self._persisted))]
        self._write_persisted()

    def _touch_persisted(self, digest: str, seen: float | None) -> None:
        """지금 쓰는 쿠키의 해시를 맨 뒤로 옮기고 마지막 사용 시각을 남긴다. 새 쿠키가 많이 생겨도 이 쿠키는 파일에서
        밀려나지 않는다. 시각만 바뀐 경우는 SEEN_WRITE_SEC마다 한 번만 쓴다."""
        if self._session_file is None or digest not in self._persisted:
            return
        old = self._persisted[digest]
        if next(reversed(self._persisted)) == digest and (seen is None or old is None or seen - old < SEEN_WRITE_SEC):
            return
        del self._persisted[digest]
        self._persisted[digest] = seen
        self._write_persisted()

    def _drop_persisted(self, digest: str) -> None:
        if self._session_file is not None and digest in self._persisted:
            del self._persisted[digest]
            self._write_persisted()

    def _write_persisted(self) -> None:
        try:
            self._session_file.parent.mkdir(parents=True, exist_ok=True)
            write_private(self._session_file, json.dumps([{"hash": h, "seen": seen} for h, seen in self._persisted.items()]))
        except OSError:
            pass  # 저장하지 못해도 이번 실행에서는 로그인이 유지된다

    def _record(self, detail: str) -> None:
        if self._audit is not None:
            self._audit.write("denial", tool="web", ok=False, detail=detail)

    def record_denied(self, status: int, method: str, path: str, message: str) -> None:
        """거부한 요청의 감사 기록. 같은 사유는 창마다 한 번만 적고 횟수를 센다(2F-11)."""
        self._denials.record(status, method, path, message, KNOWN_PATHS)

    def _connect_api(self, token: str) -> Any:
        import os

        from ohbuba.gateway.telegram import BotApi
        from ohbuba.gateway.telegram.api import API_BASE
        return BotApi(token, base_url=os.environ.get("OHBUBA_TELEGRAM_API_BASE") or API_BASE, timeout=20)

    def agent_state(self) -> dict[str, Any]:
        """U5 상태 표시: On / Ready / Off 와 이유."""
        gw = self.adapter.gateway
        if gw is None:
            return {"label": "Ready", "reason": "대기 중"}
        steps = gw.progress_steps
        last = steps[-1] if steps else None
        if last is not None and last.get("kind") in ("paused", "paused_end") and gw.queue.running is None:
            text = str(last.get("text", ""))
            kind = text.rsplit("|", 1)[-1] if "|" in text else ""
            why = {"quota": "xAI 사용량이 소진됐습니다", "auth": "로그인이 필요합니다"}.get(kind, "작업이 멈춰 있습니다")
            return {"label": "Off", "reason": "일시 정지, /재개 · " + why}
        if gw.queue.running is not None:
            if self.adapter.pending_cards():
                return {"label": "On", "reason": "승인을 기다리는 중"}
            return {"label": "On", "reason": "작업 중"}
        running = getattr(gw, "schedule_running", None)
        if running:  # 2B-5: 사용자가 쉬는 동안 예약이 실행 중
            return {"label": "On", "reason": f"예약 실행 중: {running}"}
        return {"label": "Ready", "reason": "대기 중, 바로 쓸 수 있음"}

    def _telegram_changed(self, what: str) -> dict[str, Any] | None:
        """연결 흐름의 변경을 실행 중인 Telegram에 반영하고, 반영 뒤의 실제 상태를 돌려준다(확인용)."""
        rt = self.telegram_runtime
        if rt is None:  # 이 서버에는 Telegram 실행기가 없다: 돌고 있는 어댑터도 없다
            return {"label": "Off", "running": False}
        if what == "pairing_start":
            rt.pause_for_pairing()
        elif what == "pairing_end":
            rt.resume_after_pairing()
        else:
            rt.sync()
        running = rt.adapter is not None and getattr(rt.adapter, "status", "") == "connected"
        return {**rt.state(), "running": running}

    def onboarding_state(self) -> dict[str, Any]:
        """첫 실행 안내(E1)가 쓰는 상태. 이미 있는 상태(로그인 파일, 설정 파일, Telegram 상태, 저장한 승인 모드)에서만 계산한다.

        fresh: 설정 파일도 모델 로그인도 없는 새 설치. 둘 중 하나라도 있으면 기존 설치로 보고 안내를 저절로 띄우지 않는다.
        토큰·계정·파일 위치는 넣지 않고 참·거짓과 승인 모드 이름만 돌려준다."""
        from ohbuba import auth, config_store
        from ohbuba.config import load_config
        from ohbuba.safety.modes import resolve_mode

        has_config = config_store.config_file(self.config_path).is_file()
        has_login = auth.load_token() is not None
        mode, saved = "high_only", False
        try:
            raw = load_config(self.config_path).raw
            mode = resolve_mode(raw)[0]
            saved = bool(str(raw.get("approvals", {}).get("mode") or ""))
        except OhbubaError:
            pass
        gw = self.adapter.gateway
        if gw is not None:
            mode = getattr(gw, "approval_default", mode)
        rt = self.telegram_runtime
        telegram = bool(rt is not None and rt.state().get("label") == "On") or bool(gw is not None and gw.status.get("telegram") == "connected")
        connected = has_login
        try:
            if load_config(self.config_path).provider == "claude-cli":
                connected = provider_select.logged_in("claude-cli")
        except OhbubaError:
            pass
        return {"fresh": not has_config and not has_login, "mode": mode,
                "steps": {"model": connected, "telegram": telegram, "approval": saved}}

    def settings_changes_for(self) -> Any:
        """설정 화면의 값 바꾸기 처리기(고정·확인 카드·되돌리기·감사). 처음 쓸 때 만든다."""
        if self._settings_changes is None:
            from ohbuba import settings_view
            from ohbuba.config import load_config

            def audit(kind: str, **kw: Any) -> None:
                if self.settings_audit is not None:
                    self.settings_audit(kind, **kw)

            self._settings_changes = settings_view.SettingsChanges(
                config_path=self.config_path, load_raw=lambda: load_config(self.config_path).raw, audit=audit)
        return self._settings_changes

    def csrf_for(self, session: str) -> str:
        """세션에 묶인 CSRF. 응답 본문에만 주고 로그에는 남기지 않는다."""
        with self._lock:
            token = self._csrf.get(session)
            if not token:
                token = secrets.token_urlsafe(24)
                self._csrf[session] = token
                while len(self._csrf) > MAX_CSRF:  # 가장 오래된 것부터 버린다(이 쿠키의 것은 남긴다)
                    del self._csrf[next(k for k in self._csrf if k != session)]
            return token

    def csrf_ok(self, session: str | None, given: Any) -> bool:
        if not session or not isinstance(given, str) or not given:
            return False
        with self._lock:
            expected = self._csrf.get(session)
        return bool(expected) and same_secret(given, expected)

    def lan_locked(self) -> bool:
        """서버가 LAN 모드이거나 설정에서 같은 와이파이를 허용하면 민감한 변경을 막는다."""
        if self.lan:
            return True
        try:
            return self.connect_flow.lan_locked()
        except OhbubaError:
            return False


def _qr_svg(text: str) -> str | None:
    """선택 꾸러미 qrcode가 있으면 QR을 SVG 문자열로 만든다. 없으면 None(화면은 주소만 보인다)."""
    try:
        import qrcode
        import qrcode.image.svg
    except ImportError:
        return None
    data = qrcode.make(text, image_factory=qrcode.image.svg.SvgPathImage).to_string()
    return data.decode("utf-8") if isinstance(data, bytes) else str(data)


# 브라우저로 화면 주소(/)를 열었는데 들어갈 수 없을 때 보이는 안내(날 JSON 대신). API 경로는 JSON 그대로다
NEW_ADDRESS = "새 주소는 이 컴퓨터의 OhBuba 화면에서 설정 > 연결과 모델 > [폰에서 열기]를 누르면 받을 수 있습니다."
REFUSED_PAGES = {
    "missing": ("이 주소로는 열 수 없습니다", "다른 기기에서 열려면 한 번만 쓸 수 있는 접속 주소가 필요합니다."),
    "used": ("이미 쓴 주소입니다", "이 접속 주소는 한 번만 쓸 수 있는데, 이미 다른 브라우저가 썼습니다."),
    "replaced": ("더 쓸 수 없는 주소입니다", "컴퓨터에서 새 접속 주소를 만들어 이 주소는 더 쓸 수 없습니다."),
    "wrong": ("주소가 맞지 않습니다", "주소가 잘렸거나, OhBuba를 다시 켜서 접속 주소가 바뀌었을 수 있습니다."),
}


def refused_page(kind: str) -> bytes:
    title, why = REFUSED_PAGES[kind]
    return ('<!doctype html>\n<html lang="ko">\n<head>\n<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n<title>OhBuba</title>\n</head>\n'
            f"<body>\n<h1>{title}</h1>\n<p>{why}</p>\n<p>{NEW_ADDRESS}</p>\n</body>\n</html>\n").encode()


def _static(name: str) -> bytes:
    return resources.files("ohbuba.gateway.web").joinpath("static").joinpath(name).read_bytes()


CSRF_HEADER = "X-OhBuba-CSRF"  # 본문이 없는 GET 요청의 CSRF 확인 값(E4·E1)
# 설정·승인 값을 바꾸는 POST(2F-8 R2). 모두 이 컴퓨터에서만 되는 경로라 원격은 각 처리기가 CSRF와 상관없이 거부한다
CSRF_POST_PATHS = frozenset({"/api/config", "/api/approvals/rules", "/api/approvals/preset", "/api/approvals/auto",
                             "/api/approvals/level", "/api/stopcard", "/api/phone-auto-off", "/api/config/confirm",
                             "/api/config/cancel", "/api/config/undo", "/api/notice-mark",
                             "/api/improvements", "/api/compare", "/api/folders", "/api/intent", "/api/prohibit-undo", "/api/rating",
                             "/api/moves/stop", "/api/moves/undo"})


def _make_handler(server: WebServer) -> type[BaseHTTPRequestHandler]:
    adapter = server.adapter

    class Handler(BaseHTTPRequestHandler):
        server_version = "OhBuba"
        sys_version = ""

        def log_message(self, format: str, *args: Any) -> None:  # 접속 로그에 토큰이 남지 않게 기본 출력을 끈다
            return

        # ---------------------------------------------------------- 응답 도우미
        def _send(self, status: int, body: bytes, ctype: str, extra: dict[str, str] | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self._security_headers()
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _security_headers(self) -> None:
            self.send_header("Content-Security-Policy", CSP)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")

        def _json(self, status: int, data: Any, extra: dict[str, str] | None = None) -> None:
            self._send(status, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8", extra)

        def _refuse_page(self, status: int, kind: str) -> None:
            self._drain_refused()
            server.record_denied(int(status), self.command, urlsplit(self.path).path, REFUSED_PAGES[kind][0])
            self._send(status, refused_page(kind), "text/html; charset=utf-8")

        def _deny(self, status: int, message: str) -> None:
            self._drain_refused()
            server.record_denied(int(status), self.command, urlsplit(self.path).path, message)
            self._json(status, {"error": message})

        # ---------------------------------------------------------- 공통 검사
        @property
        def client(self) -> str:
            return self.client_address[0]

        def _local(self) -> bool:
            """이 컴퓨터에서 온 요청인가. 접속 주소가 loopback이어도 프록시·터널이 붙이는 전달 머리글이 있으면
            바깥에서 넘어온 요청일 수 있으므로 다른 기기로 본다(점검 A S4)."""
            return is_loopback(self.client) and not any(self.headers.get(h) is not None for h in FORWARD_HEADERS)

        def _cookie(self) -> str | None:
            for part in (self.headers.get("Cookie") or "").split(";"):
                name, _, value = part.strip().partition("=")
                if name == COOKIE:
                    return value
            return None

        def _gate(self, *, post: bool) -> bool:
            """Host → (차단 중인가) → 쿠키 → (POST면) Origin 순으로 검사한다. 통과하면 True."""
            self._unread_body = post  # 문지기에서 거부하면 답하기 전에 본문을 읽어 버린다(_drain_refused)
            ok = self._gate_checks(post=post)
            self._unread_body = False
            return ok

        def _drain_refused(self) -> None:
            """거부할 POST가 보낸 본문을 읽어 버린다(처리하지 않음). 읽지 않고 닫으면 Windows에서 클라이언트가 답을 받기 전에
            연결이 끊긴다(WinError 10053). 크기 상한을 넘거나 크기를 모르면 읽지 않고 끊는다."""
            if not getattr(self, "_unread_body", False):
                return
            self._unread_body = False
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length < 0 or length > MAX_BODY:
                self.close_connection = True
                return
            if length:
                previous = self.connection.gettimeout()
                try:
                    self.connection.settimeout(5)
                    self.rfile.read(length)
                except OSError:
                    self.close_connection = True
                finally:
                    self.connection.settimeout(previous)

        def _gate_checks(self, *, post: bool) -> bool:
            """_gate의 검사 본체. 거부하는 답(_deny, _refuse_page)은 보내기 전에 본문을 읽어 버린다."""
            if not server.host_ok(self.headers.get("Host")):
                self._deny(HTTPStatus.FORBIDDEN, "허용되지 않은 Host입니다")
                return False
            if server.blocked(self.client):
                self._deny(HTTPStatus.TOO_MANY_REQUESTS, "잠시 막았습니다. 1분 뒤에 다시 시도하세요")
                return False
            cookie = self._cookie()
            if not server.has_session(cookie):
                if cookie and not cookie.isascii():  # 잘못된(비ASCII) 쿠키: 거부하고 실패 횟수에 넣는다
                    server.count_bad_input(self.client)
                if self.command == "GET" and urlsplit(self.path).path == "/":  # 브라우저로 화면을 연 경우: 한국어 안내 페이지
                    self._refuse_page(HTTPStatus.UNAUTHORIZED, "missing")
                else:
                    self._deny(HTTPStatus.UNAUTHORIZED, "화면을 새로 고쳐 다시 여세요" if self._local()
                               else "토큰이 필요합니다. 컴퓨터 화면의 설정에서 [폰에서 열기]로 주소를 받으세요")
                return False
            if post and not server.origin_ok(self.headers.get("Origin"), self.headers.get("Host")):
                self._deny(HTTPStatus.FORBIDDEN, "같은 출처의 요청만 받습니다")
                return False
            return True

        def _csrf_ok(self, data: dict[str, Any]) -> bool:
            given = data.get("csrf")
            if server.csrf_ok(self._cookie(), given):
                return True
            if isinstance(given, str) and not given.isascii():  # 잘못된(비ASCII) 확인 값은 실패 횟수에 넣는다
                server.count_bad_input(self.client)
            return False

        def _body(self) -> dict[str, Any] | None:
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length < 0 or length > MAX_BODY:
                self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "요청이 너무 큽니다"})
                return None
            try:
                data = json.loads(self.rfile.read(length) or b"{}")
            except (ValueError, UnicodeDecodeError):
                self._json(HTTPStatus.BAD_REQUEST, {"error": "JSON 형식이 아닙니다"})
                return None
            if not isinstance(data, dict):
                self._json(HTTPStatus.BAD_REQUEST, {"error": "JSON 객체여야 합니다"})
                return None
            return data

        def _upload(self) -> None:
            """파일 하나를 받는다(본문이 곧 파일). 크기는 받는 동안 세어 한도를 넘으면 바로 끊는다."""
            limits = adapter.attach_limits
            if not limits.enabled:
                self._json(HTTPStatus.BAD_REQUEST, {"error": "파일 첨부가 꺼져 있습니다"})
                return
            name = unquote(self.headers.get("X-File-Name") or "")
            if not name or extension(clean_name(name)) in BLOCKED_EXT:
                self._json(HTTPStatus.BAD_REQUEST, {"error": "실행 파일은 받지 않습니다" if name else "파일 이름이 없습니다"})
                return
            try:
                length = int(self.headers.get("Content-Length") or -1)
            except ValueError:
                length = -1
            if length < 0:
                self._json(HTTPStatus.LENGTH_REQUIRED, {"error": "파일 크기를 알 수 없습니다"})
                return
            if length > limits.max_file_bytes:
                self.close_connection = True  # 본문을 읽지 않고 끊는다
                self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                           {"error": f"파일이 너무 큽니다(최대 {limits.max_file_bytes // (1024 * 1024)}MB)"})
                return
            dest = adapter.stage_path()
            got = 0
            try:
                with dest.open("wb") as out:
                    while got < length:
                        chunk = self.rfile.read(min(CHUNK, length - got))
                        if not chunk:
                            break
                        got += len(chunk)
                        out.write(chunk)
                os.chmod(dest, 0o600)
            except OSError:
                dest.unlink(missing_ok=True)
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "파일을 저장하지 못했습니다"})
                return
            if got != length:
                dest.unlink(missing_ok=True)
                self._json(HTTPStatus.BAD_REQUEST, {"error": "파일이 다 올라오지 않았습니다"})
                return
            item = adapter.stage(name, dest, got)
            if item is None:
                dest.unlink(missing_ok=True)
                self._json(HTTPStatus.BAD_REQUEST, {"error": "올려 둔 파일이 너무 많습니다"})
                return
            self._json(HTTPStatus.OK, item)

        # ---------------------------------------------------------- GET
        def do_GET(self) -> None:
            split = urlsplit(self.path)
            query = parse_qs(split.query)
            if "token" in query and split.path == "/":
                self._login(query["token"][0])
                return
            if split.path == "/" and self._local() and server.host_ok(self.headers.get("Host")) \
                    and not server.has_session(self._cookie()) \
                    and self.headers.get("Sec-Fetch-Dest", "document") == "document":
                # 그림·iframe·fetch로 부른 요청은 새 세션을 만들지 않는다(다른 사이트가 세션을 밀어내지 못하게, 점검 A 낮음 5-7)
                self._auto_login()  # 이 컴퓨터에서는 토큰 없이 바로 열린다(Rev 2.13 이후). 다른 기기(LAN)는 토큰이 필요하다
                return
            if not self._gate(post=False):
                return
            path = split.path
            if path in STATIC:
                name, ctype = STATIC[path]
                try:
                    body = _static(name)
                except FileNotFoundError:  # 글꼴 파일이 없어도 화면은 대체 글꼴로 보인다
                    self._json(HTTPStatus.NOT_FOUND, {"error": "없는 파일입니다"})
                    return
                self._send(HTTPStatus.OK, body, ctype)
            elif path == "/events":
                self._events(query)
            elif path == "/api/history":
                self._json(HTTPStatus.OK, {**adapter.history(local=self._local()), "local": self._local()})
            elif path == "/api/conversations":
                fn = adapter.history_fn
                if fn is None:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "대화 기록 화면을 쓸 수 없습니다"})
                else:
                    from ohbuba.history import READ_OPS

                    q = {k: v[0] for k, v in query.items()}
                    op = q.pop("op", "list")  # GET은 Origin을 보지 않으므로 읽기만. 바꾸기는 POST로(2F-9)
                    status, body = fn(op if op in READ_OPS else "list", q, self._local())
                    self._json(status, body)
            elif path == "/api/providers":  # 공급자별 로그인 상태(글자만). 이 컴퓨터에서만
                fn = adapter.provider_fn
                if fn is None or not self._local():
                    self._deny(HTTPStatus.FORBIDDEN, "이 컴퓨터에서 확인하세요")
                else:
                    status, body = fn("get", {}, True)
                    self._json(status, body)
            elif path == "/api/model":
                fn = adapter.model_fn
                if fn is None:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "모델 선택을 쓸 수 없습니다"})
                else:
                    status, body = fn("get", {}, self._local())
                    self._json(status, body)
            elif path in ("/api/approvals/rules", "/api/approvals/log"):
                fn = adapter.approvals_fn
                if fn is None:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "승인 화면을 쓸 수 없습니다"})
                else:
                    q = {k: v[0] for k, v in query.items()}
                    status, body = fn("log" if path.endswith("/log") else "rules", q, self._local())
                    self._json(status, body)
            elif path == "/api/memory":
                fn = adapter.memory_fn
                if fn is None:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "기억 화면을 쓸 수 없습니다"})
                else:
                    q = {k: v[0] for k, v in query.items()}
                    self._json(HTTPStatus.OK, fn({"op": "list", "q": q.get("q", ""), "kind": q.get("kind", "")},
                                                  not self._local()))
            elif path == "/api/skills":
                fn = adapter.skills_fn
                if fn is None:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "스킬 화면을 쓸 수 없습니다"})
                else:
                    q = {k: v[0] for k, v in query.items()}
                    status, body = fn(q.get("op", "list") if q.get("op") in ("list", "view") else "list", q, self._local())
                    self._json(status, body)
            elif path == "/api/tools":
                fn = adapter.tools_fn
                if fn is None:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "도구 화면을 쓸 수 없습니다"})
                else:
                    q = {k: v[0] for k, v in query.items()}
                    status, body = fn(q.get("op", "list") if q.get("op") in ("list", "view") else "list", q, self._local())
                    self._json(status, body)
            elif path == "/api/apps":  # 외부 앱 목록(읽기만, 바꾸기는 POST)
                fn = adapter.apps_fn
                if fn is None:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "외부 앱 화면을 쓸 수 없습니다"})
                else:
                    self._json(HTTPStatus.OK, fn(self._local()))
            elif path == "/api/connected-tools":  # 사이드바 '연결된 도구' 전체 목록(읽기만, 2F-10B). 질의 값은 보지 않는다
                fn = adapter.connected_fn
                if fn is None:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "연결된 도구 화면을 쓸 수 없습니다"})
                else:
                    self._json(HTTPStatus.OK, fn(self._local()))
            elif path in ("/api/schedules", "/api/schedules/history"):
                q = {k: v[0] for k, v in query.items()}
                self._schedules({"op": "history" if path.endswith("history") else "list", "id": q.get("id", "")},
                                read=True)
            elif path in ("/api/files", "/api/files/get", "/api/files/zip"):  # 만든 파일 내려받기(이 컴퓨터에서만)
                self._files(path, {k: v[0] for k, v in query.items()})
            elif path == "/api/workbench":  # 작업대 읽기(Rev 2.39): 이 컴퓨터에서만, 세션과 CSRF 머리글 확인
                if not self._local():
                    self._deny(HTTPStatus.FORBIDDEN, "작업대는 이 컴퓨터에서만 엽니다")
                elif not server.csrf_ok(self._cookie(), self.headers.get(CSRF_HEADER)):
                    self._deny(HTTPStatus.FORBIDDEN, "화면을 새로 고친 뒤 다시 시도하세요")
                elif adapter.workbench_fn is None:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "작업대를 쓸 수 없습니다"})
                else:
                    status, body = adapter.workbench_fn("read", {})
                    self._json(status, body)
            elif path == "/api/state":
                self._json(HTTPStatus.OK, self._state())
            elif path == "/api/commands":  # 입력창의 `/` 제안 목록(명령 등록부에서 만든다, 점검 A 낮음 4-18)
                from ohbuba.commands import slash_menu

                self._json(HTTPStatus.OK, {"commands": slash_menu()})
            elif path == "/api/limit-reviews":  # 설정 화면의 "한도 재검토 기록"(파일 이름이 들어 있어 이 컴퓨터에서만)
                if not self._local():
                    self._deny(HTTPStatus.FORBIDDEN, "이 컴퓨터에서 확인하세요")
                else:
                    from ohbuba.kernel.limitctl import read_log
                    self._json(HTTPStatus.OK, {"items": read_log(50)})
            elif path == "/api/onboarding":  # 첫 실행 안내(E1): 이 컴퓨터에서만, 세션과 CSRF 머리글 확인. 참·거짓만 준다
                self._onboarding()
            elif path == "/api/login/status":  # 웹 로그인 진행 상태(글자만). 이 컴퓨터에서만, 세션과 CSRF 머리글 확인
                if not self._local():
                    self._deny(HTTPStatus.FORBIDDEN, "이 컴퓨터에서 확인하세요")
                elif not server.csrf_ok(self._cookie(), self.headers.get(CSRF_HEADER)):
                    self._deny(HTTPStatus.FORBIDDEN, "화면을 새로 고친 뒤 다시 시도하세요")
                else:
                    login = server.claude_login if (query.get("provider") or [""])[0] == "claude-cli" else server.web_login
                    self._json(HTTPStatus.OK, login.status() if login is not None else {"state": "idle", "error": None})
            elif path == "/api/notice-stats":  # 알림 집계(하네스 묶음 3): 이 컴퓨터에서만, 세션과 CSRF 머리글 확인
                if not self._local():
                    self._deny(HTTPStatus.FORBIDDEN, "이 컴퓨터에서 확인하세요")
                elif not server.csrf_ok(self._cookie(), self.headers.get(CSRF_HEADER)):
                    self._deny(HTTPStatus.FORBIDDEN, "화면을 새로 고친 뒤 다시 시도하세요")
                elif adapter.notice_fn is None:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "알림 집계를 쓸 수 없습니다"})
                else:
                    status, body = adapter.notice_fn("stats", {})
                    self._json(status, body)
            elif path == "/api/type_stats":  # 유형별 화면(4단계): 이 컴퓨터에서만, 세션과 CSRF 머리글 확인
                if not self._local():
                    self._deny(HTTPStatus.FORBIDDEN, "이 컴퓨터에서 확인하세요")
                elif not server.csrf_ok(self._cookie(), self.headers.get(CSRF_HEADER)):
                    self._deny(HTTPStatus.FORBIDDEN, "화면을 새로 고친 뒤 다시 시도하세요")
                elif adapter.type_stats_fn is None:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "유형별 집계를 쓸 수 없습니다"})
                else:
                    self._json(HTTPStatus.OK, adapter.type_stats_fn())
            elif path == "/api/improvements":  # 감독관 개선 후보와 장부(읽기만): 이 컴퓨터에서만, 세션과 CSRF 머리글 확인
                if not self._local():
                    self._deny(HTTPStatus.FORBIDDEN, "이 컴퓨터에서 확인하세요")
                elif not server.csrf_ok(self._cookie(), self.headers.get(CSRF_HEADER)):
                    self._deny(HTTPStatus.FORBIDDEN, "화면을 새로 고친 뒤 다시 시도하세요")
                elif adapter.improve_fn is None:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "개선 후보를 볼 수 없습니다"})
                else:
                    status, body = adapter.improve_fn("list", {})
                    self._json(status, body)
            elif path == "/api/compare":  # 방법 비교 화면(읽기만): 이 컴퓨터에서만, 세션과 CSRF 머리글 확인
                if not self._local():
                    self._deny(HTTPStatus.FORBIDDEN, "이 컴퓨터에서 확인하세요")
                elif not server.csrf_ok(self._cookie(), self.headers.get(CSRF_HEADER)):
                    self._deny(HTTPStatus.FORBIDDEN, "화면을 새로 고친 뒤 다시 시도하세요")
                elif adapter.compare_fn is None:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "방법 비교를 볼 수 없습니다"})
                else:
                    status, body = adapter.compare_fn("list", {})
                    self._json(status, body)
            elif path == "/api/runinfo":  # 설정의 읽기 전용 실행 정보(E4): 이 컴퓨터에서만, 세션과 CSRF 머리글 확인
                self._run_info()
            elif path == "/api/config":
                self._config_get()
            elif path == "/api/folders":  # 접근 폴더 목록: 이 컴퓨터에서만, 세션과 CSRF 머리글 확인
                if not self._local():
                    self._deny(HTTPStatus.FORBIDDEN, "이 컴퓨터에서 확인하세요")
                elif not self._csrf_ok({"csrf": self.headers.get("X-OhBuba-CSRF")}):
                    self._deny(HTTPStatus.FORBIDDEN, "화면을 새로 고친 뒤 다시 시도하세요")
                else:
                    self._json(HTTPStatus.OK, folders.view())
            elif path == "/api/connections":
                if not self._local():  # 연결 조회는 loopback만. 원격은 비밀 관련 필드를 주지 않는다
                    self._deny(HTTPStatus.FORBIDDEN, "이 컴퓨터에서 변경하세요")
                else:
                    body = self._connections()
                    body["csrf"] = server.csrf_for(self._cookie() or "")
                    self._json(HTTPStatus.OK, body)
            elif path == "/api/connect/pairing":
                self._connect_get()
            elif path == "/api/connect/doctor":
                self._connect_get(doctor=True)
            elif path == "/api/moves":
                if not self._local():
                    self._deny(HTTPStatus.FORBIDDEN, "이 컴퓨터에서만 이동 기록을 볼 수 있습니다")
                else:
                    from ohbuba.tools.files_move import MoveStore
                    self._json(HTTPStatus.OK, {"batches": [b.to_dict() for b in MoveStore().list_recent()]})
            else:
                self._json(HTTPStatus.NOT_FOUND, {"error": "없는 주소입니다"})

        def _claude_login(self, op: str) -> None:
            with server._lock:
                if server.claude_login is None:
                    server.claude_login = claude_cli.ClaudeWebLogin()
                login = server.claude_login
            if op == "cancel":
                login.cancel()
            else:
                login.start()
            self._json(HTTPStatus.OK, login.status())

        def _web_login(self, op: str) -> None:
            from ohbuba import auth
            from ohbuba.errors import OhbubaError

            with server._lock:
                if server.web_login is None:
                    server.web_login = auth.WebLogin()
                login = server.web_login
            if op == "cancel":
                login.cancel()
                self._json(HTTPStatus.OK, login.status())
                return
            try:
                url = login.start()
            except OhbubaError as exc:  # 인증 서버에 닿지 못한 경우 등. 이유와 다음 할 일을 그대로 보인다
                self._json(HTTPStatus.BAD_GATEWAY, {"error": f"{exc.what}. {exc.why}"})
                return
            except Exception as exc:
                self._json(HTTPStatus.BAD_GATEWAY, {"error": f"로그인을 시작하지 못했습니다({type(exc).__name__})"})
                return
            self._json(HTTPStatus.OK, {"url": url, **login.status()})

        def _onboarding(self) -> None:
            if not self._local():
                self._deny(HTTPStatus.FORBIDDEN, "이 컴퓨터에서 확인하세요")
                return
            if not server.csrf_ok(self._cookie(), self.headers.get(CSRF_HEADER)):
                self._deny(HTTPStatus.FORBIDDEN, "화면을 새로 고친 뒤 다시 시도하세요")
                return
            self._json(HTTPStatus.OK, server.onboarding_state())

        def _run_info(self) -> None:
            if not self._local():
                self._deny(HTTPStatus.FORBIDDEN, "이 컴퓨터에서 확인하세요")
                return
            if not server.csrf_ok(self._cookie(), self.headers.get(CSRF_HEADER)):
                self._deny(HTTPStatus.FORBIDDEN, "화면을 새로 고친 뒤 다시 시도하세요")
                return
            from ohbuba import __version__

            info = dict(adapter.runinfo_fn() if adapter.runinfo_fn else {})
            self._json(HTTPStatus.OK, {**info, "version": __version__, "started_at": server.started_at, "port": server.port})

        def _auto_login(self) -> None:
            self._redirect_with_cookie(server.new_session())

        def _redirect_with_cookie(self, value: str) -> None:
            self.send_response(HTTPStatus.FOUND)
            self.send_header("Location", "/")
            self.send_header("Set-Cookie", f"{COOKIE}={value}; HttpOnly; SameSite=Strict; Path=/")
            self.send_header("Content-Length", "0")
            self._security_headers()
            self.end_headers()

        def _login(self, token: str) -> None:
            if not server.host_ok(self.headers.get("Host")):
                self._deny(HTTPStatus.FORBIDDEN, "허용되지 않은 Host입니다")
                return
            if server.blocked(self.client):
                self._deny(HTTPStatus.TOO_MANY_REQUESTS, "잠시 막았습니다. 1분 뒤에 다시 시도하세요")
                return
            value = server.try_token(self.client, token, remote=not self._local())
            if value is None:
                self._refuse_page(HTTPStatus.FORBIDDEN, server.token_problem(token))
                return
            self._redirect_with_cookie(value)  # 토큰은 주소창에서 사라진다

        def _approval_level(self, data: dict[str, Any], local: bool) -> None:
            """세션 승인 모드를 바꾼다(2-C). 자동 모드는 이 길로 켤 수 없다(경고 화면을 거치는 로컬 전용 경로, 2C-3)."""
            gw = adapter.gateway
            mode = str(data.get("mode", ""))
            if not self._local():  # 원격 웹에서는 세션의 승인 모드를 바꿀 수 없다(값 검사보다 먼저, 점검 A 낮음 5-26)
                self._deny(HTTPStatus.FORBIDDEN, "이 컴퓨터에서 변경하세요")
                return
            if gw is None or mode not in ("high_only", "medium_up", "off_auto"):
                self._json(HTTPStatus.BAD_REQUEST, {"error": "승인 방식은 고위험만 확인, 중위험까지 확인 중 하나입니다"})
                return
            if mode == "off_auto":  # 자동 모드 끄기(표시를 한 번 눌러 끈다)
                gw.disable_auto_mode(via="web")
                self._json(HTTPStatus.OK, {"mode": gw.approval_mode, "saved": False})
                return
            save = bool(data.get("save_default"))
            if save:
                from ohbuba import config_store
                config_store.update({"approvals.mode": mode}, path=server.config_path)
            gw.set_approval_mode(mode, save_default=save, via="web")
            self._json(HTTPStatus.OK, {"mode": mode, "saved": save})

        def _scope_preset(self, data: dict[str, Any]) -> None:
            """작업 범위 프리셋(2-C): 이 컴퓨터에서 사용자가 고른 값만 받는다. 세션 메모리에만 둔다."""
            gw = adapter.gateway
            if gw is None or not self._local():
                self._deny(HTTPStatus.FORBIDDEN, "이 컴퓨터에서 변경하세요")
                return
            problem = gw.set_scope_preset(str(data.get("preset", "")), str(data.get("test_command", "")))
            if problem:
                self._json(HTTPStatus.BAD_REQUEST, {"error": problem})
                return
            self._json(HTTPStatus.OK, {"preset": gw.scope_preset, "test_command": gw.scope_test_command})

        def _auto_mode(self, data: dict[str, Any]) -> None:
            """자동 모드 켜기(2-C): 이 컴퓨터에서만, 경고 화면에서 확인(`confirm: true`)한 뒤에만."""
            gw = adapter.gateway
            if gw is None:
                self._json(HTTPStatus.BAD_REQUEST, {"error": "게이트웨이가 없습니다"})
                return
            refused = gw.enable_auto_mode(local=self._local(), confirmed=data.get("confirm") is True, via="web")
            if refused is not None:
                self._json(HTTPStatus.FORBIDDEN if not self._local() else HTTPStatus.BAD_REQUEST,
                           {"error": refused, "warning": gw.AUTO_WARNING})
                return
            self._json(HTTPStatus.OK, {"mode": gw.approval_mode})

        def _phone_auto_off(self) -> None:
            """텔레그램 자동 모드 끄기(이 컴퓨터에서만). 켜기는 텔레그램의 /승인 자동."""
            gw = adapter.gateway
            if gw is None or not self._local():
                self._deny(HTTPStatus.FORBIDDEN, "이 컴퓨터에서 변경하세요")
                return
            gw.stop_phone_auto("컴퓨터에서 끔")
            self._json(HTTPStatus.OK, {"on": gw.phone_auto_on()})

        def _config_get(self) -> None:
            from ohbuba.config import load_config
            from ohbuba.config_schema import SETTINGS
            cfg = load_config(server.config_path)
            values = {}
            for setting in SETTINGS:
                node: Any = cfg.raw
                for part in setting.path.split("."):
                    node = node.get(part) if isinstance(node, dict) else None
                values[setting.path] = node
            gw = adapter.gateway
            from ohbuba import settings_view
            changes = server.settings_changes_for()
            self._json(HTTPStatus.OK, {"values": values, "local": self._local(),
                                       "meta": settings_view.meta_for(cfg.raw), "recent": changes.public_recent(),
                                       "mode": getattr(gw, "approval_mode", "high_only"),
                                       "preset": getattr(gw, "scope_preset", ""), "test_command": getattr(gw, "scope_test_command", ""),
                                       "default_mode": getattr(gw, "approval_default", "high_only")})

        def _config_post(self, data: dict[str, Any]) -> None:
            """설정 저장(2F-50 PR-3): 고정 항목은 거절, 보안 성격은 확인 카드(값은 코드가 계산), 나머지는 바로 적용 + 되돌리기."""
            if not self._local():
                self._deny(HTTPStatus.FORBIDDEN, "이 컴퓨터에서 변경하세요")
                return
            changes = data.get("changes")
            if not isinstance(changes, dict) or not changes:
                self._json(HTTPStatus.BAD_REQUEST, {"error": "바꿀 항목이 없습니다"})
                return
            try:
                result = server.settings_changes_for().request({str(k): v for k, v in changes.items()})
            except OSError as exc:  # 디스크 가득 참 등: 저장하지 못한 이유를 화면에 보인다(점검 B S12)
                from ohbuba.errors import DISK_FULL_TEXT, is_disk_full
                why = DISK_FULL_TEXT if is_disk_full(exc) else f"설정 파일을 쓰지 못했습니다({type(exc).__name__})."
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": why})
                return
            self._config_reply(result)

        def _folders_post(self, data: dict[str, Any]) -> None:
            if not self._local():
                self._deny(HTTPStatus.FORBIDDEN, "이 컴퓨터에서 변경하세요")
                return
            op, path, write = str(data.get("op", "")), data.get("path"), data.get("write") is True
            if not isinstance(path, str):
                self._json(HTTPStatus.BAD_REQUEST, {"error": "폴더 경로를 적어 주세요."})
                return
            try:
                folders.change(op, path, write=write, config_path=server.config_path)
            except (folders.FolderError, OhbubaError) as exc:
                self._json(HTTPStatus.BAD_REQUEST, {"error": str(getattr(exc, "what", exc))})
                return
            except OSError as exc:
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"설정 파일을 쓰지 못했습니다({type(exc).__name__})."})
                return
            if server._audit is not None:
                server._audit.write("config", tool="web", ok=True,
                                    detail=f"접근 폴더 {op}{' (쓰기)' if write else ''}: {short_home(path, home=os.path.expanduser('~'))}")
            self._json(HTTPStatus.OK, folders.view())

        def _config_action(self, path: str, data: dict[str, Any]) -> None:
            """확인 카드의 [바꾸기]·[취소]와 [원래대로]. 화면은 번호만 보내고, 값은 서버가 카드를 만들 때 계산해 둔 것을 쓴다."""
            if not self._local():
                self._deny(HTTPStatus.FORBIDDEN, "이 컴퓨터에서 변경하세요")
                return
            changes = server.settings_changes_for()
            op = {"/api/config/confirm": changes.confirm, "/api/config/cancel": changes.cancel,
                  "/api/config/undo": changes.undo}[path]
            try:
                self._config_reply(op(data.get("id")))
            except OSError as exc:
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"설정 파일을 쓰지 못했습니다({type(exc).__name__})."})

        def _config_reply(self, result: dict[str, Any]) -> None:
            status = int(result.pop("status", 200))
            if status != 200:
                self._json(status, result)
                return
            applied = result.get("changes") or {}
            body: dict[str, Any] = {}
            if applied:
                from ohbuba.config_apply import apply_live
                body.update(apply_live({str(k): v for k, v in applied.items()}, server.live_appliers))
            body.update({k: v for k, v in result.items() if k != "changes"})
            body["recent"] = server.settings_changes_for().public_recent()
            self._json(HTTPStatus.OK, body)

        def _schedules(self, data: dict[str, Any], *, read: bool) -> None:
            """예약 탭(2B-5). 바꾸는 요청은 CSRF 확인값이 있어야 하고, 원격은 지금 실행·끄기만 된다(ScheduleWeb이 판단)."""
            fn = adapter.schedule_fn
            if fn is None:
                self._json(HTTPStatus.NOT_FOUND, {"error": "예약 화면을 쓸 수 없습니다"})
                return
            if not read:
                if str(data.get("op") or "") in ("list", "history", ""):
                    self._json(HTTPStatus.BAD_REQUEST, {"error": "알 수 없는 요청입니다"})
                    return
                if not self._csrf_ok(data):
                    self._deny(HTTPStatus.FORBIDDEN, "확인 값이 없거나 맞지 않습니다")
                    return
            try:
                status, body = fn({k: v for k, v in data.items() if k != "csrf"}, not self._local())
            except Exception as exc:  # 예약 화면 오류가 웹 서버를 멈추지 않게
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"예약 화면 처리 실패({type(exc).__name__})"})
                return
            if read and status == 200 and data.get("op") == "list":
                body["csrf"] = server.csrf_for(self._cookie() or "")
            self._json(status, body)

        def _files(self, path: str, q: dict[str, str]) -> None:
            if not self._local():
                self._deny(HTTPStatus.FORBIDDEN, "이 컴퓨터에서 확인하세요")
                return
            if path == "/api/files":
                self._json(HTTPStatus.OK, {"files": adapter.files_fn() if adapter.files_fn else []})
                return
            if path == "/api/files/zip":
                data = adapter.files_zip_fn() if adapter.files_zip_fn else None
                name, ctype = "결과파일.zip", "application/zip"
            else:
                got = adapter.file_read_fn(q.get("name", "")) if adapter.file_read_fn else None
                name, data = got if got else ("", None)
                ctype = "application/octet-stream"
            if data is None:
                self._json(HTTPStatus.NOT_FOUND, {"error": "받을 수 있는 파일이 아닙니다"})
                return
            from urllib.parse import quote
            self._send(HTTPStatus.OK, data, ctype, {"Content-Disposition": "attachment; filename*=UTF-8''" + quote(name)})

        def _state(self) -> dict[str, Any]:
            state = dict(adapter.state_fn() if adapter.state_fn else {})
            gw = adapter.gateway
            if gw is not None:
                state["queue"] = {"running": gw.queue.running is not None, "waiting": gw.queue.waiting()}
                state["midrun_apply"] = bool(gw.midrun_apply)
                state["channels"] = dict(gw.status)
                state["stop_available"] = gw.queue.running is not None
            state["pending_cards"] = adapter.pending_cards()
            state["approval_alert"] = adapter.policy.alert_after_sec > 0
            if gw is not None:  # 2F-35: 열려 있는 모든 창이 현재 승인 모드를 같이 보이게(읽기만, 쓰기 경로 아님)
                state["approval_mode"] = gw.approval_mode
                state["phone_auto"] = gw.phone_auto_on()
            state["agent"] = server.agent_state()
            state["lan"] = server.lan
            lim = adapter.attach_limits
            state["attachments"] = {"enabled": lim.enabled, "max_file_mb": lim.max_file_bytes // (1024 * 1024),
                                    "max_files": lim.max_files, "keep_days": lim.keep_days}
            return state

        def _connections(self) -> dict[str, Any]:
            cards = server.connect_flow.cards().as_dict()
            gw = adapter.gateway
            cards["runtime"] = dict(gw.status) if gw else {}
            cards["lan"] = server.lan
            cards["port"] = server.port
            cards["local_only"] = True
            cards["lan_locked"] = server.lan_locked()
            cards["pairing"] = _public_pairing(server.connect_flow.poll_pairing().data)
            if server.telegram_runtime is not None:
                cards["telegram"] = server.telegram_runtime.state()
            return cards

        def _connect_get(self, *, doctor: bool = False) -> None:
            if not self._local():
                self._deny(HTTPStatus.FORBIDDEN, "이 컴퓨터에서 변경하세요")
                return
            if doctor:
                self._json(HTTPStatus.OK, server.connect_flow.doctor().as_dict())
                return
            view = server.connect_flow.poll_pairing()
            body = view.as_dict()
            if body.get("active") and body.get("link"):  # 페어링 링크를 폰으로 옮기는 QR(선택 꾸러미 qrcode가 있을 때만)
                svg = _qr_svg(str(body["link"]))
                if svg:
                    body["qr_svg"] = svg
            body["csrf"] = server.csrf_for(self._cookie() or "")
            self._json(HTTPStatus.OK, body)

        def _events(self, query: dict[str, list[str]]) -> None:
            try:
                after = int(query.get("after", [self.headers.get("Last-Event-ID") or "0"])[0])
            except ValueError:
                after = 0
            sub, backlog = adapter.subscribe(after)
            try:
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("X-Accel-Buffering", "no")
                self._security_headers()
                self.end_headers()
                local = self._local()

                def emit(seq: int, name: str, data: dict[str, Any]) -> None:
                    if name == "item":
                        data = adapter.view_item(data, local)
                    payload = json.dumps(data, ensure_ascii=False)
                    self.wfile.write(f"id: {seq}\nevent: {name}\ndata: {payload}\n\n".encode())
                    self.wfile.flush()

                for seq, name, data in backlog:
                    emit(seq, name, data)
                idle = 0
                while not server.closing.is_set():
                    try:
                        seq, name, data = sub.get(timeout=1)
                    except Exception:  # queue.Empty
                        idle += 1
                        if idle % 15 == 0:
                            self.wfile.write(b": ping\n\n")
                            self.wfile.flush()
                        continue
                    idle = 0
                    emit(seq, name, data)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                adapter.unsubscribe(sub)

        # ---------------------------------------------------------- POST
        def do_POST(self) -> None:
            if not self._gate(post=True):
                return
            path = urlsplit(self.path).path
            if path == "/upload":
                self._upload()
                return
            data = self._body()
            if data is None:
                return
            local = self._local()
            gw = adapter.gateway
            if path in CSRF_POST_PATHS and local and not self._csrf_ok(data):  # 2F-8 R2: /api/model과 같은 확인
                self._deny(HTTPStatus.FORBIDDEN, "화면을 새로 고친 뒤 다시 시도하세요")  # 원격은 아래 처리기가 그대로 거부한다
                return
            if path == "/message":
                text = str(data.get("text", "")).strip()
                ids = data.get("attachments") or []
                if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
                    self._json(HTTPStatus.BAD_REQUEST, {"error": "첨부 목록 형식이 올바르지 않습니다"})
                    return
                if (not text and not ids) or len(text) > MAX_TEXT:
                    self._json(HTTPStatus.BAD_REQUEST, {"error": "메시지가 비었거나 너무 깁니다"})
                    return
                when = "after" if str(data.get("when", "now")) == "after" else "now"
                result = adapter.post_message(text, local=local, session_id=server.session_id,
                                              attachments=adapter.take(ids), when=when)
                self._json(HTTPStatus.OK, {"result": result})
            elif path == "/approve":
                card_id = str(data.get("card_id", ""))
                if data.get("approved") and adapter.gateway is not None:  # 규칙 버튼·묶음 제외는 승인 답보다 먼저 적어 둔다
                    excluded = data.get("excluded")
                    checks = data.get("checks")
                    adapter.gateway.note_choice(card_id, remember=str(data.get("remember", "")),
                                                excluded=excluded if isinstance(excluded, list) else None, local=local,
                                                allow_remote_rules=server.allow_remote_rules(),
                                                checks=checks if isinstance(checks, list) else None,
                                                text=str(data.get("text", "")))
                result = adapter.respond(card_id, bool(data.get("approved")), str(data.get("confirm", "")),
                                         local=local, choice=str(data.get("choice", "")),
                                         reason=str(data.get("reason", ""))[:300])
                self._json(HTTPStatus.OK, result)
            elif path == "/api/notice-mark":  # 알림 카드의 표시(사례 파일을 쓴다): 이 컴퓨터에서만, CSRF 확인
                if not local:
                    self._deny(HTTPStatus.FORBIDDEN, "이 컴퓨터에서 눌러 주세요")
                elif adapter.notice_fn is None:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "알림 표시를 쓸 수 없습니다"})
                else:
                    status, body = adapter.notice_fn("mark", data)
                    self._json(status, body)
            elif path == "/api/improvements":  # 감독관 개선의 [진단]·[적용]·[거절]·[보류]·[원래대로]: 이 컴퓨터에서만, CSRF 확인
                if not local:
                    self._deny(HTTPStatus.FORBIDDEN, "이 컴퓨터에서 눌러 주세요")
                elif adapter.improve_fn is None:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "개선 기능을 쓸 수 없습니다"})
                else:
                    status, body = adapter.improve_fn(str(data.get("op", "")), data)
                    self._json(status, body)
            elif path == "/api/compare":  # 시험 문제, 방법표 줄, [비교 실행]·[중지]: 이 컴퓨터에서만, CSRF 확인
                if not local:
                    self._deny(HTTPStatus.FORBIDDEN, "이 컴퓨터에서 눌러 주세요")
                elif adapter.compare_fn is None:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "방법 비교를 쓸 수 없습니다"})
                else:
                    status, body = adapter.compare_fn(str(data.get("op", "")), data)
                    self._json(status, body)
            elif path == "/unstage":
                adapter.unstage(str(data.get("id", "")))
                self._json(HTTPStatus.OK, {"result": "ok"})
            elif path == "/stop":
                target = str(data.get("conversation_id") or "") or adapter.viewed_conversation()  # 웹 중지는 보고 있는 대화(2F-54 PR 4)
                cancelled = gw.request_stop(shown_to="web", conversation_id=target or None) if gw is not None else 0  # 비운 대기 메시지 수(2F-1 A1이 센다)
                adapter.close_pending_cards(conversation_id=target or None)
                label = gw.conversation_label(target) if gw is not None and target else ""
                self._json(HTTPStatus.OK, {"result": "stopping", "cancelled": cancelled,
                                           "notice": f"대기 중이던 {cancelled}개를 취소했습니다." if cancelled else "",
                                           **({"stopped": label} if label else {})})
            elif path == "/command":
                text = str(data.get("text", "")).strip()
                if not text.startswith("/") or len(text) > 2000:
                    self._json(HTTPStatus.BAD_REQUEST, {"error": "명령은 /로 시작해야 합니다"})
                    return
                self._json(HTTPStatus.OK, {"result": adapter.post_message(text, local=local,
                                                                           session_id=server.session_id)})
            elif path == "/api/memory":
                if adapter.memory_fn is None or data.get("op") not in ("delete", "undo", "update", "mode", "refresh",
                                                                        "knowhow_delete", "box_save", "box_dismiss",
                                                                        "box_draft", "box_widen", "box_widen_no",
                                                                        "box_procedure"):
                    self._json(HTTPStatus.BAD_REQUEST, {"error": "알 수 없는 요청입니다"})
                elif str(data.get("op")).startswith("box_") and not (local and self._csrf_ok(data)):
                    self._deny(HTTPStatus.FORBIDDEN, "후보함은 이 컴퓨터 화면에서만 쓸 수 있습니다")  # 노하우 승인
                else:
                    self._json(HTTPStatus.OK, adapter.memory_fn(data, not local))
            elif path == "/settings":
                if "profile" in data:
                    if data["profile"] not in ("coder", "general"):
                        self._json(HTTPStatus.BAD_REQUEST, {"error": "프로필은 coder 또는 general입니다"})
                        return
                    adapter.post_message(f"/프로필 {data['profile']}", local=local, session_id=server.session_id)
                if data.get("new"):
                    adapter.post_message("/정리", local=local, session_id=server.session_id)
                self._json(HTTPStatus.OK, {"result": "ok"})
            elif path == "/api/schedules":
                self._schedules(data, read=False)
            elif path == "/api/phone-auto-off":
                self._phone_auto_off()
            elif path == "/api/conversations":  # 이름·고정·삭제·복구·새 대화·이어가기(이 컴퓨터에서만. 읽기는 GET)
                fn = adapter.history_fn
                if fn is None:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "대화 기록 화면을 쓸 수 없습니다"})
                else:
                    status, body = fn(str(data.get("op", "")), data, local)
                    self._json(status, body)
            elif path in ("/api/login/start", "/api/login/cancel"):  # 웹에서 xAI 로그인. 이 컴퓨터에서만(LAN의 폰이 이 컴퓨터의 계정을 바꾸지 못하게)
                if not local:
                    self._deny(HTTPStatus.FORBIDDEN, "로그인은 이 컴퓨터에서만 할 수 있습니다")
                elif not self._csrf_ok(data):
                    self._deny(HTTPStatus.FORBIDDEN, "확인 값이 없거나 맞지 않습니다")
                elif data.get("provider") == "claude-cli":
                    self._claude_login(path.rsplit("/", 1)[1])
                else:
                    self._web_login(path.rsplit("/", 1)[1])
            elif path == "/api/skills":  # 켜기·끄기·되돌리기·삭제·검토(이 컴퓨터에서만). 슬래시 명령으로 작업 순서에 넣는다
                fn = adapter.skills_fn
                if fn is None or not local:
                    self._deny(HTTPStatus.FORBIDDEN, "스킬은 이 컴퓨터에서 관리합니다")
                elif not self._csrf_ok(data):
                    self._deny(HTTPStatus.FORBIDDEN, "확인 값이 없거나 맞지 않습니다")
                else:
                    status, body = fn(str(data.get("op", "")), data, True)
                    if status == 200 and body.get("line"):
                        body["result"] = adapter.post_message(body.pop("line"), local=True, session_id=server.session_id)
                    self._json(status, body)
            elif path == "/api/tools":  # 도구 켜기·끄기·되돌리기·삭제·검토(이 컴퓨터에서만). 슬래시 명령으로 작업 순서에 넣는다
                fn = adapter.tools_fn
                if fn is None or not local:
                    self._deny(HTTPStatus.FORBIDDEN, "도구는 이 컴퓨터에서 관리합니다")
                elif not self._csrf_ok(data):
                    self._deny(HTTPStatus.FORBIDDEN, "확인 값이 없거나 맞지 않습니다")
                else:
                    status, body = fn(str(data.get("op", "")), data, True)
                    if status == 200 and body.get("line"):
                        body["result"] = adapter.post_message(body.pop("line"), local=True, session_id=server.session_id)
                    self._json(status, body)
            elif path == "/api/apps":  # 외부 앱 켜기·끄기·검토·삭제(이 컴퓨터에서만). 슬래시 명령으로 작업 순서에 넣는다
                fn = adapter.apps_write_fn
                if fn is None or not local:
                    self._deny(HTTPStatus.FORBIDDEN, "외부 앱은 이 컴퓨터에서 관리합니다")
                elif not self._csrf_ok(data):
                    self._deny(HTTPStatus.FORBIDDEN, "확인 값이 없거나 맞지 않습니다")
                else:
                    status, body = fn(str(data.get("op", "")), data, True)
                    if status == 200 and body.get("line"):
                        body["result"] = adapter.post_message(body.pop("line"), local=True, session_id=server.session_id)
                    self._json(status, body)
            elif path == "/api/approvals/rules":  # 규칙 지우기·모두 지우기(이 컴퓨터에서만)
                fn = adapter.approvals_fn
                if fn is None or not local:
                    self._deny(HTTPStatus.FORBIDDEN, "이 컴퓨터에서 변경하세요")
                else:
                    status, body = fn(str(data.get("op", "")), data, True)
                    self._json(status, body)
            elif path == "/api/provider":  # 공급자 고르기(이 컴퓨터에서만, 새 대화부터)
                fn = adapter.provider_fn
                if fn is None or not local:
                    self._deny(HTTPStatus.FORBIDDEN, "이 컴퓨터에서 변경하세요")
                elif not self._csrf_ok(data):
                    self._deny(HTTPStatus.FORBIDDEN, "화면을 새로 고친 뒤 다시 시도하세요")
                else:
                    status, body = fn("set", data, True)
                    self._json(status, body)
            elif path == "/api/model":  # 모델·추론 강도(이 컴퓨터에서만, 서버가 목록 밖 값을 거부)
                fn = adapter.model_fn
                if fn is None or not local:
                    self._deny(HTTPStatus.FORBIDDEN, "이 컴퓨터에서 변경하세요")
                elif not self._csrf_ok(data):  # [적용](E2): 세션에 묶인 CSRF 확인
                    self._deny(HTTPStatus.FORBIDDEN, "화면을 새로 고친 뒤 다시 시도하세요")
                else:
                    status, body = fn("set", data, True)
                    self._json(status, body)
            elif path == "/api/workbench":  # 작업대 쓰기(Rev 2.39): 쿠키·Origin(문지기) + 이 컴퓨터 + CSRF를 모두 통과해야 한다
                fn = adapter.workbench_fn
                if fn is None or not local:
                    self._deny(HTTPStatus.FORBIDDEN, "작업대는 이 컴퓨터에서만 바꿉니다")
                elif not self._csrf_ok(data):
                    self._deny(HTTPStatus.FORBIDDEN, "확인 값이 없거나 맞지 않습니다")
                else:
                    status, body = fn(str(data.get("op", "")), data)
                    self._json(status, body)
            elif path == "/api/rating":  # 항목별 평가(4단계): 쿠키·Origin(문지기) + 이 컴퓨터 + CSRF
                fn = adapter.rating_fn
                if fn is None or not local:
                    self._deny(HTTPStatus.FORBIDDEN, "이 컴퓨터에서만 평가할 수 있습니다")
                elif not self._csrf_ok(data):
                    self._deny(HTTPStatus.FORBIDDEN, "확인 값이 없거나 맞지 않습니다")
                else:
                    status, body = fn(data)
                    self._json(status, body)
            elif path == "/api/intent":  # 이해 기록의 유형 바꾸기·합치기·빼기: 쿠키·Origin(문지기) + 이 컴퓨터 + CSRF
                fn = adapter.intent_fn
                if fn is None or not local:
                    self._deny(HTTPStatus.FORBIDDEN, "이 컴퓨터에서만 바꿀 수 있습니다")
                elif not self._csrf_ok(data):
                    self._deny(HTTPStatus.FORBIDDEN, "확인 값이 없거나 맞지 않습니다")
                else:
                    self._json(HTTPStatus.OK, fn(data))
            elif path == "/api/prohibit-undo":  # 금지 파일 [되돌리기]: 이 컴퓨터 + CSRF. 값은 받지 않고 항목 번호만 받는다
                fn = adapter.prohibit_undo_fn
                if fn is None or not local:
                    self._deny(HTTPStatus.FORBIDDEN, "이 컴퓨터에서만 바꿀 수 있습니다")
                elif not self._csrf_ok(data):
                    self._deny(HTTPStatus.FORBIDDEN, "확인 값이 없거나 맞지 않습니다")
                else:
                    self._json(HTTPStatus.OK, fn(data.get("id")))
            elif path == "/api/moves/stop":  # 파일 이동 [중지]: 이 컴퓨터 + CSRF
                if not local:
                    self._deny(HTTPStatus.FORBIDDEN, "이 컴퓨터에서만 중지할 수 있습니다")
                elif not self._csrf_ok(data):
                    self._deny(HTTPStatus.FORBIDDEN, "확인 값이 없거나 맞지 않습니다")
                else:
                    from ohbuba.tools.files_move import request_stop
                    bid = str(data.get("batch_id", ""))
                    self._json(HTTPStatus.OK, {"ok": True, "stopped": request_stop(bid), "batch_id": bid})
            elif path == "/api/moves/undo":  # 파일 이동 [전체 되돌리기]: 이 컴퓨터 + CSRF
                if not local:
                    self._deny(HTTPStatus.FORBIDDEN, "이 컴퓨터에서만 되돌릴 수 있습니다")
                elif not self._csrf_ok(data):
                    self._deny(HTTPStatus.FORBIDDEN, "확인 값이 없거나 맞지 않습니다")
                else:
                    from ohbuba.tools.files_move import MoveStore, undo_move_batch
                    bid = str(data.get("batch_id", ""))
                    res = undo_move_batch(bid)
                    updated = MoveStore().load(bid)
                    if updated is not None:
                        adapter.update_move_batch(updated.to_dict())
                    self._json(HTTPStatus.OK if res.get("ok") else HTTPStatus.NOT_FOUND, res)
            elif path == "/api/stopcard":  # 멈춤 제안 카드 단추(2F-50 PR-2): 쿠키·Origin(문지기) + 이 컴퓨터 + CSRF. 값은 받지 않고 카드 번호와 동작만 받는다
                fn = adapter.stopcard_fn
                if fn is None or not local:
                    self._deny(HTTPStatus.FORBIDDEN, "이 컴퓨터에서만 바꿀 수 있습니다")
                elif not self._csrf_ok(data):
                    self._deny(HTTPStatus.FORBIDDEN, "확인 값이 없거나 맞지 않습니다")
                else:
                    body = fn(str(data.get("id", "")), str(data.get("op", "")))
                    if body.get("ok") and data.get("op") == "apply" and data.get("resume") is True:
                        body["result"] = adapter.post_message("이어서 계속해 줘", local=True, session_id=server.session_id)
                    self._json(HTTPStatus.OK if body.get("ok") else HTTPStatus.CONFLICT, body)
            elif path == "/api/workbench/paste":  # 작업대 요약 붙여넣기(Rev 2.49): 쿠키·Origin + 이 컴퓨터 + CSRF
                fn = adapter.workbench_fn
                if fn is None or not local:
                    self._deny(HTTPStatus.FORBIDDEN, "작업대는 이 컴퓨터에서만 바꿉니다")
                elif not self._csrf_ok(data):
                    self._deny(HTTPStatus.FORBIDDEN, "확인 값이 없거나 맞지 않습니다")
                else:
                    status, body = fn("paste", data)
                    if status == 200 and body.get("message"):
                        body["result"] = adapter.post_message(body.pop("message"), local=True,
                                                              session_id=server.session_id)
                    self._json(status, body)
            elif path == "/api/approvals/preset":
                self._scope_preset(data)
            elif path == "/api/approvals/auto":
                self._auto_mode(data)
            elif path == "/api/approvals/level":
                self._approval_level(data, local)
            elif path == "/api/config":
                self._config_post(data)
            elif path == "/api/folders":  # 접근 폴더 더하기·빼기·쓰기: 쿠키·Origin(문지기) + 이 컴퓨터 + CSRF
                self._folders_post(data)
            elif path in ("/api/config/confirm", "/api/config/cancel", "/api/config/undo"):
                self._config_action(path, data)
            elif path.startswith("/api/connect"):
                self._connect_post(path, data)
            else:
                self._json(HTTPStatus.NOT_FOUND, {"error": "없는 주소입니다"})

        def _connect_post(self, path: str, data: dict[str, Any]) -> None:
            """변경·삭제·재시작은 loopback + CSRF. LAN이 켜져 있으면 삭제·해제·포트는 거부한다."""
            if not self._local():
                self._deny(HTTPStatus.FORBIDDEN, "이 컴퓨터에서 변경하세요")
                return
            if not self._csrf_ok(data):
                self._deny(HTTPStatus.FORBIDDEN, "확인 값이 없거나 맞지 않습니다")
                return
            flow = server.connect_flow
            # "이 컴퓨터"는 위에서 접속한 소켓 주소(loopback)로 이미 가렸다. 토큰 저장과 재시작은 LAN이 켜져 있어도
            # 이 컴퓨터에서 되게 두고(원격은 위에서 거부), 나머지 지우기·해제·포트는 LAN이 켜져 있는 동안 막는다
            sensitive = path in {"/api/connect/telegram/users/remove", "/api/connect/disconnect", "/api/connect/web/port"}
            if sensitive and server.lan_locked():
                self._deny(HTTPStatus.FORBIDDEN, LAN_DENIED)
                return
            if path == "/api/connect/web/lan" and server.lan and data.get("lan") is not False:
                # 이미 LAN으로 떠 있으면 끄는 것만 허용(loopback에서)
                self._deny(HTTPStatus.FORBIDDEN, LAN_DENIED)
                return
            try:
                result = _dispatch_connect(flow, path, data, server)
            except ConnectError as exc:
                self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "message": exc.what, "why": exc.why,
                                                    "next": exc.next_step})
                return
            if result is None:
                self._json(HTTPStatus.NOT_FOUND, {"error": "없는 주소입니다"})
                return
            body = result.as_dict()
            body.pop("token", None)
            self._json(HTTPStatus.OK if result.ok else HTTPStatus.BAD_REQUEST, body)

    return Handler


def _public_pairing(data: dict[str, Any]) -> dict[str, Any]:
    """연결 카드용 요약. 코드와 링크는 페어링 조회에서만 준다."""
    return {
        "active": bool(data.get("active")),
        "paired": bool(data.get("paired")),
        "remaining_sec": data.get("remaining_sec") or 0,
        "attempts_left": data.get("attempts_left"),
        "discarded": bool(data.get("discarded")),
        "bot_name": data.get("bot_name"),
    }


def _lock_changed(flow: ConnectFlow, server: WebServer) -> Any:
    rt = server.telegram_runtime
    if rt is not None:
        rt.sync()
        if rt.adapter is not None:
            rt.adapter.refresh_lock()  # 잠그면 텔레그램 작업을 바로 멈춘다
    return flow.telegram_state(rt)


def _dispatch_connect(flow: ConnectFlow, path: str, data: dict[str, Any], server: WebServer) -> Any:
    if path == "/api/connect/telegram/token":
        return flow.verify_token(str(data.get("token") or ""))
    if path == "/api/connect/telegram/pairing":
        return flow.start_pairing()
    if path == "/api/connect/telegram/reconnect":
        rt = server.telegram_runtime
        if rt is not None:
            rt.paused_for_pairing = False
            rt.sync()
        return flow.telegram_state(rt)
    if path == "/api/connect/telegram/unlock":
        telegram_lock.unlock(flow.ctx.config_path)
        return _lock_changed(flow, server)
    if path == "/api/connect/telegram/lock":
        telegram_lock.lock(flow.ctx.config_path)
        return _lock_changed(flow, server)
    if path == "/api/connect/telegram/questions/list":
        return FlowResult(True, "", {"questions": telegram_lock.questions()})
    if path == "/api/connect/telegram/questions":
        raw = data.get("items")
        try:
            telegram_lock.set_questions([(str(i.get("q") or ""), str(i.get("a") or "")) for i in raw or []
                                         if isinstance(i, dict)], config_path=flow.ctx.config_path)
        except ValueError as exc:
            raise ConnectError(str(exc), "질문을 저장하지 않았습니다.", "고친 뒤 다시 저장하세요.") from None
        return FlowResult(True, "본인 확인 질문을 저장했습니다.", {})
    if path == "/api/connect/telegram/answer":
        answers = data.get("answers")
        result = telegram_lock.unlock_with_answers([str(a) for a in answers] if isinstance(answers, list) else [],
                                                   config_path=flow.ctx.config_path)
        if result != telegram_lock.OK:
            raise ConnectError(telegram_lock.TEXT[result], "잠금은 그대로입니다.", "다시 답하거나 [잠금 풀기]를 누르세요.")
        return _lock_changed(flow, server)
    if path == "/api/connect/telegram/users/remove":
        return flow.remove_user(str(data.get("user_id") or ""))
    if path == "/api/connect/disconnect":
        return flow.disconnect(str(data.get("channel") or ""), confirm=bool(data.get("confirm")))
    if path == "/api/connect/web/lan":
        if "lan" not in data:
            raise ConnectError("LAN 값이 없습니다.", "저장하지 않았습니다.", "켜기 또는 끄기를 지정하세요.")
        result = flow.set_web(lan=bool(data.get("lan")))
        if data.get("lan") and not server.lan:
            # 주소와 QR 문자열은 loopback 응답에만. 로그에는 쓰지 않는다.
            return result
        result.data.pop("addresses", None)
        result.data.pop("qr_text", None)
        return result
    if path == "/api/connect/web/port":
        try:
            port = int(data.get("port"))
        except (TypeError, ValueError):
            raise ConnectError("포트가 숫자가 아닙니다.", "저장하지 않았습니다.", "숫자 포트를 입력하세요.") from None
        return flow.set_web(port=port)
    if path == "/api/connect/restart":
        return flow.restart()
    if path == "/api/connect/phone":  # [폰에서 열기]: 이 컴퓨터(loopback)와 CSRF는 _connect_post가 이미 확인했다
        return server.phone_link()
    return None


def static_dir() -> Path:
    return Path(str(resources.files("ohbuba.gateway.web").joinpath("static")))
