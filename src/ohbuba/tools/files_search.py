"""files_search: 정규식으로 작업 공간의 파일 내용을 찾는다. grep을 부르지 않고 Python으로 구현한다."""

from __future__ import annotations

import fnmatch
import os
import re
import time
from typing import Any

from ohbuba.attachments.names import is_other_session_upload
from ohbuba.config import ohbuba_home
from ohbuba.errors import ToolError
from ohbuba.safety.actions import ActionClass
from ohbuba.safety.paths import is_sensitive_path
from ohbuba.safety.scope import Scope, protected_link_target, under_ohbuba_home
from ohbuba.tools.base import ToolEnv, ToolResult, load_description
from ohbuba.tools.files_read import decode_text
from ohbuba.tools.fs import RealFileSystem, fs_error_to_tool_error

MAX_FILE_BYTES = 2_000_000
MAX_LINE_CHARS = 200
TIME_BUDGET_SEC = 20.0


class FilesSearch:
    name = "files_search"
    extra_folders = "read"  # 설정의 접근 폴더를 받는다
    action_class = ActionClass.READ
    approval_scope = Scope.READ
    path_params = ("path",)
    external_source = True
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string"},
            "path": {"type": "string"},
            "glob": {"type": "string"},
            "ignore_case": {"type": "boolean"},
            "max_results": {"type": "integer", "minimum": 1, "maximum": 200},
        },
        "required": ["pattern"],
    }

    def description(self) -> str:
        return load_description(self.name)

    def run(self, args: dict[str, Any], env: ToolEnv) -> ToolResult:
        ws = env.workspace
        flags = re.IGNORECASE if args.get("ignore_case") else 0
        try:
            regex = re.compile(args["pattern"], flags)
        except re.error as exc:
            raise ToolError(
                f"정규식이 올바르지 않음: {args['pattern']}",
                f"{exc}",
                "정규식을 고쳐 다시 호출하세요. 글자 그대로 찾으려면 특수문자를 \\로 이스케이프하세요.",
            ) from exc
        base = ws.resolve(args.get("path", "."), allow_outside=env.outside_ok, allow_uploads=True, extra="read", uploads_session=env.session_id)
        shown_base = ws.display(base)
        try:
            base_is_dir = ws.fs.is_dir(base)
            base_is_file = False if base_is_dir else ws.fs.is_file(base)
        except OSError as exc:
            raise fs_error_to_tool_error(exc, action="검색", target=shown_base) from exc
        if not (base_is_dir or base_is_file):
            raise ToolError(
                f"검색할 경로가 없음: {shown_base}",
                "작업 공간 안에 그 파일이나 폴더가 없습니다.",
                "path를 생략하면 작업 공간 전체를 검색합니다.",
            )
        if base_is_dir and isinstance(ws.fs, RealFileSystem):
            try:
                with os.scandir(base):
                    pass
            except OSError as exc:
                raise fs_error_to_tool_error(exc, action="검색", target=shown_base) from exc
        glob = args.get("glob")
        limit = min(args.get("max_results", env.limits.search_max_results), 200)
        deadline = time.monotonic() + TIME_BUDGET_SEC

        found: list[str] = []
        more = timed_out = False
        files_scanned = skipped_sensitive = skipped_own = 0
        own_home, user_home = str(ohbuba_home()), os.path.expanduser("~")
        # 위 폴더를 찾을 때 OhBuba 설정 폴더(스킬 본문 등)는 건너뛴다. 그 폴더를 직접 찾을 때만 본다(점검 A 낮음 5-12)
        inside_own = under_ohbuba_home(str(base), ohbuba_home=own_home, home=user_home)
        too_big: list[str] = []  # 크기 상한을 넘어 검사하지 않은 파일(알리지 않으면 "없음"으로 오해한다)
        binary: list[str] = []
        for file in ws.fs.walk_files(base):
            if time.monotonic() > deadline:
                timed_out = True
                break
            if is_other_session_upload(file, env.session_id):
                continue  # 위 폴더를 찾아도 다른 대화의 첨부는 건너뛴다
            rel = ws.display(file)
            if is_sensitive_path(rel) or is_sensitive_path(str(file), base=str(base)) or protected_link_target(
                    str(file), ohbuba_home=str(ohbuba_home()), home=os.path.expanduser("~"), base=str(base)):  # 링크를 푼 경로도 본다. 비밀 파일의 내용은 검색 결과로 새지 않게 건너뛴다
                skipped_sensitive += 1
                continue
            if not inside_own and under_ohbuba_home(str(file), ohbuba_home=own_home, home=user_home):
                skipped_own += 1
                continue
            if glob and not (
                fnmatch.fnmatch(rel, glob) or ("/" not in glob and fnmatch.fnmatch(file.name, glob))
            ):
                continue
            try:
                data = ws.fs.read_bytes(file)
            except OSError:
                continue
            if b"\x00" in data[:8192]:  # 큰 이진 파일이 "큰 파일" 목록을 채워 큰 글 파일 이름을 가리지 않게 먼저 본다
                binary.append(rel)
                continue
            if len(data) > MAX_FILE_BYTES:
                too_big.append(f"{rel}({len(data) / 1_000_000:.1f}MB)")
                continue
            files_scanned += 1
            text = decode_text(data)[0]
            for number, line in enumerate(text.splitlines(), start=1):
                if regex.search(line):
                    if len(found) >= limit:
                        more = True
                        break
                    shown = line if len(line) <= MAX_LINE_CHARS else line[:MAX_LINE_CHARS] + "…"
                    found.append(f"{rel}:{number}:{shown}")
            if more:
                break

        head = f'검색 "{args["pattern"]}": 파일 {files_scanned}개 검사, 결과 {len(found)}개'
        skipped = _skipped_lines(too_big, binary)
        if not found:
            note = " (시간 제한으로 일부만 검사함)" if timed_out else ""
            return ToolResult(True, "\n".join([f"{head}{note}", "검사한 파일에는 일치하는 줄이 없습니다. "
                                                "패턴이나 glob을 바꿔 보세요.", *skipped]))
        lines = [head + ("+" if more else ""), *found, *skipped]
        if skipped_sensitive:
            lines.append(f"(비밀 파일 {skipped_sensitive}개는 내용을 검색하지 않고 건너뜀)")
        if skipped_own:
            lines.append(f"(OhBuba 설정 폴더 안 파일 {skipped_own}개는 건너뜀)")
        if more:
            lines.append(
                f"…[처음 {len(found)}개만 보임, 더 있음. 패턴이나 path/glob을 좁혀 다시 검색할 것]"
            )
        if timed_out:
            lines.append("…[시간 제한으로 일부 파일은 검사하지 못함]")
        return ToolResult(True, "\n".join(lines), truncated=more)


def _skipped_lines(too_big: list[str], binary: list[str]) -> list[str]:
    """검사하지 않은 파일 안내. 이 파일들 안에 찾는 줄이 있을 수 있다."""
    out = []
    if too_big:
        names = ", ".join(too_big[:5]) + (f" 외 {len(too_big) - 5}개" if len(too_big) > 5 else "")
        out.append(f"(크기 상한 {MAX_FILE_BYTES // 1_000_000}MB를 넘어 검사하지 않은 파일 {len(too_big)}개: {names}. "
                   "이 파일 안은 찾지 않았으니 shell_run으로 찾을 것)")
    if binary:
        out.append(f"(이진 파일 {len(binary)}개는 검사하지 않음)")
    return out
