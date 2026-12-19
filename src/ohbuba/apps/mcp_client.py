"""작은 MCP 클라이언트(stdio만). 어부바가 외부 앱의 MCP 서버를 자식 프로세스로 띄우고 표준 입출력으로 JSON-RPC를 주고받는다.

쓰는 기능은 셋뿐이다: initialize, tools/list, tools/call. 서버가 보내는 요청(sampling 등)은 ping 말고 모두 거절한다.
셸 없이 띄우고, 넘길 환경변수만 넘기고, 시간 상한을 넘으면 프로세스 묶음째 끝낸다. 한 서버에 동시에 한 호출만 한다."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ohbuba.errors import ToolError
from ohbuba.proctree import group_kwargs, kill_tree

PROTOCOL_VERSION = "2025-06-18"
LINE_MAX = 4 * 1024 * 1024  # 한 메시지 상한(넘으면 서버를 끝낸다)
TOOLS_MAX = 100
START_TIMEOUT = 60.0


class McpServer:
    def __init__(self, argv: list[str], *, env: Mapping[str, str], cwd: Path, label: str = "") -> None:
        self.argv = list(argv)
        self.env = dict(env)
        self.cwd = cwd
        self.label = label or (argv[0] if argv else "?")
        self.proc: subprocess.Popen[bytes] | None = None
        self._out: Any = None  # 서버 출력을 읽는 파이프(os.pipe로 직접 만든다)
        self._next = 0
        self._replies: dict[int, dict[str, Any]] = {}
        self._cond = threading.Condition()
        self._call_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self.last_used = time.monotonic()

    # ------------------------------------------------------------ 프로세스
    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self) -> None:
        if self.alive():
            return
        read_fd, write_fd = os.pipe()
        try:
            self.proc = subprocess.Popen(self.argv, cwd=str(self.cwd), env=self.env, stdin=subprocess.PIPE,
                                         stdout=write_fd, stderr=subprocess.DEVNULL, shell=False, **group_kwargs())
        except OSError as exc:
            os.close(read_fd)
            raise ToolError(f"{self.label} MCP 서버를 시작하지 못함", type(exc).__name__, "설치 상태를 확인하세요.") from exc
        finally:
            os.close(write_fd)
        self._out = os.fdopen(read_fd, "rb")
        threading.Thread(target=self._read, args=(self.proc, self._out), daemon=True).start()
        self._request("initialize", {"protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                                     "clientInfo": {"name": "ohbuba", "version": "1"}}, START_TIMEOUT)
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def close(self) -> None:
        proc, self.proc = self.proc, None
        if proc is None:
            return
        if proc.poll() is None:
            kill_tree(proc)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        out, self._out = self._out, None
        for pipe in (proc.stdin, out):
            try:
                if pipe is not None:
                    pipe.close()
            except OSError:
                pass
        with self._cond:
            self._cond.notify_all()

    # ------------------------------------------------------------ 주고받기
    def _send(self, message: dict[str, Any]) -> None:
        proc = self.proc
        if proc is None or proc.stdin is None:
            raise ToolError(f"{self.label} MCP 서버가 꺼져 있음", "서버 프로세스가 없습니다.", "")
        data = (json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8")
        with self._write_lock:
            try:
                proc.stdin.write(data)
                proc.stdin.flush()
            except (OSError, ValueError) as exc:
                raise ToolError(f"{self.label} MCP 서버에 보내지 못함", type(exc).__name__, "") from exc

    def _read(self, proc: subprocess.Popen[bytes], out: Any) -> None:
        while True:
            try:
                line = out.readline(LINE_MAX + 1)
            except (OSError, ValueError):
                break
            if not line:
                break
            if len(line) > LINE_MAX:
                kill_tree(proc)
                break
            try:
                msg = json.loads(line.decode("utf-8", errors="replace"))
            except ValueError:
                continue  # 서버가 표준 출력에 섞은 글은 버린다
            if not isinstance(msg, dict):
                continue
            if "method" in msg and "id" in msg:  # 서버가 보낸 요청: ping만 답하고 나머지는 거절
                reply: dict[str, Any] = {"jsonrpc": "2.0", "id": msg["id"]}
                if msg.get("method") == "ping":
                    reply["result"] = {}
                else:
                    reply["error"] = {"code": -32601, "message": "어부바는 이 요청을 받지 않습니다"}
                try:
                    self._send(reply)
                except ToolError:
                    break
                continue
            if isinstance(msg.get("id"), int):
                with self._cond:
                    self._replies[msg["id"]] = msg
                    self._cond.notify_all()
        with self._cond:
            self._cond.notify_all()

    def _request(self, method: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
        with self._cond:
            self._next += 1
            rid = self._next
        self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        deadline = time.monotonic() + timeout
        with self._cond:
            while rid not in self._replies:
                left = deadline - time.monotonic()
                if left <= 0 or not self.alive():
                    break
                self._cond.wait(min(left, 0.5))
            reply = self._replies.pop(rid, None)
        if reply is None:
            alive = self.alive()
            self.close()
            raise ToolError(f"{self.label} MCP 서버가 답하지 않음",
                            f"{method}: {int(timeout)}초 안에 답이 없어 서버를 끝냈습니다." if alive else f"{method}: 서버가 끝났습니다.",
                            "같은 요청을 바로 다시 보내지 말고 사용자에게 알리세요.")
        if "error" in reply:
            err = reply.get("error") or {}
            raise ToolError(f"{self.label} MCP 서버가 오류를 돌려줌", str(err.get("message") or err)[:300], "")
        result = reply.get("result")
        return result if isinstance(result, dict) else {}

    # ------------------------------------------------------------ MCP 기능
    def list_tools(self, timeout: float = START_TIMEOUT) -> list[dict[str, Any]]:
        with self._call_lock:
            self.start()
            tools: list[dict[str, Any]] = []
            cursor: str | None = None
            for _ in range(20):
                result = self._request("tools/list", {"cursor": cursor} if cursor else {}, timeout)
                tools += [t for t in result.get("tools") or [] if isinstance(t, dict)]
                cursor = result.get("nextCursor")
                if not cursor or len(tools) >= TOOLS_MAX:
                    break
            self.last_used = time.monotonic()
            return tools[:TOOLS_MAX]

    def call_tool(self, name: str, arguments: dict[str, Any], timeout: float) -> tuple[bool, str]:
        """(오류인가, 글). 글 아닌 내용(그림 등)은 종류만 적는다."""
        with self._call_lock:
            self.start()
            result = self._request("tools/call", {"name": name, "arguments": arguments}, timeout)
            self.last_used = time.monotonic()
        parts: list[str] = []
        for item in result.get("content") or []:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "text":
                parts.append(str(item.get("text") or ""))
            else:
                parts.append(f"[{item.get('type') or '알 수 없는'} 내용은 싣지 않았습니다]")
        if not parts and result.get("structuredContent") is not None:
            parts.append(json.dumps(result["structuredContent"], ensure_ascii=False))
        return bool(result.get("isError")), "\n".join(parts)
