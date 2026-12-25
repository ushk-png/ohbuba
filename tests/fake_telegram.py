"""가짜 Telegram Bot API 서버(시험 전용). 127.0.0.1의 임의 포트에서 돌고 실제 Telegram에 접속하지 않는다.

getMe, getUpdates(offset, 음수 offset, timeout), sendMessage, editMessageText, answerCallbackQuery,
sendChatAction, getFile과 파일 내려받기를 흉내 낸다. 받은 호출은 모두 calls에 남는다.
"""

from __future__ import annotations

import json
import threading
from email.parser import BytesParser
from email.policy import default
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

FAKE_TOKEN = "fake-token-for-tests-only"  # 시험용 가짜 값(실제 토큰 아님)
BOT_USERNAME = "ohbuba_fake_bot"


class FakeBotApi:
    def __init__(self, token: str = FAKE_TOKEN) -> None:
        self.token = token
        self.updates: list[dict[str, Any]] = []
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.rejected: list[tuple[str, dict[str, Any]]] = []
        self.files: dict[str, bytes] = {}
        self.fail_next: dict[str, list[tuple[int, str, int | None]]] = {}
        self._next_update = 100
        self._next_message = 1
        self._cond = threading.Condition()
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:  # 시험 출력에 요청 주소(토큰)를 남기지 않는다
                return

            def _reply(self, status: int, body: dict[str, Any] | bytes) -> None:
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self) -> None:
                prefix = f"/bot{server.token}/"
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length)
                content_type = self.headers.get("Content-Type", "")
                if content_type.startswith("multipart/"):  # sendDocument: 칸 값과 파일(이름, 내용)
                    params = {}
                    message = BytesParser(policy=default).parsebytes(f"Content-Type: {content_type}\r\n\r\n".encode() + raw)
                    for part in message.iter_parts():
                        name = part.get_param("name", header="content-disposition")
                        data = part.get_payload(decode=True)
                        if part.get_filename():
                            params[name], params["filename"] = data, part.get_filename()
                        else:
                            params[name] = data.decode()
                else:
                    params = json.loads(raw or b"{}")
                if not self.path.startswith(prefix):
                    self._reply(401, {"ok": False, "error_code": 401, "description": "Unauthorized"})
                    return
                status, body = server.handle(self.path[len(prefix):], params)
                self._reply(status, body)

            def do_GET(self) -> None:
                prefix = f"/file/bot{server.token}/"
                if not self.path.startswith(prefix) or self.path[len(prefix):] not in server.files:
                    self._reply(404, b"")
                    return
                self._reply(200, server.files[self.path[len(prefix):]])

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self._thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05},
                                        daemon=True)
        self._thread.start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    # ------------------------------------------------------------ 서버 동작
    def handle(self, method: str, params: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        with self._cond:
            failures = self.fail_next.get(method)
            if failures:
                self.rejected.append((method, params))  # 실패로 돌려준 호출은 calls에 넣지 않는다
                code, desc, retry = failures.pop(0)
                body: dict[str, Any] = {"ok": False, "error_code": code, "description": desc}
                if retry is not None:
                    body["parameters"] = {"retry_after": retry}
                return code, body
            self.calls.append((method, params))
        if method == "getMe":
            return 200, {"ok": True, "result": {"id": 1, "is_bot": True, "first_name": "OhBuba",
                                                "username": BOT_USERNAME}}
        if method == "getUpdates":
            return 200, {"ok": True, "result": self._get_updates(params)}
        if method == "sendMessage":
            with self._cond:
                message_id = self._next_message
                self._next_message += 1
            return 200, {"ok": True, "result": {"message_id": message_id, "chat": {"id": params.get("chat_id")},
                                                "text": params.get("text")}}
        if method == "getFile":
            file_id = str(params.get("file_id"))
            data = self.files.get(file_id)
            if data is None:
                return 400, {"ok": False, "error_code": 400, "description": "Bad Request: invalid file_id"}
            return 200, {"ok": True, "result": {"file_id": file_id, "file_size": len(data), "file_path": file_id}}
        return 200, {"ok": True, "result": True}

    def _get_updates(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        offset = params.get("offset")
        with self._cond:
            if isinstance(offset, int) and offset < 0:
                self.updates = self.updates[offset:]  # 끝에서 -offset개만 남기고 나머지는 잊는다
                return list(self.updates)
            if isinstance(offset, int):
                self.updates = [u for u in self.updates if u["update_id"] >= offset]  # offset 앞은 확인됨
            if not self.updates:
                self._cond.wait(min(float(params.get("timeout") or 0), 0.5))
            return list(self.updates)

    # ------------------------------------------------------------ 시험 도우미
    def push(self, update: dict[str, Any]) -> int:
        with self._cond:
            update_id = self._next_update
            self._next_update += 1
            self.updates.append({"update_id": update_id, **update})
            self._cond.notify_all()
        return update_id

    def push_message(self, user_id: int, text: str = "", *, date: float, chat_type: str = "private",
                     chat_id: int | None = None, **extra: Any) -> int:
        message: dict[str, Any] = {
            "message_id": self._next_update, "date": int(date),
            "from": {"id": user_id, "is_bot": False, "first_name": "Tester"},
            "chat": {"id": user_id if chat_id is None else chat_id, "type": chat_type},
            **extra,
        }
        if text:
            message["text"] = text
        return self.push({"message": message})

    def push_callback(self, user_id: int, data: str, *, chat_id: int | None = None, message_id: int = 1) -> int:
        return self.push({"callback_query": {
            "id": f"cq{self._next_update}", "data": data, "from": {"id": user_id, "is_bot": False, "first_name": "T"},
            "message": {"message_id": message_id, "date": 0, "chat": {"id": chat_id or user_id, "type": "private"}},
        }})

    def of(self, method: str) -> list[dict[str, Any]]:
        with self._cond:
            return [p for m, p in self.calls if m == method]

    def texts(self, chat_id: int | None = None) -> list[str]:
        return [p["text"] for p in self.of("sendMessage") if chat_id is None or p.get("chat_id") == chat_id]
