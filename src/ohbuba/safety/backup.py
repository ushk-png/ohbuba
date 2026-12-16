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

from ohbuba.safety.paths import is_sensitive_path

MODES = ("warn_once", "confirm_each", "block")
MB = 1024 * 1024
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
        self.workspace = workspace
        self.session_dir = home / "backups" / session_id
        self.root = self.session_dir / workspace_hash(workspace)
        self.session_id = session_id
        self._done: set[str] = set()  # 이미 백업했거나 새로 만든 파일(첫 원본만 보존)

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
            self._note("backed_up", rel)
        elif status == "new":
            self._note("created", rel)
        else:
            self._note("skipped", rel, why)
        self._done.add(rel)
        return status

    def _manifest_path(self) -> Path:
        return self.session_dir / "manifest.json"

    def _load(self) -> dict:
        try:
            return json.loads(self._manifest_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"session": self.session_id, "workspaces": {}, "backed_up": [], "created": [], "skipped": []}

    def _note(self, kind: str, rel: str, why: str = "") -> None:
        data = self._load()
        h = workspace_hash(self.workspace)
        data["workspaces"][h] = self.workspace.as_posix()
        entry = {"workspace": h, "path": rel, "ts": time.time()}
        if why:
            entry["why"] = why
        data[kind].append(entry)
        _private_dir(self.session_dir)
        self._manifest_path().write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        if os.name != "nt":
            self._manifest_path().chmod(0o600)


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
        out.append({"session": d.name, "backed_up": len(data["backed_up"]), "created": len(data["created"]),
                    "skipped": len(data["skipped"])})
    return out


def restore(home: Path, session_id: str) -> str:
    """매니페스트의 원본으로 덮어쓴다. 새로 만든 파일은 목록만 보이고 지우지 않는다."""
    d = home / "backups" / session_id
    try:
        data = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return f"백업을 찾지 못했습니다: {session_id}"
    restored = []
    for e in data["backed_up"]:
        root = Path(data["workspaces"][e["workspace"]])
        src = d / e["workspace"] / e["path"]
        dest = root / e["path"]
        if src.is_file():
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
            restored.append(e["path"])
    lines = [f"복원한 파일 {len(restored)}개: " + (", ".join(restored) or "(없음)")]
    if data["created"]:
        lines.append("이 세션에서 새로 만든 파일(자동으로 지우지 않습니다. 필요하면 직접 지우세요): "
                     + ", ".join(e["path"] for e in data["created"]))
    if data["skipped"]:
        lines.append("백업하지 못해 복원할 수 없는 파일: " + ", ".join(e["path"] for e in data["skipped"]))
    return "\n".join(lines)


def cleanup(home: Path, days: int, *, now: float | None = None) -> list[str]:
    """days일이 지난 세션 백업을 지우고 지운 세션 목록을 돌려준다(호출한 쪽이 로그에 남긴다)."""
    base = home / "backups"
    removed: list[str] = []
    if not base.exists():
        return removed
    limit = (now if now is not None else time.time()) - days * 86400
    for d in sorted(base.iterdir()):
        if d.is_dir() and d.stat().st_mtime < limit:
            shutil.rmtree(d, ignore_errors=True)
            removed.append(d.name)
    return removed


# --- 셸 mv/cp 덮어쓰기 판별(단순하고 흔한 형태만) ------------------------------------
_SPLIT = re.compile(r"\s*(?:&&|;)\s*")
_COMPLEX = re.compile(r"[|<>`$(){}*?]")
MAX_WALK = 5000


def overwrite_targets(command: str, root: Path) -> list[Path]:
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
            f.resolve().relative_to(root.resolve())
        except ValueError:
            continue
        inside.append(f.resolve())
    return list(dict.fromkeys(inside))
