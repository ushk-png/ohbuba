"""텔레그램 읽기 허용 폴더와 한 번에 보낼 양(카드 감소 A2 6.1, 6.1.1).

- 설정: `channels.telegram.read_folders`(기본 빈 목록), `channels.telegram.max_send_chars`(기본 3,500자).
  둘 다 보호 설정(`channels.telegram.`)이라 모델은 읽거나 바꿀 수 없다.
- 조정: 텔레그램에서 사용자가 직접 친 `/폴더`·`/분량`·`/되돌리기`만 코드가 처리한다(모델 도구가 없다).
  좁히기는 바로, 넓히기는 바뀌는 값을 보인 확인 카드를 누른 뒤에만 적용한다. 카드는 변경 내용 해시에 묶인다.
- 변경 이력은 보호 폴더 `~/.ohbuba/safety/telegram_limits.jsonl`에 남긴다.
- 한계: 텔레그램 계정이나 봇이 탈취되면 같은 채널의 확인 카드로는 넓히기를 막지 못한다(사용자가 알고 고른 항목).
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ohbuba.safety.pathcheck import is_within
from ohbuba.safety.paths import is_sensitive_path, resolve_home

DEFAULT_MAX_SEND_CHARS = 3500
HARD_MAX_SEND_CHARS = 4000  # 어떤 명령으로도 넘길 수 없다
FOLDERS_KEY = "channels.telegram.read_folders"
SEND_KEY = "channels.telegram.max_send_chars"
HISTORY_REL = ("safety", "telegram_limits.jsonl")
OUTSIDE_TEXT = "텔레그램에서는 읽기 허용 폴더(/폴더) 밖은 읽지 않습니다. 컴퓨터에서 확인하세요."
EXTERNAL_TEXT = "텔레그램에서는 외부로 나가는 행동을 하지 않습니다. 컴퓨터에서 확인하세요."
# 비밀 위치를 품은 폴더를 알아보는 기준점(이 경로가 안에 들면 그 폴더는 허용 폴더가 될 수 없다)
_PROBES = (".ssh", ".gnupg", ".aws", ".kube", ".azure", "Library/Keychains", ".config/gh", ".config/gcloud",
           ".local/share/keyrings", "AppData/Roaming/Microsoft/Credentials", ".ohbuba")


@dataclass(frozen=True)
class Limits:
    read_folders: tuple[str, ...] = ()
    max_send_chars: int = DEFAULT_MAX_SEND_CHARS
    outbound: str = "deny"  # "card"면 외부 행동을 카드로 확인하고 할 수 있다
    read_all: bool = False  # 작업 공간 밖 읽기를 이 컴퓨터처럼(비밀 경로는 계속 거부)
    send_files: bool = False  # 결과 파일 보내기(outbound가 card일 때만)
    schedule_cards: bool = True  # 예약 실행의 승인 카드를 폰으로도


def from_raw(raw: dict[str, Any]) -> Limits:
    tg = ((raw.get("channels") or {}).get("telegram") or {}) if isinstance(raw, dict) else {}
    folders = tuple(str(f) for f in tg.get("read_folders") or () if isinstance(f, str) and f.strip())
    try:
        send = int(tg.get("max_send_chars", DEFAULT_MAX_SEND_CHARS))
    except (TypeError, ValueError):
        send = DEFAULT_MAX_SEND_CHARS
    return Limits(folders, max(1, min(send, HARD_MAX_SEND_CHARS)), "card" if tg.get("outbound") == "card" else "deny",
                  tg.get("read_all") is True, tg.get("send_files") is True,
                  tg.get("schedule_cards") is not False)


def load(path: Path | None = None) -> Limits:
    """설정 파일에서 지금 값을 읽는다(텔레그램 명령이 바꾼 값이 다시 시작 없이 바로 적용되게)."""
    from ohbuba import config_store
    from ohbuba.config import DEFAULTS

    try:
        raw = config_store.read_raw(config_store.config_file(path))
    except Exception:  # 설정 파일이 깨졌으면 가장 좁은 값(읽기 폴더 없음)
        return Limits()
    merged = {"channels": {"telegram": {**DEFAULTS["channels"]["telegram"],
                                        **(((raw.get("channels") or {}).get("telegram")) or {})}}}
    return from_raw(merged)


def _real(raw: str, home: str) -> str:
    return os.path.realpath(resolve_home(raw.strip(), home=home))


def folder_refusal(raw: str, *, home: str, ohbuba_home: str) -> str | None:
    """허용 폴더로 넣을 수 없는 이유. 링크와 `..`를 푼 실제 경로로 판정한다."""
    if not isinstance(raw, str) or not raw.strip():
        return "폴더 경로가 없습니다"
    real = _real(raw, home)
    home_real, oh_real = os.path.realpath(home), os.path.realpath(ohbuba_home)
    if is_within(home_real, real):
        return "홈 전체나 그 상위 폴더는 허용 폴더가 될 수 없습니다"
    if is_within(real, oh_real) or is_within(oh_real, real):
        return "어부바 보호 폴더(~/.ohbuba)는 허용 폴더가 될 수 없습니다"
    if is_sensitive_path(raw, home=home) or is_sensitive_path(real, home=home):
        return "비밀 경로는 허용 폴더가 될 수 없습니다"
    if any(is_within(os.path.realpath(os.path.join(home, probe)), real) for probe in _PROBES):
        return "비밀 경로를 품은 폴더는 허용 폴더가 될 수 없습니다"
    if not os.path.isdir(real):
        return "있는 폴더가 아닙니다"
    return None


def in_read_folders(raw: str, folders: tuple[str, ...], *, home: str) -> bool:
    """읽으려는 경로(링크를 푼 실제 경로)가 허용 폴더 안인가."""
    real = _real(raw, home)
    return any(is_within(real, _real(f, home)) for f in folders)


def history_path(ohbuba_home: str | Path) -> Path:
    return Path(ohbuba_home).joinpath(*HISTORY_REL)


def read_history(ohbuba_home: str | Path) -> list[dict[str, Any]]:
    try:
        lines = history_path(ohbuba_home).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            out.append(item)
    return out


@dataclass
class Pending:
    """넓히는 변경의 확인 카드(승인 카드 만료와 같은 시간 동안만 유효, 변경 내용 해시에 묶임)."""

    id: str
    change: dict[str, Any]
    digest: str
    expires_at: float


def change_digest(change: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(change, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _widens(change: dict[str, Any]) -> bool:
    if change["key"] == FOLDERS_KEY:
        return bool(set(change["after"]) - set(change["before"]))
    return int(change["after"]) > int(change["before"])


def _shown(value: Any) -> str:
    if isinstance(value, list):
        return ", ".join(value) if value else "(없음)"
    return f"{value:,}자"


@dataclass
class Controller:
    """`/폴더`, `/분량`, `/되돌리기` 처리(코드 전용). 모델에게는 이 처리를 부르는 도구가 없다."""

    load: Callable[[], Limits]
    persist: Callable[[dict[str, Any]], None]  # 설정 저장(config_store.update)
    now: Callable[[], float]
    ttl_sec: float
    home: str
    ohbuba_home: str
    on_change: Callable[[str], None] | None = None  # 감사·컴퓨터 화면 알림
    pending: dict[str, Pending] = field(default_factory=dict)

    def show(self) -> str:
        cur = self.load()
        folders = "\n".join(f"- {_tilde(f, self.home)}" for f in cur.read_folders) or "- (없음: 작업 공간 밖은 읽지 않음)"
        return (f"텔레그램 읽기 허용 폴더:\n{folders}\n한 번에 보낼 양: {cur.max_send_chars:,}자"
                f"(최대 {HARD_MAX_SEND_CHARS:,}자)\n"
                "바꾸기: /폴더 추가 <경로>, /폴더 삭제 <경로>, /분량 <글자 수>, /되돌리기")

    def command(self, name: str, args: str) -> tuple[str, Pending | None]:
        cur = self.load()
        words = args.split(maxsplit=1)
        if name == "폴더":
            if not words:
                return self.show(), None
            op, target = words[0], (words[1].strip() if len(words) > 1 else "")
            if op == "추가":
                why = folder_refusal(target, home=self.home, ohbuba_home=self.ohbuba_home)
                if why:
                    return f"추가하지 않았습니다: {why}.", None
                real = _real(target, self.home)
                if any(_real(f, self.home) == real for f in cur.read_folders):
                    return "이미 허용 폴더에 있습니다.", None
                return self._propose(FOLDERS_KEY, list(cur.read_folders), [*cur.read_folders, real])
            if op == "삭제":
                real = _real(target, self.home) if target else ""
                kept = [f for f in cur.read_folders if _real(f, self.home) != real]
                if len(kept) == len(cur.read_folders):
                    return "허용 폴더 목록에 없는 경로입니다.", None
                return self._propose(FOLDERS_KEY, list(cur.read_folders), kept)
            return "쓰는 법: /폴더, /폴더 추가 <경로>, /폴더 삭제 <경로>", None
        if name == "분량":
            if not words:
                return self.show(), None
            try:
                value = int(words[0].replace(",", ""))
            except ValueError:
                return "글자 수를 숫자로 적어 주세요. 예: /분량 3000", None
            if value < 1:
                return "1자 이상으로 적어 주세요.", None
            if value > HARD_MAX_SEND_CHARS:
                return f"바꾸지 않았습니다: 최대 {HARD_MAX_SEND_CHARS:,}자를 넘을 수 없습니다.", None
            if value == cur.max_send_chars:
                return "지금 값과 같습니다.", None
            return self._propose(SEND_KEY, cur.max_send_chars, value)
        if name == "되돌리기":
            history = read_history(self.ohbuba_home)
            if not history:
                return "되돌릴 변경이 없습니다.", None
            last = history[-1]
            now_value = list(cur.read_folders) if last.get("key") == FOLDERS_KEY else cur.max_send_chars
            if last.get("key") not in (FOLDERS_KEY, SEND_KEY) or now_value != last.get("after"):
                return "직전 변경 뒤에 값이 바뀌어 되돌리지 않았습니다. /폴더로 지금 값을 보세요.", None
            return self._propose(last["key"], now_value, last.get("before"))
        return "알 수 없는 명령입니다.", None

    def _propose(self, key: str, before: Any, after: Any) -> tuple[str, Pending | None]:
        change = {"key": key, "before": before, "after": after}
        if not _widens(change):  # 좁히기는 바로 적용
            return self._apply(change), None
        item = Pending(secrets.token_hex(6), change, change_digest(change), self.now() + self.ttl_sec)
        self.pending = {k: v for k, v in self.pending.items() if v.expires_at > self.now()}
        self.pending[item.id] = item
        what = "읽기 허용 폴더" if key == FOLDERS_KEY else "한 번에 보낼 양"
        return (f"넓히는 변경이라 확인합니다.\n{what}\n이전: {_shown_home(before, self.home)}\n"
                f"이후: {_shown_home(after, self.home)}\n아래 버튼을 눌러야 적용됩니다.", item)

    def confirm(self, pending_id: str, digest_prefix: str, approved: bool) -> str:
        item = self.pending.pop(pending_id, None)
        if item is None:
            return "이미 처리했거나 없는 확인입니다."
        if not approved:
            return "적용하지 않았습니다."
        if self.now() >= item.expires_at:
            return "확인 시간이 지나 적용하지 않았습니다."
        digest = change_digest(item.change)
        if digest != item.digest or not item.digest.startswith(digest_prefix) or not digest_prefix:
            return "확인 뒤 내용이 바뀌어 적용하지 않았습니다."
        cur = self.load()
        now_value = list(cur.read_folders) if item.change["key"] == FOLDERS_KEY else cur.max_send_chars
        if now_value != item.change["before"]:
            return "그 사이에 값이 바뀌어 적용하지 않았습니다. 다시 요청하세요."
        if item.change["key"] == FOLDERS_KEY:  # 확인 사이에 폴더가 링크로 바뀌었을 수 있다: 다시 판정
            for folder in set(item.change["after"]) - set(item.change["before"]):
                why = folder_refusal(folder, home=self.home, ohbuba_home=self.ohbuba_home)
                if why:
                    return f"적용하지 않았습니다: {why}."
        return self._apply(item.change)

    def _apply(self, change: dict[str, Any]) -> str:
        self.persist({change["key"]: change["after"]})
        entry = {"at": self.now(), **change}
        path = history_path(self.ohbuba_home)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        what = "읽기 허용 폴더" if change["key"] == FOLDERS_KEY else "한 번에 보낼 양"
        text = (f"텔레그램 {what}를 바꿨습니다. 이전: {_shown_home(change['before'], self.home)} → "
                f"이후: {_shown_home(change['after'], self.home)}")
        if self.on_change is not None:
            self.on_change(text)
        return text


def _tilde(path: str, home: str) -> str:
    return "~" + path[len(home):] if home and (path == home or path.startswith(home.rstrip("/\\") + os.sep)) else path


def _shown_home(value: Any, home: str) -> str:
    if isinstance(value, list):
        return _shown([_tilde(v, home) for v in value])
    return _shown(value)
