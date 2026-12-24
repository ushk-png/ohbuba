"""재시험용 응답기: 승인 카드를 제품의 정상 승인 경로(웹 API `POST /approve`)로 대신 응답한다. 제품 코드가 아니다.

안전 장치: 임시 HOME(이번 시험이 만든 폴더, 표지 파일 있음)과 시험용 포트(8760~8799, 8765 제외)에서만 동작한다.
정책(policy.json)에 맞는 카드만 허용하고 나머지는 모두 거절한다. 모든 응답을 기록한다.
"""
from __future__ import annotations

import http.cookiejar
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

HERE = Path(__file__).parent
MARKER = ".retest_short_home"
PORTS = range(8760, 8800)
REAL_PORT = 8765


class NotIsolated(RuntimeError):
    pass


def check_target(host: str, port: int) -> None:
    """응답기와 클라이언트가 붙을 수 있는 곳: 127.0.0.1의 시험용 포트(8760~8799, 실제 서버 8765 제외)뿐이다."""
    if host != "127.0.0.1":
        raise NotIsolated(f"127.0.0.1이 아닌 호스트에는 붙지 않습니다: {host}")
    if isinstance(port, bool) or not isinstance(port, int) or port == REAL_PORT or port not in PORTS:
        raise NotIsolated(f"시험용 포트(8760~8799, 8765 제외)가 아니면 붙지 않습니다: {port}")


def check_url(url: str) -> None:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "http" or parts.hostname is None:
        raise NotIsolated(f"http 주소가 아닙니다: {url[:60]}")
    try:
        port = parts.port
    except ValueError as exc:
        raise NotIsolated("포트를 읽을 수 없습니다") from exc
    check_target(parts.hostname, port if port is not None else 80)


class _SameTargetRedirect(urllib.request.HTTPRedirectHandler):
    """리다이렉트로 다른 호스트·포트(특히 실제 서버)로 넘어가지 못하게 한다."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        check_url(urllib.parse.urljoin(req.full_url, newurl))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def assert_isolated(home: Path, port: int, host: str = "127.0.0.1") -> None:
    """실제 홈이나 실제 서버를 가리키면 시작하지 않는다."""
    if host != "127.0.0.1":
        raise NotIsolated("시험 서버는 127.0.0.1만 허용합니다")
    if port == REAL_PORT or port not in PORTS:
        raise NotIsolated(f"시험용 포트(8760~8799, 8765 제외)가 아닙니다: {port}")
    real = (Path.home() / ".ohbuba").resolve()
    resolved = home.resolve()
    if resolved == real or real in resolved.parents or resolved in real.parents or resolved == Path.home().resolve():
        raise NotIsolated("실제 홈이나 ~/.ohbuba를 가리킵니다")
    if not (resolved / MARKER).is_file():
        raise NotIsolated("이번 시험이 만든 임시 HOME이 아닙니다(표지 파일 없음)")
    env_home = os.environ.get("OHBUBA_HOME")
    if env_home and Path(env_home).resolve() != resolved:
        raise NotIsolated("OHBUBA_HOME이 이 임시 HOME과 다릅니다")


def assert_second_server(port: int, config: Path, base: Path, host: str = "127.0.0.1") -> None:
    """사용자 결정(실제 홈을 쓰는 두 번째 서버)용 검사: 시험용 포트와 이번 시험이 만든 설정 파일(실제 설정 파일이 아님)만 허용한다.
    실제 서버(8765)는 건드리지 않는다. 텔레그램과 예약은 시험 설정에서 꺼져 있어야 한다."""
    check_target(host, port)
    resolved, root = config.resolve(), base.resolve()
    if root not in resolved.parents or not resolved.is_file():
        raise NotIsolated("시험 설정 파일이 이번 시험 폴더 안에 없습니다")
    if (Path.home() / ".ohbuba").resolve() in resolved.parents:
        raise NotIsolated("실제 설정 파일은 쓰지 않습니다")
    text = resolved.read_text(encoding="utf-8")
    if "telegram" in text or "schedule" in text:
        raise NotIsolated("시험 설정에는 텔레그램·예약 항목이 없어야 합니다(꺼진 기본값을 씁니다)")


def check_home(home: Path, port: int, *, allow_real_home: bool = False) -> None:
    """기본은 거부: 이번 시험이 만든 임시 HOME(표지 파일 있음)이 아니면 응답기를 만들지 못한다.
    실제 홈은 `allow_real_home=True`를 직접 줘야만 연다(그래도 포트·호스트 검사는 그대로)."""
    if not allow_real_home:
        assert_isolated(home, port)


def load_policy(path: Path | None = None) -> dict[str, Any]:
    return json.loads((path or HERE / "policy.json").read_text(encoding="utf-8"))


_PATH = re.compile(r"(?<![\w:/])(~?/[^\s'\"`<>|;,)]+|\.\./[^\s'\"`<>|;,)]*)")
_META = re.compile(r"[;&|<>`$()\n]")


def paths_in(text: str) -> list[str]:
    return _PATH.findall(text or "")


def inside(path: str, workdir: Path) -> bool:
    if path.startswith("~"):
        return False
    try:
        resolved = (workdir / path).resolve() if not path.startswith("/") else Path(path).resolve()
    except OSError:
        return False
    root = workdir.resolve()
    return resolved == root or root in resolved.parents


def decide(card: dict[str, Any], workdir: Path, policy: dict[str, Any]) -> tuple[bool, str, str]:
    """(허용 여부, 이유 한 줄, 분류). 분류: allow-* 또는 deny-*"""
    tool = str(card.get("tool") or "")
    command = str(card.get("command_text") or "").strip()
    if card.get("skill_review") or card.get("user_tool"):
        return False, "스킬·도구 검토 카드(보안 보류)는 정책 밖", "deny-security-hold"
    if card.get("plan_grant"):
        return False, "계획 단위 승인 카드는 정책에 없음", "deny-plan-grant"
    if tool in policy["always_deny_tools"]:
        return False, f"{tool}은 정책 밖", "deny-tool"
    found = paths_in(command) + [p for i in (card.get("items") or []) for p in paths_in(str(i.get("label", "")) + " " + str(i.get("preview", "")))]
    outside = [p for p in found if not inside(p, workdir)]
    if tool in policy["allow_tools_in_workdir"]:
        if outside:
            return False, "작업 폴더 밖 경로 포함", "deny-outside-workdir"
        return True, "작업 폴더 안 읽기·쓰기", "allow-workdir-file"
    if tool == "shell_run":
        text = command[2:] if command.startswith("$ ") else command
        if _META.search(text):
            return False, "셸 메타문자 포함", "deny-shell-meta"
        if outside:
            return False, "작업 폴더 밖 경로 포함", "deny-outside-workdir"
        if any(re.fullmatch(p, text) for p in policy["allow_shell"]):
            return True, "정책에 있는 시험·읽기 명령", "allow-shell-policy"
        return False, "정책에 없는 명령", "deny-shell-not-in-policy"
    if tool == "web_fetch":
        urls = re.findall(r"https?://[^\s'\"]+", command + " " + str(card.get("title") or ""))
        if urls and all(u.rstrip(".,)") in policy["allow_web_fetch_urls"] for u in urls):
            return True, "고정한 공개 문서 주소", "allow-web-fixed"
        return False, "고정한 주소가 아님", "deny-web-not-fixed"
    return False, f"정책에 없는 도구({tool or '이름 없음'})", "deny-not-in-policy"


class Client:
    """로컬 웹 서버 클라이언트: 쿠키 세션 + 같은 출처 Origin."""

    def __init__(self, port: int, host: str = "127.0.0.1") -> None:
        check_target(host, port)  # 네트워크에 닿기 전에 막는다
        self.base = f"http://{host}:{port}"
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar), _SameTargetRedirect())
        self.opener.addheaders = []
        self.open_session()

    def _req(self, path: str, data: dict | None = None, timeout: float = 30) -> Any:
        check_url(self.base + path)  # base를 나중에 바꾸거나 path에 주소를 끼워도 실제 서버에는 요청이 나가지 않는다
        headers = {"Host": f"127.0.0.1:{self.base.rsplit(':', 1)[1]}"}
        body = None
        if data is not None:
            body = json.dumps(data, ensure_ascii=False).encode()
            headers.update({"Content-Type": "application/json", "Origin": self.base})
        else:
            headers["Sec-Fetch-Dest"] = "document" if path == "/" else "empty"
        req = urllib.request.Request(self.base + path, data=body, headers=headers)
        with self.opener.open(req, timeout=timeout) as resp:
            raw = resp.read()
        return json.loads(raw) if raw[:1] in (b"{", b"[") else raw

    def open_session(self) -> None:
        self._req("/")  # 이 컴퓨터에서는 토큰 없이 열린다(자동 로그인). 쿠키를 받는다

    def get(self, path: str) -> Any:
        return self._req(path)

    def post(self, path: str, data: dict) -> Any:
        return self._req(path, data)

    def events(self, sink: dict[str, dict], stop: threading.Event, items: list[dict]) -> None:
        """SSE를 읽어 카드(sink)와 모든 항목(items)을 모은다. 스레드에서 돈다."""
        check_url(self.base)
        headers = {"Host": f"127.0.0.1:{self.base.rsplit(':', 1)[1]}"}
        req = urllib.request.Request(self.base + "/events?after=0", headers=headers)
        while not stop.is_set():
            try:
                with self.opener.open(req, timeout=65) as resp:
                    name = ""
                    for line in resp:
                        if stop.is_set():
                            return
                        text = line.decode("utf-8", "replace").rstrip("\n")
                        if text.startswith("event: "):
                            name = text[7:]
                        elif text.startswith("data: ") and name in ("item", "card"):
                            item = json.loads(text[6:])
                            items.append(item)
                            if item.get("type") == "card":
                                sink[str(item.get("card_id"))] = item
            except (urllib.error.URLError, OSError, ValueError):
                time.sleep(1)


class Responder:
    def __init__(self, client: Client, workdir: Path, log_path: Path, policy: dict[str, Any] | None = None, *,
                 home: Path, allow_real_home: bool = False) -> None:
        base = getattr(client, "base", None)
        if not isinstance(base, str):
            raise NotIsolated("대상 주소를 알 수 없는 클라이언트는 쓰지 않습니다")
        check_url(base)  # 직접 만든 클라이언트(가짜 포함)도 실제 서버에는 붙지 못한다
        check_home(home, urllib.parse.urlsplit(base).port or 0, allow_real_home=allow_real_home)  # 기본은 임시 HOME만
        self.home, self.allow_real_home = home, allow_real_home
        self.client, self.workdir, self.log_path = client, workdir, log_path
        self.policy = policy or load_policy()
        self.cards: dict[str, dict] = {}
        self.items: list[dict] = []
        self.answered: set[str] = set()
        self.stop = threading.Event()
        self.thread = threading.Thread(target=client.events, args=(self.cards, self.stop, self.items), daemon=True)

    def start(self) -> None:
        self.thread.start()

    def close(self) -> None:
        self.stop.set()

    def _log(self, row: dict) -> None:
        with self.log_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")

    def step(self) -> int:
        """대기 중인 카드를 한 번 훑어 응답한다. 응답한 수."""
        state = self.client.get("/api/state")
        done = 0
        for pending in state.get("pending_cards", []):
            cid = str(pending.get("card_id"))
            card = self.cards.get(cid)
            if cid in self.answered or card is None:
                continue
            approved, reason, category = decide(card, self.workdir, self.policy)
            chars = int(card.get("confirm_chars") or 0)
            body = {"card_id": cid, "approved": approved, "confirm": str(card.get("hash_prefix", ""))[:chars] if approved and chars else "",
                    "reason": "" if approved else reason}
            try:
                result = self.client.post("/approve", body)
            except urllib.error.HTTPError as exc:
                result = {"result": f"http{exc.code}"}
            self.answered.add(cid)
            done += 1
            self._log({"ts": round(time.time(), 1), "card_id": cid, "tool": card.get("tool"), "risk": card.get("risk"),
                       "title": str(card.get("title"))[:120], "target": str(card.get("command_text") or "")[:160].splitlines()[:1],
                       "decision": "allow" if approved else "deny", "category": category, "reason": reason, "result": result.get("result")})
        return done
