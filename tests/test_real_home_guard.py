"""시험 도우미와 확인 스크립트가 실제 홈에 쓰지 않는다. 안전장치가 고장 나도 실제 홈에 쓰지 않도록, 조립까지 가는 시험은 가짜 홈을 쓴다."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

import real_home_guard
from fakes import make_rig
from real_home_guard import require_temp_home

ROOT = Path(__file__).resolve().parents[1]
ACCOUNT_HOME = Path.home() / ".ohbuba"  # 시험이 HOME을 바꾸기 전의 실제 홈


def test_a_temporary_folder_passes(tmp_path, monkeypatch):
    monkeypatch.setenv("OHBUBA_HOME", str(tmp_path / "state"))
    require_temp_home()


def test_a_fake_home_passes_even_when_home_points_there(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("OHBUBA_HOME", str(tmp_path / ".ohbuba"))
    require_temp_home()


@pytest.mark.parametrize("value", [None, "", str(ACCOUNT_HOME), str(ACCOUNT_HOME / "sub"), str(ACCOUNT_HOME).upper()],
                         ids=["unset", "empty", "real", "inside_real", "other_case"])
def test_unset_or_real_home_stops(value, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))  # HOME을 바꿔도 실제 홈을 알아본다
    if value is None:
        monkeypatch.delenv("OHBUBA_HOME")
    else:
        monkeypatch.setenv("OHBUBA_HOME", value)
    with pytest.raises(RuntimeError, match="임시 폴더"):
        require_temp_home()


def test_a_link_to_the_real_home_stops(tmp_path, monkeypatch):
    link = tmp_path / "link"
    try:
        link.symlink_to(ACCOUNT_HOME, target_is_directory=True)
    except OSError:
        pytest.skip("링크를 만들 수 없다")
    monkeypatch.setenv("OHBUBA_HOME", str(link))
    with pytest.raises(RuntimeError):
        require_temp_home()


@pytest.mark.parametrize("unset", [True, False], ids=["unset", "real"])
def test_make_rig_stops_before_writing(unset, tmp_path, monkeypatch):
    pretend = tmp_path / "home" / ".ohbuba"  # 실제 홈인 척하는 가짜 폴더
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setattr(real_home_guard, "real_home", lambda: pretend)
    if unset:
        monkeypatch.delenv("OHBUBA_HOME")
    else:
        monkeypatch.setenv("OHBUBA_HOME", str(pretend))
    with pytest.raises(RuntimeError):
        make_rig(tmp_path, [])
    assert not pretend.exists()


def test_the_demo_script_stops_without_a_temporary_home(tmp_path):
    env = {k: v for k, v in os.environ.items() if k != "OHBUBA_HOME"}
    env.update({"HOME": str(tmp_path), "USERPROFILE": str(tmp_path), "PYTHONPATH": str(ROOT / "src"), "PYTHONUTF8": "1"})
    done = subprocess.run([sys.executable, str(ROOT / "scripts" / "usability_demo.py")], env=env, capture_output=True,
                          encoding="utf-8", timeout=60)
    assert done.returncode != 0 and "임시 폴더" in done.stderr
    assert not (tmp_path / ".ohbuba").exists()
