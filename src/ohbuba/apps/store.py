"""외부 앱 저장소: `~/.ohbuba/apps/registry.json`과 앱마다의 폴더(`<앱>/venv`, `lock.txt`, `app.yaml`).

레지스트리 항목(앱마다): 패키지·버전·받은 파일 해시·설치 해시, 승인한 app.yaml 글, 도구 목록(이름·요약·인자 형식)과
그 원문 해시, 켜짐. 비밀(키)은 여기에 두지 않는다(xAI 키는 secret_store, 릴레이 키는 메모리에만)."""

from __future__ import annotations

import hashlib
import json
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ohbuba.apps.meta import AppMeta, parse
from ohbuba.apps.names import HOME_DIR
from ohbuba.fileio import write_private

REGISTRY = "registry.json"
USAGE = "usage.json"
DRAFTS_DIR = "drafts"  # 모델이 쓴 설치 초안 폴더. 앱 이름으로 쓸 수 없다
_LOCK = threading.Lock()


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class AppStore:
    def __init__(self, home: Path, *, clock: Callable[[], float] = time.time) -> None:
        self.root = home / HOME_DIR
        self.clock = clock

    # ------------------------------------------------------------ 경로
    def app_dir(self, name: str) -> Path:
        return self.root / name

    def venv_dir(self, name: str) -> Path:
        return self.app_dir(name) / "venv"

    @staticmethod
    def bin_dir(venv: Path) -> Path:
        return venv / ("Scripts" if sys.platform == "win32" else "bin")

    def program(self, name: str, program: str) -> Path:
        """전용 가상환경 안의 실행 파일. python은 가상환경의 파이썬이다."""
        bin_dir = self.bin_dir(self.venv_dir(name))
        base = "python" if program in ("python", "python3", "py") else program
        if sys.platform == "win32":
            for ext in (".exe", ".cmd", ".bat", ""):
                if (bin_dir / (base + ext)).is_file():
                    return bin_dir / (base + ext)
            return bin_dir / (base + ".exe")
        return bin_dir / base

    # ------------------------------------------------------------ 레지스트리
    def _load(self, file: str) -> dict[str, Any]:
        path = self.root / file
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save(self, file: str, data: dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        write_private(self.root / file, json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True))

    def entries(self) -> list[dict[str, Any]]:
        apps = self._load(REGISTRY).get("apps") or {}
        return [dict(v) for _, v in sorted(apps.items()) if isinstance(v, dict)]

    def entry(self, name: str) -> dict[str, Any] | None:
        item = (self._load(REGISTRY).get("apps") or {}).get(name)
        return dict(item) if isinstance(item, dict) else None

    def put(self, item: dict[str, Any]) -> None:
        with _LOCK:
            data = self._load(REGISTRY)
            data.setdefault("apps", {})[item["name"]] = item
            self._save(REGISTRY, data)

    def update(self, name: str, change: Callable[[dict[str, Any]], None]) -> dict[str, Any] | None:
        with _LOCK:
            data = self._load(REGISTRY)
            item = (data.get("apps") or {}).get(name)
            if not isinstance(item, dict):
                return None
            change(item)
            self._save(REGISTRY, data)
            return dict(item)

    def remove(self, name: str) -> None:
        with _LOCK:
            data = self._load(REGISTRY)
            (data.get("apps") or {}).pop(name, None)
            self._save(REGISTRY, data)

    def meta(self, name: str) -> AppMeta | None:
        """승인한 app.yaml(레지스트리에 둔 글)을 다시 읽는다."""
        item = self.entry(name)
        if item is None:
            return None
        meta, _ = parse(str(item.get("meta_text") or ""))
        return meta

    def now(self) -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.clock()))

    def draft_dir(self) -> Path:
        return self.root / DRAFTS_DIR

    # ------------------------------------------------------------ 릴레이 사용량(하루 단위, UTC 날짜)
    def usage_today(self, name: str) -> dict[str, int]:
        day = time.strftime("%Y-%m-%d", time.gmtime(self.clock()))
        row = (self._load(USAGE).get(day) or {}).get(name) or {}
        return {"requests": int(row.get("requests") or 0), "tokens": int(row.get("tokens") or 0)}

    def add_usage(self, name: str, *, requests: int = 0, tokens: int = 0) -> None:
        day = time.strftime("%Y-%m-%d", time.gmtime(self.clock()))
        with _LOCK:
            data = self._load(USAGE)
            data = {day: data.get(day) or {}}  # 지난 날짜는 남기지 않는다
            row = data[day].setdefault(name, {"requests": 0, "tokens": 0})
            row["requests"] = int(row.get("requests") or 0) + requests
            row["tokens"] = int(row.get("tokens") or 0) + tokens
            self._save(USAGE, data)

    def drop_usage(self, name: str) -> None:
        with _LOCK:
            data = self._load(USAGE)
            found = False
            for rows in data.values():
                if isinstance(rows, dict) and rows.pop(name, None) is not None:
                    found = True
            if found:
                self._save(USAGE, data)
