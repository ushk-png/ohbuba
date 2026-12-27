"""채널 명령 등록부(C4)와 실행 중 Telegram 연결.

채널 명령은 이름, 설명, 인자, 처리 방식, 처리기를 선언해 게이트웨이의 명령 등록부(`gateway.commands`)에
등록한다. 채널 어댑터는 이름으로 찾아 `command(args, channel=…, user_id=…)`로 부른다.

- `/상태`, `/중지`는 바로 처리한다(읽기, 중지 요청).
- `/정리`, `/검토`, `/프로필`은 커널 상태를 바꾸므로 작업 큐에 넣어 작업 스레드가 순서대로 처리한다
  (`handle_command`가 처리하고 결과는 요청한 채널로 간다).
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from ohbuba import config_store, telegram_limits, telegram_lock
from ohbuba.gateway.events import USER_MESSAGE, Event
from ohbuba.gateway.registry import SecurityDecl
from ohbuba.gateway.telegram import BotApi, TelegramAdapter, connect_telegram
from ohbuba.gateway.telegram.api import API_BASE
from ohbuba.kernel.exit import format_status_command
from ohbuba.secret_store import TELEGRAM_TOKEN, SecretStore

CHANNEL_COMMAND_SECURITY = SecurityDecl(trust="low", risk="low", remote_changeable=True)
STOP_TEXT = "중지를 요청했습니다. 대기 중인 승인 카드는 거절되고, 진행 중인 모델 호출이 끝나면 멈춥니다."
NOTHING_TO_STOP = "진행 중인 작업이 없습니다."
NEW_BUSY_TEXT = "작업 중이라 새 대화를 시작하지 못했어요. 먼저 /stop 으로 멈춰 주세요."
NOTHING_TO_STOP_EN = "멈출 작업이 없어요."
MODEL_BUSY_TEXT = "작업 중이라 모델을 바꾸지 않았어요. 먼저 /stop 으로 멈추거나 끝난 뒤에 다시 보내 주세요."
MODEL_UNKNOWN_TEXT = "목록에 없는 모델이라 바꾸지 않았어요. /models 로 쓸 수 있는 모델을 확인하세요."


@dataclass(frozen=True)
class ChannelCommand:
    name: str
    description: str
    args: str  # 인자 설명(없으면 빈 문자열)
    immediate: bool  # True면 바로 처리, False면 작업 큐에 넣는다
    handler: Callable[[str, str, str | None], str]

    def __call__(self, args: str, *, channel: str, user_id: str | None = None) -> str:
        return self.handler(args, channel, user_id)


def channel_commands(gateway: Any, kernel: Any) -> list[ChannelCommand]:
    def queued(name: str) -> Callable[[str, str, str | None], str]:
        def run(args: str, channel: str, user_id: str | None) -> str:
            text = f"/{name} {args}".strip()
            gateway.submit(Event(USER_MESSAGE, gateway.session_id, channel, user_id=user_id, payload={"text": text}))
            return ""  # 대기열 안내와 "작업 중" 안내는 게이트웨이가 보낸다

        return run

    def status(args: str, channel: str, user_id: str | None) -> str:
        return format_status_command(kernel.status_info())

    def stop(args: str, channel: str, user_id: str | None) -> str:
        if gateway.queue.running is None and not gateway.queue.waiting():
            # 폰 대화에 일이 없으면 컴퓨터에서 시킨 작업을 멈춘다(자리를 비운 때의 비상 정지). 제목은 폰에 보내지 않는다
            other = next((st for st in gateway.task_states if st.queue.running is not None), None)
            if other is None:
                return NOTHING_TO_STOP
            gateway.request_stop(conversation_id=other.conversation_id or "")
            return STOP_TEXT + " (컴퓨터에서 시킨 작업)"
        label = gateway.conversation_label()
        gateway.request_stop()
        return STOP_TEXT + (f" (멈춘 대화: {label})" if label else "")  # 대화가 둘 이상일 때만 이름을 보인다(2F-54 PR 4)

    def new(args: str, channel: str, user_id: str | None) -> str:
        if gateway.queue.running is not None:  # 실행 중이면 새 대화를 만들지 않는다(/정리와 같은 경로는 그대로 쓴다)
            return NEW_BUSY_TEXT
        return queued("정리")(args, channel, user_id)

    def stop_en(args: str, channel: str, user_id: str | None) -> str:
        text = stop(args, channel, user_id)  # /중지와 같은 함수
        return NOTHING_TO_STOP_EN if text == NOTHING_TO_STOP else text

    def models(args: str, channel: str, user_id: str | None) -> str:
        from ohbuba.models.provider import model_catalog

        names = [m.name for m in model_catalog(kernel._config.provider)]
        lines = [f"지금 쓰는 모델: {kernel.model_name}", "쓸 수 있는 모델:", *[f"- {n}" for n in names],
                 "바꾸려면 /model 모델이름"]
        return "\n".join(lines)

    def model(args: str, channel: str, user_id: str | None) -> str:
        from ohbuba.models.provider import check_model_choice

        name = args.strip()
        if not name:
            return f"지금 쓰는 모델: {kernel.model_name} (목록은 /models)"
        provider = kernel._config.provider
        if check_model_choice(provider, name, "") is not None:
            return MODEL_UNKNOWN_TEXT  # 목록(설정에 선언된 모델)에 있는 이름만 받는다
        if kernel.is_busy() or gateway.queue.running is not None:
            return MODEL_BUSY_TEXT
        old = kernel.model_name
        effort = kernel.reasoning_effort if check_model_choice(provider, name, kernel.reasoning_effort) is None else ""
        kernel.choose_model(name, effort)  # 웹의 모델 선택과 같은 함수(지금 대화의 다음 메시지부터)
        try:
            kernel._audit.write("model_change", tool="telegram", ok=True, detail=f"{old} -> {name} | 채널: {channel} | 사용자 명령")
            gateway.notify(f"Telegram 대화의 모델을 {name}(으)로 바꿨습니다.", "web")
        except Exception:  # noqa: BLE001 - 기록·알림 실패가 이미 끝난 변경을 되돌리지는 않는다
            pass
        return f"모델을 {name}(으)로 바꿨어요. 다음 메시지부터 적용돼요."

    return [
        ChannelCommand("new", "텔레그램 대화를 새로 시작(작업 중이면 시작하지 않음)", "", False, new),
        ChannelCommand("stop", "진행 중인 작업 멈추기", "", True, stop_en),
        ChannelCommand("models", "쓸 수 있는 모델 이름 보기", "", True, models),
        ChannelCommand("model", "지금 모델 보기 또는 바꾸기", "[모델이름]", True, model),
        ChannelCommand("정리", "대화 원문을 비우고 새로 시작", "", False, queued("정리")),
        ChannelCommand("검토", "마지막 결과를 검토", "", False, queued("검토")),
        ChannelCommand("프로필", "프로필 보기 또는 바꾸기", "[coder|general]", False, queued("프로필")),
        ChannelCommand("재개", "공급자 오류로 일시 정지한 작업 이어 가기", "", False, queued("재개")),
        ChannelCommand("기억", "기억 목록·검색·삭제·되돌리기", "[검색 낱말|삭제 ID|되돌리기|모드 …|새로고침]", False, queued("기억")),
        ChannelCommand("예약", "예약 목록·기록·지금 실행·일시정지(설정 변경은 이 컴퓨터에서)",
                       "[기록|실행|일시정지 ID]", False, queued("예약")),
        ChannelCommand("스킬", "승인된 스킬 이름 목록(만들기·승인·켜기는 이 컴퓨터에서)", "", False, queued("스킬")),
        ChannelCommand("도구", "승인된 사용자 도구 이름 목록(만들기·승인·켜기는 이 컴퓨터에서)", "", False, queued("도구")),
        ChannelCommand("상태", "상태 요약 보기", "", True, status),
        ChannelCommand("중지", "진행 중인 작업 멈추기", "", True, stop),
    ]


def register_channel_commands(gateway: Any, kernel: Any) -> None:
    for command in channel_commands(gateway, kernel):
        gateway.commands.register(command.name, command, security=CHANNEL_COMMAND_SECURITY)


def _limits_controller(config: Any, gateway: Any, config_path: Path | None) -> Any:
    """A2 6.1.1: 텔레그램 /폴더·/분량·/되돌리기 처리기. 바뀐 값은 설정 파일에 저장하고 컴퓨터 화면에 알린다."""
    from ohbuba.clock import SystemClock
    from ohbuba.config import ohbuba_home

    def changed(text: str) -> None:
        try:
            gateway.notify(text, "web")  # 컴퓨터 화면이 열려 있으면 남긴다(이력은 보호 폴더에 따로 남는다)
        except Exception:
            pass

    ttl = float(((config.raw.get("approvals") or {}).get("card_ttl_min")) or 15) * 60
    return telegram_limits.Controller(
        load=lambda: telegram_limits.load(config_path),
        persist=lambda changes: config_store.update(changes, path=config_path),
        now=SystemClock().time, ttl_sec=ttl, home=os.path.expanduser("~"), ohbuba_home=str(ohbuba_home()),
        on_change=changed)


def attach_telegram(config: Any, gateway: Any, err: TextIO, *, config_path: Path | None = None,
                    store: SecretStore | None = None,
                    api_factory: Callable[[str], BotApi] | None = None, **adapter_kw: Any) -> TelegramAdapter | None:
    """설정에서 Telegram이 켜져 있고 토큰과 허용 사용자가 있으면 어댑터를 만들어 게이트웨이에 등록한다.

    시작(폴링)은 `gateway.start()`가 한다. /잠금은 설정 파일에 저장해 재시작 뒤에도 유지한다.
    """
    tg = config.raw["channels"]["telegram"]
    if not tg.get("enabled"):
        return None
    token, _ = (store or SecretStore()).load(TELEGRAM_TOKEN)
    if not token:
        err.write("Telegram이 켜져 있지만 저장된 토큰이 없습니다. `ohbuba connect telegram`으로 연결하세요.\n")
        return None
    if not tg.get("allowed_user_ids"):
        err.write("Telegram이 아직 폰과 연결되지 않았습니다. `ohbuba connect telegram`으로 연결하세요.\n")
        return None

    def persist_lock(locked: bool) -> None:
        config_store.update({"channels.telegram.locked": locked}, path=config_path)

    # 기본 주소는 [다시 연결]·점검과 같다(시험용 가짜 서버 주소 OHBUBA_TELEGRAM_API_BASE 포함)
    base = os.environ.get("OHBUBA_TELEGRAM_API_BASE") or API_BASE
    api = (api_factory or (lambda value: BotApi(value, base_url=base, timeout=40)))(token)
    adapter_kw.setdefault("limits", _limits_controller(config, gateway, config_path))
    adapter = TelegramAdapter.from_config(api, config.raw, locked=bool(tg.get("locked")), on_lock=persist_lock,
                                          lock_state=lambda: telegram_lock.is_locked(config_path), **adapter_kw)
    adapter.schedule_cards_fn = lambda: telegram_limits.load(config_path).schedule_cards
    connect_telegram(gateway, adapter)
    adapter.on_stop_work = lambda: gateway.stop_channel(adapter.name)
    def _tg_rate(run_id: int, rating: str) -> None:
        k = getattr(gateway, "kernel", None)
        if k is not None:
            from ohbuba.kernel import verify_status
            verify_status.rate_run_all(k, run_id, rating, source="telegram")
    adapter.on_rating = _tg_rate
    return adapter
