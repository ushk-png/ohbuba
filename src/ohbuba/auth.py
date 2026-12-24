"""xAI 구독 OAuth(Authorization Code + PKCE). ohbuba 전용 토큰 파일을 따로 쓴다.

토큰은 `<ohbuba 홈>/auth.json`에만 저장한다(POSIX는 0600). 설정 파일, 로그, 보고서,
커밋에는 넣지 않는다. 갱신 토큰이 돌려 쓰이므로 다른 프로그램의 토큰 파일과 공유하지 않는다.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import os
import queue
import re
import secrets
import shlex
import shutil
import sys
import threading
import time
import webbrowser
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from ohbuba import __version__
from ohbuba.config import ohbuba_home
from ohbuba.errors import OhbubaError

ISSUER = "https://auth.x.ai"
CLIENT_ID = "b1a00492-073a-47ea-816f-4c329264a828"
# xAI가 최소 버전보다 낮은 클라이언트를 HTTP 426으로 거절하므로, 환경변수로 덮어쓸 수 있게 한다.
CLIENT_VERSION = os.environ.get("OHBUBA_XAI_CLIENT_VERSION", "").strip() or "1.0.42"
ALLOWED_CALLBACK_ORIGIN = "https://accounts.x.ai"
SCOPES = (
    "openid",
    "profile",
    "email",
    "offline_access",
    "grok-cli:access",
    "api:access",
    "conversations:read",
    "conversations:write",
    "workspaces:read",
    "workspaces:write",
)
REFRESH_MARGIN_MS = 5 * 60 * 1000
DEFAULT_TTL_S = 60 * 60
HTTP_TIMEOUT_S = 15.0
LOCK_WAIT_S = 20.0  # 다른 갱신이 끝나기를 기다리는 시간: 갱신 요청 하나(HTTP_TIMEOUT_S)가 끝까지 걸려도 기다릴 수 있게 그보다 길게(2F-54 PR 8a-2)
LOGIN_COMMAND = "ohbuba login"
_IS_WINDOWS = os.name == "nt"
_NEEDS_QUOTES = re.compile(r"[\s'\"$`\\!&;|<>()*?\[\]{}#~^]")


class AuthError(OhbubaError):
    pass


def login_command() -> str:
    """터미널에 그대로 칠 수 있는 로그인 명령. 가상환경을 켜지 않은 새 터미널처럼 `ohbuba`가 PATH에 없으면 이 설치의 전체 경로를 쓴다."""
    if shutil.which("ohbuba"):
        return LOGIN_COMMAND
    exe = Path(sys.executable).parent / ("ohbuba.exe" if _IS_WINDOWS else "ohbuba")
    if not exe.is_file():
        return LOGIN_COMMAND
    shown = str(exe)
    if _IS_WINDOWS:  # Windows: 공백이 있으면 큰따옴표. ~ 축약은 PowerShell·cmd에서 통하지 않으므로 쓰지 않는다
        return f'"{shown}" login' if " " in shown else f"{shown} login"
    if _NEEDS_QUOTES.search(shown):  # 한글 같은 글자는 그대로 두고, 공백·셸 특수문자가 있을 때만 따옴표를 붙인다
        return f"{shlex.quote(shown)} login"
    home = str(Path.home())
    if shown.startswith(home + os.sep):  # 사용자 이름이 든 홈 경로는 ~로 줄인다(Telegram으로도 가는 문구, 셸이 ~를 풀어 준다)
        shown = "~" + shown[len(home):]
    return f"{shown} login"


def _login_hint() -> str:
    return f"`{login_command()}`을 실행해 다시 로그인하세요."


@dataclass(frozen=True)
class Token:
    access: str
    refresh: str | None
    expires: int  # 만료 시각(epoch 밀리초)
    account_id: str | None = None

    def is_fresh(self, now_ms: int, margin_ms: int = REFRESH_MARGIN_MS) -> bool:
        return bool(self.access) and self.expires > now_ms + max(0, margin_ms)

    @classmethod
    def from_dict(cls, value: Any) -> Token | None:
        if not isinstance(value, dict):
            return None
        access = value.get("access")
        if not isinstance(access, str) or not access:
            return None
        refresh = value.get("refresh")
        account = value.get("account_id")
        try:
            expires = int(value.get("expires") or 0)
        except (TypeError, ValueError):
            expires = 0
        return cls(
            access=access,
            refresh=refresh if isinstance(refresh, str) and refresh else None,
            expires=expires,
            account_id=account if isinstance(account, str) and account else None,
        )


def now_ms() -> int:
    return int(time.time() * 1000)


# ---------------------------------------------------------------- 저장


def token_path() -> Path:
    return ohbuba_home() / "auth.json"


def load_token() -> Token | None:
    try:
        return Token.from_dict(json.loads(token_path().read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None


def save_token(token: Token) -> None:
    path = token_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(path.parent, 0o700)
    tmp = path.with_name(f"{path.name}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(asdict(token), indent=2))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()


def remove_token() -> bool:
    with _lock():
        try:
            token_path().unlink()
        except FileNotFoundError:
            return False
    return True


@contextlib.contextmanager
def _lock(timeout_s: float = LOCK_WAIT_S) -> Iterator[None]:
    """프로세스 사이 잠금. 토큰 갱신이 겹쳐 갱신 토큰이 무효화되는 일을 막는다."""
    lock = token_path().with_suffix(".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            break
        except FileExistsError:
            with contextlib.suppress(OSError):
                if time.time() - lock.stat().st_mtime > 60:  # 죽은 프로세스의 잠금
                    lock.unlink()
                    continue
            if time.monotonic() > deadline:
                raise AuthError(
                    "토큰 파일 잠금을 얻지 못함",
                    "다른 ohbuba 프로세스가 토큰을 갱신 중일 수 있습니다.",
                    f"잠시 뒤 다시 시도하세요. 계속되면 {lock.name} 파일을 지우세요.",
                ) from None
            time.sleep(0.1)
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            lock.unlink()


# ---------------------------------------------------------------- 순수 도우미


def generate_pkce() -> tuple[str, str]:
    verifier = _b64url(secrets.token_bytes(32))
    return verifier, _b64url(hashlib.sha256(verifier.encode("ascii")).digest())


def _b64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def build_authorize_url(
    endpoint: str, *, redirect_uri: str, challenge: str, state: str, nonce: str
) -> str:
    params = {
        "response_type": "code",
        "client_id": CLIENT_ID,
        "redirect_uri": redirect_uri,
        "scope": " ".join(SCOPES),
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
        "nonce": nonce,
        "referrer": "ohbuba",
    }
    return f"{endpoint}?{urlencode(params)}"


def validate_endpoint(value: Any, label: str) -> str:
    """탐색 문서가 알려 준 주소가 auth.x.ai의 https 주소일 때만 믿는다."""
    bad = AuthError(
        f"로그인 {label} 주소를 믿을 수 없음",
        "auth.x.ai의 https 주소가 아닙니다.",
        "재시도하지 말고 사용자에게 알리세요(네트워크 가로채기 가능성).",
    )
    if not isinstance(value, str):
        raise bad
    parsed = urlsplit(value)
    try:
        port = parsed.port
    except ValueError:
        raise bad from None
    if (
        parsed.scheme != "https"
        or parsed.hostname != "auth.x.ai"
        or parsed.username is not None
        or parsed.password is not None
        or port not in (None, 443)
    ):
        raise bad
    return value


def parse_pasted(text: str) -> tuple[str | None, str | None]:
    """붙여 넣은 콜백 주소 또는 인증 코드에서 (code, state)를 뽑는다."""
    text = text.strip()
    if "://" in text or text.startswith("?") or "code=" in text:
        params = parse_qs(urlsplit(text).query or text.lstrip("?"))
        code = (params.get("code") or [None])[0]
        state = (params.get("state") or [None])[0]
        return code, state
    return (text or None), None


def token_from_response(
    payload: dict[str, Any], *, account_id: str | None, previous_refresh: str | None = None
) -> Token:
    try:
        expires_in = max(1, int(payload.get("expires_in") or DEFAULT_TTL_S))
    except (TypeError, ValueError):
        expires_in = DEFAULT_TTL_S
    refresh = payload.get("refresh_token")
    if not isinstance(refresh, str) or not refresh:
        refresh = previous_refresh
    return Token(
        access=payload["access_token"],
        refresh=refresh,
        expires=now_ms() + expires_in * 1000,
        account_id=account_id,
    )


def _http_error(response: httpx.Response, action: str) -> AuthError:
    detail = ""
    with contextlib.suppress(ValueError):
        payload = response.json()
        if isinstance(payload, dict):
            parts = [payload.get("error"), payload.get("error_description") or payload.get("message")]
            detail = ": ".join(str(p)[:200] for p in parts if isinstance(p, str) and p)
    return AuthError(
        f"xAI 로그인 {action} 실패(HTTP {response.status_code})",
        detail or "제공자가 이유를 알려 주지 않았습니다.",
        _login_hint() if response.status_code in (400, 401) else
        "HTTP 426이면 환경변수 OHBUBA_XAI_CLIENT_VERSION으로 최신 클라이언트 버전을 지정하세요.",
    )


def _token_payload(response: httpx.Response) -> dict[str, Any]:
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if not isinstance(payload, dict) or not isinstance(payload.get("access_token"), str):
        raise AuthError("로그인 응답에 액세스 토큰이 없음", "형식이 예상과 다릅니다.", _login_hint())
    return payload


def _version_headers() -> dict[str, str]:
    return {"x-grok-client-version": CLIENT_VERSION}


# ---------------------------------------------------------------- 토큰 사용


def refresh_token(token: Token, http: httpx.Client) -> Token:
    data = {"grant_type": "refresh_token", "refresh_token": token.refresh or "", "client_id": CLIENT_ID}
    try:
        response = http.post(f"{ISSUER}/oauth2/token", data=data, headers=_version_headers())
    except httpx.HTTPError as exc:
        raise AuthError(
            "로그인 갱신 중 연결 실패", type(exc).__name__, "네트워크를 확인한 뒤 다시 시도하세요."
        ) from exc
    if not response.is_success:
        raise _http_error(response, "갱신")
    return token_from_response(
        _token_payload(response), account_id=token.account_id, previous_refresh=token.refresh
    )


def get_access_token(*, force_refresh: bool = False, http: httpx.Client | None = None) -> str:
    """쓸 수 있는 액세스 토큰을 돌려준다. 만료가 가까우면 잠금을 잡고 갱신한다."""
    not_signed_in = AuthError("xAI에 로그인되어 있지 않음", "저장된 토큰이 없습니다.", _login_hint())
    token = load_token()
    if token is None:
        raise not_signed_in
    if not force_refresh and token.is_fresh(now_ms()):
        return token.access
    expired = AuthError("xAI 로그인이 만료됨", "갱신 토큰이 없거나 거절됐습니다.", _login_hint())
    if not token.refresh:
        if not force_refresh and token.expires > now_ms():
            return token.access
        raise expired
    own = http is None
    client = http or httpx.Client(timeout=HTTP_TIMEOUT_S)
    try:
        with _lock():
            latest = load_token()
            if latest is None:
                raise not_signed_in
            if not force_refresh and latest.is_fresh(now_ms()):
                return latest.access
            if not latest.refresh:
                raise expired
            refreshed = refresh_token(latest, client)
            save_token(refreshed)
            return refreshed.access
    finally:
        if own:
            client.close()


# ---------------------------------------------------------------- 로그인


@dataclass(frozen=True)
class _Callback:
    code: str | None = None
    state: str | None = None
    error: str | None = None


def _callback_page(title: str, message: str) -> str:
    return (
        '<!doctype html><html lang="ko"><head><meta charset="utf-8">'
        f"<title>{title}</title></head><body style=\"font:16px system-ui;margin:3rem\">"
        f"<h1>{title}</h1><p>{message}</p></body></html>"
    )


def _make_callback_server(
    expected_state: str, results: queue.Queue[_Callback], *, back_to: str = "터미널"
) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def _cors(self) -> None:
            origin = self.headers.get("Origin")
            if origin == ALLOWED_CALLBACK_ORIGIN:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Private-Network", "true")

        def do_OPTIONS(self) -> None:  # noqa: N802
            if self.path.split("?", 1)[0] != "/callback":
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            self.send_response(HTTPStatus.NO_CONTENT)
            self._cors()
            self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
            self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlsplit(self.path)
            if parsed.path != "/callback":
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            params = parse_qs(parsed.query)
            code = (params.get("code") or [None])[0]
            state = (params.get("state") or [None])[0]
            error = (params.get("error_description") or params.get("error") or [None])[0]
            if code and state and hmac.compare_digest(state, expected_state):
                result = _Callback(code=code, state=state)
                title, message = "로그인 완료", f"이 탭을 닫고 {back_to}로 돌아가세요."
            elif code:
                result = _Callback(error="state 불일치")
                title, message = "로그인 실패", "응답을 검증하지 못했습니다. 다시 시도하세요."
            else:
                result = _Callback(error=error or "접근 거부")
                title, message = "로그인 거부됨", f"{back_to}로 돌아가 다시 시도하세요."
            with contextlib.suppress(queue.Full):
                results.put_nowait(result)
            body = _callback_page(title, message).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self._cors()
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: Any) -> None:
            return  # 주소의 질의 문자열에 인증 코드가 있다.

    return ThreadingHTTPServer(("127.0.0.1", 0), Handler)


def _discover(http: httpx.Client) -> dict[str, str | None]:
    try:
        response = http.get(f"{ISSUER}/.well-known/openid-configuration")
    except httpx.HTTPError as exc:
        raise AuthError(
            "xAI 로그인 서버에 연결하지 못함", type(exc).__name__, "네트워크를 확인하세요."
        ) from exc
    if not response.is_success:
        raise _http_error(response, "탐색")
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if str(payload.get("issuer", "")).rstrip("/") != ISSUER:
        raise AuthError(
            "로그인 서버 발급자가 예상과 다름", "탐색 문서의 issuer 불일치", "사용자에게 알리세요."
        )
    userinfo = payload.get("userinfo_endpoint")
    return {
        "authorize": validate_endpoint(payload.get("authorization_endpoint"), "인증"),
        "token": validate_endpoint(payload.get("token_endpoint"), "토큰"),
        "userinfo": validate_endpoint(userinfo, "사용자 정보") if userinfo else None,
    }


def _fetch_account(endpoint: str | None, access: str, http: httpx.Client) -> str | None:
    if not endpoint:
        return None
    try:
        response = http.get(endpoint, headers={"Authorization": f"Bearer {access}"})
        payload = response.json() if response.is_success else None
    except (httpx.HTTPError, ValueError):
        return None
    if isinstance(payload, dict):
        for key in ("email", "preferred_username", "name", "sub"):
            if isinstance(payload.get(key), str) and payload[key]:
                return payload[key]
    return None


def _exchange_and_save(
    client: httpx.Client, endpoints: dict[str, str | None], code: str, redirect_uri: str, verifier: str
) -> Token:
    """인증 코드를 토큰으로 바꿔 저장한다(터미널 로그인과 웹 로그인이 같이 쓴다)."""
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": CLIENT_ID,
        "code_verifier": verifier,
    }
    try:
        response = client.post(str(endpoints["token"]), data=data, headers=_version_headers())
    except httpx.HTTPError as exc:
        raise AuthError("로그인 코드 교환 중 연결 실패", type(exc).__name__, _login_hint()) from exc
    if not response.is_success:
        raise _http_error(response, "코드 교환")
    payload = _token_payload(response)
    account = _fetch_account(endpoints["userinfo"], payload["access_token"], client)
    token = token_from_response(payload, account_id=account)
    with _lock():
        save_token(token)
    return token


def login(
    *,
    print_fn: Callable[[str], None] = print,
    prompt_fn: Callable[[str], str] | None = None,
    open_browser: Callable[[str], bool] = webbrowser.open,
    timeout_s: float = 600.0,
    http: httpx.Client | None = None,
) -> Token:
    """브라우저 로그인을 하고 토큰을 저장한다. 브라우저가 안 열리면 콜백 주소를 붙여 넣는다."""
    own = http is None
    client = http or httpx.Client(timeout=HTTP_TIMEOUT_S)
    results: queue.Queue[_Callback] = queue.Queue(maxsize=1)
    server: ThreadingHTTPServer | None = None
    stop = threading.Event()
    try:
        endpoints = _discover(client)
        verifier, challenge = generate_pkce()
        state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        server = _make_callback_server(state, results)
        redirect_uri = f"http://127.0.0.1:{server.server_port}/callback"
        url = build_authorize_url(
            str(endpoints["authorize"]),
            redirect_uri=redirect_uri,
            challenge=challenge,
            state=state,
            nonce=nonce,
        )

        def serve() -> None:
            assert server is not None
            server.timeout = 0.2
            try:
                while not stop.is_set():
                    server.handle_request()
            except (OSError, ValueError):
                pass  # 정리 중 소켓이 닫힌 경우

        threading.Thread(target=serve, name="ohbuba-oauth-callback", daemon=True).start()
        print_fn(f"브라우저에서 xAI 로그인 창을 엽니다. 열리지 않으면 이 주소로 가세요:\n{url}")
        opened = False
        with contextlib.suppress(Exception):
            opened = bool(open_browser(url))
        if not opened and prompt_fn is not None:
            code, got_state = parse_pasted(prompt_fn("로그인 뒤 주소창의 전체 주소(또는 코드)를 붙여 넣으세요"))
            callback = _Callback(code=code, state=got_state)
        else:
            try:
                callback = results.get(timeout=timeout_s)
            except queue.Empty:
                raise AuthError(
                    "로그인 응답을 기다리다 시간이 지남", f"{timeout_s:.0f}초", _login_hint()
                ) from None
        if callback.error:
            raise AuthError("xAI 로그인이 완료되지 않음", callback.error, _login_hint())
        if not callback.code:
            raise AuthError("로그인 응답에 인증 코드가 없음", "코드를 받지 못했습니다.", _login_hint())
        if callback.state and not hmac.compare_digest(callback.state, state):
            raise AuthError("로그인 검증 실패", "state가 일치하지 않습니다.", _login_hint())
        return _exchange_and_save(client, endpoints, callback.code, redirect_uri, verifier)
    finally:
        stop.set()
        if server is not None:
            server.server_close()
        if own:
            client.close()


class WebLogin:
    """웹 화면에서 하는 브라우저 로그인. 터미널 `login()`과 같은 PKCE 흐름이다.

    start()가 로그인 주소만 돌려주고(브라우저는 화면이 연다), 콜백 서버와 코드 교환은 뒷 스레드가 맡는다. 한 번에 하나만 돌고,
    제한 시간이 지나거나 cancel()하면 콜백 서버를 닫는다. 토큰은 auth.json에만 저장하고 화면에는 상태 글자만 준다."""

    def __init__(self, *, timeout_s: float = 600.0, http_factory: Callable[[], httpx.Client] | None = None) -> None:
        self._timeout_s = timeout_s
        self._http_factory = http_factory or (lambda: httpx.Client(timeout=HTTP_TIMEOUT_S))
        self._lock = threading.Lock()
        self._state = "idle"  # idle | waiting | done | error | cancelled
        self._error: str | None = None
        self._url: str | None = None
        self._stop = threading.Event()

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {"state": self._state, "error": self._error}

    def start(self) -> str:
        """로그인 주소를 돌려준다. 이미 기다리는 중이면 같은 주소를 준다(탭을 다시 열 수 있게)."""
        with self._lock:
            if self._state == "waiting" and self._url:
                return self._url
            client = self._http_factory()
            try:
                endpoints = _discover(client)
                verifier, challenge = generate_pkce()
                state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
                results: queue.Queue[_Callback] = queue.Queue(maxsize=1)
                server = _make_callback_server(state, results, back_to="어부바 화면")
            except BaseException:
                client.close()
                raise
            redirect_uri = f"http://127.0.0.1:{server.server_port}/callback"
            self._url = build_authorize_url(
                str(endpoints["authorize"]), redirect_uri=redirect_uri, challenge=challenge, state=state, nonce=nonce
            )
            self._state, self._error = "waiting", None
            self._stop = stop = threading.Event()
            threading.Thread(
                target=self._run, name="ohbuba-web-login", daemon=True,
                args=(client, endpoints, server, results, state, verifier, redirect_uri, stop),
            ).start()
            return self._url

    def cancel(self) -> None:
        with self._lock:
            if self._state == "waiting":
                self._state = "cancelled"
            self._stop.set()

    def _finish(self, stop: threading.Event, state: str, error: str | None = None) -> None:
        with self._lock:
            if self._stop is stop and self._state in ("waiting", "cancelled"):
                self._state = state if self._state == "waiting" else "cancelled"
                self._error = error if self._state == state else None

    def _run(self, client, endpoints, server, results, state, verifier, redirect_uri, stop) -> None:  # noqa: ANN001
        server.timeout = 0.2
        deadline = time.monotonic() + self._timeout_s
        callback: _Callback | None = None
        try:
            while not stop.is_set() and time.monotonic() < deadline and callback is None:
                server.handle_request()
                with contextlib.suppress(queue.Empty):
                    callback = results.get_nowait()
            if stop.is_set():
                return
            if callback is None:
                self._finish(stop, "error", "로그인 응답을 기다리다 시간이 지났습니다. 다시 시도하세요.")
                return
            if callback.error:
                self._finish(stop, "error", f"xAI 로그인이 완료되지 않았습니다: {callback.error}")
                return
            if not callback.code or not callback.state or not hmac.compare_digest(callback.state, state):
                self._finish(stop, "error", "로그인 응답을 검증하지 못했습니다. 다시 시도하세요.")
                return
            _exchange_and_save(client, endpoints, callback.code, redirect_uri, verifier)
            self._finish(stop, "done")
        except AuthError as exc:
            self._finish(stop, "error", exc.args[0] if exc.args else "로그인에 실패했습니다")
        except Exception as exc:  # 어떤 실패도 웹 서버를 멈추지 않는다(내용은 화면에 내보내지 않는다)
            self._finish(stop, "error", f"로그인에 실패했습니다({type(exc).__name__})")
        finally:
            with contextlib.suppress(Exception):
                server.server_close()
            client.close()


def user_agent() -> str:
    return f"ohbuba/{__version__} (python)"
