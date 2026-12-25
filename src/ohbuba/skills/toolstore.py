"""사용자 도구 저장소(2-E 도구). 스킬 저장소를 이어받아 종류별 훅만 바꾼다.

- 폴더: `~/.ohbuba/tools/<이름>/`(tool.yaml과 실행 파일). 레지스트리·초안·휴지통·버전 보관은 스킬과 같다.
- 해시는 도구 폴더 전체(숨김 파일 포함, 바이트 그대로)다. 어느 파일이든 바뀌면 달라지고, 다음 호출에서 꺼진다.
- 승인·되돌리기·삭제로 해시가 바뀌면 `on_hash_change(name)`을 부른다(그 도구의 허용 규칙을 모두 지운다)."""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ohbuba.errors import ToolError
from ohbuba.skills import hints as hints_mod
from ohbuba.skills import toolrisk
from ohbuba.skills.store import (
    FILE_MAX,
    VERSIONS_DIR,
    Draft,
    SkillStore,
    _has_link,
    _short,
    safe_rel,
    tree_hash,
)
from ohbuba.skills.toolmeta import TOOL_DIR, TOOL_FILE, ToolMeta, parse

TOOLS_DIR = "tools"
EXTENSIONS = (".yaml", ".py", ".js", ".sh", ".md")
FILE_COUNT = 20
BINARY_MARK = "\x00binary sha256 "
READ_CHECK_TEXT = "코드는 실제로 검사하지 않습니다. 읽기로 표시해도 다른 일을 할 수 있습니다"
REMAINING_RISKS = (
    "샌드박스가 없어 승인한 도구는 사용자 권한으로 파일을 읽고 쓰고 네트워크로 보낼 수 있다. 설정 폴더·인증 파일 접근도 막지 못한다. "
    "힌트는 완전하지 않아 우회될 수 있다.",
    "사용자가 내용을 읽지 않고 승인하면 막을 수 있는 장치는 없다.",
    "도구가 쓰는 외부 패키지·서비스가 승인 뒤에 바뀔 수 있다(해시는 도구 폴더 파일만 본다).",
)
ENABLE_WARNING = "도구는 사용자 계정 권한으로 코드를 실행하며 샌드박스가 없어 파일·네트워크를 실제로 막지 못합니다"
NO_SANDBOX = "샌드박스 없음: 승인한 도구는 사용자 계정 권한으로 실행됩니다."
NEW_CONVERSATION = "도구 목록은 대화를 시작할 때 고정됩니다. 이번 대화에서 쓰려면 새 대화를 여세요."
WRITING_GUIDE = (
    "도구 초안 작성 가이드: tool.yaml에 ① description: 언제 쓰는지 ② not_for: 언제 쓰지 말아야 하는지(필수) "
    "③ parameters: 필요한 입력(경로 인자는 kind: path와 access: read|write|delete 필수) "
    "④ 파일 쓰기·삭제·네트워크 같은 부작용(description에 적고 risk를 정한다) ⑤ 실패하면 무엇을 돌려주는지(종료 코드와 출력)를 적는다. "
    "command는 쉘 문자열이 아니라 목록이다(예: [python, \"{tool_dir}/main.py\", \"{path}\"]). "
    "파일은 tool.yaml과 .py/.js/.sh/.md만, 하나에 100KB 이하."
)


def _read_bytes_tree(root: Path, *, skip: tuple[str, ...]) -> dict[str, str]:
    """숨김 파일까지 넣고, UTF-8이 아닌 파일은 바이트의 해시로 적는다(해시가 바이트 단위로 정확해야 한다)."""
    out: dict[str, str] = {}
    if not root.is_dir():
        return out
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if rel.split("/")[0] in skip or path.is_symlink() or not path.is_file():
            continue
        data = path.read_bytes()
        try:
            out[rel] = data.decode("utf-8")
        except UnicodeDecodeError:
            out[rel] = BINARY_MARK + hashlib.sha256(data).hexdigest()
    return out


class ToolStore(SkillStore):
    KIND = "tool"
    DIR = TOOLS_DIR
    MAIN = TOOL_FILE
    LABEL = "도구"
    CMD = "/도구"
    HIDDEN = True

    def __init__(self, *args: Any, on_hash_change: Callable[[str], None] | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.on_hash_change = on_hash_change
        self._read_confirmed = False

    def _read(self, root: Path, *, skip: tuple[str, ...] = (VERSIONS_DIR,)) -> dict[str, str]:
        return _read_bytes_tree(root, skip=skip)

    def read_meta(self, name: str) -> ToolMeta | None:  # type: ignore[override]
        return super().read_meta(name)

    # ------------------------------------------------------------ 종류별 훅
    def _max_items(self) -> int:
        return self.settings.max_tools

    def _item_count(self) -> int:
        return sum(1 for i in self.entries() if i.get("enabled"))

    def _parse_meta(self, text: str, *, builtin: bool = True) -> tuple[Any, list[str]]:
        return parse(text, self.builtin if builtin else frozenset())

    def _file_problem(self, rel: str) -> str | None:
        if any(p.startswith(".") for p in rel.split("/")):
            return f"`{rel}`: 숨김 파일은 도구에 넣을 수 없습니다"
        if not rel.endswith(EXTENSIONS):
            return f"`{rel}`: 도구에는 {', '.join(EXTENSIONS)} 파일만 넣을 수 있습니다"
        return None

    def _clean_files(self, files: dict[str, str]) -> dict[str, str]:
        clean: dict[str, str] = {}
        if len(files) > FILE_COUNT:
            raise ToolError("도구 파일이 너무 많음", f"도구 하나에 파일은 {FILE_COUNT}개까지입니다.", "파일을 합치세요.")
        for rel, text in files.items():
            rel = safe_rel(rel)
            why = self._file_problem(rel)
            if why:
                raise ToolError("초안 파일 종류가 올바르지 않음", why, "tool.yaml과 .py/.js/.sh/.md 파일만 쓰세요.")
            if not isinstance(text, str) or len(text.encode("utf-8")) > FILE_MAX:
                raise ToolError("초안 파일이 너무 큼", f"`{rel}`: 파일 하나는 100KB 이하여야 합니다.", "내용을 줄이세요.")
            clean[rel] = text
        if TOOL_FILE not in clean:
            raise ToolError("tool.yaml이 없음", "도구 초안에는 tool.yaml이 있어야 합니다.", WRITING_GUIDE)
        return clean

    def _extra_problems(self, files: dict[str, str], meta: Any) -> list[str]:
        problems: list[str] = []
        if len(files) > FILE_COUNT:
            problems.append(f"도구 하나에 파일은 {FILE_COUNT}개까지입니다")
        for rel, body in files.items():
            if body.startswith(BINARY_MARK):
                problems.append(f"`{rel}`: 글자 파일(UTF-8)이 아닙니다")
            elif len(body.encode("utf-8")) > FILE_MAX:
                problems.append(f"`{rel}`: 파일 하나는 100KB 이하여야 합니다")
        if isinstance(meta, ToolMeta):
            for part in meta.command:
                for m in re.finditer(r"\{" + TOOL_DIR + r"\}[/\\]([^\s{}]+)", part):
                    rel = m.group(1).replace("\\", "/")
                    if rel not in files:
                        problems.append(f"command가 가리키는 `{rel}`이(가) 도구 폴더에 없습니다")
        return problems

    def _similar_text(self, meta: Any) -> str:
        return meta.description + " " + meta.body

    def _hints(self, files: dict[str, str]) -> list[Any]:
        found = hints_mod.scan(files, hints_mod.TOOL_RULES)
        meta, _ = parse(files.get(TOOL_FILE, ""), frozenset())
        if meta is None:
            return found
        lines = files.get(TOOL_FILE, "").replace("\r\n", "\n").split("\n")

        def line_of(word: str) -> int:
            return next((i for i, t in enumerate(lines, start=1) if word in t), 1)

        for name in meta.env_warnings():
            no = line_of(name)
            found.append(hints_mod.Hint(hints_mod.CAUTION, TOOL_FILE, no, lines[no - 1].strip()[:120],
                                        f"환경변수 `{name}`은(는) 토큰·키 이름 같습니다(도구에 비밀이 넘어갑니다)"))
        if meta.runner:
            no = line_of("runner")
            found.append(hints_mod.Hint(hints_mod.CAUTION, TOOL_FILE, no, lines[no - 1].strip()[:120],
                                        "코딩 에이전트 실행기: 임시 키로 릴레이를 열어 OpenCode를 실행합니다(샌드박스 없음, 작업 폴더 제한은 검사일 뿐)"))
        if meta.allow_leading_dash:
            no = line_of("allow_leading_dash")
            found.append(hints_mod.Hint(hints_mod.CAUTION, TOOL_FILE, no, lines[no - 1].strip()[:120],
                                        "옵션 주입 가능성: -로 시작하는 인자 값도 받습니다"))
        found.sort(key=lambda h: (h.level != hints_mod.WARN, h.file != TOOL_FILE, h.file, h.line))
        return found

    def _stamp(self, files: dict[str, str], version: int) -> dict[str, str]:
        return dict(files)  # 도구는 정의 파일에 버전을 적지 않는다(레지스트리에만 둔다)

    def _entry_extra(self, draft: Draft, checked: dict[str, Any], old: dict[str, Any] | None) -> dict[str, Any]:
        meta: ToolMeta = checked["meta"]
        confirmed = bool(self._read_confirmed and meta.risk == "read")
        return {"read_confirmed": confirmed, "declared_risk": meta.risk,
                "risk": toolrisk.definition_tier(meta, read_confirmed=confirmed),
                "fail_count": int(old.get("fail_count") or 0) if old else 0}

    def _hash_changed(self, name: str) -> None:
        if self.on_hash_change is not None:
            try:
                self.on_hash_change(name)
            except Exception:  # noqa: BLE001 - 규칙 정리 실패가 승인을 되돌리지 않는다(규칙은 해시를 함께 본다)
                pass

    # ------------------------------------------------------------ 초안
    def write_draft(self, files: dict[str, str], *, mode: str, requested: bool, source: str = "",
                    source_hash: str = "") -> Draft:
        """도구 초안을 쓴다. 만들기(초안 쓰기·가져오기·다시 검토)는 이름과 해시만 기록에 남긴다(코드 본문은 남기지 않는다)."""
        draft = super().write_draft(files, mode=mode, requested=requested, source=source, source_hash=source_hash)
        self._log("draft", str(draft.meta.get("name") or "?"), "-", tree_hash(draft.files()), "초안")
        return draft

    # ------------------------------------------------------------ 승인·켜기
    def approve(self, draft_id: str, *, channel: str = "local", read_confirmed: bool = False) -> dict[str, Any]:
        """`read_confirmed`: 사용자가 검토 카드에서 읽기 확인 상자를 직접 체크했는가(아니면 read 선언은 중위험)."""
        self._read_confirmed = read_confirmed
        try:
            return super().approve(draft_id, channel=channel)
        finally:
            self._read_confirmed = False

    def rollback(self, name: str, version: int | None = None, *, channel: str = "local") -> dict[str, Any]:
        item = super().rollback(name, version, channel=channel)
        meta = self.read_meta(name)
        if meta is not None:  # 되돌린 버전의 정의로 실효 위험을 다시 계산한다(읽기 확인은 버전이 바뀌면 다시 받아야 한다)

            def mark(i: dict[str, Any]) -> None:
                i["read_confirmed"] = False
                i["declared_risk"] = meta.risk
                i["risk"] = toolrisk.definition_tier(meta, read_confirmed=False)
            item = self._update_entry(name, mark)
        return item

    def set_enabled(self, name: str, enabled: bool, *, by: str = "user", channel: str = "local") -> dict[str, Any]:
        item = self.entry(name)
        if enabled and item is not None and not item.get("enabled") and self._max_items() and self._item_count() >= self._max_items():  # 0이면 제한 없음
            raise ToolError("켜 둘 수 있는 도구 수를 넘음", f"도구는 한 번에 {self._max_items()}개까지 켤 수 있습니다.",
                            "쓰지 않는 도구를 먼저 끄세요.")
        return super().set_enabled(name, enabled, by=by, channel=channel)

    def note_fail(self, name: str) -> None:
        def bump(i: dict[str, Any]) -> None:
            i["fail_count"] = int(i.get("fail_count") or 0) + 1
        try:
            self._update_entry(name, bump)
        except (ToolError, OSError):
            pass

    def effective_risk(self, name: str) -> str:
        item = self.entry(name) or {}
        meta = self.read_meta(name)
        if meta is None:
            return "high"
        return toolrisk.definition_tier(meta, read_confirmed=bool(item.get("read_confirmed")))

    # ------------------------------------------------------------ 가져오기
    def import_path(self, raw: str, *, cwd: Path | None = None) -> Draft:
        """사용자가 입력한 로컬 경로의 도구 폴더(또는 tool.yaml)를 초안으로 가져온다. URL은 받지 않는다."""
        text = raw.strip().strip('"').strip("'")
        if "://" in text:
            raise ToolError("주소에서는 가져오지 않음", "도구는 이 컴퓨터의 로컬 경로에서만 가져옵니다.", "파일을 내려받아 경로를 적으세요.")
        path = Path(os.path.expanduser(text))
        if not path.is_absolute():
            path = (cwd or Path.cwd()) / path
        folder = path.parent if path.is_file() and path.name == TOOL_FILE else path
        if not (folder / TOOL_FILE).is_file():
            raise ToolError("가져올 tool.yaml이 없음", f"{_short(folder)}에 tool.yaml이 없습니다.", "경로를 확인하세요.")
        if _has_link(folder):
            raise ToolError("링크가 든 폴더", "링크가 든 폴더는 가져오지 않습니다.", "링크를 뺀 폴더를 가져오세요.")
        files: dict[str, str] = {}
        bad: list[str] = []
        for f in sorted(folder.rglob("*")):
            if not f.is_file():
                continue
            rel = f.relative_to(folder).as_posix()
            if self._file_problem(rel) or f.stat().st_size > FILE_MAX:
                bad.append(rel)
                continue
            try:
                files[rel] = f.read_bytes().decode("utf-8")
            except UnicodeDecodeError:
                bad.append(rel)
        if bad:
            raise ToolError("도구에 넣을 수 없는 파일이 있음",
                            "도구에는 tool.yaml과 .py/.js/.sh/.md 글자 파일(숨김 아님, 100KB 이하)만 담습니다: " + ", ".join(bad[:5]),
                            "그 파일을 뺀 폴더를 가져오세요.")
        meta, _ = parse(files[TOOL_FILE], self.builtin)
        mode = "edit" if meta is not None and self.entry(meta.name) is not None else "new"
        return self.write_draft(files, mode=mode, requested=True, source=_short(folder), source_hash=tree_hash(files))
