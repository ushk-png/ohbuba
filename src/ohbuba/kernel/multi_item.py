"""5단계 (다): 여러 항목 수행·미루기, 거절 재시도 차단, 이어하기 DB 저장, 핵심 파일 알림, 새 대화 제안.

설계서(docs/OhBuba-workflow-design-Rev3.md) "섞인 요청 처리하기", "질문과 되읽기", "승인, 거절, 미응답" 기준.
- 사용자가 말한 순서 우선, 승인이 필요한 일은 뒤로 미룬다(지금 승인 방식에서 실제로 카드가 뜰 일만).
- 하나가 막혀도 관계없는 항목은 계속 진행한다.
- 시간·비용이 모자라면 끝낸 것을 먼저 주고 남은 항목을 이어 할 수 있게 기존 기록 DB(observer.db)에 남긴다.
- 6개 이상이면 먼저 할 것을 제안한다.
- 거절한 행동을 다른 길(다른 도구·셸 명령)로 다시 시도하지 않는다.
- 요청에 없던 핵심 파일(인증, 설정, DB)을 바꾸면 알린다(핵심 파일이라는 이유만으로 묻지 않는다).
- 서로 관계없는 큰 일이면 새 대화로 나눌지 제안만 한다(자동으로 나누지 않는다).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from ohbuba.dbconn import SharedDb, fetchone

MANY_ITEMS_THRESHOLD = 6
NEW_CONVERSATION_MIN_CHARS = 60

# ------------------------------------------------------------------ 항목 순서·미루기·제안
@dataclass(frozen=True)
class PlannedItem:
    no: int
    goal: str
    needs_card: bool = False
    user_rank: int | None = None
    blocked: bool = False
    done: bool = False


def collect_work_items(
    session: Any,
    intent_items: Sequence[Any] = (),
    *,
    approval_needed_nos: frozenset[int] = frozenset(),
) -> list[PlannedItem]:
    """요구사항 목록(일반 요구사항 또는 이해 기록 항목)에서 항목별 수행·미루기 대상을 모은다.

    - 경우 (B): session.general_requirements(코드가 뽑았거나 plan_set이 쓴 일반 요구사항)가 있으면
      그 목록의 순서·완료 상태(status == 'done')를 기준으로 쓰고, 이해 기록 항목의 위험·유형 정보만 참고한다.
      기존 general_requirements(재촉·상태 줄·대조표)는 건드리지 않는다.
    - 경우 (A): 일반 요구사항이 없으면 이해 기록의 활성 항목(또는 session.requirements의 intent 항목)을 쓴다.
    """
    general = tuple(getattr(session, "general_requirements", ()) or ()) if session is not None else ()
    active_intent = [i for i in intent_items if not getattr(i, "changed", 0)]
    if general:
        intent_by_no = {int(getattr(i, "no", 0)): i for i in active_intent}
        out: list[PlannedItem] = []
        for idx, req in enumerate(general, start=1):
            rid = int(getattr(req, "id", idx))
            matched = intent_by_no.get(rid)
            risk = int(getattr(req, "risk", 0) or (getattr(matched, "risk", 0) if matched is not None else 0))
            order = int(getattr(req, "order", 0) or idx)
            done = str(getattr(req, "status", "open")) == "done"
            out.append(
                PlannedItem(
                    no=rid,
                    goal=str(getattr(req, "text", "") or ""),
                    needs_card=(rid in approval_needed_nos) or risk >= 2,
                    user_rank=order,
                    done=done,
                )
            )
        return out
    if active_intent:
        return [
            PlannedItem(
                no=int(getattr(i, "no", idx)),
                goal=str(getattr(i, "goal", "") or ""),
                needs_card=(int(getattr(i, "no", idx)) in approval_needed_nos) or int(getattr(i, "risk", 0) or 0) >= 2,
                user_rank=idx,
                done=False,
            )
            for idx, i in enumerate(active_intent, start=1)
        ]
    reqs = tuple(getattr(session, "requirements", ()) or ()) if session is not None else ()
    return [
        PlannedItem(
            no=int(getattr(r, "id", idx)),
            goal=str(getattr(r, "text", "") or ""),
            needs_card=(int(getattr(r, "id", idx)) in approval_needed_nos) or int(getattr(r, "risk", 0) or 0) >= 2,
            user_rank=int(getattr(r, "order", 0) or idx),
            done=str(getattr(r, "status", "open")) == "done",
        )
        for idx, r in enumerate(reqs, start=1)
    ]


def plan_item_order(
    items: Sequence[PlannedItem],
    *,
    approval_needed_nos: frozenset[int] = frozenset(),
) -> list[PlannedItem]:
    """항목 수행 순서를 정한다.

    1) 지금 승인 방식에서 실제로 카드가 뜰 항목(needs_card 또는 approval_needed_nos)은 뒤로 미룬다.
    2) 같은 묶음 안에서는 사용자가 말한 순서(user_rank)가 먼저, 없으면 원래 번호(no) 순이다.
    """
    def _key(item: PlannedItem) -> tuple[int, int, int]:
        deferred = 1 if (item.needs_card or item.no in approval_needed_nos) else 0
        rank = item.user_rank if item.user_rank is not None else 10_000 + item.no
        return (deferred, rank, item.no)

    return sorted(items, key=_key)


def should_defer_for_approval(
    *,
    would_pop_card: bool,
    has_independent_pending: bool,
) -> bool:
    """실행 중 승인이 필요해졌을 때 이 항목을 뒤로 미룰지 판정한다.

    지금 승인 방식에서 실제로 카드가 뜰 일이고, 관계없는 남은 항목이 있을 때만 미룬다.
    """
    return bool(would_pop_card and has_independent_pending)


def suggest_priority_for_many(
    items: Sequence[Any],
    *,
    threshold: int = MANY_ITEMS_THRESHOLD,
) -> str | None:
    """활성 항목이 threshold(기본 6)개 이상이면 먼저 할 것을 제안한다. 아니면 None."""
    active = [i for i in items if not getattr(i, "changed", 0) and not getattr(i, "done", False)]
    if len(active) < threshold:
        return None
    top = active[:3]
    names = ", ".join(f"{getattr(i, 'no', idx + 1)}) {str(getattr(i, 'goal', i))[:40]}" for idx, i in enumerate(top))
    return (
        f"할 일이 {len(active)}개입니다. 안전하게 바로 끝낼 수 있는 앞 항목({names})부터 먼저 처리하는 것을 권합니다. "
        "순서를 바꾸고 싶으면 말씀해 주세요."
    )


class ItemTracker:
    """항목별 상태를 추적한다. 하나가 막혀도 관계없는 항목은 계속 진행한다."""

    def __init__(self) -> None:
        self._status: dict[int, str] = {}
        self._reasons: dict[int, str] = {}

    def register(self, item_nos: Iterable[int]) -> None:
        for no in item_nos:
            self._status.setdefault(int(no), "pending")

    def mark(self, item_no: int, status: str, reason: str = "") -> None:
        self._status[int(item_no)] = status
        if reason:
            self._reasons[int(item_no)] = reason

    def status_of(self, item_no: int) -> str:
        return self._status.get(int(item_no), "pending")

    def has_independent_pending(self, exclude_no: int | None = None) -> bool:
        return any(
            st in ("pending", "in_progress") and no != exclude_no
            for no, st in self._status.items()
        )

    def done_nos(self) -> list[int]:
        return sorted(no for no, st in self._status.items() if st == "done")

    def remaining_nos(self) -> list[int]:
        return sorted(no for no, st in self._status.items() if st not in ("done",))

    def blocked_items(self) -> dict[int, str]:
        return {no: self._reasons.get(no, "") for no, st in self._status.items() if st == "blocked"}


# ------------------------------------------------------------------ 거절한 행동 재시도 차단
@dataclass(frozen=True)
class DeniedAction:
    tool: str
    kind: str  # delete | edit | move | push | shell | other
    targets: tuple[str, ...]
    raw_command: str = ""
    reason: str = ""
    strict: bool = False  # 이어하기로 넘어온 거절: 똑같은 호출도 다시 카드를 띄우지 않고 막는다


_SHELL_DELETE_RE = re.compile(
    r"(?:^|[;&|]\s*)(?:rm|unlink|del|erase|remove-item|ri)\b|os\.(?:remove|unlink)|shutil\.rmtree|\.unlink\(",
    re.IGNORECASE,
)
_SHELL_MOVE_RE = re.compile(
    r"(?:^|[;&|]\s*)(?:mv|move|move-item|mi|rename-item)\b|shutil\.move|os\.rename|\.replace\(",
    re.IGNORECASE,
)
_SHELL_PUSH_RE = re.compile(r"\bgit\s+push\b", re.IGNORECASE)
_SHELL_WRITE_RE = re.compile(r"(?:>|>>|\btee\b|\bsed\s+-i\b|\bcp\b|copy-item|set-content|out-file)", re.IGNORECASE)


# 파일을 쓰지 않는 리디렉션. 대상 이름이 더 이어지면(예: /dev/null-x.py) 빼지 않는다.
_FD_PREFIX = r"(?:(?<![^\s;&|()])[0-9]+)?"
_NULL_SINK = r"(?:/dev/null|(?i:nul|\$null))"
_DISCARD_REDIRECT_RE = re.compile(
    rf"(?:"
    rf"{_FD_PREFIX}>&(?:[0-9]+|-)"
    rf"|(?:&>>?|{_FD_PREFIX}(?:>>?|>\||>&))\s*"
    rf"(?:{_NULL_SINK}|\"{_NULL_SINK}\"|'{_NULL_SINK}')"
    rf")(?=$|[\s;&|)<>])"
)


def _without_discard_redirects(cmd: str) -> str:
    return " ".join(_DISCARD_REDIRECT_RE.sub(" ", cmd).split())


def _norm_target(raw: str) -> str:
    text = str(raw or "").strip().strip("'\"")
    if not text:
        return ""
    norm = text.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm.rstrip("/").casefold()


def _extract_targets(tool: str, args: Mapping[str, Any]) -> tuple[str, tuple[str, ...]]:
    """도구 호출에서 (행동 종류, 정규화된 대상 목록)을 뽑는다."""
    if tool == "files_delete":
        p = _norm_target(str(args.get("path", "")))
        return ("delete", (p,) if p else ())
    if tool == "files_edit":
        p = _norm_target(str(args.get("path", "")))
        return ("edit", (p,) if p else ())
    if tool == "files_move":
        raw_items = args.get("moves") or args.get("items") or []
        targets: list[str] = []
        if isinstance(raw_items, list):
            for entry in raw_items:
                if isinstance(entry, Mapping):
                    s = _norm_target(str(entry.get("src") or entry.get("source") or ""))
                    d = _norm_target(str(entry.get("dst") or entry.get("destination") or ""))
                    if s:
                        targets.append(s)
                    if d:
                        targets.append(d)
        elif args.get("src") or args.get("source"):
            s = _norm_target(str(args.get("src") or args.get("source") or ""))
            d = _norm_target(str(args.get("dst") or args.get("destination") or ""))
            targets.extend(t for t in (s, d) if t)
        return ("move", tuple(dict.fromkeys(targets)))
    if tool == "git_push":
        ref = _norm_target(str(args.get("remote", "") or args.get("branch", "") or "git_push"))
        return ("git_push", (ref,))
    if tool == "shell_run":
        cmd = " ".join(str(args.get("command", "")).split())
        cleaned = _without_discard_redirects(cmd)
        low = cleaned.casefold()
        _cmd_words = frozenset({"rm", "unlink", "del", "erase", "remove-item", "ri", "mv", "move", "move-item", "mi",
                                "rename-item", "cp", "copy-item", "sed", "tee", "git", "git_push", "python", "python3"})
        tokens = [
            _norm_target(t)
            for t in re.split(r"[\s;&|]+", cleaned)
            if t and not t.startswith("-") and _norm_target(t) and _norm_target(t) not in _cmd_words
        ]
        extracted = tuple(dict.fromkeys([*tokens, low]))
        if _SHELL_PUSH_RE.search(cmd):
            return ("git_push", extracted)
        if _SHELL_DELETE_RE.search(cmd):
            return ("delete", extracted)
        if _SHELL_MOVE_RE.search(cmd):
            return ("move", extracted)
        if _SHELL_WRITE_RE.search(cleaned):
            return ("edit", extracted)
        return ("shell", (low,))
    p = _norm_target(str(args.get("path", "") or args.get("url", "") or ""))
    return ("other", (p,) if p else ())


def _target_matches(denied_target: str, candidate_text: str) -> bool:
    if not denied_target or not candidate_text:
        return False
    if denied_target == candidate_text:
        return True
    base = denied_target.rsplit("/", 1)[-1]
    if len(base) >= 2 and re.search(rf"(?<![\w./-]){re.escape(base)}(?![\w.-])", candidate_text):
        return True
    return re.search(rf"(?<![\w.-]){re.escape(denied_target)}(?![\w.-])", candidate_text) is not None


class DeniedActions:
    """사용자가 거절한 행동을 기억해 같은 결과를 내는 다른 길(다른 도구·셸 명령) 재시도를 막는다."""

    def __init__(self) -> None:
        self._denied: list[DeniedAction] = []

    def record(self, tool: str, args: Mapping[str, Any], *, reason: str = "") -> DeniedAction:
        kind, targets = _extract_targets(tool, args)
        raw_cmd = " ".join(str(args.get("command", "")).split()) if tool == "shell_run" else ""
        entry = DeniedAction(tool=tool, kind=kind, targets=targets, raw_command=raw_cmd, reason=reason.strip())
        self._denied.append(entry)
        return entry

    def match(self, tool: str, args: Mapping[str, Any]) -> DeniedAction | None:
        """이 호출이 앞서 사용자가 거절한 행동(또는 같은 결과의 다른 길)인지 판정한다."""
        if not self._denied:
            return None
        kind, targets = _extract_targets(tool, args)
        raw_cmd = " ".join(str(args.get("command", "")).split()).casefold() if tool == "shell_run" else ""
        for d in self._denied:
            # 완전히 같은 도구·같은 명령/인자 재호출은 게이트에서 카드를 다시 띄우게 두고,
            # 다른 도구·다른 명령 등 "다른 길"로 같은 결과를 내려는 재시도를 막는다.
            same_exact = (
                d.tool == tool
                and (
                    (d.raw_command and raw_cmd and d.raw_command.casefold() == raw_cmd)
                    or (not d.raw_command and not raw_cmd and set(d.targets) == set(targets))
                )
            )
            if same_exact:
                if d.strict:
                    return d
                continue
            if d.kind == "git_push" and kind == "git_push":
                return d
            if d.kind in ("delete", "edit", "move") and kind == d.kind:
                for dt in d.targets:
                    if any(_target_matches(dt, ct) for ct in targets) or (raw_cmd and _target_matches(dt, raw_cmd)):
                        return d
            if d.tool == "shell_run" and d.kind in ("delete", "edit", "move") and kind == d.kind:
                for ct in targets:
                    if _target_matches(ct, d.raw_command.casefold()):
                        return d
            if d.kind == "delete" and tool == "shell_run" and _SHELL_DELETE_RE.search(raw_cmd):
                if any(_target_matches(dt, raw_cmd) for dt in d.targets):
                    return d
            if d.kind == "edit" and tool == "shell_run" and _SHELL_WRITE_RE.search(_without_discard_redirects(" ".join(str(args.get("command", "")).split()))):
                if any(_target_matches(dt, raw_cmd) for dt in d.targets):
                    return d
            if d.kind == "move" and tool == "shell_run" and _SHELL_MOVE_RE.search(raw_cmd):
                if any(_target_matches(dt, raw_cmd) for dt in d.targets):
                    return d

        return None

    def carry(self, entries: Iterable[DeniedAction]) -> None:
        """멈추기 전 실행에서 거절한 행동을 이어 가는 실행에 넣는다."""
        self._denied.extend(replace(d, strict=True) for d in entries)

    def clear(self) -> None:
        self._denied.clear()

    @property
    def entries(self) -> tuple[DeniedAction, ...]:
        return tuple(self._denied)


# ------------------------------------------------------------------ 사용자가 순서를 말했는가
_ORDER_RE = re.compile(
    r"먼저|순서대로|차례대로|차례로|그\s?다음|그\s?뒤|다음에|[은는]\s?뒤에|한\s?후에|후에|나서|마지막에|우선"
    r"|\bfirst\b|\bthen\b|\bafter(?:wards)?\b|\bbefore\b|\bin order\b", re.IGNORECASE)


def states_order(text: str) -> bool:
    """사용자가 일의 순서를 말했는가. 애매하면 True 쪽이다(True면 순서를 바꾸지 않고 전처럼 둔다)."""
    return bool(_ORDER_RE.search(str(text or "")))


# ------------------------------------------------------------------ 요청에 없던 핵심 파일 알림
@dataclass(frozen=True)
class CoreFileNotice:
    category: str  # "인증" | "설정" | "DB"
    path: str
    message: str


_AUTH_PATTERNS = (
    re.compile(r"(^|/)(auth|oauth|jwt|login|session|sessions|token|tokens|permission|permissions|rbac|acl|passwd|password)([^/]*)$", re.IGNORECASE),
)
_CONFIG_PATTERNS = (
    re.compile(r"(^|/)(\.env(\..+)?|config(\.[^/]+)?|settings(\.[^/]+)?|pyproject\.toml|package\.json|tsconfig\.json|docker-compose\.ya?ml|dockerfile)$", re.IGNORECASE),
    re.compile(r"(^|/)\.github/workflows/[^/]+\.ya?ml$", re.IGNORECASE),
)
_DB_PATTERNS = (
    re.compile(r"(^|/)(migrations?|alembic|schema|db|database|dbconn|models?)(/[^/]*|\.[^/]+)$", re.IGNORECASE),
    re.compile(r"\.(sql|db|sqlite|sqlite3)$", re.IGNORECASE),
)

_CATEGORY_KEYWORDS = {
    "인증": ("인증", "로그인", "토큰", "권한", "세션", "비밀번호", "auth", "oauth", "jwt", "login", "token", "rbac", "acl"),
    "설정": ("설정", "환경변수", "환경 변수", "config", "settings", ".env", "pyproject", "package.json", "workflow", "docker"),
    "DB": ("db", "데이터베이스", "스키마", "마이그레이션", "테이블", "쿼리", "sql", "sqlite", "migration", "schema", "alembic"),
}


def classify_core_file(path: str) -> str | None:
    """파일 경로가 핵심 파일(인증, 설정, DB)인지 판정한다. 해당 없으면 None."""
    norm = str(path or "").strip().replace("\\", "/").lstrip("./")
    if not norm:
        return None
    for pat in _AUTH_PATTERNS:
        if pat.search(norm):
            return "인증"
    for pat in _DB_PATTERNS:
        if pat.search(norm):
            return "DB"
    for pat in _CONFIG_PATTERNS:
        if pat.search(norm):
            return "설정"
    return None


def is_mentioned_in_request(path: str, request_text: str) -> bool:
    """사용자 요청에 해당 파일(파일명·경로·관련 핵심어)이 언급되어 있는지 판정한다."""
    req = str(request_text or "").casefold()
    norm = str(path or "").strip().replace("\\", "/").lstrip("./")
    if not req or not norm:
        return False
    low_norm = norm.casefold()
    name = low_norm.rsplit("/", 1)[-1]
    stem = name.rsplit(".", 1)[0] if "." in name else name
    if low_norm in req or name in req:
        return True
    if len(stem) >= 3 and re.search(rf"(?<![\w]){re.escape(stem)}(?![\w])", req):
        return True
    category = classify_core_file(norm)
    if category:
        for kw in _CATEGORY_KEYWORDS[category]:
            if kw in req:
                return True
    return False


def detect_unrequested_core_file_change(path: str, request_text: str) -> CoreFileNotice | None:
    """요청에 없던 핵심 파일(인증, 설정, DB) 변경인지 판정한다.

    핵심 파일이라는 이유만으로 승인 카드를 띄우지 않고, 알림 대상만 반환한다.
    """
    category = classify_core_file(path)
    if category is None:
        return None
    if is_mentioned_in_request(path, request_text):
        return None
    shown = str(path).replace("\\", "/")
    return CoreFileNotice(
        category=category,
        path=shown,
        message=f"참고: 요청에 직접 언급되지 않은 {category} 핵심 파일(`{shown}`)이 함께 변경되었습니다.",
    )


# ------------------------------------------------------------------ 새 대화 제안
_STOPWORDS = frozenset({
    "해줘", "해", "줘", "부탁", "그리고", "또", "같이", "한번", "좀", "이거", "저거", "그거",
    "파일", "코드", "작업", "확인", "수정", "정리", "the", "and", "for", "with", "this", "that", "please",
})


def _topic_tokens(text: str) -> set[str]:
    words = re.findall(r"[가-힣]{2,}|[a-z0-9_]{3,}", str(text or "").casefold())
    return {w for w in words if w not in _STOPWORDS}


def suggest_new_conversation(
    items: Sequence[Any],
    *,
    min_chars: int = NEW_CONVERSATION_MIN_CHARS,
) -> str | None:
    """서로 관계없는 큰 일이 섞여 있으면 새 대화로 나눌지 제안만 한다(자동으로 나누지 않는다)."""
    active = [i for i in items if not getattr(i, "changed", 0)]
    if len(active) < 2:
        return None
    large: list[tuple[str, set[str], int]] = []
    for item in active:
        goal = str(getattr(item, "goal", item) or "").strip()
        done_when = str(getattr(item, "done_when", "") or "").strip()
        combined = f"{goal} {done_when}".strip()
        shown_type = int(getattr(item, "shown_type", 0) or 0)
        if len(combined) >= min_chars or len(_topic_tokens(combined)) >= 5:
            large.append((goal, _topic_tokens(combined), shown_type))
    if len(large) < 2:
        return None
    for idx in range(len(large)):
        for jdx in range(idx + 1, len(large)):
            _, tok_a, type_a = large[idx]
            _, tok_b, type_b = large[jdx]
            if not tok_a or not tok_b:
                continue
            overlap = len(tok_a & tok_b) / max(1, min(len(tok_a), len(tok_b)))
            if overlap == 0.0 and (type_a != type_b or (len(tok_a) >= 4 and len(tok_b) >= 4)):
                return (
                    "서로 관계없는 큰 작업이 한 대화에 섞여 있습니다. "
                    "자동으로 나누지는 않았지만, 다음 항목은 새 대화에서 따로 진행하면 맥락이 섞이지 않아 더 깔끔합니다."
                )
    return None


# ------------------------------------------------------------------ 이어하기 기록(기존 기록 DB)
_CONTINUATION_SCHEMA = """
CREATE TABLE IF NOT EXISTS run_continuations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL,
    conversation_id TEXT NOT NULL,
    created_at REAL NOT NULL,
    reason TEXT NOT NULL,
    done_items_json TEXT NOT NULL,
    remaining_items_json TEXT NOT NULL,
    intent_version INTEGER NOT NULL DEFAULT 0,
    file_state_json TEXT NOT NULL DEFAULT '{}',
    resumed_run_id INTEGER
);
CREATE INDEX IF NOT EXISTS idx_run_continuations_conv ON run_continuations(conversation_id, id DESC);
"""


def workspace_file_snapshot(root: Path, paths: Iterable[str]) -> dict[str, str]:
    """남은 항목 이어하기를 위해 변경된 파일들의 짧은 SHA-256 지문을 남긴다."""
    out: dict[str, str] = {}
    for rel in sorted({str(p).replace("\\", "/") for p in paths if p}):
        full = (root / rel) if not Path(rel).is_absolute() else Path(rel)
        try:
            if full.is_file():
                h = hashlib.sha256(full.read_bytes()).hexdigest()[:16]
                out[rel] = h
            else:
                out[rel] = "missing"
        except OSError:
            out[rel] = "unreadable"
    return out


class ContinuationStore:
    """시간·비용 한도로 멈췄을 때 끝낸 항목·남은 항목·이해 기록 판·파일 상태를 기존 기록 DB(SharedDb)에 남긴다."""

    def __init__(self, db: SharedDb | Path) -> None:
        if isinstance(db, SharedDb):
            self._db = db
        else:
            Path(db).parent.mkdir(parents=True, exist_ok=True)
            self._db = SharedDb(Path(db))
        with self._db:
            self._db.executescript(_CONTINUATION_SCHEMA)

    def save(
        self,
        *,
        run_id: int,
        conversation_id: str,
        created_at: float,
        reason: str,
        done_items: Sequence[dict[str, Any]],
        remaining_items: Sequence[dict[str, Any]],
        intent_version: int = 0,
        file_state: Mapping[str, str] | None = None,
    ) -> int:
        with self._db:
            cur = self._db.execute(
                """
                INSERT INTO run_continuations
                (run_id, conversation_id, created_at, reason, done_items_json, remaining_items_json, intent_version, file_state_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(run_id),
                    str(conversation_id),
                    float(created_at),
                    str(reason),
                    json.dumps(list(done_items), ensure_ascii=False),
                    json.dumps(list(remaining_items), ensure_ascii=False),
                    int(intent_version),
                    json.dumps(dict(file_state or {}), ensure_ascii=False),
                ),
            )
            return int(cur.lastrowid or 0)

    def latest(self, conversation_id: str, *, only_open: bool = True) -> dict[str, Any] | None:
        clause = "AND resumed_run_id IS NULL" if only_open else ""
        with self._db:
            row = fetchone(self._db,
                f"""
                SELECT id, run_id, conversation_id, created_at, reason,
                       done_items_json, remaining_items_json, intent_version, file_state_json, resumed_run_id
                FROM run_continuations
                WHERE conversation_id = ? {clause}
                ORDER BY id DESC LIMIT 1
                """,
                (str(conversation_id),),
            )
        if row is None:
            return None
        return {
            "id": int(row["id"]),
            "run_id": int(row["run_id"]),
            "conversation_id": str(row["conversation_id"]),
            "created_at": float(row["created_at"]),
            "reason": str(row["reason"]),
            "done_items": json.loads(row["done_items_json"] or "[]"),
            "remaining_items": json.loads(row["remaining_items_json"] or "[]"),
            "intent_version": int(row["intent_version"] or 0),
            "file_state": json.loads(row["file_state_json"] or "{}"),
            "resumed_run_id": row["resumed_run_id"],
        }

    def mark_resumed(self, continuation_id: int, resumed_run_id: int) -> None:
        with self._db:
            self._db.execute(
                "UPDATE run_continuations SET resumed_run_id = ? WHERE id = ?",
                (int(resumed_run_id), int(continuation_id)),
            )
