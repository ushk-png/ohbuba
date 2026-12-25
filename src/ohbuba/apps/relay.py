"""어부바 내장 LLM 릴레이. 외부 앱이 OpenAI 호환 서버로 알고 부르는 주소를 127.0.0.1에 연다.

- 기본 켜짐(`apps.relay_enabled`, 사용자 결정). 켜져 있어도 model: relay인 외부 앱을 띄울 때만 연다. 원격 채널은 열지 못한다.
- 키: 어부바가 외부 앱을 띄울 때마다 앱별 임시 키(`ohapp_…`)를 만들어 그 프로세스의 환경변수로만 넘긴다.
  여기에는 키의 해시만 메모리에 두고, 앱을 끄면 지운다. 어부바의 로그인 정보는 외부 앱에 가지 않는다.
- 받는 것: POST /v1/chat/completions(stream 포함), GET /v1/models, GET /health. 요청 1MB 이하.
  외부 앱 키: messages의 글(system·user·assistant)과 temperature·max_tokens·stream만 넘기고 나머지(tools 등)는 버린다.
- 모델은 앱마다 고정한다(요청의 model 값은 쓰지 않는다). 답을 120초 안에 못 받으면 끊는다.
- 앱별 하루 요청 수·토큰 수 상한을 넘으면 429. 요청 내용은 기록하지 않는다(시각·앱·토큰 수만 사용량에).
- 코딩 에이전트 키(`issue_coding`): "글만 전달"의 예외. 코딩 에이전트(OpenCode 등)는 도구를 스스로 실행하므로 tools·tool_calls·
  tool 결과 메시지까지 모델에 넘기고 답의 tool_calls를 돌려준다. 도구는 릴레이가 아니라 에이전트가 실행한다.
  내장 웹 검색은 켜지 않는다. 키·사용량 이름은 `coding:<이름>`이라 외부 앱과 섞이지 않고, 대기·크기·하루 상한은 따로 둔다(임시값)."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from ohbuba.apps.names import KEY_PREFIX
from ohbuba.apps.store import AppStore
from ohbuba.models.base import ToolCall

BODY_MAX = 1024 * 1024
DRAIN_TIMEOUT = 3.0  # 거절한 요청의 본문을 비우는 데 쓰는 최대 시간(초)
ANSWER_TIMEOUT = 120.0
ROLES = ("system", "user", "assistant")
# 코딩 에이전트 모드 임시값(시범 측정 전의 추정이며 측정으로 고친다). 에이전트는 도구 한 번마다 모델을 한 번 부르고
# 매번 대화 전체를 다시 보내므로 외부 앱보다 크게 잡는다.
CODING_PREFIX = "coding:"  # 사용량·키 이름 앞글자. 외부 앱 이름에는 ':'를 쓸 수 없어 겹치지 않는다
CODING_BODY_MAX = 8 * 1024 * 1024
CODING_ANSWER_TIMEOUT = 300.0
CODING_DAILY_REQUESTS = 1000
CODING_DAILY_TOKENS = 20_000_000
CODING_REASONING_KEEP = 256  # 호출 id별로 메모리에 두는 추론 상태의 최대 개수
HOSTS = ("127.0.0.1", "localhost")


class DailyBudgetStop(Exception):
    """어부바의 하루 비용 상한(budget.daily_usd)에 닿아 모델을 부르지 않는다(코딩 에이전트 키는 429로 돌려준다)."""


@dataclass(frozen=True)
class RelayAnswer:
    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    tool_calls: tuple[ToolCall, ...] = ()  # 코딩 에이전트 키에서만 쓴다
    reasoning: tuple[dict[str, Any], ...] = ()  # 모델이 돌려준 불투명한 추론 상태(코딩 에이전트 키에서만, 메모리에만 둔다)


# backend(앱 이름, 고정 모델, 메시지, 최대 토큰, 온도, 시간 상한) -> 답
Backend = Callable[[str, str, list[dict[str, str]], int | None, float | None, float], RelayAnswer]
# coding_backend(앱 이름, 고정 모델, 메시지, 도구 정의, 최대 토큰, 온도, 시간 상한) -> 답. 메시지는 chat 형식(tool_calls·tool 포함)
CodingBackend = Callable[[str, str, list[dict[str, Any]], list[dict[str, Any]], int | None, float | None, float], RelayAnswer]


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def filter_messages(raw: Any) -> list[dict[str, str]]:
    """글만 남긴다: 역할은 system·user·assistant, 내용은 글이나 글 조각 목록. 나머지 필드와 역할은 버린다."""
    out: list[dict[str, str]] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or item.get("role") not in ROLES:
            continue
        content = item.get("content")
        if isinstance(content, list):
            content = "\n".join(str(p.get("text") or "") for p in content if isinstance(p, dict) and p.get("type") == "text")
        if isinstance(content, str) and content:
            out.append({"role": str(item["role"]), "content": content})
    return out


def _text_of(content: Any) -> str:
    if isinstance(content, list):
        return "\n".join(str(p.get("text") or "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return content if isinstance(content, str) else ""


def filter_coding_messages(raw: Any) -> list[dict[str, Any]]:
    """코딩 에이전트용: system(developer 포함)·user·assistant(tool_calls 포함)·tool 메시지를 chat 형식으로 정리한다.
    글이 아닌 조각(이미지 등)과 알 수 없는 역할·필드는 버린다."""
    out: list[dict[str, Any]] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        role, text = item.get("role"), _text_of(item.get("content"))
        if role in ("system", "developer") and text:
            out.append({"role": "system", "content": text})
        elif role == "user" and text:
            out.append({"role": "user", "content": text})
        elif role == "tool" and isinstance(item.get("tool_call_id"), str) and item["tool_call_id"]:
            out.append({"role": "tool", "tool_call_id": item["tool_call_id"], "content": text})  # 빈 결과도 결과다
        elif role == "assistant":
            calls = []
            for c in item.get("tool_calls") or []:
                fn = c.get("function") if isinstance(c, dict) else None
                if isinstance(fn, dict) and isinstance(c.get("id"), str) and c["id"] and isinstance(fn.get("name"), str):
                    args = fn.get("arguments")
                    calls.append({"id": c["id"], "type": "function",
                                  "function": {"name": fn["name"], "arguments": args if isinstance(args, str) and args else "{}"}})
            if text or calls:
                msg: dict[str, Any] = {"role": "assistant", "content": text}
                if calls:
                    msg["tool_calls"] = calls
                out.append(msg)
    return out


def filter_tools(raw: Any) -> list[dict[str, Any]]:
    """코딩 에이전트의 함수 도구 정의만 남긴다(이름·설명·인자 스키마)."""
    out: list[dict[str, Any]] = []
    for t in raw if isinstance(raw, list) else []:
        fn = t.get("function") if isinstance(t, dict) and t.get("type") == "function" else None
        if isinstance(fn, dict) and isinstance(fn.get("name"), str) and fn["name"]:
            params = fn.get("parameters")
            out.append({"type": "function", "function": {
                "name": fn["name"], "description": str(fn.get("description") or ""),
                "parameters": params if isinstance(params, dict) else {"type": "object", "properties": {}}}})
    return out


class _Server(ThreadingHTTPServer):
    # Windows의 SO_REUSEADDR은 남이 쓰는 포트에도 열려 버려서, 빈 포트로 넘어가려면 꺼야 한다
    allow_reuse_address = sys.platform != "win32"


class Relay:
    def __init__(self, store: AppStore, backend: Backend, *, port: int, daily_requests: int, daily_tokens: int,
                 coding_backend: CodingBackend | None = None) -> None:
        self.store = store
        self.backend = backend
        self.coding_backend = coding_backend
        self.coding_daily_requests = CODING_DAILY_REQUESTS
        self.coding_daily_tokens = CODING_DAILY_TOKENS
        self._coding: set[str] = set()  # 코딩 에이전트 키의 앱 이름("coding:…")
        self._reasoning: dict[str, dict[str, tuple[dict[str, Any], ...]]] = {}  # 앱 → 호출 id → 추론 상태(메모리에만)
        self.port = port
        self._wanted_port = port  # 설정한 포트. 다른 프로그램이 쓰고 있으면 이번에만 빈 포트를 쓴다
        self.daily_requests = daily_requests
        self.daily_tokens = daily_tokens
        self._keys: dict[str, tuple[str, str]] = {}  # 키 해시 → (앱, 고정 모델)
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None

    # ------------------------------------------------------------ 키
    def issue(self, app: str, model: str) -> str:
        """앱을 띄울 때마다 새 임시 키. 같은 앱의 이전 키는 지운다."""
        key = KEY_PREFIX + secrets.token_urlsafe(32)
        with self._lock:
            self._keys = {h: v for h, v in self._keys.items() if v[0] != app}
            self._keys[_hash(key)] = (app, model)
        return key

    def issue_coding(self, name: str, model: str) -> str:
        """코딩 에이전트 실행마다 새 임시 키. 같은 이름의 이전 코딩 키는 지운다. 외부 앱 키에는 손대지 않는다."""
        if self.coding_backend is None:
            raise RuntimeError("코딩 에이전트 모드의 모델 연결이 없습니다")
        app = CODING_PREFIX + name
        key = KEY_PREFIX + secrets.token_urlsafe(32)
        with self._lock:
            self._keys = {h: v for h, v in self._keys.items() if v[0] != app}
            self._keys[_hash(key)] = (app, model)
            self._coding.add(app)
            self._reasoning.pop(app, None)
        return key

    def revoke_coding(self, name: str) -> None:
        """코딩 키와 그 추론 상태만 지운다. 다른 앱의 키와 서버는 그대로 둔다."""
        self.revoke(CODING_PREFIX + name)

    def revoke(self, app: str) -> None:
        with self._lock:
            self._keys = {h: v for h, v in self._keys.items() if v[0] != app}
            self._coding.discard(app)
            self._reasoning.pop(app, None)

    def has_keys(self) -> bool:
        with self._lock:
            return bool(self._keys)

    def who(self, header: str) -> tuple[str, str] | None:
        if not header.startswith("Bearer "):
            return None
        digest = _hash(header[7:].strip())
        with self._lock:
            for h, value in self._keys.items():
                if hmac.compare_digest(h, digest):
                    return value
        return None

    # ------------------------------------------------------------ 서버
    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def running(self) -> bool:
        return self._server is not None

    def start(self) -> None:
        if self._server is not None:
            return
        relay = self

        class Handler(_Handler):
            owner = relay

        try:
            server = _Server(("127.0.0.1", self._wanted_port), Handler)
        except OSError:  # 설정한 포트가 막혀 있다: 운영체제가 주는 빈 포트(같은 127.0.0.1)를 쓴다
            server = _Server(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        self.port = server.server_address[1]
        self._server = server
        threading.Thread(target=server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        server, self._server = self._server, None
        with self._lock:
            self._keys.clear()
            self._coding.clear()
            self._reasoning.clear()
        if server is not None:
            server.shutdown()
            server.server_close()

    # ------------------------------------------------------------ 처리
    def is_coding(self, app: str) -> bool:
        with self._lock:
            return app in self._coding

    def _remember(self, app: str, answer: RelayAnswer) -> None:
        """xAI는 store=False라 추론 상태를 다음 호출에 되돌려 보내야 한다. 호출 id별로 메모리에만 두고 폐기 때 지운다."""
        if not answer.reasoning or not answer.tool_calls:
            return
        with self._lock:
            book = self._reasoning.setdefault(app, {})
            for call in answer.tool_calls:
                book[call.id] = answer.reasoning
            while len(book) > CODING_REASONING_KEEP:
                book.pop(next(iter(book)))

    def _attach_reasoning(self, app: str, messages: list[dict[str, Any]]) -> None:
        with self._lock:
            book = dict(self._reasoning.get(app) or {})
        for msg in messages:
            if msg["role"] == "assistant" and msg.get("tool_calls"):
                for call in msg["tool_calls"]:
                    if call["id"] in book:
                        msg["x_reasoning"] = list(book[call["id"]])
                        break

    def _handle_coding(self, app: str, model: str, body: dict[str, Any]) -> tuple[int, RelayAnswer | str]:
        messages = filter_coding_messages(body.get("messages"))
        if not messages or self.coding_backend is None:
            return 400, "messages에 글이 없습니다"
        used = self.store.usage_today(app)
        if used["requests"] >= self.coding_daily_requests:
            return 429, f"오늘 코딩 에이전트 요청 수 상한({self.coding_daily_requests}회)에 닿았습니다"
        if used["tokens"] >= self.coding_daily_tokens:
            return 429, f"오늘 코딩 에이전트 토큰 상한({self.coding_daily_tokens})에 닿았습니다"
        max_tokens = body.get("max_tokens")
        max_tokens = max_tokens if isinstance(max_tokens, int) and not isinstance(max_tokens, bool) and max_tokens > 0 else None
        temp = body.get("temperature")
        temp = float(temp) if isinstance(temp, (int, float)) and not isinstance(temp, bool) else None
        self._attach_reasoning(app, messages)
        self.store.add_usage(app, requests=1)
        try:
            answer = self.coding_backend(app, model, messages, filter_tools(body.get("tools")), max_tokens, temp, CODING_ANSWER_TIMEOUT)
        except DailyBudgetStop as exc:
            return 429, str(exc)
        except TimeoutError:
            return 504, f"{int(CODING_ANSWER_TIMEOUT)}초 안에 답을 받지 못해 끊었습니다"
        except Exception as exc:  # noqa: BLE001 - 모델 오류의 종류만 돌려준다(내용·비밀은 보내지 않는다)
            return 502, f"모델 호출 실패: {type(exc).__name__}"
        self.store.add_usage(app, tokens=answer.input_tokens + answer.output_tokens)
        self._remember(app, answer)
        return 200, answer

    def handle_chat(self, app: str, model: str, body: dict[str, Any]) -> tuple[int, RelayAnswer | str]:
        if self.is_coding(app):
            return self._handle_coding(app, model, body)
        messages = filter_messages(body.get("messages"))
        if not messages:
            return 400, "messages에 글이 없습니다"
        used = self.store.usage_today(app)
        if self.daily_requests and used["requests"] >= self.daily_requests:
            return 429, f"오늘 요청 수 상한({self.daily_requests}회)에 닿았습니다"
        if self.daily_tokens and used["tokens"] >= self.daily_tokens:
            return 429, f"오늘 토큰 상한({self.daily_tokens})에 닿았습니다"
        max_tokens = body.get("max_tokens")
        max_tokens = max_tokens if isinstance(max_tokens, int) and not isinstance(max_tokens, bool) and max_tokens > 0 else None
        temp = body.get("temperature")
        temp = float(temp) if isinstance(temp, (int, float)) and not isinstance(temp, bool) else None
        self.store.add_usage(app, requests=1)
        try:
            answer = self.backend(app, model, messages, max_tokens, temp, ANSWER_TIMEOUT)
        except TimeoutError:
            return 504, f"{int(ANSWER_TIMEOUT)}초 안에 답을 받지 못해 끊었습니다"
        except Exception as exc:  # noqa: BLE001 - 모델 오류의 종류만 돌려준다(내용·비밀은 보내지 않는다)
            return 502, f"모델 호출 실패: {type(exc).__name__}"
        self.store.add_usage(app, tokens=answer.input_tokens + answer.output_tokens)
        return 200, answer


class _Handler(BaseHTTPRequestHandler):
    owner: Relay
    server_version = "ohbuba-relay"
    sys_version = ""

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - 요청 기록을 남기지 않는다
        return

    def _json(self, status: int, body: dict[str, Any]) -> None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _error(self, status: int, message: str) -> None:
        self._json(status, {"error": {"message": message, "type": HTTPStatus(status).phrase}})

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
        return host in HOSTS

    def _client(self) -> tuple[str, str] | None:
        if not self._host_ok():
            self._error(403, "127.0.0.1에서만 받습니다")
            return None
        found = self.owner.who(self.headers.get("Authorization") or "")
        if found is None:
            self._error(401, "키가 없거나 맞지 않습니다")
        return found

    def _drain_body(self) -> None:
        """거절 응답을 보낸 뒤 본문을 BODY_MAX와 DRAIN_TIMEOUT 안에서만 읽어 버리고 닫는다(어디에도 남기지 않는다)."""
        self.close_connection = True
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            return
        if length <= 0 or length > BODY_MAX:  # 상한 초과나 비정상 길이는 읽지 않고 닫는다
            return
        deadline = time.monotonic() + DRAIN_TIMEOUT
        try:
            while length > 0:
                left = deadline - time.monotonic()
                if left <= 0:
                    return
                self.connection.settimeout(left)
                chunk = self.rfile.read1(min(length, 65536))
                if not chunk:
                    return
                length -= len(chunk)
        except OSError:
            return

    def do_GET(self) -> None:  # noqa: N802 - http.server 이름
        if self.path == "/health":
            self._json(200, {"ok": True}) if self._host_ok() else self._error(403, "127.0.0.1에서만 받습니다")
            return
        if self.path != "/v1/models":
            self._error(404, "없는 주소입니다")
            return
        client = self._client()
        if client is not None:
            self._json(200, {"object": "list", "data": [{"id": client[1], "object": "model", "owned_by": "ohbuba"}]})

    def do_POST(self) -> None:  # noqa: N802 - http.server 이름
        if self.path != "/v1/chat/completions":
            self._error(404, "없는 주소입니다")
            return
        client = self._client()
        if client is None:
            self._drain_body()  # 401·403 응답을 보낸 뒤에만: 안 읽은 본문이 남은 채 닫으면 클라이언트가 응답을 못 읽는다
            return
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = -1
        limit = CODING_BODY_MAX if self.owner.is_coding(client[0]) else BODY_MAX
        if length < 0 or length > limit:
            self.close_connection = True  # 본문을 읽지 않고 연결을 닫는다
            self._error(413, f"요청은 {limit // 1024}KB 이하여야 합니다")
            return
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._error(400, "JSON이 아닙니다")
            return
        if not isinstance(body, dict):
            self._error(400, "JSON 객체여야 합니다")
            return
        app, model = client
        status, answer = self.owner.handle_chat(app, model, body)
        if not isinstance(answer, RelayAnswer):
            self._error(status, answer)
            return
        cid = "chatcmpl-" + secrets.token_hex(8)
        created = int(time.time())
        usage = {"prompt_tokens": answer.input_tokens, "completion_tokens": answer.output_tokens,
                 "total_tokens": answer.input_tokens + answer.output_tokens}
        calls = [{"id": c.id, "type": "function", "function": {"name": c.name, "arguments": c.arguments}}
                 for c in answer.tool_calls if self.owner.is_coding(app)]  # 외부 앱 키에는 도구 호출을 돌려주지 않는다
        finish = "tool_calls" if calls else "stop"
        if not body.get("stream"):
            message: dict[str, Any] = {"role": "assistant", "content": (answer.text or None) if calls else answer.text}
            if calls:
                message["tool_calls"] = calls
            self._json(200, {"id": cid, "object": "chat.completion", "created": created, "model": model,
                             "choices": [{"index": 0, "message": message, "finish_reason": finish}], "usage": usage})
            return
        self.send_response(200)  # 답을 다 받은 뒤 한 번에 흘려보낸다(조각 단위 전달은 하지 않음)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        base = {"id": cid, "object": "chat.completion.chunk", "created": created, "model": model}
        deltas: list[tuple[dict[str, Any], str | None]] = [({"role": "assistant", "content": ""}, None)]
        if answer.text or not calls:
            deltas.append(({"content": answer.text}, None))
        for i, c in enumerate(calls):  # OpenAI chunk 형식: delta.tool_calls[index]에 id·이름·인자를 한 번에
            deltas.append(({"tool_calls": [{"index": i, **c}]}, None))
        deltas.append(({}, finish))
        for delta, fin in deltas:
            chunk = dict(base, choices=[{"index": 0, "delta": delta, "finish_reason": fin}])
            self.wfile.write(b"data: " + json.dumps(chunk, ensure_ascii=False).encode("utf-8") + b"\n\n")
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()
        self.close_connection = True
