"""초보자 시험에서 나온 화면 문제(Rev 1.4 묶음 B)의 시험."""

from __future__ import annotations

import pytest

from ohbuba.safety import cardfacts


@pytest.mark.parametrize("command, needle", [
    ("pip install python-pptx", "설치"),
    ("python3 -m pip install requests", "설치"),
    ("rm -rf ~/Library/Caches/pip", "지웁니다"),
    ("ls -la ~/Downloads", "읽기만"),
    ("du -sh ~/Library", "읽기만"),
    ("python3 -c \"print(1+1)\"", "파이썬 한 줄"),
    ("python3 hello.py", "파이썬 프로그램"),
    ("gcc -o scores scores.c", "컴파일"),
    ("python3 -m unittest tests.test_x", "테스트"),
])
def test_plain_line_describes_common_commands(command, needle):
    assert needle in cardfacts.plain_line("shell_run", {}, command)


def test_plain_line_warns_when_listing_personal_folders():
    assert "AI 모델에 전달" in cardfacts.plain_line("shell_run", {}, "ls ~/Downloads")
    assert "AI 모델에 전달" not in cardfacts.plain_line("shell_run", {}, "ls src")


def test_plain_line_does_not_call_writes_read_only():
    assert "읽기만" not in cardfacts.plain_line("shell_run", {}, "echo hi > out.txt")
    assert cardfacts.plain_line("shell_run", {}, "unknowntool --x") == ""
    assert cardfacts.plain_line("files_edit", {}, "") == ""


def test_delete_wins_over_read_in_chain():
    assert "지웁니다" in cardfacts.plain_line("shell_run", {}, "ls && rm -rf build")


def test_stop_closes_pending_cards():
    from ohbuba.gateway.web.adapter import WebAdapter

    assert hasattr(WebAdapter, "close_pending_cards")


def _fake_session(tmp_path):
    from types import SimpleNamespace

    repo = tmp_path / "repo"
    wt = tmp_path / "wt"
    repo.mkdir()
    wt.mkdir()
    return SimpleNamespace(workspace=SimpleNamespace(
        original_root=repo, worktree=SimpleNamespace(path=wt, repo_root=repo)))


def test_export_lists_and_reads_only_files_inside_worktree(tmp_path):
    from ohbuba.gateway.web import exports

    session = _fake_session(tmp_path)
    wt = session.workspace.worktree.path
    (wt / "a.txt").write_text("hi", encoding="utf-8")
    (wt / "deck.pptx").write_bytes(b"PK\x00\x03binary")
    (wt / "scores").write_bytes(b"\x7fELF\x00\x00")
    (tmp_path / "secret.txt").write_text("nope", encoding="utf-8")
    (wt / "link.txt").symlink_to(tmp_path / "secret.txt")
    names = ("a.txt", "deck.pptx", "scores", "link.txt", "../secret.txt", "/etc/passwd", "missing.txt")

    files = {f["name"]: f for f in exports.list_files(session, names)}

    assert set(files) == {"a.txt", "deck.pptx", "scores"}
    assert files["deck.pptx"]["binary"] and not files["deck.pptx"]["byproduct"]
    assert files["scores"]["byproduct"]  # 확장자 없는 컴파일 산출물
    assert exports.read_file(session, "deck.pptx") == ("deck.pptx", b"PK\x00\x03binary")
    for bad in ("link.txt", "../secret.txt", "/etc/passwd", "", "missing.txt", ".."):
        assert exports.read_file(session, bad) is None


def test_export_zip_skips_unsafe_names(tmp_path):
    import io
    import zipfile

    from ohbuba.gateway.web import exports

    session = _fake_session(tmp_path)
    (session.workspace.worktree.path / "a.txt").write_text("hi", encoding="utf-8")
    data = exports.make_zip(session, ["a.txt", "../x", "/etc/passwd"])
    assert data is not None
    assert zipfile.ZipFile(io.BytesIO(data)).namelist() == ["a.txt"]
    assert exports.make_zip(session, ["../x"]) is None


def test_web_upload_rejection_has_alternative_hint():
    import inspect

    from ohbuba.attachments.store import format_hint
    from ohbuba.gateway.web import server

    assert "한글에서" in format_hint("hwp") and "txt" in format_hint("zzz")
    assert "format_hint(ext)" in inspect.getsource(server)  # 웹 업로드 거절 메시지가 같은 안내를 쓴다


def test_static_beginner_texts():
    from pathlib import Path

    static = Path(__file__).resolve().parents[1] / "src" / "ohbuba" / "gateway" / "web" / "static"
    guide = (static / "guide.js").read_text(encoding="utf-8")
    home = (static / "home.js").read_text(encoding="utf-8")
    app = (static / "app.js").read_text(encoding="utf-8")
    assert "모델 연결이 아직 안 됐습니다" in guide and "⌘+스페이스" in guide
    assert "코딩 숙제" in home and "README" not in home and "/예약" not in home
    assert "refreshFiles" in app and "closeOpenCards" in app and "내용을 입력하거나" in app


def test_changed_files_keeps_korean_names_and_skips_internal_dirs(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from gitrepo import git, make_repo, use_fixture_identity
    from ohbuba.gateway.web import exports

    use_fixture_identity(monkeypatch)
    repo = make_repo(tmp_path / "repo", {"a.txt": "one\n"})
    base = git(repo, "rev-parse", "HEAD").strip()
    (repo / "성적_평균.png").write_bytes(b"\x89PNG\0")
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    (repo / ".ohbuba").mkdir()
    (repo / ".ohbuba" / "x").write_text("x", encoding="utf-8")
    session = SimpleNamespace(workspace=SimpleNamespace(
        original_root=repo, worktree=SimpleNamespace(path=repo, repo_root=repo, base_commit=base)))

    names = exports.changed_files(session)

    assert set(names) == {"a.txt", "성적_평균.png"}
    assert {f["name"] for f in exports.list_files(session, names)} == {"a.txt", "성적_평균.png"}
