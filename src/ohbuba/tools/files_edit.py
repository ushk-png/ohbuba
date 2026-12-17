"""files_edit: 줄 범위를 지정한 수정. 작업 복사본(worktree)에서만 일어난다.

- 범위 밖이거나 빈 수정은 파일에 쓰기 전에 거절한다.
- 같은 호출을 두 번 해도 파일 상태가 같다(이미 적용된 수정은 "변경 없음"으로 끝난다).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ohbuba.errors import ToolError
from ohbuba.safety.actions import ActionClass
from ohbuba.safety.scope import Scope
from ohbuba.tools.base import ToolEnv, ToolResult, load_description
from ohbuba.tools.files_read import render_numbered
from ohbuba.tools.suggest import similar_hint

BOM = b"\xef\xbb\xbf"


def _norm_lines(text: str) -> list[str]:
    """호출 인자의 문자열을 줄 목록으로. 끝의 개행 하나는 줄바꿈으로 보고 버린다."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if text.endswith("\n"):
        text = text[:-1]
    return [] if text == "" else text.split("\n")


class FilesEdit:
    name = "files_edit"
    action_class = ActionClass.WORKSPACE_WRITE
    approval_scope = Scope.REVERSIBLE
    sensitive_params = ("path",)
    writes_files = True
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "start_line": {"type": "integer", "minimum": 1},
            "end_line": {"type": "integer", "minimum": 0},
            "old_text": {"type": "string"},
            "new_text": {"type": "string"},
        },
        "required": ["path", "start_line", "end_line", "old_text", "new_text"],
    }

    def description(self) -> str:
        return load_description(self.name)

    def run(self, args: dict[str, Any], env: ToolEnv) -> ToolResult:
        ws = env.workspace
        start, end = args["start_line"], args["end_line"]
        old_lines, new_lines = _norm_lines(args["old_text"]), _norm_lines(args["new_text"])

        # 1) 인자만으로 알 수 있는 거절: 빈 수정, 거꾸로 된 범위
        if old_lines == new_lines:
            raise ToolError(
                "빈 수정: old_text와 new_text가 같음",
                "바뀌는 내용이 없습니다.",
                "바꿀 내용을 new_text에 담아 다시 호출하세요. 이미 원하는 상태면 수정하지 않아도 됩니다.",
            )
        if end < start - 1:
            raise ToolError(
                "범위가 거꾸로임",
                f"end_line={end}이 start_line={start}보다 2 이상 작습니다.",
                "바꿀 범위는 start_line ≤ end_line, 끼워 넣기는 end_line = start_line - 1로 지정하세요.",
            )
        if (end - start + 1) != len(old_lines):
            raise ToolError(
                "범위와 old_text의 줄 수가 다름",
                f"범위 {start}-{end}는 {end - start + 1}줄인데 old_text는 {len(old_lines)}줄입니다.",
                "files_read로 그 범위를 다시 읽고, old_text에 그 줄들을 그대로 넣으세요.",
            )

        # 2) 코드를 고치는 순간부터 작업 복사본에서 일한다
        nongit = not ws.in_git()
        if nongit:
            if "nongit_edit" not in env.approved_risks or env.backup is None or env.backup.cfg.mode == "block":
                ws.ensure_worktree(env.session_id)  # 설정이 막거나 승인이 없으면 기존처럼 막힌다(오류 문구도 같다)
        else:
            ws.ensure_worktree(env.session_id)
        path = ws.resolve(args["path"])
        shown = ws.display(path)

        if not ws.fs.is_file(path):
            if ws.fs.is_dir(path):
                raise ToolError(
                    f"디렉터리는 고칠 수 없음: {shown}", "files_edit는 파일만 고칩니다.", "파일 경로를 지정하세요."
                )
            if (start, end, old_lines) != (1, 0, []):
                raise ToolError(
                    f"파일이 없어 고칠 수 없음: {shown}",
                    "새 파일은 start_line=1, end_line=0, old_text=\"\"로만 만들 수 있습니다." + similar_hint(path, ws),
                    "경로를 확인하거나 새 파일 형식으로 호출하세요.",
                )
            return self._write(env, path, shown, [], new_lines, start, end, crlf=False, bom=False,
                               trailing=True, created=True, nongit=nongit)

        data = ws.fs.read_bytes(path)
        if b"\x00" in data[:8192]:
            raise ToolError(f"텍스트 파일이 아님: {shown}", "이진 파일은 고칠 수 없습니다.",
                            "재시도하지 말고 사용자에게 알리세요.")
        bom = data.startswith(BOM)
        try:
            text = (data[len(BOM):] if bom else data).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ToolError(f"UTF-8 파일이 아님: {shown}", "다른 인코딩의 파일은 고칠 수 없습니다.",
                            "재시도하지 말고 사용자에게 알리세요.") from exc
        crlf = "\r\n" in text
        norm = text.replace("\r\n", "\n")
        trailing = norm.endswith("\n") or norm == ""
        lines = norm.split("\n")
        if norm.endswith("\n") or norm == "":
            lines.pop()
        total = len(lines)

        # 3) 범위 검사(파일 상태 기준): 실행 전에 거절
        if start > total + 1 or end > total:
            raise ToolError(
                f"범위가 파일 끝을 넘음: {shown}",
                f"파일은 전체 {total}줄인데 범위가 {start}-{end}입니다.",
                f"1~{total} 사이로 지정하세요(맨 끝에 덧붙이려면 start_line={total + 1}, end_line={total}).",
            )
        region = lines[start - 1:end]
        applied_here = bool(new_lines) and lines[start - 1:start - 1 + len(new_lines)] == new_lines
        if old_lines:
            if region != old_lines:
                if applied_here:  # 같은 호출을 이미 한 번 적용한 상태
                    env.read_cache.note_read(path)
                    return ToolResult(True, f"[{shown}] 변경 없음: 이미 적용된 수정입니다(파일은 그대로).")
                raise ToolError(
                    f"old_text가 {start}-{end}줄의 현재 내용과 다름: {shown}",
                    "그 범위의 현재 내용은 다음과 같습니다:\n" + (render_numbered(lines, start, end) if region else "(빈 범위)"),
                    "files_read로 최신 내용을 확인한 뒤 old_text와 범위를 맞춰 다시 호출하세요.",
                )
        elif applied_here:  # 끼워 넣기를 이미 한 상태
            return ToolResult(True, f"[{shown}] 변경 없음: 이미 적용된 수정입니다(파일은 그대로).")
        return self._write(env, path, shown, lines, new_lines, start, end, crlf=crlf, bom=bom,
                           trailing=trailing, created=False, nongit=nongit)

    def _write(self, env: ToolEnv, path: Path, shown: str, lines: list[str], new_lines: list[str],
               start: int, end: int, *, crlf: bool, bom: bool, trailing: bool, created: bool, nongit: bool = False) -> ToolResult:
        result = lines[:start - 1] + new_lines + lines[end:]
        body = "\n".join(result) + ("\n" if result and trailing else "")
        if crlf:
            body = body.replace("\n", "\r\n")
        data = (BOM if bom else b"") + body.encode("utf-8")
        ws = env.workspace
        if nongit:  # 되돌릴 방법이 없으므로 쓰기 직전에 원본을 백업한다(첫 수정만)
            env.backup.prepare(path)
        ws.fs.write_bytes(path, data)
        env.read_cache.invalidate(path)
        env.artifacts.record(shown, "생성" if created else "수정")

        last = start + len(new_lines) - 1
        lo, hi = max(1, start - 2), min(len(result), max(last, start) + 2)
        context = render_numbered(result, lo, hi) if result else "(빈 파일)"
        verb = "새 파일을 만들었습니다" if created else f"{start}-{end}줄을 {len(new_lines)}줄로 바꿨습니다"
        return ToolResult(
            True,
            f"[{shown}] {verb}(전체 {len(lines)}→{len(result)}줄). 수정 뒤 해당 부분:\n{context}",
        )
