"""재시작 뒤 복원 안내(2F-54 PR 6): 재시작 전에 멈춘 채 끝난 대화를 찾아 알린다.

멈출 때 `~/.ohbuba/paused/<session_id>.json`에 대화마다 사본을 남긴다(옛 이름 파일도 같은 방식으로 읽는다). 이 모듈은 **읽기만 한다**:
파일을 지우거나 고치거나 이름을 바꾸지 않는다. 사본이 아직 "멈춘 상태"인지는 그 session_id의 **마지막 실행이 정지로 끝났는지**로 본다
(그 뒤에 다시 돌았으면 이미 이어 간 것이다). 이어 가기는 지금까지처럼 대화 목록의 "이어가기"다(파일로 다른 프로세스에서 `/재개`하는
기능은 없다).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PAUSED_STATUSES = {"paused": "공급자 문제로 멈춤", "limit_paused": "한도에 닿아 멈춤"}
MAX_LISTED = 5  # 안내에 이름을 보이는 대화 수(나머지는 개수만)


def snapshot_path(folder: Path, session_id: str, conversation_id: str) -> Path:
    """이 대화의 사본 파일 이름. 기본은 옛 이름 `<session_id>.json`이고, 그 이름을 다른 대화가 이미 쓰고 있으면(상한 1에서 대화를
    바꿔 가며 멈춘 경우) `<session_id>-<대화 번호>.json`을 쓴다. 다른 대화의 사본을 덮어쓰지 않는다. 같은 대화는 자기 사본을 갱신한다."""
    plain = folder / f"{session_id}.json"
    if not plain.exists():
        return plain
    try:
        owner = json.loads(plain.read_text(encoding="utf-8")).get("conversation_id")
    except (OSError, ValueError, AttributeError):
        owner = None  # 읽지 못하는 파일은 건드리지 않고 새 이름을 쓴다
    return plain if owner == conversation_id else folder / f"{session_id}-{conversation_id}.json"


@dataclass(frozen=True)
class PausedConversation:
    conversation_id: str
    title: str
    reason: str
    snapshots: int  # 이 대화의 사본 파일 수(보통 1)
    messages: int


def scan(folder: Path, last_status: Any, conversation: Any) -> list[PausedConversation]:
    """folder의 사본들 가운데 아직 멈춘 채인 대화를 대화마다 하나로 모은다.

    last_status(session_id) → 그 session_id의 마지막 실행 상태(없으면 None), conversation(대화 번호) → 대화 기록 한 줄(없으면 None).
    읽지 못하거나 모양이 다른 파일, 지운 대화의 사본은 건너뛴다."""
    if not folder.is_dir():
        return []
    found: dict[str, dict[str, Any]] = {}
    for path in sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            cid = data["conversation_id"]
            turns = data.get("conversation") or []
            status = last_status(path.stem.split("-", 1)[0])  # 이름 앞부분이 session_id(옛 이름은 전체)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
        if not isinstance(cid, str) or not cid or status not in PAUSED_STATUSES:
            continue
        row = conversation(cid)
        if row is None or row.get("deleted_ts") is not None:
            continue
        entry = found.setdefault(cid, {"title": str(row.get("title") or ""), "reason": PAUSED_STATUSES[status],
                                       "snapshots": 0, "messages": len(turns) if isinstance(turns, list) else 0})
        entry["snapshots"] += 1
    return [PausedConversation(cid, e["title"], e["reason"], e["snapshots"], e["messages"]) for cid, e in found.items()]


def notice(items: list[PausedConversation]) -> list[str]:
    """시작할 때 한 번 보일 안내(없으면 빈 목록). 대화별로 한 줄, 개수와 이어 가는 방법을 적는다."""
    if not items:
        return []
    from ohbuba.gateway.labels import conversation_label

    lines = [f"재시작 전에 멈춘 대화가 {len(items)}개 있어요. 대화 목록에서 '이어가기'로 이어 갈 수 있어요(멈춘 작업을 파일로 바로 "
             "재개하지는 않아요)."]
    for item in items[:MAX_LISTED]:
        extra = f", 사본 {item.snapshots}개" if item.snapshots > 1 else ""
        lines.append(f"- {conversation_label(item.title, item.conversation_id)}: {item.reason}(메시지 {item.messages}개{extra})")
    if len(items) > MAX_LISTED:
        lines.append(f"- 그 밖에 {len(items) - MAX_LISTED}개")
    return lines
