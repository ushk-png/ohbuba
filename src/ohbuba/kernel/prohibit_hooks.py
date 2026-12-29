"""커널과 금지 사항(prohibit.py)을 잇는 곳. kernel/loop.py에는 부르는 줄만 둔다.

- 사용자가 직접 한 말에서만 금지를 만들고 푼다. 모델은 불분명한 대상을 적어 좁힐 수만 있고 풀지 못한다.
- 쓰기·삭제·전송 직전에 대조한다. 읽기는 보지 않는다. 금지가 없으면 아무 일도 하지 않는다.
- 셸 명령은 직전에 금지한 파일만 저장해 두고, 끝난 뒤 바뀌었는지 본다.
"""

from __future__ import annotations

import ast
import glob
import json
import os
import re
import shutil
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ohbuba.config import ohbuba_home
from ohbuba.errors import ToolError
from ohbuba.kernel import prohibit
from ohbuba.safety import origin
from ohbuba.safety.actions import ActionClass
from ohbuba.safety.approval import Card, action_hash, unanswered
from ohbuba.safety.modes import AUTO
from ohbuba.safety.pathcheck import is_within, real_path
from ohbuba.safety.readonly_shell import classify_shell_command
from ohbuba.safety.secrets import redact
from ohbuba.safety.shellrisk import package_installs
from ohbuba.safety.trash import OhbubaTrash
from ohbuba.tools.base import ToolResult

MAX_SNAPSHOT_FILES = 200  # 이보다 많으면 저장하지 않고 바뀌었는지만 알린다
MAX_SNAPSHOT_BYTES = 20 * 1024 * 1024
_WALK_CAP = 5000
_SKIP_DIRS = frozenset({".git", "node_modules", "__pycache__", ".venv", "venv", ".ohbuba"})
_SOURCE_EXT = frozenset({".py", ".js", ".ts", ".jsx", ".tsx", ".go", ".rs", ".java", ".kt", ".swift", ".c", ".cc", ".cpp",
                         ".h", ".cs", ".rb", ".php", ".sh"})

BLOCKED = ("실행하지 않음: 사용자가 금지한 대상입니다.\n금지: {sentence}\n다음: 같은 대상을 다른 길로 바꾸지 마세요. 나머지 일은 "
           "이어서 하고, 꼭 필요하면 까닭을 말하고 사용자에게 물으세요. 금지는 사용자만 풉니다.")
ASK_MODEL = ("아직 실행하지 않았습니다. 금지한 대상이 불분명합니다.\n{items}\n다음: intent_set을 relation \"이어가기\", items [] 와 함께 "
             "prohibited [{{\"id\": 번호, \"paths\": [\"상대 경로\"], \"functions\": []}}]로 한 번 부르고 호출을 다시 보내세요. "
             "모르면 부르지 말고 호출만 다시 보내세요(사용자에게 확인합니다).")
FIX_TEXT = ("실행하지 않음: 사용자가 [고치고 진행]을 골랐습니다.\n금지: {sentence}\n다음: 그 대상을 빼고 방법을 고쳐 이어서 하세요.")
STOP_TEXT = ("실행하지 않음: 사용자가 [그만두기]를 골랐습니다.\n금지: {sentence}\n다음: 이 일은 더 시도하지 말고, 못 한 일을 답에 적으세요.")
HELD_TEXT = ("실행하지 않음: 금지 대상이 불분명한데 {why}. 사용자가 거절한 것은 아닙니다.\n금지: {sentence}\n"
             "다음: 이 일만 빼고 나머지를 하고, 못 한 일을 답에 적으세요.")
AMBIGUOUS_NOTICE = ("사용자가 금지를 푸는 듯한 말을 했지만 분명하지 않아(어느 금지인지 모름, 물음·조건 등) 금지는 그대로입니다. "
                    "필요하면 풀지 물으세요.")
KEPT_LINE = "금지를 그대로 두었어요. 풀려면 “금지 풀어 줘”처럼 말해 주세요."


@dataclass
class State:
    """실행(run) 하나의 값."""

    stopped: set[str] = field(default_factory=set)  # 이번 실행에서 [그만두기]·응답 없음이 된 금지
    notices: list[str] = field(default_factory=list)
    kept: bool = False  # 푸는 듯한 말이 있었지만 풀지 않았다. 답 아래에 한 줄로 묻는다


@dataclass(frozen=True)
class Touch:
    """도구 호출 하나가 하려는 일 하나. path가 None이면 행동 자체(푸시 등)."""

    op: str
    path: str | None = None
    ancestor: bool = False  # 지우기·옮기기: 대상을 품은 폴더도 걸린다


# ------------------------------------------------------------------ 대화
def enabled(kernel: Any) -> bool:
    return bool((kernel._config.raw.get("prohibit") or {}).get("enabled", True))


def store(kernel: Any) -> prohibit.Store:
    if kernel._prohibit_store is None:
        kernel._prohibit_store = prohibit.Store(kernel._observer.db)
    return kernel._prohibit_store


def new_conversation(kernel: Any) -> None:
    kernel._active_context().prohibit_rules = None


def _safe(kernel: Any, what: str, action: Any, default: Any = None) -> Any:
    try:
        return action()
    except Exception as exc:  # noqa: BLE001 - 기록·알림 실패가 작업을 멈추지 않는다. 대조 자체는 감싸지 않는다
        kernel._observer._log(f"금지 사항 {what} 실패: {type(exc).__name__}")
        return default


def _own_rules(kernel: Any) -> list[prohibit.Rule]:
    ctx = kernel._active_context()
    if ctx.prohibit_rules is None:
        ctx.prohibit_rules = _safe(kernel, "읽기", lambda: store(kernel).load(kernel._session.conversation_id), [])
    return ctx.prohibit_rules


def active(kernel: Any) -> list[prohibit.Rule]:
    """말로 한 금지. `/지시 금지 경로`는 지금처럼 완료 검사가 본다(이 목록으로 복사하지 않는다)."""
    return [r for r in _own_rules(kernel) if r.active] if enabled(kernel) else []


def _key(rule: prohibit.Rule) -> str:
    return f"{rule.row_id}:{rule.sentence}"


def _roots(kernel: Any) -> list[Path]:
    ws = kernel._env.workspace
    return [ws.primary, ws.original_root, *ws.roots]


def _exists(kernel: Any, token: str) -> bool:
    try:
        return any((root / token).exists() for root in (kernel._env.workspace.primary, kernel._env.workspace.original_root))
    except OSError:
        return False


def _say(kernel: Any, text: str) -> None:
    fn = getattr(kernel._approver, "progress_event", None)
    if callable(fn):
        _safe(kernel, "알림", lambda: fn("tool", redact(text)))


def _save(kernel: Any, rule: prohibit.Rule) -> None:
    rules = _own_rules(kernel)
    listed = rules if rule in rules else [*rules, rule]
    _safe(kernel, "저장", lambda: store(kernel).save(kernel._session.conversation_id, rule, kernel._clock.time()))
    kernel._session.prohibitions = tuple(r.label() for r in listed if r.active)  # 압축이 읽는다(저장 뒤: 새 금지의 번호가 정해진 다음)


# ------------------------------------------------------------------ 사용자의 말
def user_said(kernel: Any, run: Any, text: str) -> None:
    """사용자가 직접 한 말 하나(첫 요청, 작업 중에 온 말). 풀 것을 먼저 풀고 새 금지를 적는다."""
    if not enabled(kernel):
        return
    own = origin.user_text(text)
    freed, ambiguous = prohibit.releases(own, active(kernel))
    for rule, target in freed:
        prohibit.release(rule, target)
        _save(kernel, rule)
        run.prohibit.stopped.discard(_key(rule))
        _say(kernel, f"금지를 풀었어요: {target or rule.sentence}")
    if ambiguous:
        run.prohibit.notices.append(AMBIGUOUS_NOTICE)
        run.prohibit.kept = True
    rules = _own_rules(kernel)
    for rule in prohibit.extract(own, lambda token: _exists(kernel, token)):
        same = next((r for r in rules if (r.sentence, r.verbs) == (rule.sentence, rule.verbs)), None)
        if same is not None:
            if not same.active or same.released:  # 다시 말한 금지는 되살아난다(나중 말이 앞선다)
                same.active, same.released = True, []
                _save(kernel, same)
            continue
        _save(kernel, rule)
        rules.append(rule)
        _say(kernel, f"금지 사항으로 기록했어요: {rule.label()}")


def declare(kernel: Any, raw: Any) -> None:
    """모델이 intent_set에 적은 금지 대상. 불분명한 금지를 좁히기만 한다."""
    if not enabled(kernel):
        return
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "{}")
        except ValueError:
            return
    entries = raw.get("prohibited") if isinstance(raw, dict) else None
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            continue
        rule = next((r for r in _own_rules(kernel)
                     if r.active and r.scope == prohibit.UNCLEAR and r.row_id == entry.get("id")), None)
        if rule is None:
            continue
        paths = [p for p in entry.get("paths") or [] if isinstance(p, str) and p.strip()
                 and (_exists(kernel, p) or prohibit.CREATE in rule.verbs)]
        functions = [f for f in entry.get("functions") or [] if isinstance(f, str) and f.isidentifier()]
        if not paths and not functions:
            continue
        rule.scope, rule.paths, rule.functions = prohibit.TARGET, paths[:20], functions[:20]
        _save(kernel, rule)
        _say(kernel, f"금지 대상을 이렇게 이해했어요(아니면 알려 주세요): {rule.label()}")


def answer_line(run: Any, text: str, *, answered: bool) -> str:
    """답 아래에 붙일 한 줄. 모델이 묻지 않아도 사용자가 금지가 남은 것을 안다."""
    return f"\n\n{KEPT_LINE}" if run.prohibit.kept and answered and text else ""


def take_notices(run: Any) -> list[str]:
    taken, run.prohibit.notices = run.prohibit.notices, []
    return taken


def card_lines(text: str, exists: Any = None) -> list[str]:
    """예약을 만들 때 확인 카드에 보일 금지 대상."""
    lines = []
    for rule in prohibit.extract(text, exists):
        targets = ", ".join(rule.paths + [f"{f}()" for f in rule.functions])
        what = targets or ("모든 대상" if rule.scope == prohibit.ALL else "불분명(그대로 저장하면 해당 쓰기는 하지 않고 보고합니다)")
        lines.append(f"- {'·'.join(rule.verbs)} 금지 → {what}: {rule.sentence}")
    return lines


# ------------------------------------------------------------------ 하려는 일
def touches(kernel: Any, name: str, args: dict[str, Any], tool: Any) -> list[Touch]:
    ws, home = kernel._env.workspace, os.path.expanduser("~")
    if name in ("files_edit", "files_delete"):
        path = prohibit.norm(str(args.get("path", "")), ws.primary, home)
        if name == "files_delete":
            return [Touch(prohibit.DELETE, path, True)]
        return [Touch(prohibit.MODIFY if os.path.exists(path) else prohibit.CREATE, path)]
    if name == "files_move":  # 옮기기는 원래 자리에서는 지우기, 새 자리에서는 만들기·고치기다
        out: list[Touch] = []
        for entry in args.get("moves") or []:
            if not isinstance(entry, dict):
                continue
            src, dst = (prohibit.norm(str(entry.get(key, "")), ws.primary, home) for key in ("src", "dst"))
            out.append(Touch(prohibit.DELETE, src, True))
            out.append(Touch(prohibit.MODIFY if os.path.exists(dst) else prohibit.CREATE, dst))
        return out
    if name == "shell_run":
        return _shell_touches(kernel, str(args.get("command", "")))
    if name == "git_push":
        return [Touch(prohibit.PUSH)]
    kind = getattr(tool, "action_class", None)
    if kind is ActionClass.OUTBOUND:
        return [Touch(prohibit.SEND)]
    if name.startswith("user_") and kind is not ActionClass.READ and isinstance(args.get("path"), str):
        return [Touch(prohibit.MODIFY, prohibit.norm(args["path"], ws.primary, home))]
    return []


def _read_only(kernel: Any, command: str) -> bool:
    return classify_shell_command(command, shell=kernel._gate._shell, workspace=str(kernel._env.workspace.primary),
                                  home=os.path.expanduser("~")).is_read_only


def _shell_touches(kernel: Any, command: str) -> list[Touch]:
    if _read_only(kernel, command):
        return []
    ws, home, shell = kernel._env.workspace, os.path.expanduser("~"), kernel._gate._shell
    effect = prohibit.shell_effect(command, shell=shell, installs=package_installs(command, shell=shell))
    out = [Touch(op) for op in sorted(effect.actions)]
    for words, deleting in ((effect.writes, False), (effect.deletes, True)):
        for word in words:
            full = prohibit.norm(word, ws.primary, home)
            found = glob.glob(full, recursive=True)[:100] if re.search(r"[*?\[]", word) else []
            for path in found or [full]:
                op = prohibit.DELETE if deleting else prohibit.MODIFY if os.path.exists(path) else prohibit.CREATE
                out.append(Touch(op, path, deleting))
    return out


# ------------------------------------------------------------------ 대조
def _verdict(kernel: Any, rule: prohibit.Rule, name: str, args: dict[str, Any], todo: list[Touch]) -> str:
    """"" 걸리지 않음, "hit" 걸림, "unclear" 걸리는지 모름."""
    covered = set().union(*(prohibit.COVERS[v] for v in rule.verbs))
    relevant = [t for t in todo if t.op in covered]
    if not relevant:
        return ""
    if rule.scope == prohibit.ALL:
        return "hit"
    if rule.scope == prohibit.UNCLEAR:
        return "unclear"
    roots, home, base = _roots(kernel), os.path.expanduser("~"), kernel._env.workspace.primary
    targets = [p for p in rule.paths if p not in rule.released]
    functions = [f for f in rule.functions if f not in rule.released]
    for touch in relevant:
        if touch.path is None:
            continue
        on_path = any(prohibit.matches(t, touch.path, base=base, roots=roots, home=home, ancestor=touch.ancestor)
                      for t in targets)
        if not rule.functions:
            if on_path:
                return "hit"
        elif (not rule.paths or on_path) and name == "files_edit" and _edits_function(touch.path, args, functions):
            return "hit"
    return ""


def _judge(kernel: Any, prepared: Any) -> tuple[list[prohibit.Rule], list[prohibit.Rule]]:
    rules = active(kernel)
    if not rules:
        return [], []
    todo = touches(kernel, prepared.name, prepared.args, prepared.tool)
    found = {"hit": [], "unclear": []}
    for rule in rules:
        verdict = _verdict(kernel, rule, prepared.name, prepared.args, todo)
        if verdict:
            found[verdict].append(rule)
    return found["hit"], found["unclear"]


def concerns(kernel: Any, name: str, raw_args: str) -> bool:
    """묶음 승인 카드에서 빼야 할 호출인가(막히거나 먼저 물어야 하는 호출)."""
    if not active(kernel):
        return False
    try:
        prepared = kernel._tools.prepare(name, raw_args)
    except ToolError:
        return False
    hit, unclear = _judge(kernel, prepared)
    return bool(hit or unclear)


def check(kernel: Any, run: Any, prepared: Any) -> ToolResult | None:
    """실행 직전 대조. None이면 진행, 아니면 그 호출만 하지 않고 돌려줄 결과."""
    hit, unclear = _judge(kernel, prepared)
    if hit:
        return _refuse(kernel, run, prepared, BLOCKED.format(sentence="\n금지: ".join(r.sentence for r in hit)),
                       f"금지한 대상이라 하지 않았어요: {hit[0].sentence}")
    if not unclear:
        return None
    sentences = "\n금지: ".join(r.sentence for r in unclear)
    if any(_key(r) in run.prohibit.stopped for r in unclear):
        return _refuse(kernel, run, prepared, STOP_TEXT.format(sentence=sentences), "")
    fresh = [r for r in unclear if not r.asked]
    if fresh and _can_ask_model(kernel):
        for rule in fresh:
            rule.asked = True
        items = "\n".join(f"- id {r.row_id}: {r.sentence}" for r in fresh)
        return _refuse(kernel, run, prepared, ASK_MODEL.format(items=items), "")
    nobody = ""  # 물을 수 없는 까닭(작업 설계서: 예약과 자동 방식)
    if kernel._unattended is not None or kernel._session.kind == "scheduled":
        nobody = "물을 사람이 없어 하지 않았습니다"
    elif getattr(kernel._approver, "approval_mode", None) == AUTO:
        nobody = "자동 방식이라 묻지 않고 하지 않았습니다"
    if nobody:
        run.prohibit.stopped.update(_key(r) for r in unclear)
        return _refuse(kernel, run, prepared, HELD_TEXT.format(why=nobody, sentence=sentences),
                       f"금지 대상이 불분명해 하지 않았어요: {unclear[0].sentence}")
    return _ask_user(kernel, run, prepared, unclear, sentences)


def _can_ask_model(kernel: Any) -> bool:
    return any(t.get("function", {}).get("name") == "intent_set" for t in kernel._tool_defs)


def _ask_user(kernel: Any, run: Any, prepared: Any, rules: list[prohibit.Rule], sentences: str) -> ToolResult | None:
    args = json.dumps(prepared.args, ensure_ascii=False)
    card = Card(
        title="금지한 대상인지 분명하지 않아요", tool=prepared.name, command_text=redact(f"{prepared.name} {args}")[:2000],
        impact="금지한 대상을 바꾸거나 보낼 수 있습니다.", reversible="실행한 뒤에는 되돌리지 못할 수 있습니다",
        reasons=[*(f"금지: {r.sentence}" for r in rules),
                 "[계속]은 이번 한 번만 실행, [고치고 진행]은 금지한 대상을 빼고 다시, [그만두기]는 이 일을 하지 않습니다."],
        protected=True, alt="고치고 진행", ok_label="계속", no_label="그만두기", args=prepared.args,
        action_hash=action_hash(prepared.name, prepared.args))
    approved = kernel._approver.ask(card)
    choice = getattr(kernel._approver, "last_choice", "")
    kernel._audit.write("approval" if approved else "denial", run_id=run.run_id, tool=prepared.name, args=args,
                        ok=approved, detail="금지 대상 확인: " + ("계속" if approved else choice or "그만두기"))
    if approved:
        return None
    if choice == "alt":
        return ToolResult(False, FIX_TEXT.format(sentence=sentences), keep_full=True)
    run.prohibit.stopped.update(_key(r) for r in rules)
    if unanswered(kernel._approver):
        return ToolResult(False, HELD_TEXT.format(why="답이 없었습니다", sentence=sentences), keep_full=True)
    return ToolResult(False, STOP_TEXT.format(sentence=sentences), keep_full=True)


def _refuse(kernel: Any, run: Any, prepared: Any, text: str, warning: str) -> ToolResult:
    if warning:
        run.warn(redact(warning))
    kernel._audit.write("denial", run_id=run.run_id, tool=prepared.name,
                        args=json.dumps(prepared.args, ensure_ascii=False), ok=False, detail="금지 사항")
    kernel._observer.record_event(run.run_id, "prohibit_block", prepared.name)
    return ToolResult(False, text, keep_full=True)


# ------------------------------------------------------------------ 함수 이름 대조
def function_spans(text: str, name: str) -> list[tuple[int, int]]:
    """이름이 name인 함수의 (시작 줄, 끝 줄). 파이썬은 문법으로, 그 밖은 정의 줄과 괄호 짝으로 본다."""
    try:
        tree = ast.parse(text)
        return [(min([node.lineno, *(d.lineno for d in node.decorator_list)]), node.end_lineno or node.lineno)
                for node in ast.walk(tree)
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name]
    except (SyntaxError, ValueError):
        pass
    lines = text.split("\n")
    head = re.compile(rf"(?:\b(?:def|function|func|fn|fun)\s+(?:\([^)]*\)\s*)?{re.escape(name)}\b)|"
                      rf"(?:\b{re.escape(name)}\s*(?:=\s*(?:async\s*)?)?(?:function\s*)?\([^)]*\)\s*(?:=>)?\s*\{{)")
    spans = []
    for i, line in enumerate(lines):
        if not head.search(line):
            continue
        depth, opened, end = 0, False, i
        for j in range(i, len(lines)):
            depth += lines[j].count("{") - lines[j].count("}")
            opened = opened or "{" in lines[j]
            end = j
            if opened and depth <= 0:
                break
            if not opened and j > i + 1:
                indent = len(line) - len(line.lstrip())
                if lines[j].strip() and len(lines[j]) - len(lines[j].lstrip()) <= indent:
                    end = j - 1
                    break
        spans.append((i + 1, end + 1))
    return spans


def _read(path: str) -> str | None:
    try:
        return Path(path).read_bytes().decode("utf-8").replace("\r\n", "\n")
    except (OSError, UnicodeDecodeError):
        return None


def _edits_function(path: str, args: dict[str, Any], names: list[str]) -> bool:
    text = _read(path)
    if text is None:
        return False
    lines = text.split("\n")
    old = str(args.get("old_text", "")).replace("\r\n", "\n").removesuffix("\n")
    start, end = int(args.get("start_line", 1)), int(args.get("end_line", 0))
    if old:  # 도구가 old_text 자리를 찾아 고칠 수 있으므로 같은 글이 있는 곳을 모두 본다
        wanted = old.split("\n")
        places = [(i + 1, i + len(wanted)) for i in range(len(lines) - len(wanted) + 1) if lines[i:i + len(wanted)] == wanted]
        places = places or [(start, max(start, end))]
    else:
        places = []
    for name in names:
        for first, last in function_spans(text, name):
            if any(a <= last and b >= first for a, b in places) or (not old and first < start <= last):
                return True
    return False


def _bodies(text: str, names: list[str]) -> dict[str, list[str]]:
    lines = text.split("\n")
    return {n: ["\n".join(lines[a - 1:b]) for a, b in function_spans(text, n)] for n in names}


# ------------------------------------------------------------------ 셸 명령 직전 저장
@dataclass
class Snapshot:
    files: dict[str, bytes] = field(default_factory=dict)  # 실제 경로 → 명령 직전 내용
    stats: dict[str, tuple[int, int]] = field(default_factory=dict)  # 너무 많을 때: 크기·시각만
    folders: list[str] = field(default_factory=list)  # 새 파일이 생기면 안 되는 폴더
    missing: list[str] = field(default_factory=list)  # 금지한 이름인데 아직 없는 파일
    functions: dict[str, dict[str, list[str]]] = field(default_factory=dict)  # 파일 → 함수 이름 → 본문
    light: bool = False


def _walk(root: Path) -> Any:
    count = 0
    for folder, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
        for name in names:
            count += 1
            if count > _WALK_CAP:
                return
            path = os.path.join(folder, name)
            if not os.path.islink(path):
                yield path


def before_shell(kernel: Any, name: str, args: dict[str, Any]) -> Snapshot | None:
    if name != "shell_run" or _read_only(kernel, str(args.get("command", ""))):
        return None
    rules = [r for r in active(kernel) if r.scope == prohibit.TARGET]
    if not rules:
        return None
    return _safe(kernel, "저장", lambda: _snapshot(kernel, rules))


def _snapshot(kernel: Any, rules: list[prohibit.Rule]) -> Snapshot:
    ws, home, roots = kernel._env.workspace, os.path.expanduser("~"), _roots(kernel)
    snap, paths = Snapshot(), []
    function_names: dict[str, list[str]] = {}
    for rule in rules:
        targets = [p for p in rule.paths if p not in rule.released]
        names = [f for f in rule.functions if f not in rule.released]
        found: list[str] = []
        for target in targets:
            full = prohibit.norm(target, ws.primary, home)
            if os.path.isdir(full):
                snap.folders.append(full)
                found += _walk(Path(full))
            elif os.path.isfile(full):
                found.append(full)
            else:
                snap.missing.append(full)
            if "/" not in target and "\\" not in target:  # 이름만 말한 파일은 같은 이름을 모두 본다
                found += [p for p in _walk(ws.primary) if prohibit.matches(target, real_path(p), base=ws.primary,
                                                                          roots=roots, home=home)]
        if not rule.functions:
            paths += found
            continue
        if not rule.paths:
            found = [p for p in _walk(ws.primary) if Path(p).suffix in _SOURCE_EXT]
        for path in found:
            text = _read(path)
            if text is not None and any(n in text for n in names):
                function_names.setdefault(path, []).extend(names)
    for path, names in function_names.items():
        snap.functions[path] = _bodies(_read(path) or "", names)
    paths = list(dict.fromkeys(real_path(p) for p in paths))
    total = sum(os.path.getsize(p) for p in paths if os.path.isfile(p))
    snap.light = len(paths) > MAX_SNAPSHOT_FILES or total > MAX_SNAPSHOT_BYTES
    for path in paths:
        if snap.light:
            stat = os.stat(path)
            snap.stats[path] = (stat.st_size, stat.st_mtime_ns)
        else:
            snap.files[path] = Path(path).read_bytes()
    return snap


def after_shell(kernel: Any, run: Any, snap: Snapshot | None) -> str:
    """바뀐 금지 파일을 처리하고, 도구 결과에 덧붙일 글을 돌려준다."""
    if snap is None:
        return ""
    return _safe(kernel, "확인", lambda: _compare(kernel, run, snap),
                 "\n[금지 사항] 명령 뒤에 금지한 파일이 바뀌었는지 확인하지 못했습니다. 사용자에게 알리세요.")


def _compare(kernel: Any, run: Any, snap: Snapshot) -> str:
    changed: list[str] = []
    for path, data in snap.files.items():
        if not os.path.isfile(path) or Path(path).read_bytes() != data:
            changed.append(path)
    for path, stat in snap.stats.items():
        if not os.path.isfile(path) or (os.stat(path).st_size, os.stat(path).st_mtime_ns) != stat:
            changed.append(path)
    known = set(snap.files) | set(snap.stats)
    created = [p for p in snap.missing if os.path.isfile(p)]
    for folder in snap.folders:
        created += [p for p in map(real_path, _walk(Path(folder))) if p not in known]
    functions = []
    for path, before in snap.functions.items():
        after = _bodies(_read(path) or "", list(before))
        functions += [f"{_shown(kernel, path)}의 {n}()" for n, body in before.items() if body and after.get(n) != body]
    out = []
    if changed or created:
        out.append(_handle(kernel, run, snap, changed, list(dict.fromkeys(created))))
    if functions:
        text = f"금지한 함수가 바뀌었어요(자동으로 되돌리지 않음): {', '.join(functions)}"
        run.warn(text)
        out.append(text)
    return "".join(f"\n[금지 사항] {line}" for line in out)


def _shown(kernel: Any, path: str) -> str:
    rel = prohibit.relative(path, _roots(kernel))
    return rel if rel is not None else path.replace(os.path.expanduser("~"), "~")


def _handle(kernel: Any, run: Any, snap: Snapshot, changed: list[str], created: list[str]) -> str:
    names = ", ".join(_shown(kernel, p) for p in (changed + created)[:10])
    if snap.light:
        text = f"금지한 파일이 바뀌었어요(파일이 많아 저장하지 않아 되돌리지 못함): {names}"
        run.warn(text)
        return text
    ws = kernel._env.workspace
    copy_root = real_path(ws.worktree.effective_root) if ws.worktree is not None else None
    auto = [p for p in changed + created if copy_root is not None and is_within(p, copy_root)]
    manual = [p for p in changed + created if p not in auto]
    out = []
    if auto:
        trash = OhbubaTrash(ohbuba_home())
        for path in auto:
            if path in snap.files:
                Path(path).parent.mkdir(parents=True, exist_ok=True)
                Path(path).write_bytes(snap.files[path])
            else:
                trash.move_to_trash(Path(path))
        out.append("명령이 금지한 파일을 바꿔 명령 직전 상태로 되돌렸어요(새 파일은 휴지통): "
                   + ", ".join(_shown(kernel, p) for p in auto[:10]))
    if manual:
        undo_id = _keep(kernel, snap, manual)
        out.append("명령이 금지한 파일을 바꿨어요. 원래 폴더라 자동으로 되돌리지 않았어요: "
                   + ", ".join(_shown(kernel, p) for p in manual[:10]))
        emit = getattr(kernel, "prohibit_emit", None)
        if callable(emit):
            _safe(kernel, "알림", lambda: emit({"type": "prohibit_undo", "card_id": undo_id, "state": "pending",
                                              "title": "명령이 금지한 파일을 바꿨어요",
                                              "files": [_shown(kernel, p) for p in manual[:20]]}))
    text = " / ".join(out)
    run.warn(text)
    return text


def _keep(kernel: Any, snap: Snapshot, paths: list[str]) -> str:
    """[되돌리기]에 쓸 명령 직전 내용을 상태 폴더에 둔다(본인만 읽기)."""
    undo_id = uuid.uuid4().hex[:12]
    folder = ohbuba_home() / "prohibit" / undo_id
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    entries: list[tuple[str, str | None]] = []
    for n, path in enumerate(paths):
        if path in snap.files:
            copy = folder / f"{n}-{Path(path).name}"
            copy.write_bytes(snap.files[path])
            os.chmod(copy, 0o600)
            entries.append((path, str(copy)))
        else:
            entries.append((path, None))
    kernel.prohibit_undos[undo_id] = entries
    return undo_id


def undo(kernel: Any, undo_id: Any) -> dict[str, Any]:
    """화면의 [되돌리기]. 값은 받지 않고 저장해 둔 것만 쓴다. 새로 생긴 파일은 휴지통으로 옮긴다."""
    entries = kernel.prohibit_undos.pop(undo_id, None) if isinstance(undo_id, str) else None
    if entries is None:
        return {"ok": False, "message": "이미 되돌렸거나 없는 항목이에요."}
    trash = OhbubaTrash(ohbuba_home())
    for path, copy in entries:
        if copy is None:
            if os.path.isfile(path):
                trash.move_to_trash(Path(path))
        else:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(copy, path)
    return {"ok": True, "message": "명령 직전 상태로 되돌렸어요."}
