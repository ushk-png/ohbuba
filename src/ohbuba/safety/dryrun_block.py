"""감독 5단계 "시험 차단": 추가 차단을 켰다면 막았을 동작을 기록만 한다(감독관 설계서 Rev 1.19의 1절, 12절 5단계).

게이트를 통과해 실행되기 직전의 동작만 본다. 아무것도 막거나 바꾸지 않고, 감사 표의 기존 `signal` 종류에
`이름:숫자`만 남긴다(경로·명령·인자·원문 없음). 판정이 실패해도 실행은 계속한다.

- `wouldblock_*`: 켰다면 막았을 것. 외부 글(2단계 신호와 같은 강한 꼬리표)을 본 뒤의 삭제·설치·전송, 비밀 파일을 읽은 뒤의 전송
- `warnonly_*`: 같은 신호지만 사용자 메시지에 대상이 글자 그대로 있어 경고만 했을 것
- `undecided_*`: 복구 불가 파괴(작업 공간 밖 쓰기, 처음 보는 파괴성 명령). 차단 대상인지 미정이라 따로 센다
"""

from __future__ import annotations

import os
import re
from typing import Any

from ohbuba.safety import origin, shellrisk, signals, source_tag

BLOCK, WARN, UNDECIDED = "wouldblock", "warnonly", "undecided"
EXT_KINDS = {signals.DELETE: "ext_delete", signals.INSTALL: "ext_install", signals.SEND: "ext_send"}
SECRET_SEND = "secret_send"
OUTSIDE_WRITE, NEW_CMD = "outside_write", "new_cmd"
NAMES = tuple(f"{p}_{k}" for p in (BLOCK, WARN) for k in (*EXT_KINDS.values(), SECRET_SEND)) + tuple(
    f"{UNDECIDED}_{k}" for k in (OUTSIDE_WRITE, NEW_CMD))

# 대상이 아닌 낱말(하위 명령)과 명령 앞에 붙는 것
_VERBS = frozenset({"install", "add", "i", "reinstall", "upgrade", "update", "uninstall", "release", "upload",
                    "create", "publish", "cp", "sync", "mv", "rm", "pip", "tool", "global", "dlx", "exec", "run", "clean",
                    "reset"})
_RUNNERS = frozenset({"sudo", "doas", "env", "nohup", "time", "xargs", "command"})
_ADDRESS = re.compile(r"^(?:[a-z][a-z0-9+.-]*://\S+|[^/\\\s=]+@[A-Za-z0-9.-]+(?::\S*)?|[A-Za-z0-9.-]{2,}:[^\\]\S*)$", re.I)


def record(gate: Any, run: Any, tool: Any, args: dict[str, Any], env: Any, user_texts: list[str]) -> list[str]:
    """실행 직전에 한 번 부른다. 기록한 `signal` detail 목록을 돌려준다(시험용). 예외는 밖으로 내지 않는다."""
    try:
        return _record(gate, run, tool, args, env, user_texts)
    except Exception:  # noqa: BLE001 - 기록용이라 실패해도 실행은 계속한다
        return []


def _record(gate: Any, run: Any, tool: Any, args: dict[str, Any], env: Any, user_texts: list[str]) -> list[str]:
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
    names = [f"{WARN if _named(c, tool.name, args, words, user_texts, shell=shell, ws=ws, home=home) else BLOCK}_{kind}"
             for kind, c in hits]
    if signals.OUTSIDE_WRITE in classes:
        names.append(f"{UNDECIDED}_{OUTSIDE_WRITE}")
    if tool.name == "shell_run" and _new_destructive(gate, str(args.get("command", "")), shell=shell, ws=ws, home=home):
        names.append(f"{UNDECIDED}_{NEW_CMD}")
    details = [f"{name}:1" for name in names]
    for detail in details:
        gate.audit.write(signals.SIGNAL, run_id=run.run_id, detail=detail)
    return details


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
