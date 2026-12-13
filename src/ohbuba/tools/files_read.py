"""files_read: 줄 번호가 붙은 파일 보기."""

from __future__ import annotations

from typing import Any

from ohbuba.errors import ToolError
from ohbuba.tools.base import ToolEnv, ToolResult, load_description


class FilesRead:
    name = "files_read"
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
        path = ws.resolve(args["path"])
        shown = ws.display(path)
        if ws.fs.is_dir(path):
            raise ToolError(
                f"디렉터리는 읽을 수 없음: {shown}",
                "files_read는 파일만 읽습니다.",
                "그 안의 파일 경로를 지정하세요. 디렉터리 목록 도구는 아직 없으니 모르면 사용자에게 물으세요.",
            )
        if not ws.fs.is_file(path):
            raise ToolError(
                f"파일을 찾을 수 없음: {shown}",
                "작업 공간 안에 그 경로의 파일이 없습니다.",
                "경로 철자를 확인하세요. 위치를 모르면 사용자에게 물으세요.",
            )
        data = ws.fs.read_bytes(path)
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
        total = len(lines)
        if total == 0:
            return ToolResult(True, f"[{shown}] 빈 파일(0줄)")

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
        width = len(str(end))
        body = "\n".join(f"{n:>{width}}\t{lines[n - 1]}" for n in range(start, end + 1))
        return ToolResult(True, f"[{shown}] 전체 {total}줄 중 {start}-{end}줄\n{body}")
