"""도구 시험 격리: 임시 HOME, 줄인 PATH(임시 bin과 git이 있는 폴더만). 실제 사용자 폴더를 보지 않는다."""

from __future__ import annotations

import os
import shutil

import pytest


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    git = shutil.which("git")
    path = os.pathsep.join([str(fake_bin)] + ([os.path.dirname(git)] if git else []))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("PATH", path)
    monkeypatch.setenv("FAKE_SECRET_TOKEN", "ghp_" + "S" * 36)  # 도구에 넘기지 않아야 하는 가짜 비밀
    return home
