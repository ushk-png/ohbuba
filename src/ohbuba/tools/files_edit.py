"""files_edit: 줄 범위를 지정한 수정. 작업 복사본(worktree)에서만 일어난다.

- 범위 밖이거나 빈 수정은 파일에 쓰기 전에 거절한다.
- 같은 호출을 두 번 해도 파일 상태가 같다(이미 적용된 수정은 "변경 없음"으로 끝난다).
- 범위는 힌트다(2F-14): 범위의 내용이 old_text와 다르면 파일 전체에서 old_text가 정확히 한 번 나올 때만 그 위치에 적용한다.
  경로 보호와 승인 판정은 실행 전에 대상 파일 경로 기준으로 끝나고, 보정은 같은 파일 안의 위치만 바꾼다.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ohbuba.errors import ToolError
from ohbuba.safety.actions import ActionClass
from ohbuba.safety.scope import Scope
from ohbuba.tools.base import ToolEnv, ToolResult, load_description
from ohbuba.tools.files_read import render_numbered
from ohbuba.tools.fs import fs_error_to_tool_error
from ohbuba.tools.suggest import similar_hint

BOM = b"\xef\xbb\xbf"


FAIL_CONTEXT_LINES = 3  # 실패 응답에 보여 줄 지정 범위 앞뒤 줄 수
FAIL_LINE_CHARS = 200  # 실패 응답의 한 줄 상한(응답 크기 상한)
MAX_CANDIDATES = 3


REDACTION_MARK = re.compile(r"\[비밀(?::[^\]\n]{1,20})?\]")  # 가림 규칙이 넣는 표시(규칙은 safety/secrets.py, 바꾸지 않음)


def _redaction_error(shown: str) -> ToolError:
    return _fail(
        "redaction_mark", f"새 내용에 비밀 가림 표시가 있어 쓰지 않음: {shown}",
        "읽기 결과의 [비밀] 표시는 가려진 값이라 파일의 실제 내용이 아닙니다. 그대로 쓰면 원래 값이 사라집니다.",
        "가려진 줄은 옮기거나 고치지 말고, 그 값이 필요하면 사용자에게 직접 고쳐 달라고 알리세요.",
    )


def _adds_marks(new: list[str], old: list[str], existing: list[str]) -> bool:
    """새 내용이 가림 표시를 더 넣는가. 파일에 같은 표시가 원래 글자로 있으면(가림 규칙의 소스 등) 허용한다."""
    added = [m for m in REDACTION_MARK.findall("\n".join(new))]
    if len(added) <= len(REDACTION_MARK.findall("\n".join(old))):
        return False
    body = "\n".join(existing)
    return any(mark not in body for mark in added)


def _fail(code: str, what: str, why: str, nxt: str) -> ToolError:
    """실패 이유 코드(range_mismatch / not_found / ambiguous / file_missing)를 붙인 도구 오류. 코드는 기록에 남는다."""
    exc = ToolError(what, why, nxt)
    exc.code = code  # type: ignore[attr-defined]
    return exc


def find_block(lines: list[str], block: list[str]) -> list[int]:
    """block이 lines에 연속으로 나오는 시작 줄 번호(1부터) 목록."""
    n = len(block)
    if n == 0:
        return []
    return [i + 1 for i in range(len(lines) - n + 1) if lines[i:i + n] == block]


def _near(lines: list[str], start: int, end: int) -> str:
    """지정 범위 근처의 현재 내용(줄마다 길이 상한). 모델 입력에 넣기 전에 커널이 비밀 가림을 거친다."""
    if not lines:
        return "(빈 파일)"
    lo = max(1, min(start, len(lines)) - FAIL_CONTEXT_LINES)
    hi = min(len(lines), max(end, start) + FAIL_CONTEXT_LINES)
    clipped = [line if len(line) <= FAIL_LINE_CHARS else line[:FAIL_LINE_CHARS] + "…" for line in lines]
    return render_numbered(clipped, lo, hi)


def _norm_lines(text: str) -> list[str]:
    """호출 인자의 문자열을 줄 목록으로. 끝의 개행 하나는 줄바꿈으로 보고 버린다."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if text.endswith("\n"):
        text = text[:-1]
    return [] if text == "" else text.split("\n")


class FilesEdit:
    name = "files_edit"
    extra_folders = "write"  # 설정의 접근 폴더를 받는다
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
        if not old_lines and end != start - 1:
            raise _fail(
                "range_mismatch", "범위와 old_text의 줄 수가 다름",
                f"범위 {start}-{end}는 {end - start + 1}줄인데 old_text가 비어 있습니다.",
                "끼워 넣기는 end_line = start_line - 1로, 바꾸기는 old_text에 그 줄들을 그대로 넣으세요.",
            )

        # 2) 코드를 고치는 순간부터 작업 복사본에서 일한다
        folder = ws.extra_folder(args["path"])  # 접근 폴더에는 작업 복사본이 없으므로 git이 아닌 폴더처럼 백업하고 바로 쓴다
        nongit = folder is not None or not ws.in_git()
        if folder is not None:
            ws.resolve(args["path"], extra="write")  # 읽기만 폴더와 .git 안은 여기서 거절
            if "nongit_edit" not in env.approved_risks or env.backup is None or env.backup.cfg.mode == "block":
                raise ToolError("접근 폴더의 파일을 고칠 수 없음", "git이 아닌 폴더 편집이 막혀 있거나 확인을 받지 못했습니다.",
                                "재시도하지 말고 사용자에게 알리세요.")
        elif nongit:
            if "nongit_edit" not in env.approved_risks or env.backup is None or env.backup.cfg.mode == "block":
                ws.ensure_worktree(env.session_id)  # 설정이 막거나 승인이 없으면 기존처럼 막힌다(오류 문구도 같다)
        else:
            ws.ensure_worktree(env.session_id)
        path = ws.resolve(args["path"], extra="write")
        shown = ws.display(path)
        backup = env.backup.scoped(Path(folder.path)) if folder is not None else env.backup

        try:
            is_file = ws.fs.is_file(path)
            is_dir = False if is_file else ws.fs.is_dir(path)
        except OSError as exc:
            raise fs_error_to_tool_error(exc, action="수정", target=shown) from exc
        if not is_file:
            if is_dir:
                raise ToolError(
                    f"디렉터리는 고칠 수 없음: {shown}", "files_edit는 파일만 고칩니다.", "파일 경로를 지정하세요."
                )
            if (start, end, old_lines) != (1, 0, []):
                raise _fail(
                    "file_missing",
                    f"파일이 없어 고칠 수 없음: {shown}",
                    "새 파일은 start_line=1, end_line=0, old_text=\"\"로만 만들 수 있습니다." + similar_hint(path, ws),
                    "경로를 확인하거나 새 파일 형식으로 호출하세요.",
                )
            if _adds_marks(new_lines, [], []):
                raise _redaction_error(shown)
            return self._write(env, path, shown, [], new_lines, start, end, crlf=False, bom=False,
                               trailing=True, created=True, backup=backup if nongit else None)

        try:
            data = ws.fs.read_bytes(path)
        except OSError as exc:
            raise fs_error_to_tool_error(exc, action="읽기", target=shown) from exc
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
        if _adds_marks(new_lines, old_lines, lines):  # 2F-14 사용자 결정: 가려진 줄을 파일에 써 넣지 않는다
            raise _redaction_error(shown)

        # 3) 범위 검사(파일 상태 기준): 실행 전에 거절. 바꾸기(old_text 있음)는 범위가 힌트라 아래 보정으로 간다
        if not old_lines and (start > total + 1 or end > total):
            raise _fail(
                "range_mismatch",
                f"범위가 파일 끝을 넘음: {shown}",
                f"파일은 전체 {total}줄인데 범위가 {start}-{end}입니다.",
                f"1~{total} 사이로 지정하세요(맨 끝에 덧붙이려면 start_line={total + 1}, end_line={total}).",
            )
        region = lines[start - 1:end]
        applied_here = bool(new_lines) and lines[start - 1:start - 1 + len(new_lines)] == new_lines
        note = ""
        if old_lines:
            if region != old_lines:
                if applied_here:  # 같은 호출을 이미 한 번 적용한 상태
                    env.read_cache.note_read(path)
                    return ToolResult(True, f"[{shown}] 변경 없음: 이미 적용된 수정입니다(파일은 그대로).")
                found = find_block(lines, old_lines)
                if len(found) != 1:
                    raise self._mismatch(shown, lines, old_lines, start, end, found)
                req = f"L{start}-L{end}"
                start, end = found[0], found[0] + len(old_lines) - 1  # 같은 파일 안의 위치만 바꾼다
                note = f"위치 보정: 요청 {req} → 실제 L{start}-L{end}. "
        elif applied_here:  # 끼워 넣기를 이미 한 상태
            return ToolResult(True, f"[{shown}] 변경 없음: 이미 적용된 수정입니다(파일은 그대로).")
        result = self._write(env, path, shown, lines, new_lines, start, end, crlf=crlf, bom=bom,
                             trailing=trailing, created=False, backup=backup if nongit else None)
        if note:
            result = ToolResult(True, note + result.text, meta={"corrected": True})
        return result

    @staticmethod
    def _mismatch(shown: str, lines: list[str], old_lines: list[str], start: int, end: int,
                  found: list[int]) -> ToolError:
        """보정하지 못한 경우: 이유 코드, 지정 범위 근처의 현재 내용, 후보 줄 번호(최대 3개)."""
        near = "지정 범위 근처의 현재 내용:\n" + _near(lines, start, end)
        if found:
            cands = ", ".join(f"L{n}-{n + len(old_lines) - 1}" for n in found[:MAX_CANDIDATES])
            return _fail(
                "ambiguous", f"old_text가 파일에 {len(found)}번 나와 위치를 정할 수 없음: {shown}",
                f"지정 범위 {start}-{end}의 내용이 old_text와 다르고, 같은 내용이 여러 곳에 있습니다(후보: {cands}).\n" + near,
                "후보 중 바꿀 곳의 범위를 정확히 지정해 다시 호출하세요.",
            )
        first = old_lines[0].strip()
        hits = [i + 1 for i, line in enumerate(lines) if first and line.strip() == first][:MAX_CANDIDATES]
        hint = f" old_text 첫 줄과 같은 줄: {', '.join(f'L{n}' for n in hits)}." if hits else ""
        return _fail(
            "not_found", f"old_text가 {start}-{end}줄의 현재 내용과 다름: {shown}",
            "이전 내용이 파일에 없습니다. 이미 바뀌었을 수 있습니다." + hint + "\n" + near,
            "위 현재 내용을 기준으로 old_text와 범위를 맞춰 다시 호출하세요(이미 원하는 상태면 고치지 않아도 됩니다).",
        )

    def _write(self, env: ToolEnv, path: Path, shown: str, lines: list[str], new_lines: list[str],
               start: int, end: int, *, crlf: bool, bom: bool, trailing: bool, created: bool, backup: Any = None) -> ToolResult:
        result = lines[:start - 1] + new_lines + lines[end:]
        body = "\n".join(result) + ("\n" if result and trailing else "")
        if crlf:
            body = body.replace("\n", "\r\n")
        data = (BOM if bom else b"") + body.encode("utf-8")
        ws = env.workspace
        try:
            if backup is not None:  # 되돌릴 방법이 없으므로 쓰기 직전에 원본을 백업한다(첫 수정만)
                backup.prepare(path)
            ws.fs.write_bytes(path, data)
        except OSError as exc:
            raise fs_error_to_tool_error(exc, action="쓰기", target=shown) from exc
        env.read_cache.invalidate(path)
        env.artifacts.record(shown, "생성" if created else "수정")
        ledger = getattr(env, "process_file_ledger", None)
        if created and ledger is not None:  # 2F-27: 어부바가 만든 파일은 장부에 적어 나중에 지울 때 알아본다
            ledger.record_file(path)

        last = start + len(new_lines) - 1
        lo, hi = max(1, start - 2), min(len(result), max(last, start) + 2)
        context = render_numbered(result, lo, hi) if result else "(빈 파일)"
        verb = "새 파일을 만들었습니다" if created else f"{start}-{end}줄을 {len(new_lines)}줄로 바꿨습니다"
        return ToolResult(
            True,
            f"[{shown}] {verb}(전체 {len(lines)}→{len(result)}줄). 수정 뒤 해당 부분:\n{context}",
        )
