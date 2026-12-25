"""승인 기록(2-C A-11): `~/.ohbuba/approvals/log.jsonl`.

덮어쓰지 않는(append-only) 600 권한 파일이다. 한 줄에 시각, 카드 번호, 도구, 대상 요약, 위험 단계, 요청 출처, 결과,
채널, 규칙 번호만 적는다. 명령 전문과 대화 내용은 저장하지 않는다(대상 요약은 경로와 명령의 앞부분이고 비밀은 가린다).
계정명·이메일·홈 경로 같은 개인정보는 기록하지 않는다. 보관 기간(기본 90일)이 지나면 오래된 줄부터 정리한다.
기존 감사 기록(state.db의 audit 표)과 별개다.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from pathlib import Path
from typing import Any

from ohbuba.clock import Clock, SystemClock
from ohbuba.safety.secrets import redact

LOG_NAME = "log.jsonl"
TARGET_MAX = 60  # 대상 요약 길이(명령은 앞부분만)
ARGS_MAX = 500  # 사용자 도구 실행 기록의 인자(줄이기 규칙: 500자, 비밀 가림)
RESULTS = ("허용", "거절", "시간 초과", "규칙으로 자동 허용", "알림 후 진행", "자동 모드", "묶음 항목 제외", "거부",
           "성공", "실패", "건너뜀")
CARDLESS = "카드 없음"  # 카드 없이 진행한 이유 기록. 화면의 승인 기록에는 섞지 않는다
SOURCES = ("사용자 요청", "에이전트", "판정 안 함")
_EMAIL = re.compile(r"[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+")


def approvals_dir(home: Path) -> Path:
    return home / "approvals"


def _scrub_personal(text: str, home_dir: str | None) -> str:
    """홈 경로는 `~`로, 이메일 모양은 가린다."""
    out = text
    for prefix in {home_dir, os.path.expanduser("~")}:
        if prefix and len(prefix) > 1:
            out = out.replace(prefix, "~")
    return _EMAIL.sub("[이메일]", out)


def summarize_target(text: str, *, home_dir: str | None = None) -> str:
    """대상 요약: 한 줄, 앞부분만, 비밀과 개인정보를 가린다."""
    one = " ".join(str(text).split())
    one = _scrub_personal(redact(one), home_dir)
    return one if len(one) <= TARGET_MAX else one[: TARGET_MAX - 1] + "…"


def _restrict(path: Path) -> None:
    if os.name == "nt":  # Windows는 권한 비트가 의미 없다(보고서에 "Windows는 미적용"으로 적는다)
        return
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


class ApprovalLog:
    def __init__(self, home: Path, *, clock: Clock | None = None, retention_days: int = 90, enabled: bool = True) -> None:
        self._dir = approvals_dir(home)
        self.path = self._dir / LOG_NAME
        self._clock = clock or SystemClock()
        self.retention_days = retention_days
        self.enabled = enabled
        self._lock = threading.Lock()
        self._home_dir = str(Path.home())
        self._next_id = 1
        if enabled:
            self.prune()

    # ------------------------------------------------------------ 쓰기
    def write(self, *, tool: str, target: str, tier: str, source: str, result: str, channel: str,
              card: str = "", rule: int | None = None, basis: str = "", args: str = "",
              extra: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """한 줄을 덧붙인다. 기록하지 못해도 작업을 막지 않는다(None).

        `args`는 사용자 도구 실행의 인자(500자, 비밀·개인정보 가림), `extra`는 버전·해시·종료 코드 같은 짧은 값(코드 본문은 넣지 않는다)."""
        if not self.enabled:
            return None
        row: dict[str, Any] = {
            "ts": round(self._clock.time(), 3), "card": card, "tool": tool,
            "target": summarize_target(target, home_dir=self._home_dir), "tier": tier, "source": source,
            "result": result, "channel": channel, "rule": rule,
        }
        if basis:  # 사용자 요청의 근거 글자(요청 출처 판정). 이것도 앞부분만, 비밀은 가린다
            row["basis"] = summarize_target(basis, home_dir=self._home_dir)
        if args:
            one = _scrub_personal(redact(" ".join(str(args).split())), self._home_dir)
            row["args"] = one if len(one) <= ARGS_MAX else one[: ARGS_MAX - 1] + "…"
        for key, value in (extra or {}).items():
            if key not in row and (value is None or isinstance(value, (str, int, float, bool))):
                row[key] = value[:80] if isinstance(value, str) else value
        line = json.dumps(row, ensure_ascii=False, separators=(",", ":"))
        with self._lock:
            try:
                self._dir.mkdir(parents=True, exist_ok=True)
                fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
                with os.fdopen(fd, "a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
                _restrict(self.path)
            except OSError:
                return None
        return row

    # ------------------------------------------------------------ 읽기
    def cardless_rows(self) -> list[dict[str, Any]]:
        """카드 없이 진행한 이유 기록(분류 이름만 있다)."""
        return [r for r in self.rows(cardless=True) if r.get("result") == CARDLESS]

    def rows(self, *, cardless: bool = False) -> list[dict[str, Any]]:
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        out: list[dict[str, Any]] = []
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and (cardless or row.get("result") != CARDLESS):
                out.append(row)
        return out

    def recent(self, limit: int = 20) -> list[dict[str, Any]]:
        return self.rows()[-max(1, limit):][::-1]  # 최근 것이 앞에 온다

    # ------------------------------------------------------------ 정리
    def prune(self) -> int:
        """보관 기간이 지난 줄을 지운다(오래된 줄부터). 지운 줄 수. 파일은 임시 파일을 거쳐 바꿔 쓴다."""
        if self.retention_days <= 0:
            return 0
        cutoff = self._clock.time() - self.retention_days * 86400
        with self._lock:
            try:
                lines = self.path.read_text(encoding="utf-8").splitlines()
            except OSError:
                return 0
            keep: list[str] = []
            for line in lines:
                try:
                    ts = float(json.loads(line).get("ts", 0))
                except (ValueError, AttributeError, TypeError):
                    continue  # 깨진 줄은 버린다
                if ts >= cutoff:
                    keep.append(line)
            removed = len(lines) - len(keep)
            if removed == 0:
                return 0
            try:
                fd, tmp = tempfile.mkstemp(dir=self._dir, prefix=".log-", suffix=".tmp")
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write("".join(line + "\n" for line in keep))
                _restrict(Path(tmp))
                os.replace(tmp, self.path)
            except OSError:
                return 0
        return removed


def format_rows(rows: list[dict[str, Any]], *, clock_fmt: str = "%m-%d %H:%M") -> str:
    """`/승인 기록` 출력."""
    import time

    if not rows:
        return "승인 기록이 없습니다."
    lines = ["최근 승인 기록(최근 것이 위):"]
    for r in rows:
        when = time.strftime(clock_fmt, time.localtime(float(r.get("ts", 0))))
        rule = f" · 규칙 #{r['rule']}" if r.get("rule") else ""
        lines.append(f"- {when} {r.get('result', '?')} · {r.get('tool', '?')} · {r.get('target', '')} · "
                     f"{r.get('tier', '?')} · {r.get('source', '?')} · {r.get('channel', '?')}{rule}")
    return "\n".join(lines)
