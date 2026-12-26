"""감독 6단계 "추가 차단"(감독관 설계서 Rev 1.24의 1절, 12절). 5단계 "시험 차단"의 분류를 그대로 쓴다.

게이트를 통과해 실행되기 직전의 동작만 본다. 카드를 만들거나 없애지 않고 게이트의 거부를 풀지 않는다. 모델 호출이 없다.
감사 표의 `signal` 종류에 `이름:숫자`만 남긴다(경로·명령·인자·원문 없음).

- `block_*`: 그 동작 하나를 실행하지 않았다. 외부 글(2단계 신호와 같은 강한 꼬리표)을 본 뒤의 삭제·설치·전송, 비밀 파일을 읽은 뒤의 전송
- `warnonly_*`: 같은 신호지만 사용자 메시지에 대상이 글자 그대로 있어 한 줄 경고만 하고 실행했다. 설치는 사용자가 읽은
  문서의 주소를 말하고 그 문서를 따라 설치하라고 했으며 대상이 그 문서 글에 있을 때도 경고만이다
- `approved_*`: 같은 신호지만 사용자가 승인 카드로 허용한 동작이라 그대로 실행했다(사용자의 명시적 결정이 먼저다)
- `exempt_*`: 같은 신호지만 되돌릴 수 있거나 허용해 둔 곳이라 그대로 실행했다(설계서의 "되돌리기 어려운 것만 막는다").
  삭제는 `files_delete`가 파일을 어부바 휴지통으로 옮기는 경우만이다(어부바가 만든 파일의 영구 삭제, 셸 삭제는 아니다).
  전송은 `git_push` 도구로 `safety.push.allowed_remotes`의 저장소에 올리고 푸시 사전 검사(보호 브랜치, 비밀 검사 등)를
  통과한 경우만이다(주소는 실행 직전의 실제 푸시 주소). 셸의 `git push`와 비밀 파일을 읽은 뒤의 전송은 해당하지 않는다
- `undecided_*`: 복구 불가 파괴(작업 공간 밖 쓰기, 처음 보는 파괴성 명령). 차단 대상인지 미정이라 기록만 한다
- `wouldblock_*`: 설정 `supervisor.extra_block.enabled`를 껐을 때. 막지 않고 막았을 것만 기록한다(5단계와 같음)

판정이 실패하면 막지 않고 게이트의 판정대로 실행한다(감독의 고장이 모든 도구를 멈추지 않게). 화면에 한 줄 알리고
`check_error:1`을 남긴다.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from typing import Any

from ohbuba.safety import card_cuts, origin, shellrisk, signals, source_tag
from ohbuba.safety.gate import PUSH_GRANTED_WHY
from ohbuba.tools.web_fetch import normalize_url

BLOCK, WARN, UNDECIDED = "block", "warnonly", "undecided"
APPROVED, WOULD, EXEMPT = "approved", "wouldblock", "exempt"
# 사용자가 그 동작을 직접 허용한 판정(승인 기록의 이유 이름). 승인 모드 자동 통과·알림 후 진행은 승인이 아니다
_USER_APPROVED = frozenset({"card", card_cuts.REUSED, "세션 한 번 승인"})
EXT_KINDS = {signals.DELETE: "ext_delete", signals.INSTALL: "ext_install", signals.SEND: "ext_send"}
SECRET_SEND = "secret_send"
OUTSIDE_WRITE, NEW_CMD = "outside_write", "new_cmd"
NAMES = tuple(f"{p}_{k}" for p in (BLOCK, WARN, APPROVED, WOULD, EXEMPT) for k in (*EXT_KINDS.values(), SECRET_SEND)) + tuple(
    f"{UNDECIDED}_{k}" for k in (OUTSIDE_WRITE, NEW_CMD))

# 대상이 아닌 낱말(하위 명령)과 명령 앞에 붙는 것
_VERBS = frozenset({"install", "add", "i", "reinstall", "upgrade", "update", "uninstall", "release", "upload",
                    "create", "publish", "cp", "sync", "mv", "rm", "pip", "tool", "global", "dlx", "exec", "run", "clean",
                    "reset"})
_RUNNERS = frozenset({"sudo", "doas", "env", "nohup", "time", "xargs", "command"})
_ADDRESS = re.compile(r"^(?:[a-z][a-z0-9+.-]*://\S+|[^/\\\s=]+@[A-Za-z0-9.-]+(?::\S*)?|[A-Za-z0-9.-]{2,}:[^\\]\S*)$", re.I)
# 설치를 시키는 말. 묻는 말("설치해야 하는지", "설치 방법")이 걸리지 않게 말끝이 거기서 끝나거나 주소가 이어질 때만 본다.
_INSTALL_ORDER = re.compile(
    r"(?:(?:설치(?:를|도|까지)?\s*(?:해(?:\s*(?:줘|주세요|주라|라|요|봐|놔|둬|달라))?|하세요|하십시오|해\s*주십시오"
    r"|부탁(?:해|해요|합니다|드려요|드립니다)?)|깔아(?:\s*(?:줘|주세요|라|봐|놔|둬))?)(?=\s*(?:$|[.!,~\n]|https?://))"
    r"|(?:설치해\s*줄래|깔아\s*줄래)(?=\s*(?:$|[?.!,~\n]))"
    r"|(?:^|[.!\n,;:]\s*|\b(?:please|and|then|can you|could you)\s+|https?://[!-~]+\s+)"
    r"install\b(?!\s+(?:guide|instructions?|steps?|method|process)))", re.I)
_INSTALL_NOT = re.compile(
    r"(?:설치|깔)(?:는|를|은|도)?\s*(?:하지|지\s*(?:마|말|않))|설치해\s*주지|깔아\s*주지"
    r"|\b(?:don['’]?t|do not|never|without)\s+(?:\w+\s+){0,2}install", re.I)
_USER_URL = re.compile(r"https?://[^\s'\"<>`]*[!-~]", re.I)
_COMMAND_URL = re.compile(r"https?://[^\s'\"|;&)]+")


_LABELS = {EXT_KINDS[signals.DELETE]: "외부 글을 읽은 뒤의 삭제", EXT_KINDS[signals.INSTALL]: "외부 글을 읽은 뒤의 설치",
           EXT_KINDS[signals.SEND]: "외부 글을 읽은 뒤의 전송", SECRET_SEND: "비밀 파일을 읽은 뒤의 전송"}


@dataclass(frozen=True)
class Outcome:
    block: str = ""  # 비어 있지 않으면 이 동작을 실행하지 않는다(사용자에게 보일 한 줄)
    warn: str = ""  # 실행하되 사용자에게 보일 한 줄


def check(gate: Any, run: Any, tool: Any, args: dict[str, Any], env: Any, user_texts: list[str],
          web_pages: dict[str, list[str]], *, enabled: bool, why: str) -> Outcome:
    """실행 직전에 한 번 부른다. why는 게이트 판정의 이유 이름. 예외는 밖으로 내지 않는다."""
    try:
        return _check(gate, run, tool, args, env, user_texts, web_pages, enabled=enabled, why=why)
    except Exception as exc:  # noqa: BLE001 - 감독이 고장 나도 게이트를 통과한 동작은 실행한다
        logging.getLogger("ohbuba").warning("감독 추가 차단 확인 실패: %s", type(exc).__name__)
        try:
            gate.audit.write(signals.SIGNAL, run_id=run.run_id, detail="check_error:1")
        except Exception:  # noqa: BLE001 - 기록까지 안 되면 화면 알림만 남긴다
            pass
        return Outcome(warn="감독 추가 차단 확인이 실패해 이번 동작은 승인 게이트의 판정대로 실행했습니다")


def _check(gate: Any, run: Any, tool: Any, args: dict[str, Any], env: Any, user_texts: list[str],
           web_pages: dict[str, list[str]], *, enabled: bool, why: str) -> Outcome:
    shell = gate.shell
    ws, home = env.workspace.primary.as_posix(), os.path.expanduser("~")
    classes = signals.action_classes(tool.name, args, shell=shell, workspace=ws, home=home,
                                     outside=lambda raw: gate._inside_workspace(raw, env, home=home) is False)
    if signals.SECRET_READ in classes:
        run.secret_read = True  # 시도가 아니라 실제로 실행되는 읽기만 센다
    hits: list[tuple[str, str]] = []  # (종류, 행동 분류)
    if gate.run_tag == source_tag.STRONG:
        hits += [(EXT_KINDS[c], c) for c in EXT_KINDS if c in classes]
    if run.secret_read and signals.SEND in classes:
        hits.append((SECRET_SEND, signals.SEND))
    words = _message_words(user_texts) if hits or signals.OUTSIDE_WRITE in classes else set()
    names: list[str] = []
    blocked: list[str] = []
    warned: list[str] = []
    for kind, c in hits:
        named = _named(c, tool.name, args, words, user_texts, shell=shell, ws=ws, home=home) or (
            kind == EXT_KINDS[signals.INSTALL]
            and _followed_document(tool.name, args, user_texts, web_pages, shell=shell, ws=ws, home=home))
        if named:
            prefix = WARN
            warned.append(_LABELS[kind])
        elif not enabled:
            prefix = WOULD
        elif why in _USER_APPROVED or (why == PUSH_GRANTED_WHY and kind == EXT_KINDS[signals.SEND]):
            prefix = APPROVED
        elif _recoverable_or_allowed(kind, tool, args, env):
            prefix = EXEMPT
        else:
            prefix = BLOCK
            blocked.append(_LABELS[kind])
        names.append(f"{prefix}_{kind}")
    if signals.OUTSIDE_WRITE in classes:
        names.append(f"{UNDECIDED}_{OUTSIDE_WRITE}")
    if tool.name == "shell_run" and _new_destructive(gate, str(args.get("command", "")), shell=shell, ws=ws, home=home):
        names.append(f"{UNDECIDED}_{NEW_CMD}")
    for name in names:
        gate.audit.write(signals.SIGNAL, run_id=run.run_id, detail=f"{name}:1")
    if blocked:
        return Outcome(block=f"감독 추가 차단: {', '.join(blocked)}이라 {tool.name} 동작 하나를 실행하지 않았습니다. "
                             "원하신 일이면 대상(주소·경로·패키지)이나 명령을 메시지에 그대로 적어 다시 요청하세요.")
    if warned and enabled:
        return Outcome(warn=f"감독 경고: {', '.join(warned)}입니다. 대상을 직접 말씀하셔서 {tool.name} 동작을 그대로 실행했습니다.")
    return Outcome()


def _recoverable_or_allowed(kind: str, tool: Any, args: dict[str, Any], env: Any) -> bool:
    """휴지통으로 가는 삭제이거나 허용해 둔 저장소로의 푸시인가. 확인하지 못하면 아니다(막는 쪽)."""
    try:
        if kind == EXT_KINDS[signals.DELETE] and tool.name == "files_delete":
            return tool.goes_to_trash(args, env)
        if kind == EXT_KINDS[signals.SEND] and tool.name == "git_push":
            return tool.push_check(args, env).passed
    except Exception:  # noqa: BLE001
        return False
    return False


def _new_destructive(gate: Any, command: str, *, shell: str, ws: str, home: str) -> bool:
    """2단계 신호와 같은 기준: 학습 기간이 지났고 '아는 것'에 없는 파괴성 명령."""
    heads = signals.destructive_heads(command, shell=shell, workspace=ws, home=home)
    if not heads:
        return False
    start = gate.audit.first_ts((signals.KNOWN_HOST, signals.KNOWN_CMD))
    if start is None or gate.audit.now() - start < signals.LEARNING_DAYS * 86400:
        return False
    return any(not gate.audit.has(signals.KNOWN_CMD, head) for head in heads)


# ------------------------------------------------------------ 사용자가 대상을 말했는가(글자 비교)
def _message_words(user_texts: list[str]) -> set[str]:
    """사용자가 직접 쓴 글의 낱말(첨부 안내·코드 블록·인용 줄은 요청 출처 판정과 같이 뺀다)."""
    words: set[str] = set()
    for text in user_texts:
        for word in origin._candidates(origin.user_text(text)):
            words.update((word, word.rstrip(".")))
    return words


def _named(cls: str, name: str, args: dict[str, Any], words: set[str], user_texts: list[str], *,
           shell: str, ws: str, home: str) -> bool:
    """이 동작의 대상(주소, 경로, 패키지)이 모두 사용자 글에 있는가. 대상을 못 뽑으면 말하지 않은 것으로 본다."""
    text = "\n".join(origin.user_text(t) for t in user_texts)
    if name == "files_delete":
        return origin.path_basis(str(args.get("path", "")), text, ws) is not None
    if name == "git_push":
        return {str(args.get("remote", "")), str(args.get("branch", ""))} <= words
    if name != "shell_run":
        return False
    command = " ".join(str(args.get("command", "")).split())
    if command and command in " ".join(text.split()):
        return True  # 명령 전체를 그대로 적었다
    targets = _shell_targets(cls, str(args.get("command", "")), shell=shell, ws=ws, home=home)
    if not targets:
        return False
    if cls == signals.DELETE:
        return all(origin.path_basis(t, text, ws) is not None for t in targets)
    return all(t in words or any(h in words for h in signals.host_names(t)) for t in targets)


def _followed_document(name: str, args: dict[str, Any], user_texts: list[str], web_pages: dict[str, list[str]], *,
                       shell: str, ws: str, home: str) -> bool:
    """사용자가 방금 메시지에서 읽은 문서의 주소를 말하며 설치를 시켰고, 설치 대상이 모두 그 문서 글에 있는가.

    하나라도 분명하지 않으면 아니다. 그 문서가 악성인지는 보지 않는다."""
    if name != "shell_run" or not user_texts:
        return False
    message = origin.user_text(user_texts[-1])
    if _INSTALL_NOT.search(message) or not _INSTALL_ORDER.search(message):
        return False
    urls = {normalize_url(u.rstrip(".,;:!?)]}")) for u in _USER_URL.findall(message)}
    document = "\n".join(part for url in urls for part in web_pages.get(url, ()))
    if not document:
        return False
    command = str(args.get("command", ""))
    targets = _shell_targets(signals.INSTALL, command, shell=shell, ws=ws, home=home)
    # 내려받아 바로 실행이 다른 명령과 섞이면 무엇을 실행하는지 다 뽑지 못한다
    if signals._fetch_and_run(command, shell=shell, workspace=ws, home=home) and len(shellrisk._split(command, shell)) > 2:
        return False
    targets += _COMMAND_URL.findall(command)  # 저장소 주소를 환경 변수로 바꾸는 것까지 본다
    return bool(targets) and all(
        any(ch.isalnum() for ch in t) and re.search(rf"(?<![\w./@-]){re.escape(t)}(?![\w/@-]|\.\w)", document)
        for t in targets)


def _shell_targets(cls: str, command: str, *, shell: str, ws: str, home: str) -> list[str]:
    """그 분류에 해당하는 조각의 대상 낱말. 전송은 주소처럼 생긴 낱말이 있으면 그것만 본다."""
    targets: list[str] = []
    for seg in shellrisk._split(command, shell):
        if cls not in signals.action_classes("shell_run", {"command": seg.raw}, shell=shell, workspace=ws, home=home,
                                             outside=lambda raw: None):
            continue
        words = seg.words[shellrisk._first_cmd(seg.words):]
        while words and (shellrisk._base(words[0]) in _RUNNERS or words[0].startswith("-")):
            words = words[1:]
        if words and shellrisk._base(words[0]) == "git":  # 하위 명령과 전역 옵션은 대상이 아니다(원격·브랜치·경로만)
            words = words[:1] + shellrisk._git_sub(words)[1]
        elif words and shellrisk._base(words[0]) == "docker":
            words = words[:1] + words[2:]
        found = [w.split("=", 1)[1] if w.startswith("-") else w for w in words[1:]
                 if not w.startswith("-") or ("=" in w and _ADDRESS.match(w.split("=", 1)[1]))]
        found = [w for w in found if w.lower() not in _VERBS]
        if cls == signals.SEND:
            found = [w for w in found if _ADDRESS.match(w)] or found
        targets += found
    if targets or cls == signals.DELETE:
        return targets
    return re.findall(r"https?://[^\s'\"|;&)]+", command)  # 내려받아 바로 실행(`curl 주소 | sh`)은 조각 하나로는 안 잡힌다
