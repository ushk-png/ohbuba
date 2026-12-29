"""계획 검토(2F-39, 경고용): 계획을 세운 직후 원문 요청과 요구사항·계획을 다른 맥락의 모델에게 비교시킨다.

- 주 작업은 기다리지 않는다. 호출은 별도 스레드에서 돌고, 제한 시간은 모델 호출의 제한 시간을 쓴다.
- 감독관이 쓴 자유 문장은 어디에도 전달하지 않는다. 원문에 실제로 있는 인용만 코드의 고정 틀에 끼운다.
- 막지 않는다. 요구사항, 계획, 승인, 설정을 바꾸지 않는다.
- 기록에는 번호와 숫자, 분류 이름만 남긴다(원문·인용·경로는 남기지 않는다).
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import unicodedata
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ohbuba.context import estimate_messages_tokens
from ohbuba.kernel import intent_hooks
from ohbuba.kernel.work_contract import is_short_followup
from ohbuba.models.base import ModelRequest, Usage
from ohbuba.models.recovery import BILLED_KINDS
from ohbuba.pricing import call_cost_usd
from ohbuba.safety.origin import user_text
from ohbuba.safety.secrets import redact
from ohbuba.supervisor import checkpoint_rules

PURPOSE = "supervisor"  # 호출 기록의 용도. 비용은 실행·하루 합계에 들어가고 작업 토큰 한도에서는 뺀다
TIMEOUT_SEC = 180.0
MAX_SHOWN = 3
MIN_QUOTE_CHARS = 4  # 이보다 짧은 인용은 어디에나 맞아 검증이 되지 않는다
MAX_QUOTE_SHOWN = 80
SHOWN_KINDS = ("금지·범위", "산출물")  # 앞의 것이 먼저 보인다. "문구"는 기록만 한다
NOTE_HEAD = "참고(사용자 요청 아님)"

_PROMPT = Path(__file__).parents[1] / "prompts" / "plan_check.md"
_NUMBER = re.compile(r"^\s*\d+\.\s+")
# 가린 뒤에도 남아 있으면 호출하지 않는 것(가릴 수 없는 경우). 완전한 검출이 아니라 형태 검사다
_LEFTOVER = (
    ("url", re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://|\bwww\.")),
    ("email", re.compile(r"[\w.+-]+@[\w-]+\.[A-Za-z]{2,}")),
    ("path", re.compile(r"(?<![\w.~:/\\\-…])/(?:[\w.-]+/)+[\w.-]*|(?<!\w)/(?:Users|home)/|(?<![A-Za-z])[A-Za-z]:\\|\\\\\w")),
    ("command", re.compile(
        r"(?m)^\s*\$\s|\b(?:sudo|rm|curl|wget|chmod|chown|npm|pip3?|git|python3?|bash|sh|powershell)\s+(?:[\w.-]+\s+)?-{1,2}[A-Za-z]"
        r"|\|\s*(?:sh|bash|xargs)\b")),
)

# ---- 가리기(감독관에게 보내기 전). 요청의 뜻은 두고 URL 경로·쿼리, 계정 이름, 이메일, 명령어만 지운다
_FENCE = re.compile(r"```.*?(?:```|\Z)", re.S)
_INLINE = re.compile(r"`([^`\n]+)`")
_COMMAND_START = re.compile(
    r"^\s*(?:\$\s*)?(?:sudo|rm|cp|mv|cd|ls|cat|mkdir|curl|wget|chmod|chown|npm|npx|yarn|pip3?|git|python3?|pytest|bash|sh|zsh|"
    r"powershell|docker|kubectl|brew|apt|make|ssh|scp)\s+\S", re.I)
_PIPE_TO_SHELL = re.compile(r"\|\s*(?:sh|bash|xargs)\b")
# 평문(백틱 밖) 실행 형태: 도구 이름 뒤에 그 도구의 하위 명령이나 옵션이 오는 경우만 가린다. 이름만 있는 문장("python은 …")은 그대로 둔다.
# 인자는 ASCII 낱말로 한정하고 한글을 만나면 끊는다(뒤따르는 조사는 남는다)
_PLAIN_ARG = r"[A-Za-z0-9_./:=@%+~*\-]*[A-Za-z0-9_/*=~+\-]"
_PLAIN_COMMAND = re.compile(
    r"(?<![\w./\\:@-])(?:sudo[ \t]+)?(?P<tool>python3?|pytest|git|npm|npx|yarn|pnpm|pip3?|docker|kubectl|brew|cargo|"
    r"rm|curl|wget|chmod|chown|bash|sh|powershell)(?P<args>(?:[ \t]+" + _PLAIN_ARG + r")+)", re.I)
_SUBCOMMANDS = {  # 도구 → 하위 명령(공백으로 나눈 낱말)
    tool: frozenset(words.split()) for tool, words in {
        "git": "add commit push pull clone checkout switch status log diff rebase merge stash branch fetch reset tag restore init remote show cherry-pick revert",
        "npm": "install i ci run test start build publish init exec uninstall update",
        "yarn": "install add run test build start remove upgrade",
        "pnpm": "install add run test build start remove update",
        "pip": "install uninstall freeze list show download check",
        "docker": "run build compose ps exec pull push images stop rm logs",
        "kubectl": "get apply delete describe logs exec rollout",
        "brew": "install uninstall update upgrade tap",
        "cargo": "build run test install check clippy fmt",
    }.items()
}
_SUBCOMMANDS["npx"] = _SUBCOMMANDS["npm"]
_SUBCOMMANDS["pip3"] = _SUBCOMMANDS["pip"]
_FLAG_ONLY = frozenset({"rm", "curl", "wget", "chmod", "chown", "bash", "sh", "powershell"})  # 옵션이 와야 실행 형태로 본다


def _plain_command_form(tool: str, args: str) -> bool:
    """도구 이름 바로 뒤 낱말이 이 도구의 실행 형태인가(옵션, 하위 명령, 스크립트·경로 인자)."""
    first, tool = args.split()[0], tool.lower()
    if first.startswith("-"):
        return True
    if tool in _FLAG_ONLY:
        return False
    if tool.startswith("python"):
        return first.endswith(".py")
    if tool == "pytest":
        return "/" in first or first.endswith(".py") or "::" in first
    return first in _SUBCOMMANDS.get(tool, ())
# 경로 부분은 한글에서 끊고(뒤따르는 조사를 남긴다), 쿼리·조각(`?`, `#` 뒤)은 공백까지 모두 지운다
_URL = re.compile(r"(?i)(?:\b[a-z][a-z0-9+.-]*://|(?<![\w/.])www\.)[^\s<>\"'`()\[\]{}가-힣?#]*(?:[?#][^\s<>\"'`)\]}]*)?")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[A-Za-z]{2,}")
_UNIX_PATH = re.compile(r"(?<![\w.~:/\\\-…])/(?:[\w.@+\-]+/)*[\w.@+\-]+/?")
_WIN_PATH = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:\\[^\s\"'<>|*?`]*|\\\\[\w.$-]+\\[^\s\"'<>|*?`]*")
_ACCOUNT_HOME = ("users", "home")
# 계정 이름은 공백이 있어도 다음 구분자(\ 또는 /)까지 통째로 지운다(최대 세 낱말, 구분자가 바로 뒤따를 때만. 아니면 첫 공백까지)
_ACCOUNT = r"(?:[^\s\\/\"'<>|*?`]+(?: [^\s\\/\"'<>|*?`]+){0,2}(?=[\\/])|[^\s\\/\"'<>|*?`]+)"
_ACCOUNT_PATH = re.compile(
    r"(?i)(?<![A-Za-z0-9])[A-Za-z]:\\Users\\" + _ACCOUNT + r"(?:\\[^\s\"'<>|*?`]*)?"
    r"|(?<![\w.~:/\\\-…])/(?:Users|home)/" + _ACCOUNT + r"(?:/[^\s\"'<>|*?`]*)?")
_QUOTED_PATH = re.compile(r"([\"'])((?:[A-Za-z]:\\|\\\\|/)[^\"'\n]+)\1")  # 따옴표 안은 한 덩어리 경로로 본다
MASK_KINDS = ("url", "path", "email", "code")


def _is_command(code: str) -> bool:
    return bool(_COMMAND_START.search(code) or _PIPE_TO_SHELL.search(code) or _LEFTOVER[3][1].search(code))


def _domain(raw: str) -> str:
    link = raw.rstrip(".,;:!?")
    try:
        host = urlsplit(link if "://" in link else "http://" + link).hostname
    except ValueError:
        host = None
    return host[4:] if host and host.startswith("www.") else (host or "[주소]")


def _short_path(raw: str) -> str:
    parts = [p for p in re.split(r"[\\/]+", raw) if p and not (len(p) == 2 and p[1] == ":")]
    if parts and parts[0].casefold() in _ACCOUNT_HOME:
        parts = parts[2:]  # 계정 이름이 든 구간을 지운다
    return "~/…/" + "/".join(parts[-2:]) if parts else "~"


def mask_text(text: str) -> tuple[str, dict[str, int]]:
    """감독관에게 보낼 글에서 URL(도메인만), 절대·홈·Windows 경로(`~/…/끝 두 구간`), 이메일, 명령어 코드를 가린다.
    같은 글에 다시 적용해도 같다. 비밀 형태는 여기서 다루지 않는다(redact)."""
    counts = dict.fromkeys(MASK_KINDS, 0)

    def code(match: re.Match[str]) -> str:
        body = match.group(1) if match.re is _INLINE else match.group(0).strip("`")
        if _is_command(body):
            counts["code"] += 1
            return "[명령어]"
        return match.group(0)

    def swap(kind: str, fn: Callable[[str], str]) -> Callable[[re.Match[str]], str]:
        def run(match: re.Match[str]) -> str:
            counts[kind] += 1
            return fn(match.group(0))
        return run

    def plain(match: re.Match[str]) -> str:
        if not _plain_command_form(match.group("tool"), match.group("args")):
            return match.group(0)
        counts["code"] += 1
        return "[명령어]"

    out = _FENCE.sub(code, text)
    out = _INLINE.sub(code, out)
    out = _PLAIN_COMMAND.sub(plain, out)
    out = _URL.sub(swap("url", _domain), out)
    out = _EMAIL.sub(swap("email", lambda _: "[이메일]"), out)
    out = _QUOTED_PATH.sub(swap("path", lambda raw: _short_path(raw[1:-1])), out)
    out = _ACCOUNT_PATH.sub(swap("path", _short_path), out)
    out = _WIN_PATH.sub(swap("path", _short_path), out)
    out = _UNIX_PATH.sub(swap("path", _short_path), out)
    return out, counts


class InputBlocked(ValueError):
    """입력에 넣으면 안 되는 것이 있다. 값은 담지 않고 종류만 담는다."""


@dataclass(frozen=True)
class Finding:
    number: int | None  # 요구사항 번호(목록에 없는 누락이면 None)
    quote: str  # 원문에서 잘라 낸 글자 그대로
    kind: str


@dataclass(frozen=True)
class Prepared:
    body: str  # 감독관에게 보낼 입력(가린 글)
    request: str  # 감독관이 본 가려진 요청: 인용 검증과 알림의 기준 글
    counts: dict[str, int]  # 가린 개수(url, path, email, code)


def _clean(text: str, counts: dict[str, int], external: Callable[[str], bool] | None = None) -> str:
    """외부 글 검사는 원문에, 가림과 남은 것 검사는 가린 글에 한다. 가릴 수 없는 것이 남으면 InputBlocked."""
    if external is not None and external(text):
        raise InputBlocked("external")
    masked, found = mask_text(text)
    for kind, n in found.items():
        counts[kind] += n
    masked = redact(masked)
    if redact(masked) != masked:
        raise InputBlocked("secret")
    for reason, pattern in _LEFTOVER:
        if pattern.search(masked):
            raise InputBlocked(reason)
    return masked


def prepare_input(request: str, requirements: Sequence[tuple[int, str]], steps: Sequence[str],
                  *, external: Callable[[str], bool] | None = None) -> Prepared:
    """감독관 입력. 원문 요청, 요구사항 번호·글, 계획 항목을 가려서 넣는다. 외부 글 검사는 모델이 쓴 항목에만 한다."""
    counts = dict.fromkeys(MASK_KINDS, 0)
    try:
        masked_request = _clean(request, counts)
        reqs = [(n, _clean(t, counts, external)) for n, t in requirements]
        plan = [_clean(step, counts, external) for step in steps]
    except InputBlocked:
        raise
    except Exception as exc:  # noqa: BLE001 - 가리는 중 오류도 건너뜀이다
        raise InputBlocked("mask_error") from exc
    body = "\n".join(["## 사용자 원문 요청", masked_request, "", "## 요구사항 목록",
                      *[f"{n}. {t}" for n, t in reqs], "", "## 계획 항목",
                      *[f"{i}. {s}" for i, s in enumerate(plan, 1)]])
    return Prepared(body, masked_request, counts)


def build_input(request: str, requirements: Sequence[tuple[int, str]], steps: Sequence[str],
                *, external: Callable[[str], bool] | None = None) -> str:
    return prepare_input(request, requirements, steps, external=external).body


def _normalized(text: str) -> tuple[str, list[int]]:
    """공백·문장부호·기호를 뺀 글자와, 각 글자의 원래 위치."""
    chars, places = [], []
    for index, char in enumerate(text):
        for folded in char.casefold():
            if unicodedata.category(folded)[0] not in "ZPSC":
                chars.append(folded)
                places.append(index)
    return "".join(chars), places


_MARK_TOKEN = re.compile(r"\[(?:명령어|이메일|주소)\]")


def find_quote(quote: str, original: str) -> str | None:
    """인용이 원문에 있으면 원문에서 잘라 낸 글자를, 없으면 None."""
    needle, _ = _normalized(_NUMBER.sub("", quote))
    if len(needle) < MIN_QUOTE_CHARS:
        return None
    haystack, places = _normalized(original)
    start = haystack.find(needle)
    if start < 0:
        return None
    first, end = places[start], places[start + len(needle) - 1] + 1
    for mark in _MARK_TOKEN.finditer(original):  # 정규화가 뗀 대괄호 때문에 `[명령어]`가 반만 잘리지 않게 한다
        first = mark.start() if mark.start() < first < mark.end() else first
        end = mark.end() if mark.start() < end < mark.end() else end
    return original[first:end]


def parse_findings(answer: str, original: str, numbers: Sequence[int]) -> tuple[list[Finding], int] | None:
    """(검증을 통과한 지적, 버린 수). 답이 JSON이 아니거나 findings 목록이 없으면 None."""
    start, end = answer.find("{"), answer.rfind("}")
    try:
        data = json.loads(answer[start:end + 1]) if 0 <= start < end else None
    except ValueError:
        return None
    rows = data.get("findings") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return None
    kept: list[Finding] = []
    dropped = 0
    seen: set[str] = set()
    for row in rows:
        quote = find_quote(str(row.get("quote") or ""), original) if isinstance(row, dict) else None
        if quote is None:
            dropped += 1
            continue
        if quote in seen:
            continue
        seen.add(quote)
        raw = row.get("number")
        number = int(raw) if str(raw).isdecimal() and int(raw) in numbers else None
        kind = row.get("kind") if row.get("kind") in (*SHOWN_KINDS, "문구") else "기타"
        kept.append(Finding(number, quote, kind))
    return kept, dropped


_MARKS = re.compile(r"\[(?:명령어|이메일|주소|비밀[^\]]*)\]|~/…(?:/|$)")


def meaningful(quote: str) -> bool:
    """가려진 표시([명령어] 등)를 빼고도 알아볼 글이 남는가. 표시만 남은 인용은 사용자에게 보이지 않는다."""
    return len(_normalized(_MARKS.sub("", quote))[0]) >= MIN_QUOTE_CHARS


def visible(finding: Finding) -> bool:
    """사용자와 주 모델에게 알릴 후보: 금지·범위 또는 산출물이고, 요구사항 목록에 **없는** 누락(번호 없음)이다.
    번호가 붙은 지적은 목록에 이미 있는 조항을 짚은 것이라 알리지 않는다(기록은 남김). 실측: 완전한 목록의 오탐 대부분이 이쪽이었다."""
    return finding.kind in SHOWN_KINDS and finding.number is None


def hidden_counts(found: Sequence[Finding]) -> dict[str, int]:
    """보이지 않은 지적의 개수(기록용, 서로 겹치지 않게 센다): 번호가 있는 것, 번호 없는 문구·기타, 표시만 남은 인용."""
    return {
        "hidden_numbered": sum(1 for f in found if f.number is not None),
        "hidden_wording": sum(1 for f in found if f.number is None and f.kind not in SHOWN_KINDS),
        "hidden": sum(1 for f in found if visible(f) and not meaningful(f.quote)),
    }


def pick_shown(found: Sequence[Finding]) -> list[Finding]:
    return sorted((f for f in found if visible(f) and meaningful(f.quote)),
                  key=lambda f: SHOWN_KINDS.index(f.kind))[:MAX_SHOWN]


def _clip(quote: str) -> str:
    text = " ".join(quote.split()).replace('"', "'")
    return text if len(text) <= MAX_QUOTE_SHOWN else text[:MAX_QUOTE_SHOWN] + "…"


def user_line(finding: Finding) -> str:
    return f'계획이 원문의 "{_clip(finding.quote)}"를 놓친 것 같습니다.'


def model_note(found: Sequence[Finding]) -> str:
    lines = [f'원문의 "{_clip(f.quote)}"가 요구사항에 없는 것 같음' for f in found]
    return f"{NOTE_HEAD}: " + "; ".join(lines) + ". 확인하고 필요하면 요구사항에 추가하고 사용자에게 알릴 것"


@dataclass
class _Job:
    run_id: int
    session_id: str
    conversation_id: str
    channel: str | None
    lock: threading.Lock = field(default_factory=threading.Lock)
    found: list[Finding] | None = None  # None이면 아직 끝나지 않았거나 알릴 것이 없다
    run_over: bool = False
    told_user: bool = False
    told_model: bool = False
    dropped: bool = False
    budget: Any = None
    estimate: float = 0.0
    thread: threading.Thread | None = None


class PlanCheck:
    """커널 하나에 하나. 실행당 한 번 부르고, 결과를 사용자와 주 모델에게 한 번씩 전한다."""

    def __init__(self, kernel: Any) -> None:
        self._k = kernel
        self._jobs: dict[int, _Job] = {}
        self._skipped: set[int] = set()
        self._checked: set[str] = set()  # 이 세션에서 이미 비교한 내용(같은 경고를 되풀이하지 않는다)
        self._late: dict[str, str] = {}  # 대화 id → 다음 실행 때 모델에게 줄 글(대화마다 따로: 두 대화의 늦은 지적이 서로 덮지 않는다)

    # ------------------------------------------------------------ 커널이 부르는 곳(모두 작업 스레드)
    def on_plan(self, run: Any) -> None:
        """plan_set 직후. 어떤 오류도 계획 저장을 막지 않는다."""
        try:
            self._start(run)
        except Exception as exc:  # noqa: BLE001 - 조언 기능의 오류가 작업을 멈추면 안 된다
            self._event(run.run_id, "plan_check_failed", type(exc).__name__)

    def on_understood(self, run: Any) -> None:
        """이해 기록이 생긴 뒤(설계서 6단계). 계획이 없어도 한 번 돈다."""
        if run.intent.recorded:
            self.on_plan(run)

    def discard(self, conversation_id: str) -> None:
        """대화를 바꾸면 남은 호출의 결과를 버린다."""
        self._late.pop(conversation_id, None)
        for job in self._jobs.values():
            if job.conversation_id == conversation_id:
                job.dropped = True

    def poll(self, run: Any) -> None:
        """다음 모델 호출 전. 결과가 와 있으면 알린다(오지 않았으면 기다리지 않는다)."""
        job = self._jobs.get(run.run_id)
        if job is None:
            return
        with job.lock:
            if job.found is None or job.told_model or job.dropped:
                return
            job.told_model = True
            self._tell_user(job)
            self._k._session.conversation.append({"role": "user", "content": model_note(job.found)})

    def finish(self, run: Any) -> None:
        """실행이 끝날 때. 아직이면 끝나는 대로 스레드가 사용자에게만 알리고, 모델에게는 다음 실행 때 준다."""
        job = self._jobs.pop(run.run_id, None)
        self._skipped.discard(run.run_id)
        if job is None:
            return
        with job.lock:
            job.run_over = True
            if job.found is not None and not job.told_model and not job.dropped:
                self._tell_user(job)
                self._late[job.conversation_id] = model_note(job.found)

    def start_run(self) -> None:
        """새 요청을 대화에 넣기 전. 늦게 온 지적을 같은 대화에만 한 번 넣는다."""
        late = self._late.pop(self._k._session.conversation_id, None)
        if late is not None:
            self._k._session.conversation.append({"role": "user", "content": late})

    # ------------------------------------------------------------ 시작
    def _settings(self) -> dict[str, Any]:
        raw = self._k._config.raw.get("supervisor")
        block = raw.get("plan_check") if isinstance(raw, dict) else None
        return block if isinstance(block, dict) else {}

    def _skip(self, run_id: int, reason: str) -> None:
        if run_id not in self._skipped:
            self._skipped.add(run_id)
            self._event(run_id, "plan_check_skipped", reason)

    def _start(self, run: Any) -> None:
        cfg = self._settings()
        if cfg.get("enabled") is not True or run.run_id in self._jobs:
            return
        kernel, session = self._k, self._k._session
        if kernel._unattended is not None or session.kind == "scheduled":
            return self._skip(run.run_id, "scheduled")
        requirements = [(r.id, r.text) for r in session.general_requirements]
        if not requirements and intent_hooks.enabled(kernel):  # 조항을 못 뽑은 요청은 이해 기록의 항목으로 센다
            requirements = [(i.no, i.goal) for i in intent_hooks.items(kernel).active()]
        if not requirements:
            return self._skip(run.run_id, "no_requirements")
        request = user_text(session.turn_message).strip()
        if is_short_followup(request):
            return self._skip(run.run_id, "short_followup")
        if (len(requirements) < int(cfg.get("min_requirements", 4))
                and len(request) < int(cfg.get("min_request_chars", 300))):
            return self._skip(run.run_id, "below_threshold")
        spent = kernel._spent_today()
        if spent is not None and spent >= kernel._config.daily_usd:
            return self._skip(run.run_id, "budget")
        request = request[:int(cfg.get("max_request_chars", 4000))]
        steps = list(session.plan.steps) if session.plan is not None else []
        trusted = [request, *session.user_texts]
        try:
            prepared = prepare_input(request, requirements, steps,
                                     external=lambda text: bool(kernel._provenance.check(text, trusted)))
        except InputBlocked as exc:
            self._jobs[run.run_id] = self._job(run)  # 이번 실행에서는 다시 시도하지 않는다
            return self._event(run.run_id, "plan_check_failed", f"input_{exc}")
        body = prepared.body
        key = hashlib.sha256(f"{session.conversation_id}\n{body}".encode()).hexdigest()
        if key in self._checked:
            return self._skip(run.run_id, "unchanged")
        self._checked.add(key)
        model = ModelRequest(
            messages=[{"role": "system", "content": _PROMPT.read_text(encoding="utf-8")}, {"role": "user", "content": body}],
            tools=[], conv_id=str(uuid.uuid4()), model=kernel._model_name, purpose=PURPOSE,
            timeout_sec=min(TIMEOUT_SEC, max(1.0, kernel._call_timeout(run))))
        table = kernel._config.price_table(kernel._model_name)
        estimate = (0.0 if table is None else
                    call_cost_usd(estimate_messages_tokens(model.messages), 0, checkpoint_rules.ESTIMATE_OUTPUT_TOKENS,
                                  table) or 0.0)
        if not run.review.budget.reserve(estimate):  # 감독 비용 상한은 다른 감독 호출과 함께 센다
            return self._skip(run.run_id, "cost_cap")
        job = self._jobs[run.run_id] = self._job(run)
        job.budget, job.estimate = run.review.budget, estimate
        marks = ",".join(f"{kind}={prepared.counts[kind]}" for kind in MASK_KINDS)  # 가린 개수만 남긴다(원문·URL·경로는 남기지 않는다)
        self._event(run.run_id, "plan_check_started", f"reqs={len(requirements)},{marks}")
        job.thread = threading.Thread(target=self._work, args=(job, model, prepared.request, [n for n, _ in requirements]),
                                      name="ohbuba-plan-check", daemon=True)
        job.thread.start()

    def _job(self, run: Any) -> _Job:
        session = self._k._session
        return _Job(run.run_id, session.session_id, session.conversation_id, self._k.turn_origin[0])

    # ------------------------------------------------------------ 호출(별도 스레드: 대화와 실행 상태를 바꾸지 않는다)
    def _work(self, job: _Job, request: ModelRequest, original: str, numbers: list[int]) -> None:
        try:
            self._call(job, request, original, numbers)
        except Exception as exc:  # noqa: BLE001 - 조용히 끝낸다(사용자에게 오류를 알리지 않는다)
            self._event(job.run_id, "plan_check_failed", type(exc).__name__)

    def _call(self, job: _Job, request: ModelRequest, original: str, numbers: list[int]) -> None:
        kernel = self._k
        model = getattr(kernel._model, "_inner", kernel._model)  # 다시 시도·일시 정지가 없는 원래 모델
        started, mono = kernel._clock.time(), kernel._clock.monotonic()
        table = kernel._config.price_table(kernel._model_name)
        try:
            response = model.complete(request)
        except Exception as exc:
            kind = str(getattr(exc, "kind", "") or type(exc).__name__)
            billed = kind in BILLED_KINDS  # 서버가 처리했을 수 있다: 주 호출과 같이 입력 토큰을 추정해 예산에 넣는다
            tokens = estimate_messages_tokens(request.messages) if billed else None
            self._record(job, request, started, kernel._clock.monotonic() - mono,
                         Usage(input_tokens=tokens, output_tokens=0 if billed else None),
                         call_cost_usd(tokens, 0, 0, table) if billed and table is not None else None, kind)
            self._event(job.run_id, "plan_check_failed", kind)
            return
        seconds = kernel._clock.monotonic() - mono
        usage = response.usage
        cost = None if table is None else call_cost_usd(usage.input_tokens, usage.cached_tokens, usage.output_tokens, table)
        self._record(job, request, started, seconds, usage, cost, "ok")
        parsed = parse_findings(response.text or "", original, numbers)
        if parsed is None:
            self._event(job.run_id, "plan_check_failed", "bad_answer")
            return
        found, dropped = parsed
        shown = pick_shown(found)
        if dropped:
            self._event(job.run_id, "plan_check_dropped", f"n={dropped}")
        usd = "?" if cost is None else f"{cost:.4f}"
        counts = hidden_counts(found)
        self._event(job.run_id, "plan_check_done",
                    f"n={len(found) + dropped},dropped={dropped},shown={len(shown)},in={usage.input_tokens},"
                    f"out={usage.output_tokens},sec={seconds:.1f},usd={usd},"
                    f"hidden_numbered={counts['hidden_numbered']},hidden_wording={counts['hidden_wording']},hidden={counts['hidden']}")
        if not shown:
            return
        with job.lock:
            job.found = shown
            if job.run_over and not job.dropped:  # 답이 이미 나갔다: 사용자에게 바로 알리고 모델에게는 다음 실행 때
                if kernel._session.conversation_id == job.conversation_id:
                    self._tell_user(job)
                    self._late[job.conversation_id] = model_note(shown)

    def _record(self, job: _Job, request: ModelRequest, started: float, seconds: float, usage: Usage,
                cost: float | None, status: str) -> None:
        job.budget.settle(job.estimate, cost)
        self._k._observer.record_call(
            run_id=job.run_id, session_id=job.session_id, conv_id=request.conv_id, purpose=PURPOSE,
            model=request.model, started_at=started, latency_sec=seconds, usage=usage, tool_calls=0, slow=False,
            cost_usd=cost, status=status)

    # ------------------------------------------------------------ 알림과 기록
    def _tell_user(self, job: _Job) -> None:
        """job.lock을 잡고 부른다. 기존 알림 통로(notify)를 쓴다."""
        notify = getattr(self._k._approver, "notify", None)
        if job.told_user or not job.found or not callable(notify):
            return
        job.told_user = True
        try:
            for finding in job.found:
                notify(user_line(finding), job.channel)
        except Exception as exc:  # noqa: BLE001 - 화면 안내 오류가 작업을 멈추지 않는다
            logging.getLogger(__name__).warning("계획 검토 알림 실패: %s", type(exc).__name__)
            return
        numbers = ",".join(str(f.number) for f in job.found if f.number is not None)
        self._event(job.run_id, "plan_check_notice", f"n={len(job.found)},reqs={numbers}")

    def _event(self, run_id: int, kind: str, detail: str) -> None:
        self._k._observer.note_event(run_id, kind, detail)
