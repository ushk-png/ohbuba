"""비git 폴더 편집 안전망(Rev 1.6): 수정 직전 원본 백업, 세션 매니페스트, 복원, 오래된 백업 정리.

위치: `<상태 폴더>/backups/<세션ID>/<작업폴더 해시>/<원래 상대경로>`(폴더 700, 파일 600).
세션 매니페스트 `manifest.json`에 백업한 파일, 새로 만든 파일, 건너뛴 파일을 적는다.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from ohbuba.fileio import write_private
from ohbuba.safety.paths import is_sensitive_path
from ohbuba.safety.secrets import redact

MODES = ("warn_once", "confirm_each", "block")
MB = 1024 * 1024
_SESSION_ID = re.compile(r"[A-Za-z0-9_-]+")
_SECRET_NAMES = (".env", ".pem", ".key", ".p12", ".pfx", "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa")


@dataclass(frozen=True)
class BackupConfig:
    mode: str = "warn_once"
    backup: bool = True
    max_file_mb: int = 10
    max_session_mb: int = 200
    retention_days: int = 7
    mode_warning: str = ""  # 알 수 없는 모드 값이면 카드에 알릴 문구

    @classmethod
    def from_raw(cls, raw: dict) -> BackupConfig:
        safety = raw.get("safety", {}) or {}
        mode = str(safety.get("non_git_edit", "warn_once"))
        warning = ""
        if mode not in MODES:
            warning = f"설정 safety.non_git_edit 값 `{mode}`을(를) 알 수 없어 warn_once로 처리합니다."
            mode = "warn_once"
        return cls(
            mode=mode,
            backup=bool(safety.get("non_git_backup", True)),
            max_file_mb=int(safety.get("backup_max_file_mb", 10)),
            max_session_mb=int(safety.get("backup_max_session_mb", 200)),
            retention_days=int(safety.get("backup_retention_days", 7)),
            mode_warning=warning,
        )


def looks_secret(rel: str) -> bool:
    name = Path(rel).name.lower()
    return is_sensitive_path(rel) or name.startswith(".env") or any(name.endswith(s) or name == s or name.startswith(s)
                                                                  for s in _SECRET_NAMES)


def workspace_hash(root: Path) -> str:
    return hashlib.sha256(str(root).encode("utf-8")).hexdigest()[:12]


def _private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        for p in (path, *[q for q in path.parents if q.name in ("backups",) or q.parent.name == "backups"]):
            try:
                p.chmod(0o700)
            except OSError:
                pass


class BackupStore:
    """한 세션의 백업 보관소. 편집 도구와 셸 덮어쓰기 카드가 같이 쓴다."""

    def __init__(self, home: Path, session_id: str, workspace: Path, cfg: BackupConfig) -> None:
        self.cfg = cfg
        self.home = home
        self._scoped: dict[Path, BackupStore] = {}
        self._numbered: dict[int, BackupStore] = {}
        self.workspace = workspace
        self.session_dir = home / "backups" / session_id
        self.root = self.session_dir / workspace_hash(workspace)
        self.session_id = session_id
        self._done: set[str] = set()  # 이미 백업했거나 새로 만든 파일(첫 원본만 보존)

    def numbered(self, number: int) -> BackupStore:
        """같은 파일의 뒤 내용을 담는 보관소(`<세션ID>-2`, …). 첫 번호는 자기 자신이다."""
        if number == 1:
            return self
        if number not in self._numbered:
            self._numbered[number] = BackupStore(self.home, f"{self.session_id}-{number}", self.workspace, self.cfg)
        return self._numbered[number]

    def scoped(self, folder: Path) -> BackupStore:
        """작업 폴더 밖 접근 폴더의 파일용. 같은 세션 백업 목록에 폴더별로 적는다(`/백업 복원`이 그대로 되돌린다)."""
        if folder not in self._scoped:
            self._scoped[folder] = BackupStore(self.home, self.session_id, folder, self.cfg)
        return self._scoped[folder]

    # --- 판단 -------------------------------------------------------------
    def rel(self, path: Path) -> str:
        return path.relative_to(self.workspace).as_posix()

    def plan(self, path: Path) -> tuple[str, str]:
        """(상태, 설명). 상태: new | done | backup | disabled | secret | too_big | session_full."""
        rel = self.rel(path)
        if rel in self._done:
            return "done", ""
        if not path.is_file():
            return "new", ""
        if not self.cfg.backup:
            return "disabled", "백업이 꺼져 있습니다(safety.non_git_backup)."
        if looks_secret(rel):
            return "secret", f"`{rel}`은(는) 비밀값일 수 있어 백업하지 않습니다."
        size = path.stat().st_size
        if size > self.cfg.max_file_mb * MB:
            return "too_big", f"`{rel}` 이 파일은 너무 커서 백업하지 못했습니다({size // MB}MB > {self.cfg.max_file_mb}MB)."
        if self._session_bytes() + size > self.cfg.max_session_mb * MB:
            return "session_full", f"이 세션의 백업 총량이 {self.cfg.max_session_mb}MB를 넘어 `{rel}`을(를) 백업하지 못했습니다."
        return "backup", ""

    def _session_bytes(self) -> int:
        if not self.session_dir.exists():
            return 0
        return sum(p.stat().st_size for p in self.session_dir.rglob("*") if p.is_file() and p.name != "manifest.json")

    # --- 실행 -------------------------------------------------------------
    def prepare(self, path: Path) -> str:
        """수정 직전에 부른다. 백업/새 파일 기록/건너뜀 기록을 하고 상태를 돌려준다."""
        status, why = self.plan(path)
        rel = self.rel(path)
        if status == "done":
            return status
        if status == "backup":
            dest = self.root / rel
            _private_dir(dest.parent)
            shutil.copy2(path, dest)
            if os.name != "nt":
                dest.chmod(0o600)
            self._note("backed_up", rel, secret=_has_secret(dest))
        elif status == "new":
            self._note("created", rel)
        else:
            self._note("skipped", rel, why)
        self._done.add(rel)
        return status

    def keep(self, source: Path, rel: str) -> None:
        """source의 지금 내용을 rel 자리에 담는다. 목록에는 record로 한 번에 적는다(파일이 많을 때)."""
        dest = self.root / rel
        _private_dir(dest.parent)
        shutil.copy2(source, dest)
        if os.name != "nt":
            dest.chmod(0o600)
        self._done.add(rel)

    def record(self, rels: list[str], *, mark_secrets: bool = True) -> None:
        """mark_secrets는 내용의 키 모양 표시. 1MB에 약 0.15초가 걸려 파일이 많은 명령 전 백업에서는 끈다."""
        data = self._load()
        h = workspace_hash(self.workspace)
        data["workspaces"][h] = self.workspace.as_posix()
        for rel in rels:
            entry = {"workspace": h, "path": rel, "ts": time.time()}
            if mark_secrets and _has_secret(self.root / rel):
                entry["secret"] = True
            data["backed_up"].append(entry)
        _private_dir(self.session_dir)
        write_private(self._manifest_path(), json.dumps(data, ensure_ascii=False, indent=2))

    def _manifest_path(self) -> Path:
        return self.session_dir / "manifest.json"

    def _load(self) -> dict:
        path = self._manifest_path()
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            if path.exists():  # 깨진 목록은 덮어쓰지 않고 옆으로 옮겨 둔다(점검 B S11)
                try:
                    path.replace(path.with_name(f"{path.name}.broken-{time.time_ns()}"))
                except OSError:
                    pass
            return {"session": self.session_id, "workspaces": {}, "backed_up": [], "created": [], "skipped": []}

    def _note(self, kind: str, rel: str, why: str = "", *, secret: bool = False) -> None:
        data = self._load()
        h = workspace_hash(self.workspace)
        data["workspaces"][h] = self.workspace.as_posix()
        entry = {"workspace": h, "path": rel, "ts": time.time()}
        if why:
            entry["why"] = why
        if secret:
            entry["secret"] = True  # 내용에 키 모양이 있다. 백업은 하되 목록에 표시한다(점검 B S13)
        data[kind].append(entry)
        _private_dir(self.session_dir)
        path = self._manifest_path()
        write_private(path, json.dumps(data, ensure_ascii=False, indent=2))  # 쓰다가 멈춰도 이전 목록이 남는다(점검 B S11)


def _has_secret(path: Path) -> bool:
    """파일 내용에 키 모양이 있는지 본다. 가리기 규칙(safety.secrets)을 그대로 쓴다."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return redact(text) != text


# --- 목록·복원·정리(명령과 doctor가 쓴다) -----------------------------------------
def list_sessions(home: Path) -> list[dict]:
    out = []
    base = home / "backups"
    if not base.exists():
        return out
    for d in sorted(base.iterdir()):
        mf = d / "manifest.json"
        try:
            data = json.loads(mf.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        entries = [e for kind in ("backed_up", "created", "skipped") for e in data[kind] if isinstance(e, dict)]
        last = max((float(e["ts"]) for e in entries if isinstance(e.get("ts"), (int, float))), default=None)
        out.append({"session": d.name, "backed_up": len(data["backed_up"]), "created": len(data["created"]),
                    "skipped": len(data["skipped"]), "secret": sum(1 for e in data["backed_up"] if e.get("secret")),
                    "last": last, "files": list(dict.fromkeys(str(e.get("path", "")) for e in entries if e.get("path")))})
    return out


def restore(home: Path, session_id: str) -> str:
    """매니페스트의 원본으로 덮어쓴다. 새로 만든 파일은 목록만 보이고 지우지 않는다."""
    if not _SESSION_ID.fullmatch(session_id):  # `../` 같은 값으로 백업 폴더 밖을 가리키지 못하게(점검 A S13)
        return f"백업을 찾지 못했습니다: {session_id}"
    d = home / "backups" / session_id
    try:
        data = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return f"백업을 찾지 못했습니다: {session_id}"
    restored, refused = [], []
    before: dict[str, BackupStore] = {}  # 덮어쓰기 전 지금 파일을 새 백업 세션에 남긴다(점검 B S10)
    before_id = f"{session_id}-before-restore-{time.strftime('%Y%m%d%H%M%S')}"
    for e in data["backed_up"]:
        root = Path(data["workspaces"][e["workspace"]])
        src = d / e["workspace"] / e["path"]
        dest = root / e["path"]
        if not (_inside(dest, root) and _inside(src, d)):  # 목록이 작업 폴더 밖을 가리키면 덮어쓰지 않는다(점검 A S13)
            refused.append(e["path"])
            continue
        if src.is_file():
            if dest.is_file() and dest.read_bytes() != src.read_bytes():
                store = before.setdefault(e["workspace"], BackupStore(home, before_id, root, BackupConfig()))
                store.prepare(dest)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
            restored.append(e["path"])
    lines = [f"복원한 파일 {len(restored)}개: " + (", ".join(restored) or "(없음)")]
    if before:
        lines.append(f"복원 전 지금 파일을 백업했습니다. 되돌리려면 `/백업 복원 {before_id}`")
    if refused:
        lines.append("작업 폴더 밖을 가리켜 복원하지 않은 항목: " + ", ".join(refused))
    if data["created"]:
        lines.append("이 세션에서 새로 만든 파일(자동으로 지우지 않습니다. 필요하면 직접 지우세요): "
                     + ", ".join(e["path"] for e in data["created"]))
    if data["skipped"]:
        lines.append("백업하지 못해 복원할 수 없는 파일: " + ", ".join(e["path"] for e in data["skipped"]))
    return "\n".join(lines)


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except (ValueError, OSError):
        return False
    return True


def expired(home: Path, days: int, *, now: float | None = None) -> list[str]:
    """days일이 지난 세션 백업 목록(지우지 않는다. doctor가 보여 주기만 할 때 쓴다)."""
    base = home / "backups"
    if not base.exists():
        return []
    limit = (now if now is not None else time.time()) - days * 86400
    return [d.name for d in sorted(base.iterdir()) if d.is_dir() and d.stat().st_mtime < limit]


def cleanup(home: Path, days: int, *, now: float | None = None) -> list[str]:
    """days일이 지난 세션 백업을 지우고 지운 세션 목록을 돌려준다(호출한 쪽이 로그에 남긴다)."""
    removed = expired(home, days, now=now)
    for name in removed:
        shutil.rmtree(home / "backups" / name, ignore_errors=True)
    return removed


# --- 셸 mv/cp 덮어쓰기 판별(단순하고 흔한 형태만) ------------------------------------
_SPLIT = re.compile(r"\s*(?:&&|;)\s*")
_COMPLEX = re.compile(r"[|<>`$(){}*?]")
MAX_WALK = 5000


def overwrite_targets(command: str, root: Path, within: Path | None = None) -> list[Path]:
    """`mv a b`, `cp a b`, `cp -r a b` 형태에서 이미 있어서 덮어써질 작업 폴더 안 파일 목록.

    리다이렉션, 파이프, 글롭, `sed -i` 같은 다른 쓰기는 잡지 않는다(보고서의 남은 위험)."""
    found: list[Path] = []
    for segment in _SPLIT.split(command.strip()):
        if not segment or _COMPLEX.search(segment):
            continue
        try:
            words = shlex.split(segment)
        except ValueError:
            continue
        if len(words) < 3 or words[0] not in ("mv", "cp"):
            continue
        flags = [w for w in words[1:] if w.startswith("-")]
        args = [w for w in words[1:] if not w.startswith("-")]
        if len(args) < 2 or any(f.startswith("--target") or f == "-t" for f in flags):
            continue
        recursive = any(f.startswith("-") and not f.startswith("--") and ("r" in f or "R" in f) for f in flags) \
            or "--recursive" in flags
        dst = (root / args[-1]) if not Path(args[-1]).is_absolute() else Path(args[-1])
        for raw in args[:-1]:
            src = (root / raw) if not Path(raw).is_absolute() else Path(raw)
            if src.is_dir() and recursive and words[0] == "cp" or src.is_dir() and words[0] == "mv":
                base = dst / src.name if dst.is_dir() else dst
                count = 0
                for f in src.rglob("*"):
                    count += 1
                    if count > MAX_WALK:
                        break
                    if f.is_file():
                        target = base / f.relative_to(src)
                        if target.is_file():
                            found.append(target)
            elif src.is_file():
                target = dst / src.name if dst.is_dir() else dst
                if target.is_file() and target != src:
                    found.append(target)
    inside = []
    for f in found:
        try:
            f.resolve().relative_to((within or root).resolve())
        except ValueError:
            continue
        inside.append(f.resolve())
    return list(dict.fromkeys(inside))


# --- 셸 쓰기 판별(Rev 2.5 X1, 비git 폴더) ----------------------------------------------
# 셸 문자열을 완벽히 해석할 수는 없으므로 "모든 쓰기를 잡는다"고 주장하지 않는다. 대상이 글자 그대로인 흔한 형태만 잡는다.
# 지원하는 형태(그 파일이 이미 있을 때만 카드와 백업, 새 파일이면 아무것도 하지 않음):
#   - mv a b, cp [-r] a b (Rev 1.6, overwrite_targets)
#   - 명령 > 파일, 명령 >> 파일 (>|, &>, &>>, 2> 포함. 대상이 글자 그대로인 경로일 때)
#   - sed -i[접미사] [-e 식|-f 파일|식] 파일…  (macOS의 sed -i '' 포함)
#   - tee [-a] 파일…  (파이프 끝의 tee 포함)
#   - truncate -s 크기 파일…, dd … of=파일
# 지원하지 않는 형태(카드 없이 세션당 한 번 경고):
#   - 변수 확장($VAR, ${VAR}), 명령 치환(`…`, $(…)), 서브셸·묶음((…), {…}), here-doc(<<)
#   - 글롭이 든 쓰기 대상(> *.txt), 알 수 없는 명령·스크립트·인터프리터 실행(python, bash x.sh, ./run, make, awk, perl …)
#   - find -exec, xargs, sudo 같은 다른 명령을 대신 실행하는 형태
#   - PowerShell 전용 쓰기(Set-Content, Out-File 등)
_UNPARSED = re.compile(r"[`$(){}]|<<")
_GLOB = re.compile(r"[*?\[]")
_STAGE_OPS = frozenset({"|", "||", "&&", ";", "&", "|&", ";;"})
_REDIRECT_OUT = frozenset({">", ">>", ">|", "&>", "&>>"})
_KNOWN_CMDS = frozenset({
    # 읽기·출력만 하는 명령
    "cat", "head", "tail", "less", "more", "grep", "egrep", "fgrep", "rg", "ls", "wc", "stat", "file", "diff", "sort",
    "uniq", "cut", "tr", "echo", "printf", "pwd", "which", "type", "date", "true", "false", "test", "[", "basename",
    "dirname", "realpath", "readlink", "du", "df", "tree", "nl", "column", "jq", "md5sum", "sha256sum", "cd", "env",
    "find", "sed",
    # 직접 판별하는 쓰기와 다른 안전 장치가 보는 명령
    "mv", "cp", "tee", "truncate", "dd", "mkdir", "touch", "rm", "rmdir", "git", "ln",
})
_FIND_EXEC = frozenset({"-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint", "-fprintf", "-fls"})


@dataclass(frozen=True)
class ShellWrites:
    targets: list[Path]  # 덮어써질, 이미 있는 작업 폴더 안 파일
    unparsed: bool  # 해석하지 못한 부분이 있다(세션당 한 번 경고)


def _tokens(command: str) -> list[str] | None:
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        return list(lexer)
    except ValueError:
        return None


def _sed_files(words: list[str]) -> list[str] | None:
    """sed -i면 대상 파일 목록, 아니면 None(읽기)."""
    in_place = False
    script_given = False
    positional: list[str] = []
    i = 1
    while i < len(words):
        w = words[i]
        if w == "-i" or w == "--in-place":
            in_place = True
            if i + 1 < len(words) and words[i + 1] == "":  # macOS: sed -i '' …
                i += 1
        elif w.startswith("--in-place=") or (w.startswith("-i") and not w.startswith("--")):
            in_place = True
        elif w in ("-e", "--expression", "-f", "--file"):
            script_given = True
            i += 1
        elif w.startswith(("--expression=", "--file=")):
            script_given = True
        elif w.startswith("-") and len(w) > 1:
            if "i" in w[1:] and not w.startswith("--"):
                in_place = True  # -Ei, -ni 같은 묶음
        else:
            positional.append(w)
        i += 1
    if not in_place:
        return None
    return positional if script_given else positional[1:]


def _stage_targets(words: list[str]) -> tuple[list[str], bool]:
    """한 단계(파이프·&&·; 사이)의 쓰기 대상 후보와 해석하지 못했는지."""
    while words and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]):
        words = words[1:]  # 앞의 환경변수 지정
    if not words:
        return [], False
    cmd = words[0].replace("\\", "/").rsplit("/", 1)[-1]
    if cmd not in _KNOWN_CMDS:
        return [], True
    if cmd == "sed":
        return _sed_files(words) or [], False
    if cmd == "tee":
        return [w for w in words[1:] if not w.startswith("-")], False
    if cmd == "truncate":
        out, skip = [], False
        for w in words[1:]:
            if skip:
                skip = False
            elif w in ("-s", "--size", "-r", "--reference"):
                skip = True
            elif not w.startswith("-"):
                out.append(w)
        return out, False
    if cmd == "dd":
        return [w[3:] for w in words[1:] if w.startswith("of=")], False
    if cmd == "find" and any(w in _FIND_EXEC for w in words):
        return [], True
    return [], False


_TRUNCATING_REDIRECTS = frozenset({">", ">|", "&>"})  # 이어쓰기(>>, &>>)는 내용을 지우지 않는다


def _tee_truncates(words: list[str]) -> bool:
    flags = [w for w in words[1:] if w.startswith("-")]
    return not any(f == "--append" or (not f.startswith("--") and "a" in f[1:]) for f in flags)


@dataclass(frozen=True)
class OverwriteScan:
    targets: list[Path]  # 덮어써질, 이미 있는 작업 폴더 안 파일
    ambiguous: bool  # 작업 폴더를 옮긴 뒤의 쓰기라 상대 경로가 어느 파일인지 알 수 없다(백업 대신 카드)


_CD_CMDS = frozenset({"cd", "pushd", "popd"})


def truncating_overwrites(command: str, root: Path, within: Path | None = None) -> OverwriteScan:
    """셸 명령이 내용을 비우거나 바꿀 작업 폴더 안의 이미 있는 파일(git 폴더의 미추적 파일 백업용).

    아는 형태만 본다: 리다이렉트 `>`(`>|`, `&>`, `>& 파일`, `2>` 포함), `tee`(-a·--append 없음), `cp`·`mv`의 도착 파일. `>>`, `sed -i`,
    `truncate`, `dd`, 변수·글롭·명령 치환이 든 대상, 모르는 명령은 잡지 않는다(지금과 같다). 명령 안에서 `cd`·`pushd`·`popd`로 작업 폴더를
    옮긴 뒤에 상대 경로로 쓰면 어느 파일인지 알 수 없으므로 대상을 정하지 않고 ambiguous로 알린다."""
    found = list(overwrite_targets(command, root, within))  # mv/cp 도착 파일
    tokens = _tokens(command)
    if tokens is None:
        return OverwriteScan(found, False)
    raw: list[str] = []
    stages: list[list[str]] = [[]]
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in _STAGE_OPS:
            stages.append([])
        elif tok in _REDIRECT_OUT:
            if i + 1 < len(tokens) and tokens[i + 1] not in _STAGE_OPS:
                if tok in _TRUNCATING_REDIRECTS:
                    raw.append(tokens[i + 1])
                i += 1
        elif tok == ">&":
            nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
            if nxt and not (nxt.isdigit() or nxt == "-") and nxt not in _STAGE_OPS:
                raw.append(nxt)  # `>& 파일`은 출력과 오류를 파일에 쓴다(`>&2`, `>&-`는 파일 설명자)
            i += 1
        elif tok in ("<", "<&", "<>"):
            i += 1
        elif tok.isdigit() and i + 1 < len(tokens) and tokens[i + 1] in (*_REDIRECT_OUT, ">&", "<"):
            pass
        elif tok and set(tok) <= set("();<>|&"):
            pass
        else:
            stages[-1].append(tok)
        i += 1
    # 폴더를 옮길 수 있는 낱말(cd·pushd·popd)이 어디에든 있으면(앞붙이·묶음·제어문 안 포함) 상대 경로가 어느 폴더 기준인지 알 수 없다
    moved_dir = any(t in _CD_CMDS for t in tokens)
    copies_or_moves = False
    for words in stages:
        while words and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]):
            words = words[1:]
        base = words[0].replace("\\", "/").rsplit("/", 1)[-1] if words else ""
        if any(w in ("-C", "-D") or w.startswith(("--directory", "--chdir")) for w in words) and any(
                w.replace("\\", "/").rsplit("/", 1)[-1] in ("cp", "mv", "tee") for w in words):
            return OverwriteScan([], True)  # `env -C 폴더 tee …`처럼 도구가 폴더를 옮겨 실행한다
        if base in ("cp", "mv") and any(not w.startswith(("-", "/")) for w in words[1:]):
            copies_or_moves = True  # 상대 경로 인자가 있는 복사·이동
        elif base == "tee" and _tee_truncates(words):
            raw += [w for w in words[1:] if not w.startswith("-")]
    relative_raw = any(name and not name.startswith(("/", "~")) and "$" not in name and not _GLOB.search(name) for name in raw)
    if moved_dir and (relative_raw or copies_or_moves):
        return OverwriteScan([], True)
    real_root = (within or root).resolve()  # 상대 경로는 root 기준, 잡는 범위는 within
    for name in raw:
        if not name or _GLOB.search(name) or name.startswith("~") or "$" in name:
            continue
        path = Path(name) if Path(name).is_absolute() else root / name
        try:
            resolved = path.resolve()
            resolved.relative_to(real_root)
        except (ValueError, OSError):
            continue
        if resolved.is_file():
            found.append(resolved)
    return OverwriteScan(list(dict.fromkeys(found)), False)


def shell_writes(command: str, root: Path) -> ShellWrites:
    """비git 폴더에서 셸 명령이 덮어쓸 기존 파일과, 해석하지 못한 부분이 있는지. 판별은 이 모듈 한 곳에 모은다."""
    found = list(overwrite_targets(command, root))  # mv/cp
    unparsed = bool(_UNPARSED.search(command))
    tokens = _tokens(command)
    if tokens is None:
        return ShellWrites(found, True)
    raw_targets: list[str] = []
    stage: list[str] = []
    i = 0
    stages: list[list[str]] = []
    while i < len(tokens):
        tok = tokens[i]
        if tok in _STAGE_OPS:
            stages.append(stage)
            stage = []
        elif tok in _REDIRECT_OUT:
            if i + 1 < len(tokens) and tokens[i + 1] not in _STAGE_OPS:
                raw_targets.append(tokens[i + 1])
                i += 1
        elif tok in (">&", "<", "<&", "<>"):
            i += 1  # 입력·파일 설명자 복제는 쓰기 대상이 아니다
        elif tok.isdigit() and i + 1 < len(tokens) and tokens[i + 1] in (*_REDIRECT_OUT, ">&", "<"):
            pass  # 2> 의 2
        elif tok and set(tok) <= set("();<>|&"):
            unparsed = True  # 모르는 기호 조합
        else:
            stage.append(tok)
        i += 1
    stages.append(stage)
    for words in stages:
        targets, unknown = _stage_targets(words)
        raw_targets += targets
        unparsed = unparsed or unknown
    real_root = root.resolve()
    for raw in raw_targets:
        if not raw or _GLOB.search(raw) or raw.startswith("~"):
            unparsed = unparsed or bool(_GLOB.search(raw or "")) or raw.startswith("~")
            continue
        path = Path(raw) if Path(raw).is_absolute() else root / raw
        try:
            resolved = path.resolve()
            resolved.relative_to(real_root)
        except (ValueError, OSError):
            continue  # 작업 폴더 밖(/dev/null 등)은 다른 경고가 본다
        if resolved.is_file():
            found.append(resolved)
    return ShellWrites(list(dict.fromkeys(found)), unparsed)
