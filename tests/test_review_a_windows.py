"""점검 A 중간(4) Windows·시험 빈틈: 어느 OS에서나 도는 Windows 모양 판정과 Windows에서만 도는 실제 확인."""

from __future__ import annotations

import json
import sys

import pytest

from ohbuba.tools.base import ToolEnv, ToolLimits, ToolRegistry
from ohbuba.tools.shell_run import ShellRun
from ohbuba.tools.workspace import Workspace


def shell(root, **args):
    env = ToolEnv(Workspace([root]), ToolLimits())
    return ToolRegistry([ShellRun()]).execute("shell_run", json.dumps(args), env)


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell 출력 인코딩은 Windows에서만 확인한다")
def test_powershell_output_keeps_korean(tmp_path):
    """PowerShell이 콘솔 코드 페이지로 내보낸 한글을 UTF-8로 풀면 깨진다(점검 A 중간 #12)."""
    (tmp_path / "한글파일.txt").write_text("x", encoding="utf-8")
    r = shell(tmp_path, command="Write-Output '한글 확인'; (Get-ChildItem).Name")
    assert r.ok, r.text
    assert "한글 확인" in r.text and "한글파일.txt" in r.text
