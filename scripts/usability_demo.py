"""가짜 모델 데모 서버(사용성 개선 전후 화면 확인용). 실제 모델과 실제 Telegram에 접속하지 않는다.

    HOME=<임시> OHBUBA_HOME=<임시>/.ohbuba python scripts/usability_demo.py

- 모델은 가짜다. 메시지에 따라 일반 답, 도구를 쓰는 답, 기억 저장, 승인 카드를 흉내 낸다.
- Telegram은 가짜 Bot API 서버(127.0.0.1)로 보낸다. 환경변수 DEMO_TG=bad|offline 로 실패를 흉내 낸다.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from fake_telegram import FakeBotApi  # noqa: E402
from ohbuba import cli  # noqa: E402
from ohbuba.gateway.telegram import api as tg_api  # noqa: E402
from ohbuba.models.fake import FakeModel, text_response, tool_response  # noqa: E402
from real_home_guard import require_temp_home  # noqa: E402


class DemoModel(FakeModel):
    def __init__(self) -> None:
        super().__init__([])
        self.n = 0

    def complete(self, request):
        self.requests.append(request)
        last = request.messages[-1] if request.messages else {}
        text = str(last.get("content") or "")
        role = last.get("role")
        users = [m for m in request.messages if m.get("role") == "user" and not str(m.get("content") or "").startswith("[시스템 상태")]
        if role != "tool" and users:
            text = str(users[-1].get("content") or "")
        idx = max((i for i, m in enumerate(request.messages) if m.get("role") == "user" and not str(m.get("content") or "").startswith("[시스템 상태")), default=-1)
        if any(m.get("role") == "tool" for m in request.messages[idx + 1:]):
            role = "tool"
        if role in ("tool", "function") or last.get("tool_call_id"):
            return text_response("요청하신 작업을 마쳤습니다.\n\n- 파일을 읽고 내용을 확인했습니다.\n- 필요한 곳을 고쳤습니다.")
        if "기억" in text and "저장했습니다" not in text and role != "tool":
            return tool_response(("memory_save", {"text": "사용자는 짧은 답을 좋아한다", "scope": "user",
                                                  "evidence": "기억해 줘", "source": "user_said"}))
        if "도구" in text:
            return tool_response(("files_read", {"path": "README.md"}))
        if "명령" in text:
            return tool_response(("shell_run", {"command": "ls -la"}))
        if "삭제" in text:
            return tool_response(("files_delete", {"path": "old.txt"}))
        if "느리게" in text:
            time.sleep(35)
        return text_response("안녕하세요! 무엇을 도와드릴까요?\n\n원하시는 작업을 말씀해 주세요.")


def main() -> int:
    require_temp_home()
    bot = FakeBotApi()
    mode = os.environ.get("DEMO_TG", "")
    base = bot.base_url if mode != "offline" else "http://127.0.0.1:9"
    original = tg_api.BotApi.__init__

    def patched(self, token, *a, **kw):
        kw["base_url"] = base
        original(self, token, *a, **kw)

    tg_api.BotApi.__init__ = patched
    port = int(os.environ.get("DEMO_PORT", "8799"))
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Ctl(BaseHTTPRequestHandler):  # 시험용: 폰에서 보낸 메시지 흉내
        def log_message(self, *a):
            return

        def do_GET(self):
            import urllib.parse
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            bot.push_message(int(q.get("user", ["4242"])[0]), q.get("text", [""])[0], date=time.time())
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

    ctl = ThreadingHTTPServer(("127.0.0.1", 8798), Ctl)
    threading.Thread(target=ctl.serve_forever, daemon=True).start()
    threading.Thread(target=lambda: None, daemon=True).start()
    return cli.main(["web", "--port", str(port)], model_factory=lambda config: DemoModel())


if __name__ == "__main__":
    sys.exit(main())
