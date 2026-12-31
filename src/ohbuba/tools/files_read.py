"""files_read: 줄 번호가 붙은 파일 보기."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ohbuba.attachments.names import is_upload_path, label_of_stored
from ohbuba.config import ohbuba_home
from ohbuba.errors import ToolError
from ohbuba.safety.actions import ActionClass
from ohbuba.safety.scope import Scope
from ohbuba.tools.base import ToolEnv, ToolResult, load_description
from ohbuba.tools.fs import fs_error_to_tool_error
from ohbuba.tools.suggest import similar_hint
from ohbuba.tools.truncate import truncate_text


def decode_text(data: bytes) -> tuple[str, str]:
    """(글, 인코딩). UTF-8이 아니면 CP949(윈도에서 저장한 한글 파일)로, 그래도 안 되면 깨진 글자를 �로 바꿔 읽는다."""
    for encoding in ("utf-8", "cp949"):
        try:
            return data.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace"), "broken"


def encoding_note(encoding: str) -> str:
    """머리말에 붙일 인코딩 안내. UTF-8이면 빈 문자열."""
    if encoding == "cp949":
        return " (UTF-8이 아니라 CP949(한글 윈도 인코딩)로 읽음. 스크립트로 읽을 때는 encoding='cp949'를 지정할 것)"
    if encoding == "broken":
        return " (UTF-8도 CP949도 아닌 바이트가 있어 그 글자는 �로 보임. 원래 글자가 아님)"
    return ""


def binary_error(shown: str, data: bytes) -> ToolError:
    head = " ".join(f"{b:02x}" for b in data[:16])
    return ToolError(
        f"텍스트 파일이 아님: {shown}",
        f"NUL 바이트가 있는 이진 파일입니다. 앞 16바이트(16진수): {head}",
        "files_read로는 재시도하지 말고, 내용이 필요하면 shell_run으로 형식에 맞는 방법(예: python3 스크립트의 "
        "sqlite3·gzip 모듈)을 쓰세요. 그럴 수 없으면 사용자에게 알리세요.",
    )


def text_lines(data: bytes, shown: str) -> tuple[list[str], str]:
    """바이트를 (줄 목록, 인코딩)으로. 이진 파일은 오류."""
    if b"\x00" in data[:8192]:
        raise binary_error(shown, data)
    text, encoding = decode_text(data)
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines, encoding


def read_text_lines(data: bytes, shown: str) -> list[str]:
    """바이트를 줄 목록으로. 이진 파일은 오류."""
    return text_lines(data, shown)[0]


def render_numbered(lines: list[str], start: int, end: int) -> str:
    """start~end줄(1부터, 끝 포함)을 `줄번호<탭>내용`으로."""
    width = len(str(end))
    return "\n".join(f"{n:>{width}}\t{lines[n - 1]}" for n in range(start, end + 1))


def shown_upload(path: Any) -> str:
    """장부에 적는 첨부 이름: `이름(해시8)`. 해시는 저장 이름의 앞 8자다."""
    label = label_of_stored(path)
    prefix = path.name.split("-", 1)[0]
    return f"{label}({prefix})"


DB_ROWS = 100  # 표마다 보이는 최근 행 수
DB_CELL = 300  # 값 하나의 글자 수


def database_lines(path: Path, shown: str) -> list[str]:
    """기록 DB(state.db)를 읽기 전용으로 열어 글로 푼다: 표 목록(시작 줄) 뒤에 표마다 최근 행부터."""
    sections: list[tuple[str, list[str]]] = []
    try:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=5)) as db:
            db.text_factory = lambda data: data.decode("utf-8", "replace")
            names = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
            for name in names:
                if name.startswith("sqlite_") or "_fts" in name:  # 검색 색인의 내부 표
                    continue
                table = '"' + name.replace('"', '""') + '"'
                total = db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                columns = [r[1] for r in db.execute(f"PRAGMA table_info({table})")]
                try:
                    rows = db.execute(f"SELECT * FROM {table} ORDER BY rowid DESC LIMIT {DB_ROWS}").fetchall()
                except sqlite3.OperationalError:  # rowid가 없는 표
                    rows = db.execute(f"SELECT * FROM {table} LIMIT {DB_ROWS}").fetchall()
                body = [f"## {name} ({total}행, 최근 {len(rows)}행) 열: {', '.join(columns)}"]
                for row in rows:
                    cells = [f"<{len(v)}바이트>" if isinstance(v, bytes) else v for v in row]
                    body.append(json.dumps(
                        [v[:DB_CELL] + "…" if isinstance(v, str) and len(v) > DB_CELL else v for v in cells],
                        ensure_ascii=False))
                sections.append((name, body))
    except sqlite3.Error as exc:
        raise ToolError(f"기록 DB를 읽지 못함: {shown}", type(exc).__name__, "잠시 뒤 다시 읽거나 사용자에게 알리세요.") from exc
    head, at = ["표 목록(start_line으로 그 표부터 읽습니다):"], len(sections) + 2
    for name, body in sections:
        head.append(f"- {name}: {at}번째 줄")
        at += len(body)
    return [*head, *(line for _, body in sections for line in body)]


def read_signature(path: Any, args: dict[str, Any], mtime_ns: int) -> dict[str, Any]:
    """같은 도구·같은 경로·같은 범위·같은 파일 상태(크기, 수정 시각)의 읽기는 같은 표지를 갖는다(2F-44 C).

    표지는 경로를 해시한 값이라 경로 글자가 기록에 가지 않는다. 확장자만 따로 준다. 크기를 알 수 없으면 표지를 만들지 않는다."""
    try:
        size = path.stat().st_size
    except (OSError, AttributeError):
        return {}
    raw = f"{path}|{args.get('start_line')}|{args.get('end_line')}|{size}|{mtime_ns}"
    ext = "".join(c for c in path.suffix.lower().lstrip(".") if c.isalnum())[:8] or "none"
    return {"read_sig": hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest(), "read_ext": ext}


class FilesRead:
    name = "files_read"
    extra_folders = "read"  # 설정의 접근 폴더를 받는다
    action_class = ActionClass.READ
    approval_scope = Scope.READ
    path_params = ("path",)
    external_source = True
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "start_line": {"type": "integer", "minimum": 1},
            "end_line": {"type": "integer", "minimum": 1},
        },
        "required": ["path"],
    }

    def description(self) -> str:
        return load_description(self.name)

    def run(self, args: dict[str, Any], env: ToolEnv) -> ToolResult:
        ws = env.workspace
        path = ws.resolve(args["path"], allow_outside=env.outside_ok, allow_uploads=True, extra="read", uploads_session=env.session_id)
        shown = ws.display(path)
        try:
            is_dir = ws.fs.is_dir(path)
            is_file = False if is_dir else ws.fs.is_file(path)
        except OSError as exc:
            raise fs_error_to_tool_error(exc, action="읽기", target=shown) from exc
        if is_dir:
            raise ToolError(
                f"디렉터리는 읽을 수 없음: {shown}",
                "files_read는 파일만 읽습니다.",
                "그 안의 파일을 찾으려면 files_search를 쓰세요.",
            )
        if not is_file:
            raise ToolError(
                f"파일을 찾을 수 없음: {shown}",
                "작업 공간 안에 그 경로의 파일이 없습니다." + similar_hint(path, ws),
                "files_search로 파일 이름이나 내용을 찾아 경로를 확인하세요.",
            )
        if is_upload_path(path):  # 읽은 첨부는 산출물 장부에 이름, 해시, 시각으로 남긴다
            env.artifacts.record(shown_upload(path), f"첨부 읽음 {datetime.now(UTC):%Y-%m-%dT%H:%MZ}")
        ranged = "start_line" in args or "end_line" in args
        record_db = path == (ohbuba_home() / "state.db").resolve()
        try:
            mtime = ws.fs.mtime_ns(path)
        except OSError as exc:
            raise fs_error_to_tool_error(exc, action="읽기", target=shown) from exc
        seen = {} if record_db else read_signature(path, args, mtime)  # 2F-44 C: 같은 읽기를 세는 표지(기록만, 읽기 결과는 바꾸지 않는다)
        if not ranged and not record_db and env.read_cache.is_unchanged(path, mtime):
            reread = env.read_cache.note_read(path) > 0
            return ToolResult(
                True,
                f"[{shown}] 변경 없음(수정 시각 동일). 이미 읽은 내용이라 다시 보내지 않습니다. "
                "원문이 필요하면 start_line/end_line을 지정해 다시 읽으세요.",
                meta={"reread": reread, "cache_hit": True, **seen},
            )

        try:
            lines, encoding = (database_lines(path, shown), "utf-8") if record_db else text_lines(ws.fs.read_bytes(path), shown)
        except OSError as exc:
            raise fs_error_to_tool_error(exc, action="읽기", target=shown) from exc
        note = encoding_note(encoding)
        total = len(lines)
        reread = env.read_cache.note_read(path) > 0
        if total == 0:
            env.read_cache.mark_full(path, mtime)
            return ToolResult(True, f"[{shown}] 빈 파일(0줄)", meta={"reread": reread, **seen})

        start = args.get("start_line", 1)
        end = args.get("end_line", total)
        if "end_line" in args and end < start:
            raise ToolError(
                "범위가 거꾸로임",
                f"start_line={start}이 end_line={end}보다 큽니다.",
                "start_line ≤ end_line이 되도록 고쳐 다시 호출하세요.",
            )
        if start > total:
            raise ToolError(
                f"start_line이 파일 끝을 넘음: {shown}",
                f"파일은 전체 {total}줄인데 start_line={start}입니다.",
                f"1~{total} 사이의 줄을 지정하세요.",
            )
        end = min(end, total)
        full = f"[{shown}] 전체 {total}줄 중 {start}-{end}줄{note}\n{render_numbered(lines, start, end)}"
        cut = truncate_text(
            full,
            max_chars=env.limits.output_max_chars,
            max_lines=env.limits.output_max_lines,
            hint="범위를 지정해 다시 읽을 것",
        )
        if cut.truncated:
            next_line = start + max(cut.kept_lines - 1, 0)  # 머리말 한 줄을 뺀 만큼 보였다
            text = f"{cut.text}\n(다음은 start_line={next_line}부터 읽으면 이어집니다)"
            return ToolResult(True, text, truncated=True, meta={"reread": reread, **seen})
        if start == 1 and end == total and not record_db:  # 새 기록은 WAL에 쌓여 수정 시각이 그대로일 수 있다
            env.read_cache.mark_full(path, mtime)
        return ToolResult(True, full, meta={"reread": reread, **seen})


def mark_prefetched_full(env: ToolEnv, path: Path) -> None:
    """미리 붙이기로 파일 전체가 대화에 들어갔으면 읽기 캐시에 알린다.

    이미 한 번 읽은 것으로 세므로, 모델이 같은 파일을 다시 읽으면 '다시 읽음'으로 기록된다."""
    env.read_cache.mark_full(path, env.workspace.fs.mtime_ns(path))
    env.read_cache.note_read(path)
