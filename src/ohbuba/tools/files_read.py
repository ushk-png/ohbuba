"""files_read: 줄 번호가 붙은 파일 보기."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ohbuba.attachments.names import is_upload_path, label_of_stored
from ohbuba.errors import ToolError
from ohbuba.safety.actions import ActionClass
from ohbuba.safety.scope import Scope
from ohbuba.tools.base import ToolEnv, ToolResult, load_description
from ohbuba.tools.suggest import similar_hint
from ohbuba.tools.truncate import truncate_text


def read_text_lines(data: bytes, shown: str) -> list[str]:
    """바이트를 줄 목록으로. 이진 파일은 오류."""
    if b"\x00" in data[:8192]:
        raise ToolError(
            f"텍스트 파일이 아님: {shown}",
            "NUL 바이트가 있는 이진 파일입니다.",
            "재시도하지 말고 사용자에게 알리세요.",
        )
    text = data.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def render_numbered(lines: list[str], start: int, end: int) -> str:
    """start~end줄(1부터, 끝 포함)을 `줄번호<탭>내용`으로."""
    width = len(str(end))
    return "\n".join(f"{n:>{width}}\t{lines[n - 1]}" for n in range(start, end + 1))


def shown_upload(path: Any) -> str:
    """장부에 적는 첨부 이름: `이름(해시8)`. 해시는 저장 이름의 앞 8자다."""
    label = label_of_stored(path)
    prefix = path.name.split("-", 1)[0]
    return f"{label}({prefix})"


class FilesRead:
    name = "files_read"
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
        path = ws.resolve(args["path"], allow_outside=env.outside_ok, allow_uploads=True)
        shown = ws.display(path)
        if ws.fs.is_dir(path):
            raise ToolError(
                f"디렉터리는 읽을 수 없음: {shown}",
                "files_read는 파일만 읽습니다.",
                "그 안의 파일을 찾으려면 files_search를 쓰세요.",
            )
        if not ws.fs.is_file(path):
            raise ToolError(
                f"파일을 찾을 수 없음: {shown}",
                "작업 공간 안에 그 경로의 파일이 없습니다." + similar_hint(path, ws),
                "files_search로 파일 이름이나 내용을 찾아 경로를 확인하세요.",
            )
        if is_upload_path(path):  # 읽은 첨부는 산출물 장부에 이름, 해시, 시각으로 남긴다
            env.artifacts.record(shown_upload(path), f"첨부 읽음 {datetime.now(UTC):%Y-%m-%dT%H:%MZ}")
        ranged = "start_line" in args or "end_line" in args
        mtime = ws.fs.mtime_ns(path)
        if not ranged and env.read_cache.is_unchanged(path, mtime):
            reread = env.read_cache.note_read(path) > 0
            return ToolResult(
                True,
                f"[{shown}] 변경 없음(수정 시각 동일). 이미 읽은 내용이라 다시 보내지 않습니다. "
                "원문이 필요하면 start_line/end_line을 지정해 다시 읽으세요.",
                meta={"reread": reread, "cache_hit": True},
            )

        lines = read_text_lines(ws.fs.read_bytes(path), shown)
        total = len(lines)
        reread = env.read_cache.note_read(path) > 0
        if total == 0:
            env.read_cache.mark_full(path, mtime)
            return ToolResult(True, f"[{shown}] 빈 파일(0줄)", meta={"reread": reread})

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
        full = f"[{shown}] 전체 {total}줄 중 {start}-{end}줄\n{render_numbered(lines, start, end)}"
        cut = truncate_text(
            full,
            max_chars=env.limits.output_max_chars,
            max_lines=env.limits.output_max_lines,
            hint="범위를 지정해 다시 읽을 것",
        )
        if cut.truncated:
            next_line = start + max(cut.kept_lines - 1, 0)  # 머리말 한 줄을 뺀 만큼 보였다
            text = f"{cut.text}\n(다음은 start_line={next_line}부터 읽으면 이어집니다)"
            return ToolResult(True, text, truncated=True, meta={"reread": reread})
        if start == 1 and end == total:
            env.read_cache.mark_full(path, mtime)
        return ToolResult(True, full, meta={"reread": reread})


def mark_prefetched_full(env: ToolEnv, path: Path) -> None:
    """미리 붙이기로 파일 전체가 대화에 들어갔으면 읽기 캐시에 알린다.

    이미 한 번 읽은 것으로 세므로, 모델이 같은 파일을 다시 읽으면 '다시 읽음'으로 기록된다."""
    env.read_cache.mark_full(path, env.workspace.fs.mtime_ns(path))
    env.read_cache.note_read(path)
