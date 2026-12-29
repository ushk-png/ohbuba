"""git 폴더에서 읽기 전용이 아닌 셸 명령 전에, 명령 모양과 상관없이 커밋 안 된 파일을 백업한다.

대상: 마지막 커밋과 다른 추적 파일, 추적하지 않는 파일, 무시된 파일. 설치·캐시 폴더는 뺀다. 크기 상한은 기존 백업
설정(파일 하나 `backup_max_file_mb`, 합계 `backup_max_session_mb`)을 쓴다. 카드는 띄우지 않는다. 백업하지 못한 파일은
대화에서 한 번만 알리고, 명령 뒤에 지워지거나 바뀐 파일이 있으면 그 파일만 담은 복원 번호를 따로 만들어 알려 준다.
"""

from __future__ import annotations

import filecmp
import os
from dataclasses import dataclass, field
from pathlib import Path

from ohbuba.gitutil import GitRunner
from ohbuba.safety.backup import MAX_WALK, MB, BackupConfig, BackupStore, looks_secret
from ohbuba.safety.unrecoverable import _CACHE_DIRS, INSTALL_DIRS

_SKIP_DIRS = _CACHE_DIRS | INSTALL_DIRS | {".git"}
_MAX_VERSIONS = 99
_SHOWN = 5


@dataclass
class _Kept:
    rel: str
    path: Path
    copy: Path  # 백업해 둔 명령 전 내용
    stamp: tuple[int, int, int]  # (크기, 수정 시각, 파일 번호). 이름만 바꾸면 그대로다


@dataclass
class ShellSnapshot:
    """대화 하나의 값."""

    seen: dict[str, tuple[tuple[int, int, int], str]] = field(default_factory=dict)  # 파일 → (stamp, 담은 번호)
    told: set[str] = field(default_factory=set)  # 이미 알린 "백업하지 못함"
    pending: list[_Kept] = field(default_factory=list)  # 이번 명령 전에 담은 것
    home: Path = Path()
    base: str = ""
    root: Path = Path()

    def take(self, base: BackupStore, git: GitRunner, root: Path) -> list[str]:
        """명령 전에 부른다. 알릴 말(처음 보는 것만)을 돌려준다."""
        self.home, self.base, self.root = base.home, base.session_id, root.resolve()
        self.pending = []
        files, problem = _uncommitted(git, self.root, self.home)
        missed: dict[str, list[str]] = {}  # 이유 → 파일
        used = sum(p.stat().st_size for d in (self.home / "backups").glob(f"{self.base}-shell*")
                   for p in d.rglob("*") if p.is_file())
        added: dict[str, list[str]] = {}  # 번호 → 새로 담은 파일
        slots: dict[str, BackupStore] = {}
        for path in files:
            rel = path.relative_to(self.root).as_posix()
            try:
                info = path.stat()
                stamp = _stamp(info)
                last = self.seen.get(rel)
                if last is not None and last[0] == stamp:
                    copy = BackupStore(self.home, last[1], self.root, base.cfg).root / rel
                    if copy.is_file():
                        self.pending.append(_Kept(rel, path, copy, stamp))
                        continue
                if looks_secret(rel):
                    missed.setdefault("비밀값일 수 있음", []).append(rel)
                    continue
                if info.st_size > base.cfg.max_file_mb * MB:
                    missed.setdefault(f"파일이 {base.cfg.max_file_mb}MB를 넘음", []).append(rel)
                    continue
                for number in range(1, _MAX_VERSIONS + 1):
                    sid = f"{self.base}-shell" + ("" if number == 1 else f"-{number}")
                    slot = slots.setdefault(sid, BackupStore(self.home, sid, self.root, base.cfg))
                    copy = slot.root / rel
                    if copy.is_file() and not filecmp.cmp(copy, path, shallow=False):
                        continue
                    if not copy.is_file():
                        if used + info.st_size > base.cfg.max_session_mb * MB:
                            missed.setdefault(f"백업 합계가 {base.cfg.max_session_mb}MB를 넘음", []).append(rel)
                            break
                        slot.keep(path, rel)
                        used += info.st_size
                        added.setdefault(sid, []).append(rel)
                    self.seen[rel] = (stamp, sid)
                    self.pending.append(_Kept(rel, path, copy, stamp))
                    break
                else:
                    missed.setdefault("같은 파일의 백업이 너무 많음", []).append(rel)
            except OSError:
                missed.setdefault("읽거나 쓰지 못함", []).append(rel)
        for sid, rels in added.items():
            slots[sid].record(rels, mark_secrets=False)
        messages = []
        if problem and problem not in self.told:
            self.told.add(problem)
            messages.append(problem)
        for why, rels in missed.items():
            new = [r for r in rels if r not in self.told]
            if new:
                self.told.update(new)
                messages.append(f"{_names(new)}은(는) {why}: 셸 명령이 지우거나 바꾸면 되돌릴 수 없습니다.")
        return messages

    def lost(self, git: GitRunner, skip: set[str]) -> str:
        """명령 뒤에 부른다. 지워지거나 바뀐 파일만 새 번호에 담고 알릴 한 줄을 돌려준다(없으면 빈 문자열)."""
        kept, self.pending = self.pending, []
        gone = [item for item in kept if item.rel not in skip and _content_lost(item)]
        if any(not item.path.exists() for item in gone):  # 이름만 바꾼 것은 잃은 것이 아니다
            moved = set()
            for path in _uncommitted(git, self.root, self.home)[0]:
                try:
                    moved.add(_stamp(path.stat()))
                except OSError:
                    pass
            gone = [item for item in gone if item.path.exists() or item.stamp not in moved]
        if not gone:
            return ""
        number = 1
        while (self.home / "backups" / f"{self.base}-lost-{number}").exists():
            number += 1
        store = BackupStore(self.home, f"{self.base}-lost-{number}", self.root, BackupConfig())
        for item in gone:
            store.keep(item.copy, item.rel)
        store.record([item.rel for item in gone])
        return (f"셸 명령 뒤 커밋 안 한 파일 {len(gone)}개가 지워지거나 바뀌었습니다({_names([i.rel for i in gone])}). "
                f"명령 전 내용으로 되돌리려면 이 컴퓨터에서 `/백업 복원 {store.session_id}`를 쓰세요.")


def _stamp(info: os.stat_result) -> tuple[int, int, int]:
    return info.st_size, info.st_mtime_ns, info.st_ino


def _content_lost(item: _Kept) -> bool:
    """명령 전 내용이 사라졌는가. 그대로이거나 뒤에 이어 쓴 것은 잃은 것이 아니다."""
    try:
        if _stamp(item.path.stat()) == item.stamp:
            return False
        with item.copy.open("rb") as before, item.path.open("rb") as now:
            while chunk := before.read(MB):
                if now.read(len(chunk)) != chunk:
                    return True
        return False
    except OSError:
        return True


def _names(rels: list[str]) -> str:
    more = f" 외 {len(rels) - _SHOWN}개" if len(rels) > _SHOWN else ""
    return ", ".join(f"`{r}`" for r in rels[:_SHOWN]) + more


def _uncommitted(git: GitRunner, root: Path, home: Path) -> tuple[list[Path], str]:
    """커밋 안 된 파일. 고친 추적 파일, 추적 안 하는 파일, 무시된 파일 순서로 MAX_WALK개까지."""
    changed = git.run(["diff", "--name-only", "--relative", "-z", "HEAD"], root)
    if changed.rc != 0:  # 첫 커밋 전
        changed = git.run(["ls-files", "-z", "--cached", "--modified"], root)
    others = ["ls-files", "-z", "--others", "--exclude-standard", "--directory"]
    plain = git.run(others, root)
    ignored = git.run([*others, "--ignored"], root)
    if changed.rc != 0 or plain.rc != 0 or ignored.rc != 0:
        return [], "git에서 커밋 안 한 파일 목록을 얻지 못해 셸 명령 전 백업을 하지 못했습니다."
    skip_home = home.resolve()
    found: dict[Path, None] = {}

    def add(path: Path) -> bool:
        if path.is_file() and not path.is_symlink() and path.suffix != ".pyc" and not path.is_relative_to(skip_home):
            found[path] = None
        return len(found) <= MAX_WALK

    for name in changed.out.split("\0"):
        if name and not add(root / name):
            break
    for name in [*plain.out.split("\0"), *ignored.out.split("\0")]:
        if not name or len(found) > MAX_WALK:
            continue
        parts = Path(name).parts
        if _SKIP_DIRS.intersection(parts if name.endswith("/") else parts[:-1]) or parts[:2] == (".ohbuba", "worktrees"):
            continue
        if not name.endswith("/"):
            add(root / name)
            continue
        for top, dirs, names in os.walk(root / name):
            here = Path(top)
            dirs[:] = [d for d in dirs if d not in _SKIP_DIRS and not (d == "worktrees" and here.name == ".ohbuba")]
            if not all(add(here / n) for n in names):
                break
    if len(found) > MAX_WALK:
        return list(found)[:MAX_WALK], f"커밋 안 한 파일이 {MAX_WALK}개를 넘어 일부는 셸 명령 전에 백업하지 못했습니다."
    return list(found), ""
