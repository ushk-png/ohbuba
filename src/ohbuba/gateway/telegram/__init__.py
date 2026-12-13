"""Telegram 채널(C3): 롱 폴링, 페어링, 허용 목록, 승인 버튼, 나눠 보내기와 속도 제한, /잠금."""

from ohbuba.gateway.telegram.adapter import (
    TELEGRAM_CAPABILITIES,
    TELEGRAM_SECURITY,
    TelegramAdapter,
    connect_telegram,
)
from ohbuba.gateway.telegram.api import BotApi, TelegramError
from ohbuba.gateway.telegram.pairing import Pairing, deep_link

__all__ = ["TELEGRAM_CAPABILITIES", "TELEGRAM_SECURITY", "BotApi", "Pairing", "TelegramAdapter", "TelegramError",
           "connect_telegram", "deep_link"]
