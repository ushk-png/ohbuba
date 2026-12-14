"""재시작이나 종료로 작업이 끊기면 조용히 사라지지 않게 표시를 남기고, 다음 시작 때 알린다."""

from __future__ import annotations

import json
import os
import time

from ohbuba.config import ohbuba_home


def marker_path():
    return ohbuba_home() / "interrupted.json"


def record(channel: str, running: bool, waiting: int, cards: int) -> None:
    """끊긴 작업이 있으면 표시를 남긴다(내용은 남기지 않고 채널과 개수만)."""
    if not (running or waiting or cards):
        return
    path = marker_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"channel": channel, "running": running, "waiting": waiting, "cards": cards, "ts": time.time()}, f)


def consume() -> tuple[str, str] | None:
    """(안내 글, 채널). 표시가 없으면 None. 읽으면 지운다."""
    path = marker_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    path.unlink(missing_ok=True)
    parts = []
    if data.get("running"):
        parts.append("진행 중이던 작업 1개")
    if data.get("waiting"):
        parts.append(f"대기 중이던 작업 {int(data['waiting'])}개")
    if data.get("cards"):
        parts.append(f"답을 기다리던 승인 카드 {int(data['cards'])}개")
    text = ("다시 시작하면서 " + ", ".join(parts) + "가 중단되었습니다. 필요하면 요청을 다시 보내세요. "
            "승인하지 않은 행동은 실행되지 않았습니다.")
    return text, str(data.get("channel") or "web")
