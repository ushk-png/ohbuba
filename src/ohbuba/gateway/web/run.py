"""`ohbuba web`: 웹 어댑터와 서버를 켜고, 작업 스레드가 게이트웨이 큐를 처리한다."""

from __future__ import annotations

import threading
import time
from typing import Any, TextIO

from ohbuba.attachments.intake import Intake
from ohbuba.attachments.store import cleanup
from ohbuba.channel_commands import attach_telegram, register_channel_commands
from ohbuba.commands import handle_command
from ohbuba.gateway.web.adapter import WEB_CAPABILITIES, WEB_SECURITY, WebAdapter
from ohbuba.gateway.web.server import WebServer


def run_web(args: Any, config: Any, gateway: Any, kernel: Any, observer: Any, audit: Any, session: Any,
            out: TextIO, err: TextIO, *, until: threading.Event | None = None) -> int:
    cfg = config.raw["channels"]["web"]
    lan = bool(args.lan or cfg.get("lan"))
    port = args.port if args.port is not None else int(cfg["port"])

    def state() -> dict[str, Any]:
        info = kernel.status_info()
        cap = config.context_max_tokens
        pct = None if info.last_input_tokens is None else round(100 * info.last_input_tokens / cap)
        return {"goal": info.goal, "remaining_steps": list(info.remaining_steps), "decisions": list(info.decisions),
                "spend_usd": info.spend_usd, "daily_cap_usd": info.daily_cap_usd, "context_pct": pct,
                "profile": kernel.profile, "model": config.model_name, "warnings": list(info.warnings)}

    adapter = WebAdapter(config.approval_policy(), state_fn=state)
    gateway.connect("web", adapter, security=WEB_SECURITY, capabilities=WEB_CAPABILITIES, remote=False)
    server = WebServer(adapter, host=str(cfg["host"]), port=port, lan=lan, audit=audit,
                       session_id=session.session_id)
    register_channel_commands(gateway, kernel)  # /상태 /중지 /정리 /검토 /프로필(C4)
    telegram = attach_telegram(config, gateway, err, config_path=getattr(args, "config_sub", None) or args.config)
    server.start()
    gateway.start()
    if telegram is not None:
        state = gateway.status.get("telegram")
        out.write("Telegram도 함께 켰습니다.\n" if state == "connected" else
                  "Telegram을 켜지 못했습니다. ohbuba doctor로 점검하세요.\n")
    adapter.start(gateway)
    out.write(f"웹 화면이 켜졌습니다. 이 주소를 여세요(토큰은 한 번만 쓸 수 있습니다):\n  {server.login_url()}\n")
    if lan:
        out.write("같은 네트워크의 다른 기기에서는 아래 주소를 여세요. http라 암호화되지 않으니 믿을 수 있는 망에서만 쓰세요.\n")
        for url in server.lan_urls():
            out.write(f"  {url}\n")
    out.write("끝내려면 Ctrl+C\n")
    out.flush()

    intake = Intake(config.raw, session.session_id, gateway.notify)  # 웹과 Telegram의 첨부가 같은 길로 들어온다
    adapter.attach_limits = intake.limits
    cleanup(intake.limits.keep_days)

    def handler(task: Any) -> None:
        notice = handle_command(task.text, kernel, observer) if task.text.startswith("/") else None
        if notice is not None:
            if notice:
                gateway.notify(notice, task.channel)
            return
        text, images = intake.prepare(task)
        if text:
            kernel.handle(text, images)

    try:
        while until is None or not until.is_set():
            if gateway.queue.running is not None:
                gateway.run_pending(handler)
            else:
                time.sleep(0.1)
    except KeyboardInterrupt:
        out.write("\n웹 화면을 끕니다.\n")
    finally:
        server.stop()
        gateway.stop()
    return 0
