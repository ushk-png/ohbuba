"""점검 A 중간(2) 데이터 안정성: 동시 쓰기와 원자적 쓰기."""

from __future__ import annotations

import os
import threading

import pytest
import yaml

from ohbuba import config_store
from ohbuba.memory.store import Entry, MemoryStore


def _run_threads(target, n: int = 2) -> list[BaseException]:
    errors: list[BaseException] = []

    def wrap(i: int) -> None:
        try:
            target(i)
        except BaseException as exc:  # noqa: BLE001 - 시험에서 모든 실패를 모은다
            errors.append(exc)

    threads = [threading.Thread(target=wrap, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    return errors


def test_memory_adds_from_two_threads_keep_every_entry(tmp_path):
    def add(i: int) -> None:
        store = MemoryStore(tmp_path / "home", "p1")  # 웹과 커널처럼 저장소 객체가 따로 있다
        for k in range(60):
            store.add(Entry(store.new_id(), "확인됨", "2026-12-18 10:00", f"s{i}", f"스레드{i} 기억 {k}", "user"))

    assert _run_threads(add) == []
    entries = MemoryStore(tmp_path / "home", "p1").load("user")
    assert len(entries) == 120
    assert not list((tmp_path / "home" / "memory").glob("*.tmp"))


def test_config_updates_from_two_threads_keep_both_values(ohbuba_home):
    keys = ("limits.hard_max_minutes", "channels.web.port")

    def update(i: int) -> None:
        for k in range(25):
            config_store.update({keys[i]: (10 + k % 5) if i == 0 else 9000 + k})

    assert _run_threads(update) == []
    raw = yaml.safe_load((ohbuba_home / "config.yaml").read_text(encoding="utf-8"))
    assert raw["limits"]["hard_max_minutes"] == 14 and raw["channels"]["web"]["port"] == 9024
    assert not list(ohbuba_home.glob("*.tmp"))


def test_write_private_replaces_whole_file_and_leaves_no_temp(tmp_path):
    from ohbuba.fileio import write_private

    path = tmp_path / "d" / "state.json"
    path.parent.mkdir()
    write_private(path, "첫째")
    write_private(path, b"second")
    assert path.read_bytes() == b"second"
    assert [p.name for p in path.parent.iterdir()] == ["state.json"]
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600


def test_write_private_from_many_threads_never_fails(tmp_path):
    from ohbuba.fileio import write_private

    path = tmp_path / "same.json"
    assert _run_threads(lambda i: [write_private(path, f"{i}-{k}") for k in range(40)], n=4) == []
    assert path.read_text(encoding="utf-8").count("-") == 1
    assert [p.name for p in tmp_path.iterdir()] == ["same.json"]


def test_write_private_keeps_old_file_when_writing_fails(tmp_path, monkeypatch):
    from ohbuba import fileio

    path = tmp_path / "keep.txt"
    fileio.write_private(path, "old")

    def broken(fd):
        raise OSError("디스크 오류")

    monkeypatch.setattr(fileio.os, "fsync", broken)
    with pytest.raises(OSError):
        fileio.write_private(path, "new")
    assert path.read_text(encoding="utf-8") == "old"
    assert [p.name for p in tmp_path.iterdir()] == ["keep.txt"]


def test_write_private_retries_a_busy_target_on_windows(tmp_path, monkeypatch):
    from ohbuba import fileio

    path = tmp_path / "busy.txt"
    real_replace = os.replace
    calls = []

    def busy_twice(src, dst):
        calls.append(dst)
        if len(calls) <= 2:
            raise PermissionError(13, "Access is denied")  # Windows: 다른 스레드가 대상을 바꿔 끼우는 중
        real_replace(src, dst)

    monkeypatch.setattr(fileio.os, "replace", busy_twice)
    monkeypatch.setattr(fileio.os, "name", "nt")
    monkeypatch.setattr(fileio.time, "sleep", lambda s: None)
    fileio.write_private(path, "ok")
    assert path.read_text(encoding="utf-8") == "ok" and len(calls) == 3
