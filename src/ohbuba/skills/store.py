"""스킬 저장소: 초안, 승인(한 번에 바꿔 끼우기), 레지스트리(600), 버전, 되돌리기, 켜기·끄기, 휴지통.

모델의 파일 도구는 이 폴더들을 쓰지 못한다(safety.gate가 막는다). 여기의 코드만 쓴다."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from ohbuba.errors import ToolError
from ohbuba.skills import hints as hints_mod
from ohbuba.skills.meta import (
    DESC_MAX,
    NAME_RE,
    SkillMeta,
    parse,
    split_front,
    summary_problem,
    with_version,
)

REGISTRY_NAME = "registry.json"
SKILLS_DIR = "skills"
DRAFTS_DIR = "drafts"
TRASH_DIR = "skill_trash"
SKILL_FILE = "SKILL.md"
REF_DIR = "references"
VERSIONS_DIR = "versions"
JUNK_NAMES = ("thumbs.db", "desktop.ini")  # 운영체제가 만드는 파일: 스킬 내용으로 치지 않는다
FILE_MAX = 100 * 1024  # 초안 파일 하나
BODY_MAX = 20 * 1024  # 승인된 SKILL.md
REF_MAX = 20 * 1024
REF_COUNT = 5
DRAFTS_PER_TASK = 3
SIMILAR_MIN = 0.35


@dataclass(frozen=True)
class SkillSettings:
    enabled: bool = True
    tools_enabled: bool = True  # 사용자 결정(2-E): 처음부터 켜짐
    max_skills: int = 50
    max_loaded_per_conversation: int = 5
    propose_after_task: bool = True
    folder_skills: bool = False
    versions_kept: int = 5
    trash_days: int = 7
    max_tools: int = 0  # 한 번에 켜 둘 수 있는 사용자 도구(0=제한 없음, 사용자 결정)
    tool_output_max_kb: int = 64  # 사용자 도구 출력 한도
    tools_schedule_any: bool = True  # 예약에 지정한 사용자 도구는 schedule_ok가 없어도 쓴다(사용자 결정)
    tools_remote_any: bool = True  # 원격(Telegram·LAN 웹)에서 모든 사용자 도구를 쓰고 그 카드를 원격에서 승인한다(사용자 결정)
    summary_max_chars: int = 60  # 목록 한 줄(summary) 길이 상한
    find_threshold: int = 20  # 승인된 스킬이 이 개수를 넘으면 목록은 이름만, skill_find를 보인다
    import_dir: str = ""  # 스킬 이름만 적고 가져올 때 찾는 폴더(스킬 폴더들이 든 상위 폴더). 비면 작업 폴더의 skill-pack만 본다

    @classmethod
    def from_raw(cls, raw: dict[str, Any]) -> SkillSettings:
        block = raw.get("skills") if isinstance(raw.get("skills"), dict) else {}

        def flag(key: str, default: bool) -> bool:
            v = block.get(key, default)
            return v if isinstance(v, bool) else default

        def num(key: str, default: int, lo: int, hi: int) -> int:
            v = block.get(key, default)
            return v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else default

        return cls(flag("enabled", True), flag("tools_enabled", True), num("max_skills", 50, 1, 500),
                   num("max_loaded_per_conversation", 5, 1, 50), flag("propose_after_task", True),
                   flag("folder_skills", False), num("versions_kept", 5, 1, 50), num("trash_days", 7, 1, 365),
                   num("max_tools", 0, 0, 1000), num("tool_output_max_kb", 64, 1, 1024),
                   flag("tools_schedule_any", True), flag("tools_remote_any", True),
                   num("summary_max_chars", 60, 10, 200), num("find_threshold", 20, 0, 500),
                   block.get("import_dir") if isinstance(block.get("import_dir"), str) else "")


@dataclass
class Draft:
    id: str
    path: Path
    meta: dict[str, Any] = field(default_factory=dict)  # mode, name, created, source, source_hash, requested

    def files(self) -> dict[str, str]:
        return read_tree(self.path)


def _now_iso(clock: Callable[[], float]) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(clock()))


def private(path: Path) -> None:
    """600(폴더는 700). Windows는 권한 모델이 달라 건너뛴다."""
    if os.name == "nt":
        return
    try:
        path.chmod(0o700 if path.is_dir() else 0o600)
    except OSError:
        pass


def write_private_text(path: Path, text: str) -> None:
    """임시 파일(600)에 쓰고 바꿔 끼운다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(text.encode("utf-8"))
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
    private(path)


def safe_rel(rel: str) -> str:
    """초안 안의 상대 경로 검사: 절대 경로, `..`, 숨김 이름, 빈 조각을 거부한다."""
    text = str(rel).replace("\\", "/").strip()
    parts = text.split("/")
    if not text or text.startswith("/") or (len(text) > 1 and text[1] == ":") \
            or any(p in ("", ".", "..") or p.startswith(".") for p in parts):
        raise ToolError("초안 파일 경로가 올바르지 않음", f"`{rel}`: 폴더 밖이나 숨김 경로는 쓸 수 없습니다.",
                        "SKILL.md 또는 references/<이름>.md처럼 적으세요.")
    return "/".join(parts)


def read_tree(root: Path, *, skip: tuple[str, ...] = (VERSIONS_DIR,), hidden: bool = False) -> dict[str, str]:
    """폴더 안 파일(링크 제외)을 상대 경로 → 글자로. versions/는 뺀다. hidden=True면 숨김 파일도 넣는다(도구의 해시)."""
    out: dict[str, str] = {}
    if not root.is_dir():
        return out
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if rel.split("/")[0] in skip or path.is_symlink() or not path.is_file():
            continue
        if not hidden and (path.name.lower() in JUNK_NAMES or any(p.startswith(".") for p in rel.split("/"))):
            continue
        out[rel] = path.read_bytes().decode("utf-8", errors="replace")
    return out


def tree_hash(files: dict[str, str]) -> str:
    """정렬한 상대 경로와 내용으로 만든 해시. 어느 파일이든 바뀌면 달라진다."""
    h = hashlib.sha256()
    for rel in sorted(files):
        data = files[rel].encode("utf-8")
        h.update(rel.encode("utf-8") + b"\0" + str(len(data)).encode() + b"\0" + data + b"\0")
    return h.hexdigest()


def _has_link(root: Path) -> bool:
    return any(p.is_symlink() for p in [root, *root.rglob("*")]) if root.exists() else False


class SkillStore:
    """kind=skill 항목을 다룬다. 레지스트리 파일은 도구(kind=tool, skills.toolstore.ToolStore)와 함께 쓴다.

    도구 저장소는 이 클래스를 이어받아 아래 클래스 값과 훅(_clean_files, _parse_meta, _extra_problems, _stamp)만 바꾼다."""

    KIND = "skill"
    DIR = SKILLS_DIR
    MAIN = SKILL_FILE
    LABEL = "스킬"
    CMD = "/스킬"
    HIDDEN = False  # 해시에 숨김 파일을 넣는가(도구는 넣는다)

    def __init__(self, home: Path, settings: SkillSettings | None = None, *, log: Any = None,
                 clock: Callable[[], float] | None = None, builtin: frozenset[str] = frozenset()) -> None:
        self.home = Path(home)
        self.settings = settings or SkillSettings()
        self.log = log  # safety.approvallog.ApprovalLog (없으면 기록하지 않는다)
        self.clock = clock or time.time
        self.builtin = builtin
        self.notices: list[str] = []  # 사용자에게 알릴 말(해시 불일치 자동 끄기 등). 커널이 답에 붙인다

    # ------------------------------------------------------------ 경로
    @property
    def skills_dir(self) -> Path:
        return self.home / self.DIR

    @property
    def drafts_dir(self) -> Path:
        return self.home / DRAFTS_DIR

    @property
    def trash_dir(self) -> Path:
        return self.home / TRASH_DIR

    @property
    def registry_path(self) -> Path:
        return self.home / REGISTRY_NAME

    def active_dir(self, name: str) -> Path:
        return self.skills_dir / name

    # ------------------------------------------------------------ 레지스트리
    def registry(self) -> dict[str, Any]:
        try:
            data = json.loads(self.registry_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"version": 1, "items": []}
        except (OSError, ValueError):
            return {"version": 1, "items": [], "broken": True}
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            return {"version": 1, "items": [], "broken": True}
        data["items"] = [i for i in data["items"] if isinstance(i, dict) and isinstance(i.get("name"), str)]
        return data

    def _save_registry(self, data: dict[str, Any]) -> None:
        data = {k: v for k, v in data.items() if k != "broken"}
        write_private_text(self.registry_path, json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n")

    def entries(self, kind: str | None = None) -> list[dict[str, Any]]:
        kind = kind or self.KIND
        return sorted((i for i in self.registry()["items"] if i.get("kind") == kind), key=lambda i: i["name"])

    def entry(self, name: str, kind: str | None = None) -> dict[str, Any] | None:
        return next((i for i in self.entries(kind) if i["name"] == name), None)

    def _update_entry(self, name: str, fn: Callable[[dict[str, Any]], None], kind: str | None = None) -> dict[str, Any]:
        kind = kind or self.KIND
        data = self.registry()
        for item in data["items"]:
            if item.get("kind") == kind and item["name"] == name:
                fn(item)
                self._save_registry(data)
                return item
        raise self._missing(name)

    def _missing(self, name: str) -> ToolError:
        noun = f"{self.LABEL}이" if self.LABEL == "스킬" else f"{self.LABEL}가"
        return ToolError(f"{noun} 없음", f"`{name}`이라는 {noun} 없습니다.", f"{self.CMD} 로 목록을 보세요.")

    def _read(self, root: Path, *, skip: tuple[str, ...] = (VERSIONS_DIR,)) -> dict[str, str]:
        return read_tree(root, skip=skip, hidden=self.HIDDEN)

    def _log(self, action: str, name: str, version: Any, digest: str, result: str, channel: str = "") -> None:
        """승인 기록: 이름, 버전, 해시, 결과만 남긴다(본문은 남기지 않는다)."""
        if self.log is None:
            return
        try:
            self.log.write(tool=f"{self.KIND}.{action}", target=f"{name} v{version} {str(digest)[:12]}", tier="protected",
                           source="user" if action not in ("mismatch", "off_model") else "system", result=result,
                           channel=channel)
        except Exception:  # noqa: BLE001 - 기록 실패가 동작을 막지 않는다
            pass

    # ------------------------------------------------------------ 승인된 스킬 읽기
    def active_files(self, name: str) -> dict[str, str]:
        return self._read(self.active_dir(name))

    def approved_files(self, name: str) -> dict[str, str]:
        """승인한 그대로의 파일(사본의 해시가 맞을 때). 사본이 없거나 다르면 지금 파일."""
        item = self.entry(name) or {}
        copy = self.active_dir(name) / VERSIONS_DIR / str(item.get("version"))
        if copy.is_dir() and not _has_link(copy):
            files = self._read(copy, skip=())
            if tree_hash(files) == item.get("hash"):
                return files
        return self.active_files(name)

    def current_hash(self, name: str) -> str:
        return tree_hash(self.active_files(name))

    def verify(self, name: str, *, disable: bool = True) -> bool:
        """승인 때 해시와 지금 폴더의 해시가 같은가. 다르면 끄고 알린다."""
        item = self.entry(name)
        if item is None:
            return False
        folder = self.active_dir(name)
        ok = folder.is_dir() and not _has_link(folder) and self.current_hash(name) == item.get("hash")
        if not ok and disable and item.get("status") != "mismatch":
            def mark(i: dict[str, Any]) -> None:
                i["enabled"] = False
                i["status"] = "mismatch"
            self._update_entry(name, mark)
            self.notices.append(f"{self.LABEL} `{name}`이(가) 승인한 내용과 달라져 꺼 두었습니다. "
                                f"이 컴퓨터의 설정 화면에서 [다시 검토]하거나 {self.CMD} 되돌리기 로 이전 버전을 쓰세요.")
            self._log("mismatch", name, item.get("version"), item.get("hash", ""), "꺼짐")
        return ok

    def read_meta(self, name: str) -> SkillMeta | None:
        text = self.active_files(name).get(self.MAIN)
        if text is None:
            return None
        meta, _ = self._parse_meta(text, builtin=False)
        return meta

    def listed(self) -> list[tuple[dict[str, Any], SkillMeta]]:
        """켜져 있고 해시가 맞는 스킬(이름순). 프롬프트 목록이 쓴다."""
        out = []
        for item in self.entries():
            if not item.get("enabled"):
                continue
            if not self.verify(item["name"]):
                continue
            meta = self.read_meta(item["name"])
            if meta is not None:
                out.append((item, meta))
        return out

    def note_use(self, name: str) -> None:
        def bump(i: dict[str, Any]) -> None:
            i["use_count"] = int(i.get("use_count") or 0) + 1
            i["last_used"] = _now_iso(self.clock)
        try:
            self._update_entry(name, bump)
        except (ToolError, OSError):
            pass

    # ------------------------------------------------------------ 초안
    def drafts(self) -> list[Draft]:
        out = []
        if not self.drafts_dir.is_dir():
            return out
        for meta_path in sorted(self.drafts_dir.glob("*.meta.json")):
            draft = self.draft(meta_path.name[: -len(".meta.json")])
            if draft is not None and draft.meta.get("kind", "skill") == self.KIND:
                out.append(draft)
        return out

    def draft(self, draft_id: str) -> Draft | None:
        if not draft_id or not all(c.isalnum() or c == "-" for c in draft_id):
            return None
        path = self.drafts_dir / draft_id
        meta_path = self.drafts_dir / f"{draft_id}.meta.json"
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not path.is_dir() or path.is_symlink() or not isinstance(meta, dict):
            return None
        return Draft(draft_id, path, meta)

    def write_draft(self, files: dict[str, str], *, mode: str, requested: bool, source: str = "",
                    source_hash: str = "") -> Draft:
        """초안 하나를 새로 쓴다. 파일 종류·크기·경로를 여기서 검사한다(모델의 인자를 믿지 않는다)."""
        clean = self._clean_files(files)
        draft_id = time.strftime("%Y%m%d%H%M%S", time.gmtime(self.clock())) + "-" + secrets.token_hex(3)
        return self._store_draft(draft_id, clean, mode=mode, requested=requested, source=source, source_hash=source_hash)

    def _clean_files(self, files: dict[str, str]) -> dict[str, str]:
        """초안 파일의 종류·위치·크기 검사(스킬: SKILL.md와 references/*.md)."""
        clean: dict[str, str] = {}
        for rel, text in files.items():
            rel = safe_rel(rel)
            if not rel.endswith(".md"):
                raise ToolError("초안 파일 종류가 올바르지 않음", f"`{rel}`: 스킬 초안에는 .md 파일만 쓸 수 있습니다.",
                                "SKILL.md와 references/*.md만 쓰세요.")
            if rel != SKILL_FILE and not (rel.startswith(REF_DIR + "/") and rel.count("/") == 1):
                raise ToolError("초안 파일 위치가 올바르지 않음", f"`{rel}`: SKILL.md 또는 references/<이름>.md만 됩니다.",
                                "references 아래에 한 단계로만 두세요.")
            if not isinstance(text, str) or len(text.encode("utf-8")) > FILE_MAX:
                raise ToolError("초안 파일이 너무 큼", f"`{rel}`: 파일 하나는 100KB 이하여야 합니다.", "내용을 줄이세요.")
            clean[rel] = text
        if SKILL_FILE not in clean:
            raise ToolError("SKILL.md가 없음", "초안에는 SKILL.md가 있어야 합니다.", "content에 SKILL.md 전체를 넣으세요.")
        return clean

    def _store_draft(self, draft_id: str, clean: dict[str, str], *, mode: str, requested: bool, source: str,
                     source_hash: str) -> Draft:
        root = self.drafts_dir / draft_id
        root.mkdir(parents=True, exist_ok=False)
        private(self.drafts_dir)
        private(root)
        for rel, text in clean.items():
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(text.encode("utf-8"))
        meta, _ = self._parse_meta(clean[self.MAIN])
        info = {"kind": self.KIND, "mode": mode, "name": meta.name if meta else "", "created": _now_iso(self.clock),
                "requested": bool(requested), "source": source, "source_hash": source_hash}
        write_private_text(self.drafts_dir / f"{draft_id}.meta.json", json.dumps(info, ensure_ascii=False))
        return Draft(draft_id, root, info)

    def remove_draft(self, draft_id: str) -> None:
        draft = self.draft(draft_id)
        if draft is None:
            return
        shutil.rmtree(draft.path, ignore_errors=True)
        try:
            (self.drafts_dir / f"{draft_id}.meta.json").unlink()
        except OSError:
            pass

    def check(self, draft: Draft) -> dict[str, Any]:
        """코드 검사(검토 전에): 메타 형식, 크기, 개수, 이름 겹침, 새로 만들기·수정 구분. 문제가 있으면 승인할 수 없다."""
        files = draft.files()
        problems: list[str] = []
        if _has_link(draft.path):
            problems.append("초안 폴더에 링크가 있습니다")
        for f in sorted(draft.path.rglob("*")):  # 승인 단계에서도 실행 파일을 다시 본다
            rel = str(f.relative_to(draft.path)).replace("\\", "/")
            if f.is_file() and not f.is_symlink():
                why = self._file_problem(rel)
                if why:
                    problems.append(why)
                elif os.name != "nt" and f.stat().st_mode & 0o111:
                    problems.append(f"`{rel}`: 실행 권한이 있는 파일은 {self.LABEL}에 넣을 수 없습니다")
        text = files.get(self.MAIN, "")
        meta, meta_problems = self._parse_meta(text)
        problems += meta_problems
        problems += self._extra_problems(files, meta)
        name = meta.name if meta else ""
        existing = self.entry(name) if name else None
        mode = draft.meta.get("mode", "new")
        if mode == "edit" and existing is not None and self._keeps_auto_summary(draft, meta, name):
            missing = summary_problem(None, self.settings.summary_max_chars)  # F0-a: 예전 스킬의 다시 검토는 자동 요약 줄로
            problems = [p for p in problems if p != missing]
        if mode == "new" and existing is not None:
            problems.append(f"`{name}`은(는) 이미 있습니다. 같은 이름은 새로 만들 수 없고 수정으로만 고칩니다")
        if mode == "edit" and existing is None:
            problems.append(f"`{name}`이라는 {self.LABEL}{'이' if self.LABEL == '스킬' else '가'} 없어 수정할 수 없습니다")
        if mode == "new" and self._max_items() and self._item_count() >= self._max_items():  # 0이면 제한 없음
            problems.append(f"{self.LABEL}은(는) {self._max_items()}개까지입니다" if self.LABEL != "스킬"
                            else f"스킬은 {self._max_items()}개까지입니다")
        similar = []
        if meta is not None:
            for item in self.entries():
                if item["name"] == name:
                    continue
                other = self.read_meta(item["name"])
                if other is None:
                    continue
                score = hints_mod.overlap(self._similar_text(meta), self._similar_text(other))
                if score >= SIMILAR_MIN:
                    similar.append({"name": item["name"], "score": round(score, 2)})
        diff = ""
        previous = None
        if mode == "edit" and existing is not None:
            diff = tree_diff(self.approved_files(name), files)
            previous = self.read_meta(name)
        return {"meta": meta, "problems": problems, "files": files, "hints": self._hints(files),
                "similar": similar, "mode": mode, "diff": diff, "hash": tree_hash(files), "previous": previous}

    # ------------------------------------------------------------ 승인(한 번에 바꿔 끼우기)
    def approve(self, draft_id: str, *, channel: str = "local") -> dict[str, Any]:
        draft = self.draft(draft_id)
        if draft is None:
            raise ToolError("초안이 없음", "이미 처리했거나 지워진 초안입니다.", "목록을 새로 고치세요.")
        result = self.check(draft)
        if result["problems"]:
            raise ToolError("초안을 승인할 수 없음", "; ".join(result["problems"]), "모델에게 수정을 요청하세요.")
        meta: SkillMeta = result["meta"]
        name = meta.name
        old = self.entry(name)
        history = list(old.get("history") or []) if old else []
        version = max([int(h.get("version", 0)) for h in history] + [int(old.get("version", 0)) if old else 0]) + 1
        files = dict(result["files"])
        files = self._stamp(files, version)
        digest = tree_hash(files)
        now = _now_iso(self.clock)
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        private(self.skills_dir)
        target = self.active_dir(name)
        tmp = self.skills_dir / f".{name}.new-{secrets.token_hex(3)}"
        backup = self.skills_dir / f".{name}.old-{secrets.token_hex(3)}"
        try:
            _write_files(tmp, files)
            if old is not None and target.is_dir():  # 이전 버전들과 지금 버전을 versions/로
                prev = target / VERSIONS_DIR
                if prev.is_dir():
                    shutil.copytree(prev, tmp / VERSIONS_DIR, symlinks=True)
                current = self._read(target)
                kept = tmp / VERSIONS_DIR / str(old.get("version"))
                if tree_hash(current) != old.get("hash"):  # 승인 뒤 바뀐 파일은 보관하지 않고, 승인 때 사본이 맞으면 그것을 보관한다
                    current = self._read(kept, skip=()) if kept.is_dir() else {}
                if current and tree_hash(current) == old.get("hash"):
                    shutil.rmtree(kept, ignore_errors=True)
                    _write_files(kept, current)
                    history = [h for h in history if h.get("version") != old.get("version")]
                    history.append({"version": old.get("version"), "hash": old.get("hash"),
                                    "approved_at": old.get("approved_at")})
                else:
                    shutil.rmtree(kept, ignore_errors=True)
            history = self._trim_versions(tmp, history)
            _write_files(tmp / VERSIONS_DIR / str(version), files)  # 승인한 그대로의 사본(다시 검토의 차이, 바뀐 뒤 되돌리기에 쓴다)
            data = self.registry()
            items = [i for i in data["items"] if not (i.get("kind") == self.KIND and i["name"] == name)]
            entry = {"name": name, "kind": self.KIND, "version": version, "hash": digest, "approved_at": now,
                     "enabled": True, "status": "ok", "scope": "user", "history": history,
                     "use_count": int(old.get("use_count") or 0) if old else 0,
                     "last_used": old.get("last_used", "") if old else ""}
            if draft.meta.get("source"):
                entry["source_hash"] = draft.meta.get("source_hash", "")
            entry.update(self._entry_extra(draft, result, old))
            items.append(entry)
            if target.exists():
                os.replace(target, backup)
            os.replace(tmp, target)
            try:
                self._save_registry({**data, "items": items})
            except OSError:
                shutil.rmtree(target, ignore_errors=True)
                if backup.exists():
                    os.replace(backup, target)
                raise
        except OSError as exc:
            shutil.rmtree(tmp, ignore_errors=True)
            if backup.exists() and not target.exists():
                os.replace(backup, target)
            self._log("approve", name, version, digest, "실패")
            raise ToolError(f"{self.LABEL}을(를) 활성화하지 못함" if self.LABEL != "스킬" else "스킬을 활성화하지 못함", type(exc).__name__, "이전 상태는 그대로입니다. 다시 시도하세요.") from exc
        shutil.rmtree(backup, ignore_errors=True)
        self.remove_draft(draft_id)
        self._log("approve" if old is None else "edit", name, version, digest, "승인", channel)
        self._hash_changed(name)
        return entry

    def _trim_versions(self, folder: Path, history: list[dict[str, Any]]) -> list[dict[str, Any]]:
        keep = self.settings.versions_kept
        history = sorted(history, key=lambda h: int(h.get("version") or 0))
        while len(history) > keep:
            gone = history.pop(0)
            shutil.rmtree(folder / VERSIONS_DIR / str(gone.get("version")), ignore_errors=True)
        return history

    def reject(self, draft_id: str, *, channel: str = "local") -> None:
        draft = self.draft(draft_id)
        if draft is not None:
            self._log("reject", draft.meta.get("name", "?"), "-", tree_hash(draft.files()), "거절", channel)
        self.remove_draft(draft_id)

    # ------------------------------------------------------------ 되돌리기, 켜기·끄기, 삭제
    def rollback(self, name: str, version: int | None = None, *, channel: str = "local") -> dict[str, Any]:
        item = self.entry(name)
        if item is None:
            raise self._missing(name)
        history = sorted(item.get("history") or [], key=lambda h: int(h.get("version") or 0))
        candidates = list(history)
        if item.get("status") == "mismatch":  # 바뀐 스킬: 승인한 그대로의 사본으로 되돌릴 수 있다(기본값)
            candidates.append({"version": item.get("version"), "hash": item.get("hash"),
                               "approved_at": item.get("approved_at")})
        if not candidates:
            raise ToolError("되돌릴 버전이 없음", f"`{name}`에는 보관된 이전 버전이 없습니다.", "")
        pick = candidates[-1] if version is None else next((h for h in candidates if h.get("version") == version), None)
        if pick is None:
            raise ToolError("그 버전이 없음", f"보관된 버전: {', '.join(str(h['version']) for h in candidates)}", "")
        target = self.active_dir(name)
        source = target / VERSIONS_DIR / str(pick["version"])
        files = self._read(source, skip=()) if source.is_dir() and not _has_link(source) else {}
        if tree_hash(files) != pick.get("hash"):  # 되돌릴 때도 해시를 다시 대조한다
            self._log("rollback", name, pick["version"], pick.get("hash", ""), "해시 불일치")
            raise ToolError("이전 버전이 승인한 내용과 다름", f"v{pick['version']}의 내용이 보관할 때와 다릅니다.",
                            "되돌리지 않았습니다. 그 버전은 쓰지 마세요.")
        tmp = self.skills_dir / f".{name}.new-{secrets.token_hex(3)}"
        backup = self.skills_dir / f".{name}.old-{secrets.token_hex(3)}"
        try:
            _write_files(tmp, files)
            shutil.copytree(target / VERSIONS_DIR, tmp / VERSIONS_DIR, symlinks=True)
            current = self._read(target)
            rest = [h for h in history if h.get("version") != pick["version"]]
            if pick["version"] != item["version"]:  # 지금 버전도 보관(바뀌었으면 승인 때 사본이 맞을 때만)
                kept = tmp / VERSIONS_DIR / str(item["version"])
                if tree_hash(current) != item.get("hash"):
                    current = self._read(kept, skip=()) if kept.is_dir() else {}
                shutil.rmtree(kept, ignore_errors=True)
                if current and tree_hash(current) == item.get("hash"):
                    _write_files(kept, current)
                    rest.append({"version": item["version"], "hash": item["hash"], "approved_at": item.get("approved_at")})
            rest = self._trim_versions(tmp, rest)
            data = self.registry()
            for i in data["items"]:
                if i.get("kind") == self.KIND and i["name"] == name:
                    i.update(version=pick["version"], hash=pick["hash"], approved_at=pick.get("approved_at"),
                             history=rest, enabled=True, status="ok")
                    new_item = dict(i)
            os.replace(target, backup)
            os.replace(tmp, target)
            try:
                self._save_registry(data)
            except OSError:
                shutil.rmtree(target, ignore_errors=True)
                os.replace(backup, target)
                raise
        except OSError as exc:
            shutil.rmtree(tmp, ignore_errors=True)
            if backup.exists() and not target.exists():
                os.replace(backup, target)
            raise ToolError("되돌리지 못함", type(exc).__name__, "이전 상태는 그대로입니다.") from exc
        shutil.rmtree(backup, ignore_errors=True)
        self._log("rollback", name, pick["version"], pick["hash"], "되돌림", channel)
        self._hash_changed(name)
        return new_item

    def set_enabled(self, name: str, enabled: bool, *, by: str = "user", channel: str = "local") -> dict[str, Any]:
        """켜기는 사용자만(by=user), 끄기는 모델도 된다. 켤 때 해시를 대조한다."""
        if enabled and by != "user":
            raise ToolError(f"{self.LABEL}을(를) 켤 수 없음" if self.LABEL != "스킬" else "스킬을 켤 수 없음",
                            f"{self.LABEL} 켜기는 사용자가 직접 해야 합니다.", f"사용자에게 {self.CMD} 켜기 를 안내하세요.")
        item = self.entry(name)
        if item is None:
            raise self._missing(name)
        if enabled and (item.get("status") == "mismatch" or self.current_hash(name) != item.get("hash")):
            raise ToolError("승인 내용과 달라 켤 수 없음", f"`{name}`의 내용이 승인 때와 다릅니다.",
                            f"설정 화면에서 [다시 검토]하거나 {self.CMD} 되돌리기 를 쓰세요.")

        def mark(i: dict[str, Any]) -> None:
            i["enabled"] = enabled
        got = self._update_entry(name, mark)
        self._log("on" if enabled else ("off" if by == "user" else "off_model"), name, item.get("version"),
                  item.get("hash", ""), "켬" if enabled else "끔", channel)
        return got

    def delete(self, name: str, *, channel: str = "local") -> None:
        item = self.entry(name)
        if item is None:
            raise self._missing(name)
        self.trash_dir.mkdir(parents=True, exist_ok=True)
        private(self.trash_dir)
        stamp = time.strftime("%Y%m%d%H%M%S", time.gmtime(self.clock()))
        dest = self.trash_dir / f"{name}.{stamp}-{secrets.token_hex(2)}"
        if self.active_dir(name).exists():
            os.replace(self.active_dir(name), dest)
        else:
            dest.mkdir()
        write_private_text(dest.with_name(dest.name + ".json"), json.dumps(item, ensure_ascii=False))
        data = self.registry()
        data["items"] = [i for i in data["items"] if not (i.get("kind") == self.KIND and i["name"] == name)]
        self._save_registry(data)
        self._hash_changed(name)
        self._log("delete", name, item.get("version"), item.get("hash", ""), "휴지통", channel)

    def purge_trash(self) -> int:
        """보관 일수가 지난 휴지통 항목을 지운다."""
        if not self.trash_dir.is_dir():
            return 0
        limit = self.clock() - self.settings.trash_days * 86400
        gone = 0
        for path in list(self.trash_dir.iterdir()):
            try:
                if path.stat().st_mtime < limit:
                    shutil.rmtree(path) if path.is_dir() and not path.is_symlink() else path.unlink()
                    gone += 1
            except OSError:
                continue
        return gone

    # ------------------------------------------------------------ 종류별 훅(도구 저장소가 바꾼다)
    def _max_items(self) -> int:
        return self.settings.max_skills

    def _item_count(self) -> int:
        return len(self.entries())

    def _parse_meta(self, text: str, *, builtin: bool = True) -> tuple[Any, list[str]]:
        return parse(text, self.builtin if builtin else frozenset(), self.settings.summary_max_chars)

    def _file_problem(self, rel: str) -> str | None:
        return None if rel.endswith(".md") else f"`{rel}`: 스킬에는 .md 파일만 넣을 수 있습니다"

    def _extra_problems(self, files: dict[str, str], meta: Any) -> list[str]:
        problems = []
        if len(files.get(SKILL_FILE, "").encode("utf-8")) > BODY_MAX:
            problems.append("SKILL.md는 20KB 이하여야 합니다")
        refs = {r: t for r, t in files.items() if r != SKILL_FILE}
        if len(refs) > REF_COUNT:
            problems.append(f"참고 파일은 {REF_COUNT}개까지입니다")
        for rel, body in refs.items():
            if len(body.encode("utf-8")) > REF_MAX:
                problems.append(f"{rel}은(는) 20KB 이하여야 합니다")
        return problems

    def _similar_text(self, meta: Any) -> str:
        return meta.description + " " + meta.body[:2000]

    def _hints(self, files: dict[str, str]) -> list[Any]:
        return hints_mod.scan(files)

    def _stamp(self, files: dict[str, str], version: int) -> dict[str, str]:
        out = dict(files)
        out[SKILL_FILE] = with_version(out[SKILL_FILE], version)
        return out

    def _entry_extra(self, draft: Draft, checked: dict[str, Any], old: dict[str, Any] | None) -> dict[str, Any]:
        return {}

    def _hash_changed(self, name: str) -> None:
        """승인·되돌리기·삭제로 그 항목의 승인 해시가 바뀌었다(도구는 허용 규칙을 무효로 한다)."""

    def _keeps_auto_summary(self, draft: Draft, meta: Any, name: str) -> bool:
        """F0-a: [다시 검토] 초안이고, 승인했던 버전에도 지금 파일에도 summary가 없는 예전 스킬인가.

        그러면 summary를 새로 요구하지 않고 자동 요약 줄(description 앞부분)을 쓰는 상태 그대로 검토한다.
        새로 만들기, 모델이 쓴 수정 초안, 승인 때 summary가 있던 스킬은 지금처럼 summary를 요구한다."""
        if self.LABEL != "스킬" or not draft.meta.get("rereview") or meta is None or meta.summary:
            return False
        approved = self.approved_files(name).get(self.MAIN)
        if approved is None:
            return False
        before, _ = parse(approved, frozenset(), self.settings.summary_max_chars)
        return before is not None and not before.summary

    def rereview_draft(self, name: str) -> Draft:
        """승인 뒤 바뀐 스킬의 지금 파일을 초안으로 만든다. 검토 카드에서 승인하면 새 버전으로 다시 켜진다."""
        item = self.entry(name)
        if item is None:
            raise self._missing(name)
        target = self.active_dir(name)
        if _has_link(target):
            raise ToolError(f"링크가 든 {self.LABEL}", f"{self.LABEL} 폴더에 링크가 있어 검토하지 않습니다.", "링크를 지우거나 이전 버전으로 되돌리세요.")
        files = self._read(target)
        draft = self.write_draft(files, mode="edit", requested=True, source="승인 뒤 바뀐 파일", source_hash=tree_hash(files))
        draft.meta["rereview"] = True  # 사용자가 연 [다시 검토]라는 표시(초안 폴더는 모델이 쓸 수 없는 보호 폴더)
        write_private_text(self.drafts_dir / f"{draft.id}.meta.json", json.dumps(draft.meta, ensure_ascii=False))
        return draft

    # ------------------------------------------------------------ 가져오기
    def _resolve_import(self, text: str, cwd: Path | None) -> Path:
        """경로를 풀어 낸다. 이름만 적었으면(스킬 이름 형식) 가져올 폴더들에서 그 이름의 스킬 폴더를 찾는다."""
        if NAME_RE.match(text) and not (Path(os.path.expanduser(text)).is_absolute()):
            base = cwd or Path.cwd()
            roots = [Path(os.path.expanduser(self.settings.import_dir))] if self.settings.import_dir.strip() else []
            roots += [base / "skill-pack", base]
            for root in roots:
                if (root / text / SKILL_FILE).is_file():
                    return root / text
            where = ", ".join(_short(r) for r in roots)
            raise ToolError("그 이름의 스킬 폴더가 없음", f"`{text}` 폴더(SKILL.md가 든)를 찾지 못했습니다. 찾은 곳: {where}.",
                            "설정 `skills.import_dir`에 스킬 폴더들이 든 폴더를 적거나, 경로로 가져오세요.")
        path = Path(os.path.expanduser(text))
        if not path.is_absolute():
            path = (cwd or Path.cwd()) / path
        return path

    def import_path(self, raw: str, *, cwd: Path | None = None) -> Draft:
        """사용자가 입력한 로컬 경로(또는 스킬 이름)의 SKILL.md 폴더를 초안으로 가져온다. URL은 받지 않는다."""
        text = raw.strip().strip('"').strip("'")
        if "://" in text:
            raise ToolError("주소에서는 가져오지 않음", "스킬은 이 컴퓨터의 로컬 경로에서만 가져옵니다.", "파일을 내려받아 경로를 적으세요.")
        path = self._resolve_import(text, cwd)
        if path.is_file():
            if path.name != SKILL_FILE:
                raise ToolError("SKILL.md가 아님", "SKILL.md 파일이나 그 파일이 든 폴더를 적으세요.", "")
            folder = path.parent
        else:
            folder = path
        if not (folder / SKILL_FILE).is_file():
            raise ToolError("가져올 SKILL.md가 없음", f"{_short(folder)}에 SKILL.md가 없습니다.", "경로를 확인하세요.")
        extra = sorted(str(f.relative_to(folder)).replace("\\", "/") for f in folder.rglob("*")
                       if (f.is_file() or f.is_symlink()) and not any(part.startswith(".") for part in f.relative_to(folder).parts)
                       and not (f.name == SKILL_FILE and f.parent == folder) and not _left_out(f)
                       and not (f.parent == folder / REF_DIR and f.suffix == ".md" and not f.is_symlink()))
        if extra:  # 실행 파일이나 다른 파일이 든 폴더는 가져오지 않는다(스킬은 .md만)
            raise ToolError("스킬에 넣을 수 없는 파일이 있음", "스킬은 SKILL.md와 references/*.md만 담습니다: " + ", ".join(extra[:5]),
                            "그 파일을 뺀 폴더를 가져오세요. 스크립트는 나중에 사용자 도구로 따로 만듭니다.")
        files: dict[str, str] = {SKILL_FILE: (folder / SKILL_FILE).read_text(encoding="utf-8")}
        refs = folder / REF_DIR
        if refs.is_dir():
            for ref in sorted(refs.glob("*.md")):
                if ref.is_file() and not ref.is_symlink():
                    files[f"{REF_DIR}/{ref.name}"] = ref.read_text(encoding="utf-8")
        source_hash = tree_hash(files)
        files[SKILL_FILE], adjusted = _fill_meta(files[SKILL_FILE], self.settings.summary_max_chars)
        meta, _ = parse(files[SKILL_FILE], self.builtin)
        mode = "edit" if meta is not None and self.entry(meta.name) is not None else "new"
        draft = self.write_draft(files, mode=mode, requested=True, source=_short(folder), source_hash=source_hash)
        if adjusted:  # 검토 카드가 무엇을 채웠는지 보인다
            draft.meta["adjusted"] = adjusted
            write_private_text(self.drafts_dir / f"{draft.id}.meta.json", json.dumps(draft.meta, ensure_ascii=False))
        return draft


def _left_out(path: Path) -> bool:
    """가져올 때 두고 오는 파일: 라이선스 고지와 운영체제가 만든 파일."""
    if path.name.lower() in JUNK_NAMES:
        return True
    return path.stem.upper() in ("LICENSE", "LICENCE", "NOTICE") and path.suffix.lower() in ("", ".txt", ".md")


def _fill_meta(text: str, summary_max: int) -> tuple[str, list[str]]:
    """가져온 SKILL.md의 길거나 빠진 description·summary를 채운다. (새 글, 채운 것). 긴 설명 원문은 본문에 남긴다."""
    data, body, _ = split_front(text)
    if data is None:
        return text, []
    notes: list[str] = []
    desc = data.get("description")
    if not isinstance(desc, str) or not desc.strip():
        desc = next((x.strip() for x in body.splitlines() if x.strip() and not x.lstrip().startswith("#")), "")
        if desc:
            data["description"] = desc = desc[:DESC_MAX]
            notes.append("description을 본문 첫 줄로 채움")
    elif len(desc) > DESC_MAX:
        body = f"{body.rstrip()}\n\n## 원래 설명\n{desc.strip()}\n"
        data["description"] = desc = " ".join(desc.split())[:DESC_MAX]
        notes.append(f"description을 {DESC_MAX}자로 줄임(원문은 본문 끝)")
    if summary_problem(data.get("summary"), summary_max) and isinstance(desc, str) and desc.strip():
        data["summary"] = " ".join(desc.split())[:summary_max].strip()
        notes.append("summary(목록 한 줄)를 description에서 만듦")
    if not notes:
        return text, []
    head = yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=10_000)
    return f"---\n{head}---\n{body}", notes


def _short(path: Path) -> str:
    text = str(path)
    home = str(Path.home())
    return "~" + text[len(home):] if text.startswith(home) else text


def _write_files(root: Path, files: dict[str, str]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    private(root)
    for rel, text in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text.encode("utf-8"))
        private(target)


def tree_diff(old: dict[str, str], new: dict[str, str], limit: int = 400) -> str:
    """수정 카드에 먼저 보여 줄 차이(줄 단위)."""
    import difflib

    out: list[str] = []
    for rel in sorted(set(old) | set(new)):
        a = old.get(rel, "").splitlines()
        b = new.get(rel, "").splitlines()
        if a == b:
            continue
        out.extend(difflib.unified_diff(a, b, fromfile=f"이전/{rel}", tofile=f"새/{rel}", lineterm=""))
    if len(out) > limit:
        out = out[:limit] + [f"… {len(out) - limit}줄 더"]
    return "\n".join(out)
