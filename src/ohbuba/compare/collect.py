"""지난 작업에서 시험 문제를 담는다. 모델을 부르지 않는다.

담는 것: 그 작업이 읽거나 고친 파일과 관련 시험 파일의 작업 직전 내용(git이면 실행 시작 전의 마지막 커밋, 아니면
수정 전 저장본). 직전 상태를 알 수 없으면 담지 않는다. 비밀·개인 정보로 보이는 파일은 바꾸지 않고 뺀다.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import re
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ohbuba.compare import checks
from ohbuba.gitutil import SubprocessGit
from ohbuba.safety.backup import looks_secret, workspace_hash
from ohbuba.safety.secrets import redact
from ohbuba.sessionlog import project_id

FILES_MAX, BYTES_MAX = 50, 2 * 1024 * 1024
TEXT_MAX = 4_000
SKIP_PARTS = {".git", ".ohbuba", ".venv", "venv", "env", "__pycache__", ".pytest_cache", ".ruff_cache",
              ".mypy_cache", "node_modules", ".tox", "dist", "build"}
NEEDS_REPRO = (4, 7)  # 원인 찾기, 고치기(intent.TYPES 번호)
STUCK_EVENTS = ("meta_signal", "meta_card", "repeat_blocked", "read_stall", "skill_step_failed")
_BAD_END = ("interrupted", "model_error", "internal_error", "paused")
_PERSONAL = (
    re.compile(r"[\w.+-]+@(?![\w-]*\.?(?:example|invalid|test)\b)[\w-]+(?:\.[\w-]+)+"),
    re.compile(r"(?<!\d)01[016789][- .]?\d{3,4}[- .]?\d{4}(?!\d)"),
    re.compile(r"(?<!\d)\d{6}-[1-4]\d{6}(?!\d)"),
    re.compile(r"(?:/Users|/home)/(?!<|\$|example\b|user\b)[\w.-]+|[A-Za-z]:\\+Users\\+[\w.-]+"),
)


class Refused(Exception):
    """화면에 보일 이유."""


def personal(text: str) -> bool:
    return redact(text) != text or any(p.search(text) for p in _PERSONAL)


def mask(text: str) -> str:
    """문제 글에서 가린다(파일 내용은 바꾸지 않는다)."""
    out = redact(text)
    for pattern, word in zip(_PERSONAL, ("<email>", "<전화>", "<번호>", "~"), strict=True):
        out = pattern.sub(word, out)
    return out


# ------------------------------------------------------------------ 후보
def candidates(kernel: Any, taken: set[int], limit: int = 20) -> list[dict[str, Any]]:
    """담을 만한 지난 작업. "아쉬워요"와 막혔다가 풀린 작업이 먼저, 그다음 유형을 바로잡은 작업과 확인된 작업이다.
    담는 것은 사용자가 한다."""
    observer, found = kernel._observer, {}
    for row in _verify_rows(kernel, "SELECT run_id FROM item_ratings WHERE rating = 'bad'"):
        found[row["run_id"]] = "아쉬워요"
    for row in observer.rows("events"):
        if row["kind"] in STUCK_EVENTS:
            found.setdefault(row["run_id"], "막혔다가 풀림")
    first = set(found)
    from ohbuba.kernel import intent_hooks

    for row in intent_hooks.store(kernel)._db.execute(
            "SELECT run_id FROM intent_items WHERE type_changes NOT IN ('', '[]')").fetchall():
        found.setdefault(row["run_id"], "유형을 바로잡음")
    for row in _verify_rows(kernel, "SELECT run_id FROM verify_results WHERE status = 'verified'"):
        found.setdefault(row["run_id"], "확인됨")
    out = []
    for run_id in sorted(found, key=lambda r: (r in first, r), reverse=True):
        runs = observer.rows("runs", id=run_id)
        if run_id in taken or not runs or (found[run_id] != "아쉬워요" and runs[0]["status"] in _BAD_END):
            continue
        text, _ = _request(kernel, runs[0])
        if not text:
            continue
        out.append({"run_id": run_id, "why": found[run_id], "title": " ".join(mask(text).split())[:80]})
        if len(out) >= limit:
            break
    return out


def _verify_rows(kernel: Any, sql: str, *args: Any) -> list[Any]:
    from ohbuba.kernel import verify_status

    return verify_status.store(kernel)._db.execute(sql, args).fetchall()


def _request(kernel: Any, run: Any) -> tuple[str, str]:
    """(그 실행에 사용자가 한 말, 프로젝트 폴더). 대화 기록이 없으면 빈 글."""
    log = kernel._session_log
    if log is None:
        return "", ""
    end = run["ended_at"] or run["started_at"] + 3600
    row = log.db.execute(
        "SELECT text, project_path FROM messages WHERE session_id = ? AND role = 'user' AND ts >= ? AND ts <= ?"
        " ORDER BY ts LIMIT 1", (run["session_id"], run["started_at"] - 5, end)).fetchone()
    return (row["text"], row["project_path"]) if row else ("", "")


# ------------------------------------------------------------------ 그 작업이 다룬 것
@dataclass
class Trace:
    read: list[str] = field(default_factory=list)
    wrote: list[str] = field(default_factory=list)
    urls: list[str] = field(default_factory=list)
    ran_tests: bool = False


def trace(kernel: Any, run_id: int, base: str) -> Trace:
    out = Trace()
    for row in kernel._audit._db.execute(
            "SELECT tool, args FROM audit WHERE run_id = ? AND kind = 'call' ORDER BY id", (run_id,)).fetchall():
        tool = row["tool"]
        try:
            args = json.loads(row["args"])
        except ValueError:
            continue
        if not isinstance(args, dict):
            continue
        if tool == "web_fetch" and isinstance(args.get("url"), str):
            out.urls.append(args["url"])
        elif tool == "shell_run" and "pytest" in str(args.get("command", "")):
            out.ran_tests = True
        elif tool.startswith("files_"):
            rel = _relative(args.get("path"), base)
            if rel:
                (out.read if tool in ("files_read", "files_search", "files_list") else out.wrote).append(rel)
    out.read = list(dict.fromkeys(out.read))
    out.wrote = list(dict.fromkeys(out.wrote))
    out.urls = list(dict.fromkeys(out.urls))
    return out


def _relative(path: Any, base: str) -> str:
    if not isinstance(path, str) or not path or not base:
        return ""
    text = path.replace("\\", "/")
    if text.startswith("~"):
        text = os.path.expanduser(text)
    if os.path.isabs(text):
        root = os.path.realpath(base)
        real = os.path.realpath(text)
        if not real.startswith(root + os.sep):
            return ""
        text = real[len(root) + 1:]
    text = os.path.normpath(text).replace("\\", "/")
    return "" if text == "." or text.startswith("..") else text


def related_tests(base: Path, paths: list[str]) -> list[str]:
    stems = {Path(p).stem for p in paths if p.endswith(".py")}
    out = []
    for stem in sorted(stems):
        for rel in (f"tests/test_{stem}.py", f"test_{stem}.py", f"{stem}_test.py"):
            if (base / rel).is_file() and rel not in paths:
                out.append(rel)
    return out


# ------------------------------------------------------------------ 작업 직전 내용
def _commit(git: SubprocessGit, base: Path, ts: float) -> str:
    result = git.run(["rev-list", "-1", f"--before=@{int(ts)}", "HEAD"], base)
    return result.out.strip() if result.rc == 0 else ""


def _backup_state(kernel: Any, run: Any, home: Path, base: Path, rel: str, wrote: bool) -> tuple[bytes | None, str]:
    """git이 아닌 폴더: 수정 전 저장본. 읽기만 한 파일은 그 뒤에 안 바뀌었을 때 지금 내용."""
    target = base / rel
    if not wrote:
        if target.is_file() and target.stat().st_mtime < run["started_at"]:
            return target.read_bytes(), ""
        return None, "작업 직전 내용을 알 수 없음"
    earlier = kernel._audit._db.execute(
        "SELECT args FROM audit WHERE session_id = ? AND kind = 'call' AND tool IN ('files_edit','files_delete',"
        "'files_move') AND run_id < ?", (run["session_id"], run["id"])).fetchall()
    if any(rel in str(r["args"]) for r in earlier):
        return None, "앞 작업에서 이미 고친 파일이라 직전 내용을 알 수 없음"
    session = home / "backups" / run["session_id"]
    saved = session / workspace_hash(base) / rel
    if saved.is_file():
        return saved.read_bytes(), ""
    try:
        manifest = json.loads((session / "manifest.json").read_text(encoding="utf-8"))
        if any(e.get("path") == rel for e in manifest.get("created", ())):
            return None, "새로 만든 파일"
    except (OSError, ValueError):
        pass
    return None, "수정 전 저장본이 없음"


def excluded(base: Path | None, rel: str) -> str:
    """담지 않는 까닭. 담을 수 있으면 빈 글."""
    if not checks.safe_path(rel):
        return "작업 폴더 밖"
    if SKIP_PARTS & set(Path(rel).parts):
        return "가상환경·캐시·git 폴더"
    if looks_secret(rel):
        return "비밀·인증 파일"
    if base is not None:
        current = base
        for part in Path(rel).parts:
            current = current / part
            if current.is_symlink():
                return "링크"
    return ""


def content_problem(body: bytes) -> str:
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        return "바이너리 파일"
    if "\x00" in text:
        return "바이너리 파일"
    return "비밀이나 개인 정보로 보이는 값이 있음" if personal(text) else ""


@dataclass
class Source:
    kernel: Any
    run: Any
    home: Path
    base: Path | None
    commit: str
    found: Trace

    def read(self, rel: str) -> tuple[bytes | None, str]:
        """(직전 내용, 못 담는 까닭). 없던 파일은 (None, "없던 파일")."""
        if why := excluded(self.base, rel):
            return None, why
        if self.base is None:
            return None, "작업 폴더를 알 수 없음"
        if self.commit:
            git = SubprocessGit()
            spec = f"{self.commit}:./{rel}"
            if git.run(["cat-file", "-e", spec], self.base).rc != 0:
                return None, "작업 직전에는 없던 파일(또는 git에 없는 파일)"
            shown = git.run(["show", spec], self.base)
            body, why = (shown.out.encode("utf-8", errors="surrogateescape"), "") if shown.rc == 0 \
                else (None, "작업 직전 내용을 알 수 없음")
        else:
            body, why = _backup_state(self.kernel, self.run, self.home, self.base, rel, rel in self.found.wrote)
        if body is not None and (bad := content_problem(body)):
            return None, bad
        return body, why


def source(kernel: Any, run_id: Any, home: Path) -> tuple[Source, str]:
    runs = kernel._observer.rows("runs", id=run_id) if type(run_id) is int else []
    if not runs:
        raise Refused("그 작업을 찾지 못했어요.")
    run = runs[0]
    text, project = _request(kernel, run)
    if not text:
        raise Refused("그 작업의 요청 글이 남아 있지 않아 담을 수 없어요.")
    base = Path(project) if project and Path(project).is_dir() else None
    found = trace(kernel, run_id, str(base or ""))
    commit = _commit(SubprocessGit(), base, run["started_at"]) if base is not None else ""
    return Source(kernel, run, home, base, commit, found), text


def draft(kernel: Any, run_id: Any, home: Path) -> dict[str, Any]:
    """담기 전에 보일 것: 문제 글, 파일 목록(빼거나 더할 수 있음), 미리 채운 검사."""
    src, text = source(kernel, run_id, home)
    wanted = [*src.found.read, *src.found.wrote]
    if src.base is not None:
        wanted += related_tests(src.base, wanted)
    files = []
    for rel in dict.fromkeys(wanted):
        body, why = src.read(rel)
        if body is not None or why:
            files.append({"path": rel, "ok": body is not None, "why": why, "size": len(body or b""),
                          "changed": rel in src.found.wrote})
    prefill: list[dict[str, Any]] = [{"kind": "only_changed", "paths": src.found.wrote[:50]}] if src.found.wrote \
        else [{"kind": "unchanged"}]
    if src.found.ran_tests:
        prefill.append({"kind": "pytest"})
    if src.found.urls:
        prefill.append({"kind": "sources_opened"})
    from ohbuba.kernel import intent_hooks

    row = intent_hooks.store(kernel)._db.execute(
        "SELECT COALESCE(user_type, type) AS type FROM intent_items WHERE run_id = ? AND changed = '' ORDER BY no LIMIT 1",
        (run_id,)).fetchall()
    searched = any(c["search_calls"] for c in kernel._observer.rows("calls", run_id=run_id))
    return {"run_id": run_id, "title": " ".join(mask(text).split())[:80], "text": mask(text)[:TEXT_MAX],
            "type_id": row[0]["type"] if row else 0, "files": files, "checks": prefill,
            "urls": src.found.urls[:10], "web": searched}


# ------------------------------------------------------------------ 담기
def missing_packages(files: dict[str, bytes], needs_pytest: bool) -> list[str]:
    """설치돼 있지 않은 패키지. 비교는 내려받지 않으므로 담을 때 거른다."""
    local = {Path(p).parts[0].removesuffix(".py") for p in files} | {Path(p).stem for p in files}
    wanted = {"pytest"} if needs_pytest else set()
    for rel, body in files.items():
        if not rel.endswith(".py"):
            continue
        try:
            tree = ast.parse(body.decode("utf-8", errors="replace"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                wanted |= {n.name.split(".")[0] for n in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                wanted.add(node.module.split(".")[0])
    return sorted(n for n in wanted - local - set(sys.stdlib_module_names) - {"__future__"}
                  if importlib.util.find_spec(n) is None)


def _test_env(base: Path) -> dict[str, str]:
    from ohbuba.tools.shell_run import child_env

    env = child_env(os.environ, base)
    home = base / "userhome"
    home.mkdir(exist_ok=True)
    return {**env, "HOME": str(home), "USERPROFILE": str(home), "PIP_NO_INDEX": "1"}


def reproduced(files: dict[str, bytes], wanted: list[dict[str, Any]]) -> bool:
    """원본에서 파일·시험 검사가 하나라도 실패하는가. 그런 검사가 없으면 True(볼 것이 없음)."""
    probes = [c for c in wanted if c["kind"] in ("file_exists", "file_has", "file_lacks", "pytest")]
    if not probes:
        return True
    with tempfile.TemporaryDirectory(prefix="ohbuba-compare-") as tmp:
        ws = Path(tmp) / "ws"
        ws.mkdir()
        for rel, body in files.items():
            (ws / rel).parent.mkdir(parents=True, exist_ok=True)
            (ws / rel).write_bytes(body)
        return not checks.judge(probes, ws, checks.snapshot(ws), checks.Facts(), env=_test_env(Path(tmp)))["pass"]


def build(kernel: Any, data: dict[str, Any], home: Path) -> tuple[dict[str, Any], dict[str, bytes], dict[str, str]]:
    """사용자가 확인·수정한 내용으로 문제를 만든다. 파일 내용은 직전 상태에서만 읽는다."""
    src, _ = source(kernel, data.get("run_id"), home)
    text = mask(str(data.get("text", "")).strip())[:TEXT_MAX]
    title = " ".join(mask(str(data.get("title", ""))).split())[:80] or " ".join(text.split())[:80]
    type_id = data.get("type_id")
    wanted = data.get("checks")
    if not text:
        raise Refused("문제 글이 비었어요.")
    if type(type_id) is not int or not 1 <= type_id <= 8:
        raise Refused("유형을 골라 주세요.")
    if bad := checks.problems(wanted):
        raise Refused(" ".join(bad))
    names = data.get("files") or []
    if not isinstance(names, list) or len(names) > FILES_MAX or not all(isinstance(n, str) for n in names):
        raise Refused(f"파일은 {FILES_MAX}개까지 담아요.")
    files: dict[str, bytes] = {}
    for rel in dict.fromkeys(names):
        body, why = src.read(rel)
        if body is None:
            raise Refused(f"{rel}: {why or '담을 수 없음'}")
        files[rel] = body
    if sum(map(len, files.values())) > BYTES_MAX:
        raise Refused("파일 합계가 2MB를 넘어요.")
    if missing := missing_packages(files, any(c["kind"] == "pytest" for c in wanted)):
        raise Refused(f"설치돼 있지 않은 패키지가 필요해 담지 않았어요: {', '.join(missing[:5])}")
    if type_id in NEEDS_REPRO and not reproduced(files, wanted):
        raise Refused("문제가 재현되지 않음: 원본이 이미 검사를 통과해 담지 않았어요.")
    pages = {}
    if src.found.urls:
        pages = _pages(kernel, src.found.urls[:10], BYTES_MAX - sum(map(len, files.values())))
    searched = any(c["search_calls"] for c in kernel._observer.rows("calls", run_id=data["run_id"]))
    row = {"type_id": type_id, "title": title, "text": text, "checks": wanted, "web": searched,
           "source_run": data["run_id"],
           "project": project_id(src.base.resolve()) if src.base is not None else ""}
    return row, files, pages


def _pages(kernel: Any, urls: list[str], budget: int) -> dict[str, str]:
    """직접 연 페이지를 저장한다(담는 누름에서 한 번 다시 연다). 못 열면 저장하지 않는다."""
    tool = kernel._tools.get("web_fetch")
    out: dict[str, str] = {}
    for url in urls:
        if tool is None or tool.risks({"url": url}, kernel._env):
            continue
        try:
            result = tool.run({"url": url}, kernel._env)
        except Exception:  # noqa: BLE001, S112 - 사라진 페이지는 빼고 담는다
            continue
        if not result.ok:
            continue
        text = redact(result.text)
        budget -= len(text.encode("utf-8"))
        if budget < 0:
            break
        out[url] = text
    return out
