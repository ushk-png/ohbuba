"""승인 허용 규칙(2-C A-8): 중위험·읽기 호출을 같은 종류라면 다시 묻지 않는 규칙.

- 범위: 세션(메모리만) / 이 폴더(기본 30일) / 모든 폴더(기본 90일, 설정을 켠 경우만).
- 파일: `~/.ohbuba/approvals/rules.yaml`(600). 모델의 파일 도구는 읽지도 고치지도 못한다(보호 경로).
- 규칙은 카드 버튼과 설정 화면에서만 만든다. 모델 도구와 원격 채널은 만들 수 없다.
- 일치는 글자 그대로다: 셸 명령은 문자열 전체가 같아야 하고(와일드카드 없음), 파이프·`&&`·`;`·변수 치환이 든 명령은 어떤 규칙에도
  맞지 않는다. 파일 수정 규칙은 "그 폴더 안의 수정"이다.
- 호출 때마다 위험 단계를 다시 매겨 고위험이면 규칙을 무시한다(이 모듈은 읽기·중위험 단계에서만 불린다). 손으로 고친 파일의
  고위험 규칙은 불러올 때 버린다. 파일이 깨졌으면 규칙을 전부 무시하고 경고한다(그러면 카드가 뜬다).
"""

from __future__ import annotations

import os
import re
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from ohbuba.clock import Clock, SystemClock
from ohbuba.safety.pathcheck import is_within, real_path

RULES_NAME = "rules.yaml"
SCOPES = ("session", "folder", "global")
SCOPE_LABELS = {"session": "이번 대화", "folder": "이 폴더", "global": "모든 폴더"}
TIERS = ("read", "medium")  # 규칙으로 허용할 수 있는 단계(고위험은 규칙을 만들 수도, 따를 수도 없다)
KINDS = ("shell", "folder_edit", "tool", "exact")  # exact: 사용자 도구의 정확히 같은 인자(도구 해시 포함)
DAY = 86400.0
_OPAQUE = re.compile(r"\|\||&&|[|;&<>]|\$\(|`|\$\{|\$[A-Za-z_]|\n|\*|\?|\[")


@dataclass
class Rule:
    id: int
    scope: str  # session | folder | global
    tool: str
    kind: str  # shell: 명령 문자열 전체 일치 · folder_edit: 그 폴더 안의 수정 · tool: 도구 이름만 · exact: 같은 인자와 도구 해시
    match: str  # shell이면 명령 문자열, 그 밖에는 사람이 읽는 설명
    tier: str  # read | medium
    folder: str  # 폴더 규칙의 폴더(전체 규칙은 빈 글자)
    created: float
    last_used: float
    expires: float | None  # 세션 규칙은 None
    conv: str = ""  # 세션 규칙을 만든 대화 번호. 같은 대화에서만 맞는다(저장하지 않는다, 2F-54 PR 1c)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "scope": self.scope, "tool": self.tool, "kind": self.kind, "match": self.match,
                "tier": self.tier, "folder": self.folder, "created": self.created, "last_used": self.last_used,
                "expires": self.expires}

    def describe(self, now: float) -> str:
        where = SCOPE_LABELS[self.scope] + (f"({self.folder})" if self.folder else "")
        left = "" if self.expires is None else f" · 남은 기간 {max(0, int((self.expires - now) // DAY))}일"
        what = {"shell": f"명령 `{self.match}`", "folder_edit": "폴더 안 파일 수정", "tool": "도구 호출",
                "exact": f"같은 인자일 때만 `{self.match.rsplit('#', 1)[0][:80]}`"}[self.kind]
        return f"#{self.id} [{where}] {self.tool}: {what}{left}"


class RulesConfig:
    def __init__(self, raw: dict[str, Any] | None = None) -> None:
        r = ((raw or {}).get("approvals") or {}).get("rules") or {}
        r = r if isinstance(r, dict) else {}

        def flag(key: str, default: bool) -> bool:
            return r[key] if isinstance(r.get(key), bool) else default

        def num(key: str, default: int, lo: int, hi: int) -> int:
            v = r.get(key)
            return v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else default

        self.enabled = flag("enabled", True)
        self.session_rules = flag("session_rules", True)
        self.folder_rules = flag("folder_rules", True)
        self.global_rules = flag("global_rules", False)
        self.folder_ttl_days = num("folder_ttl_days", 30, 1, 365)
        self.global_ttl_days = num("global_ttl_days", 90, 1, 365)
        self.max_rules = num("max_rules", 50, 1, 500)
        self.suggest_after = num("suggest_after", 3, 1, 100)
        self.scheduled_use_rules = flag("scheduled_use_rules", False)

    def allows(self, scope: str) -> bool:
        return self.enabled and {"session": self.session_rules, "folder": self.folder_rules, "global": self.global_rules}[scope]


def opaque_command(command: str) -> bool:
    """파이프·연결·치환·와일드카드가 든 명령은 규칙에 맞지 않는다."""
    return bool(_OPAQUE.search(command))


# 여러 명령을 한 도구로 부르는 말 명령 도구: 도구 전체를 덮는 규칙은 만들지도 쓰지도 않는다(명령마다 따로 판단한다)(2F-21)
NO_RULE_TOOLS = frozenset({"ohbuba_command"})


class RuleStore:
    def __init__(self, home: Path, cfg: RulesConfig | None = None, clock: Clock | None = None) -> None:
        self.path = home / "approvals" / RULES_NAME
        self.cfg = cfg or RulesConfig()
        self._clock = clock or SystemClock()
        self._lock = threading.Lock()
        self.conversation_fn: Callable[[], str] | None = None  # 지금 대화 번호(커널이 넣는다, 2F-54 PR 1c)
        self._session: list[Rule] = []
        self._file: list[Rule] = []
        self._next = 1
        self.warnings: list[str] = []
        self.corrupt = False
        self._removed: set[tuple[str, ...]] = set()  # 이 저장소에서 지운 규칙(파일에서 다시 합치지 않는다)
        self.load()

    def now(self) -> float:
        return self._clock.time()

    # ------------------------------------------------------------ 불러오기·저장
    def load(self) -> None:
        self._file, self.warnings, self.corrupt = [], [], False
        if not self.path.exists():
            return
        try:
            data = yaml.safe_load(self.path.read_text(encoding="utf-8"))
            if data is None:
                return
            if not isinstance(data, dict) or not isinstance(data.get("rules", []), list):
                raise ValueError("형식이 규칙 목록이 아님")
            parsed = [self._parse(item) for item in data.get("rules", [])]
        except (OSError, ValueError, yaml.YAMLError) as exc:
            self.corrupt = True
            self.warnings.append(f"승인 규칙 파일을 읽지 못해 규칙을 모두 쓰지 않습니다({type(exc).__name__}). 카드로 물어봅니다.")
            return
        dropped = sum(1 for p in parsed if p is None)
        if dropped:
            self.warnings.append(f"승인 규칙 {dropped}개는 형식이 맞지 않거나 고위험이라 쓰지 않습니다.")
        self._file = [r for r in parsed if r is not None]
        self._next = max([r.id for r in self._file] + [self._next - 1]) + 1

    @staticmethod
    def _parse(item: Any) -> Rule | None:
        if not isinstance(item, dict):
            return None
        try:
            rule = Rule(id=int(item["id"]), scope=str(item["scope"]), tool=str(item["tool"]), kind=str(item["kind"]),
                        match=str(item.get("match", "")), tier=str(item["tier"]), folder=str(item.get("folder", "")),
                        created=float(item["created"]), last_used=float(item.get("last_used", item["created"])),
                        expires=None if item.get("expires") is None else float(item["expires"]))
        except (KeyError, TypeError, ValueError):
            return None
        if rule.scope not in ("folder", "global") or rule.kind not in KINDS or rule.tier not in TIERS or rule.expires is None:
            return None  # 세션 규칙은 파일에 없다. 고위험 단계로 적힌 규칙은 버린다
        if rule.kind in ("shell", "exact") and (not rule.match or (rule.kind == "shell" and opaque_command(rule.match))):
            return None
        if rule.scope == "folder" and not rule.folder:
            return None
        return rule

    @staticmethod
    def _key(rule: Rule) -> tuple[str, ...]:
        return (rule.scope, rule.tool, rule.kind, rule.match, rule.tier, rule.folder)

    def _merge_from_disk(self) -> None:
        """저장 직전에 파일을 다시 읽어 다른 프로세스(서버, CLI)가 더한 규칙을 합친다(점검 B S8).
        이 저장소에서 지운 규칙, 기한이 지난 규칙, 이미 있는 규칙은 합치지 않는다. 번호가 겹치면 새 번호를 준다."""
        if self.corrupt or not self.path.exists():
            return
        try:
            data = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
            items = data.get("rules", []) if isinstance(data, dict) else []
        except (OSError, ValueError, yaml.YAMLError):
            return
        now = self._clock.time()
        have = {self._key(r) for r in self._file}
        ids = {r.id for r in [*self._session, *self._file]}
        for item in items if isinstance(items, list) else []:
            rule = self._parse(item)
            if rule is None or self._key(rule) in have or self._key(rule) in self._removed:
                continue
            if rule.expires is not None and rule.expires <= now:
                continue
            if rule.id in ids:
                rule.id = self._next
            self._next = max(self._next, rule.id + 1)
            ids.add(rule.id)
            have.add(self._key(rule))
            self._file.append(rule)

    def _keep_corrupt_file(self) -> None:
        """읽지 못한 규칙 파일은 덮어쓰기 전에 옆으로 옮겨 둔다(점검 B S8). 깨짐 표시는 그대로 둔다."""
        if not self.corrupt or not self.path.exists():
            return
        aside = self.path.with_name(f"{self.path.name}.corrupt-{int(self._clock.time())}")
        if not aside.exists():
            os.replace(self.path, aside)

    def _save(self, *, merge: bool = True) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._keep_corrupt_file()
        if merge:
            self._merge_from_disk()
        text = yaml.safe_dump({"version": 1, "rules": [r.to_dict() for r in self._file]}, allow_unicode=True, sort_keys=False)
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), prefix=".rules-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
            if os.name != "nt":
                os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    # ------------------------------------------------------------ 조회
    def all(self) -> list[Rule]:
        now = self._clock.time()
        self._file = [r for r in self._file if r.expires is None or r.expires > now]
        return sorted([*self._session, *self._file], key=lambda r: r.id)

    def count(self) -> int:
        return len(self.all())

    def match(self, tool: str, args: dict[str, Any], *, tier: str, workspace: str, command: str | None = None,
              target: str | None = None, exact: str | None = None, conv: str = "") -> Rule | None:
        """이 호출에 맞는 규칙. 읽기·중위험이 아니면 None. 맞으면 마지막 사용 시각을 갱신한다.

        `exact`는 사용자 도구의 (인자 + 도구 해시) 글자다. 주어지면 같은 글자의 exact 규칙만 맞는다(다른 종류는 무시)."""
        if not self.cfg.enabled or self.corrupt or tier not in TIERS or tool in NO_RULE_TOOLS:
            return None
        ws = real_path(workspace)
        for rule in self.all():
            if rule.tool != tool or rule.tier != tier or not self.cfg.allows(rule.scope):
                continue
            if rule.scope == "folder" and real_path(rule.folder) != ws:
                continue
            if rule.scope == "session" and rule.conv and rule.conv != conv:
                continue  # 이번 대화 허용은 만든 대화에서만 맞는다(대화 번호 없이 만든 규칙은 이전처럼 어디서나 맞는다)
            if exact is not None or rule.kind == "exact":
                if exact is None or rule.kind != "exact" or rule.match != exact:
                    continue
            elif rule.kind == "shell":
                if command is None or opaque_command(command) or command != rule.match:
                    continue
            elif rule.kind == "folder_edit":
                if target is None or not is_within(target, ws if rule.scope != "folder" else real_path(rule.folder)):
                    continue
            with self._lock:
                rule.last_used = self._clock.time()
                if rule.scope != "session":
                    self._save()
            return rule
        return None

    # ------------------------------------------------------------ 만들기·지우기
    def key_for(self, tool: str, args: dict[str, Any], command: str | None, exact: str | None = None) -> tuple[str, str] | None:
        """이 호출로 만들 수 있는 규칙의 (종류, 설명). 만들 수 없는 호출이면 None."""
        if tool in NO_RULE_TOOLS:
            return None
        if exact is not None:
            return ("exact", exact) if exact else None
        if command is not None:
            return None if (not command.strip() or opaque_command(command)) else ("shell", command)
        if tool == "files_edit":
            return "folder_edit", "작업 폴더 안 파일 수정"
        return "tool", tool

    def add(self, scope: str, tool: str, kind: str, match: str, tier: str, workspace: str, conv: str = "") -> Rule | str:
        """규칙을 만든다. 만들 수 없으면 사유 문구(str)."""
        if scope not in SCOPES or not self.cfg.allows(scope):
            return f"{SCOPE_LABELS.get(scope, scope)} 규칙은 설정에서 꺼져 있습니다."
        if tier not in TIERS:
            return "고위험 작업은 규칙으로 허용할 수 없습니다."
        with self._lock:
            if self.count() >= self.cfg.max_rules:
                oldest = min(self.all(), key=lambda r: r.last_used)
                return (f"규칙이 최대 {self.cfg.max_rules}개입니다. 가장 오래 쓰지 않은 규칙 #{oldest.id}을(를) 지울까요? "
                        f"(/승인 규칙 삭제 {oldest.id})")
            now = self._clock.time()
            ttl = {"session": None, "folder": self.cfg.folder_ttl_days, "global": self.cfg.global_ttl_days}[scope]
            rule = Rule(id=self._next, scope=scope, tool=tool, kind=kind, match=match, tier=tier,
                        folder=real_path(workspace) if scope == "folder" else "", created=now, last_used=now,
                        expires=None if ttl is None else now + ttl * DAY, conv=conv if scope == "session" else "")
            self._next += 1
            if scope == "session":
                self._session.append(rule)
            else:
                self._file.append(rule)
                self._save()
            return rule

    def delete(self, rule_id: int) -> bool:
        with self._lock:
            for bucket in (self._session, self._file):
                for r in list(bucket):
                    if r.id == rule_id:
                        bucket.remove(r)
                        if bucket is self._file:
                            self._removed.add(self._key(r))
                            self._save()
                        return True
        return False

    def drop_tool(self, tool: str) -> int:
        """그 도구의 규칙을 모두 지운다(사용자 도구의 해시가 바뀌면 부른다). 지운 개수."""
        with self._lock:
            before = len(self._session) + len(self._file)
            self._session = [r for r in self._session if r.tool != tool]
            kept = [r for r in self._file if r.tool != tool]
            self._removed.update(self._key(r) for r in self._file if r.tool == tool)
            changed = len(kept) != len(self._file)
            self._file = kept
            if changed:
                self._save()
            return before - len(self._session) - len(self._file)

    def clear_session(self, conv: str | None = None) -> int:
        """이번 대화 한정 규칙만 지운다(새 대화를 시작할 때). 폴더·전역 규칙은 그대로. 지운 개수.
        conv를 주거나 `conversation_fn`이 있으면 그 대화의 규칙만 지운다(다른 대화 것은 남긴다. 번호 없는 규칙은 함께 지운다).
        둘 다 없으면 모두 지운다."""
        if conv is None and self.conversation_fn is not None:
            conv = self.conversation_fn()
        with self._lock:
            keep = [] if conv is None else [r for r in self._session if r.conv and r.conv != conv]
            n = len(self._session) - len(keep)
            self._session = keep
            return n

    def clear(self) -> int:
        with self._lock:
            n = len(self._session) + len(self._file)
            self._session, self._file = [], []
            if self.path.exists() or n:
                self._save(merge=False)  # 초기화는 다른 프로세스의 규칙까지 모두 지운다
            return n

    def format(self) -> str:
        rules = self.all()
        head = [f"허용 규칙 {len(rules)}개(최대 {self.cfg.max_rules}개)"] + [f"주의: {w}" for w in self.warnings]
        if not rules:
            return "\n".join([*head, "규칙이 없습니다. 카드의 [이번 대화 허용]·[이 폴더 허용] 버튼으로 만듭니다."])
        now = self._clock.time()
        return "\n".join([*head, *[r.describe(now) for r in rules], "지우기: /승인 규칙 삭제 <번호> · 모두 지우기: /승인 규칙 초기화"])
