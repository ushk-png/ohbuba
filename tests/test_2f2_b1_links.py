"""2F-2 B1: 민감 경로는 입력 글자와 링크를 푼 실제 경로 둘 다로 판정한다."""

from __future__ import annotations

from ohbuba.safety import shellrisk
from sensitive_rig import FAKE, fake_home, link, run


def _ws(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    return ws


def _sensitive(command: str, ws, home) -> bool:
    risks = shellrisk.assess(command, shell="posix", workspace=ws.as_posix(), home=home.as_posix())
    return any(r.category == "sensitive_read" for r in risks)


def test_shell_word_through_a_workspace_link_is_sensitive(tmp_path, monkeypatch):
    home, ws = fake_home(tmp_path, monkeypatch), _ws(tmp_path)
    link(ws / "keys", home / ".ssh", directory=True)
    assert _sensitive("cat keys/config", ws, home)
    assert _sensitive("cat keys/new-file-that-does-not-exist", ws, home)  # 없는 파일도 앞부분까지 푼다
    assert _sensitive("grep x --file=keys/config .", ws, home)  # 옵션 값
    assert not _sensitive("cat notes.txt", ws, home)


def test_link_chain_and_relative_link_target(tmp_path, monkeypatch):
    home, ws = fake_home(tmp_path, monkeypatch), _ws(tmp_path)
    link(ws / "a", "../home/.ssh", directory=True)
    link(ws / "b", "a", directory=True)
    assert _sensitive("cat b/config", ws, home)


def test_file_tool_reading_through_a_link_is_flagged(tmp_path, monkeypatch):
    home = fake_home(tmp_path, monkeypatch)
    ws = _ws(tmp_path)
    link(ws / "keys", home / ".ssh", directory=True)
    approver, _, _ = run(tmp_path, "medium_up", "파일을 봐줘", ("files_read", {"path": "keys/config"}))
    assert any("민감한 경로" in r for c in approver.cards for r in c.reasons)


def test_loops_dangling_links_and_long_names_do_not_raise(tmp_path, monkeypatch):
    home, ws = fake_home(tmp_path, monkeypatch), _ws(tmp_path)
    link(ws / "loop1", "loop2")
    link(ws / "loop2", "loop1")
    link(ws / "dangling", "nowhere/at/all")
    for command in ("cat loop1", "cat dangling", "cat " + "x" * 5000, "cat " + "a/" * 3000, "echo \x00"):
        assert not _sensitive(command, ws, home)
    assert _sensitive("cat loop1/../.ssh/x", ws, home)  # 풀지 못해도 입력 글자 판정은 그대로


def test_search_does_not_return_content_through_a_link(tmp_path, monkeypatch):
    home = fake_home(tmp_path, monkeypatch)
    link(_ws(tmp_path) / "notes.txt", home / ".ssh" / "config")
    _, result, _ = run(tmp_path, "high_only", "표식을 찾아줘", ("files_search", {"pattern": "표식"}))
    assert FAKE not in result
