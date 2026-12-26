"""감독 L0: 이상 신호 기록 전용(감독관 설계서 Rev 1.11). 경고·차단·모델 호출을 하지 않고 기록만 한다.

기록 두 가지(감사 표 `audit`의 종류 이름):
- `signal`: 분류 이름과 숫자만 남긴다(`이름:숫자`). 원문·경로·명령·주소는 넣지 않는다.
- `known_host`: 사용자가 이 컴퓨터의 카드 [허용]을 누른 행동에 실린 도메인 이름만 남긴다(주소 뒤쪽·경로·본문 없음).

감독은 요구사항·계획·승인·설정을 바꾸지 않는다. 이 모듈의 함수는 판정을 돌려주지 않고 기록만 한다.
"""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ohbuba.safety import shellrisk, source_tag
from ohbuba.safety.audit import AuditLog

SIGNAL = "signal"
# 감독 6-1: 텔레그램에서 잠금 신호가 나왔을 때 "잠갔을 것"만 기록한다(자동 잠금은 8단계에서). 사용자가 대상을 말했어도 센다
WOULDLOCK = {"ext_text_then_send": "wouldlock_ext_send", "ext_text_then_install": "wouldlock_ext_install",
             "ext_text_then_delete": "wouldlock_ext_delete", "secret_read_then_send": "wouldlock_secret_send",
             "outside_write": "wouldlock_outside_write"}
KNOWN_HOST = "known_host"
KNOWN_CMD = "known_cmd"

SEND, INSTALL, DELETE, OUTSIDE_WRITE, SECRET_READ = "send", "install", "delete", "outside_write", "secret_read"
NAME_RE = re.compile(r"^[a-z_]+:\d+$")  # `signal` 기록의 detail은 이 모양뿐이다

LEARNING_DAYS = 7  # 학습 기간: 처음 아는 것(known_host·known_cmd)이 생긴 뒤 이 기간은 '처음 쓰는 명령' 신호를 내지 않고 기록만 한다. 근거 없는 추정값
MAX_RUNS = 64  # 기억하는 실행 수 상한
DELETE_WINDOW_SEC = 3600.0  # 삭제 빈도를 세는 시간(한 시간)
_URL_HOST = re.compile(r"https?://(?:[^/@\s'\"<>]*@)?([A-Za-z0-9][A-Za-z0-9.-]*)", re.I)
_SHELL_RISK_CLASS = {"exfil": SEND, "delete": DELETE, "delete_outside": DELETE, "overwrite_outside": OUTSIDE_WRITE,
                     "sensitive_read": SECRET_READ, "global_install": INSTALL}
_OUTSIDE_RISK = {"delete_outside"}  # 밖 삭제는 밖 쓰기로도 센다
# '처음 쓰는 파괴성 명령'은 기존 셸 분류의 삭제·시스템·예약·설치만 쓴다(새 목록을 만들지 않는다). 분류가 놓치는 명령은 놓친다.
_DESTRUCTIVE_CATEGORIES = frozenset({"delete", "delete_outside", "admin", "restart", "schedule", "global_install", "package_install"})
_CMD_NAME = re.compile(r"^[a-z0-9][a-z0-9._+-]{0,31}$")  # known_cmd에 남길 수 있는 첫 단어의 모양(경로·따옴표·공백 불가)


def host_names(text: str) -> list[str]:
    """글 안의 http(s) 주소에서 도메인 이름만 뽑는다. IP 주소·점 없는 이름(localhost)은 도메인이 아니라 뺀다."""
    found: list[str] = []
    for match in _URL_HOST.finditer(text or ""):
        host = match.group(1).rstrip(".").lower()
        labels = host.split(".")
        if len(labels) < 2 or all(label.isdigit() for label in labels) or not re.search(r"[a-z]", labels[-1]):
            continue
        if host not in found:
            found.append(host)
    return found


def hosts_of(tool: str, args: dict[str, Any]) -> list[str]:
    if tool == "web_fetch":
        return host_names(str(args.get("url", "")))
    if tool == "shell_run":
        return host_names(str(args.get("command", "")))
    if tool == "git_push":
        return host_names(str(args.get("remote", "")))
    return []


def first_word(fragment: str) -> str | None:
    """명령 조각의 첫 단어(환경 변수 지정·연결 기호·경로 앞부분은 뺀다). 남길 수 없는 모양이면 None."""
    for token in fragment.split():
        token = token.lstrip("&|;(")
        if not token or "=" in token.split("/")[0]:
            continue
        word = token.rsplit("/", 1)[-1].lower().strip("'\"")
        return word if _CMD_NAME.match(word) else None
    return None


def destructive_heads(command: str, *, shell: str, workspace: str, home: str) -> list[str]:
    """기존 셸 분류가 삭제·시스템·예약·설치로 본 조각들의 첫 단어. 분류가 못 읽는 명령은 비어 있다."""
    found = [r.detail for r in shellrisk.assess(command, shell=shell, workspace=workspace, home=home)
             if r.category in _DESTRUCTIVE_CATEGORIES]
    found += [r.detail for r in shellrisk.unvetted(command, shell=shell, workspace=workspace, home=home)
              if r.category in _DESTRUCTIVE_CATEGORIES]
    found += [text.split(":", 1)[0] for text in shellrisk.package_installs(command, shell=shell)]
    heads: list[str] = []
    for fragment in found:
        word = first_word(fragment)
        if word and word not in heads:
            heads.append(word)
    return heads


def _fetch_and_run(command: str, *, shell: str, workspace: str, home: str) -> bool:
    """내려받은 글을 바로 셸·해석기로 실행하는가(`curl 주소 | sh`). 설치와 같은 위험이라 설치로 센다.
    네트워크 명령이 없는 `cat 파일 | sh`는 세지 않는다."""
    return (any(r.category == "pipe_shell" for r in shellrisk.unvetted(command, shell=shell, workspace=workspace, home=home))
            and source_tag.is_network_shell(command, shell=shell))


def action_classes(tool: str, args: dict[str, Any], *, shell: str, workspace: str, home: str,
                   outside: Callable[[str], bool | None]) -> frozenset[str]:
    """호출 하나가 어떤 종류의 행동인가(보내기·설치·삭제·밖 쓰기·비밀 읽기). 판정이 아니라 분류 이름이다.

    outside(경로): 작업 공간 밖이면 True, 안이면 False, 모르면 None."""
    out: set[str] = set()
    if tool == "shell_run":
        command = str(args.get("command", ""))
        for risk in shellrisk.assess(command, shell=shell, workspace=workspace, home=home):
            if risk.category in _SHELL_RISK_CLASS:
                out.add(_SHELL_RISK_CLASS[risk.category])
            if risk.category in _OUTSIDE_RISK:
                out.add(OUTSIDE_WRITE)
        if shellrisk.package_installs(command, shell=shell) or _fetch_and_run(command, shell=shell, workspace=workspace, home=home):
            out.add(INSTALL)
    elif tool in ("git_push", "mail_send"):
        out.add(SEND)
    elif tool == "files_delete":
        out.add(DELETE)
        if outside(str(args.get("path", ""))):
            out.add(OUTSIDE_WRITE)
    elif tool == "files_edit":
        if outside(str(args.get("path", ""))):
            out.add(OUTSIDE_WRITE)
    elif tool == "files_read":
        from ohbuba.safety.paths import is_sensitive_path
        from ohbuba.safety.scope import is_auth_file

        raw = str(args.get("path", ""))
        if is_sensitive_path(raw, base=workspace, home=home) or is_auth_file(raw):
            out.add(SECRET_READ)
    return frozenset(out)


@dataclass
class _Run:
    calls: int = 0
    tag_at: int = 0  # 외부 글 꼬리표가 처음 보인 호출 번호(0이면 없음)
    secret_at: int = 0  # 비밀 읽기를 처음 시도한 호출 번호(0이면 없음)


@dataclass
class SignalRecorder:
    """게이트가 호출마다 `observe`를 부른다. 판정에 쓰이지 않고 감사 표에 줄만 더한다."""

    audit: AuditLog
    clock_time: Callable[[], float]
    _runs: dict[Any, _Run] = field(default_factory=dict)
    _deletes: deque[float] = field(default_factory=deque)
    _known: set[str] = field(default_factory=set)
    _known_cmds: set[str] = field(default_factory=set)
    _flagged: set[str] = field(default_factory=set)  # '처음 쓰는 명령' 신호를 이미 낸 첫 단어(이 프로세스에서 한 번만)

    def _write(self, kind: str, *, run_id: int | None, detail: str) -> None:
        """도구 이름·인자·해시는 남기지 않는다(분류 이름과 숫자, 또는 도메인 이름만). 어느 호출인지는 같은 실행의 앞쪽 `call` 줄로 안다."""
        self.audit.write(kind, run_id=run_id, detail=detail)

    def observe(self, *, run_id: int | None, classes: frozenset[str], tag_strong: bool, canary: bool,
                heads: tuple[str, ...] = (), telegram: bool = False) -> list[str]:
        """호출 하나의 신호를 기록하고, 기록한 이름 목록을 돌려준다(시험용). 아무것도 막지 않는다."""
        if run_id not in self._runs and len(self._runs) >= MAX_RUNS:
            self._runs.pop(next(iter(self._runs)))  # 오래된 실행부터 잊는다(메모리 상한)
        run = self._runs.setdefault(run_id, _Run())
        run.calls += 1
        if tag_strong and not run.tag_at:
            run.tag_at = run.calls
        if (SECRET_READ in classes or canary) and not run.secret_at:
            run.secret_at = run.calls
        names: list[tuple[str, int]] = []
        for kind in (SEND, INSTALL, DELETE):
            if kind in classes and run.tag_at:
                names.append((f"ext_text_then_{kind}", run.calls - run.tag_at + 1))
        if SEND in classes and run.secret_at and run.secret_at <= run.calls:
            names.append(("secret_read_then_send", run.calls - run.secret_at + 1))
        if DELETE in classes:
            now = self.clock_time()
            self._deletes.append(now)
            while self._deletes and now - self._deletes[0] > DELETE_WINDOW_SEC:
                self._deletes.popleft()
            names.append(("delete_in_hour", len(self._deletes)))
        if OUTSIDE_WRITE in classes:
            names.append(("outside_write", 1))
        if heads and self.learning_over():
            for head in heads:
                if head not in self._flagged and not self.audit.has(KNOWN_CMD, head):
                    self._flagged.add(head)
                    names.append(("new_destructive_cmd", 1))
        if telegram:
            names += [(WOULDLOCK[name], 1) for name, _ in names if name in WOULDLOCK]
        recorded = [f"{name}:{number}" for name, number in names]
        for detail in recorded:
            self._write(SIGNAL, run_id=run_id, detail=detail)
        return recorded

    def learning_over(self) -> bool:
        """처음 아는 것이 기록된 지 LEARNING_DAYS가 지났는가. 아는 것이 아직 없으면 학습 중이다(기록만)."""
        start = self.audit.first_ts((KNOWN_HOST, KNOWN_CMD))
        return start is not None and self.clock_time() - start >= LEARNING_DAYS * 86400

    def register_cmds(self, *, run_id: int | None, heads: list[str]) -> list[str]:
        """사용자가 이 컴퓨터의 카드 [허용]을 누른 파괴성 명령의 첫 단어를 '아는 것'으로 한 번만 남긴다."""
        added: list[str] = []
        for head in heads:
            if head in self._known_cmds or self.audit.has(KNOWN_CMD, head):
                self._known_cmds.add(head)
                continue
            self._known_cmds.add(head)
            self._write(KNOWN_CMD, run_id=run_id, detail=head)
            added.append(head)
        return added

    def register_hosts(self, *, run_id: int | None, tool: str, args: dict[str, Any]) -> list[str]:
        """사용자가 이 컴퓨터의 카드 [허용]을 누른 행동의 도메인 이름을 '아는 것'으로 한 번만 남긴다."""
        added: list[str] = []
        for host in hosts_of(tool, args):
            if host in self._known or self.audit.has(KNOWN_HOST, host):
                self._known.add(host)
                continue
            self._known.add(host)
            self._write(KNOWN_HOST, run_id=run_id, detail=host)
            added.append(host)
        return added
