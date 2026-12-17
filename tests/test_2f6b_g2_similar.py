"""2F-6b G2: 파일이 없을 때 같은 폴더의 비슷한 이름을 최대 3개 알려 준다. 민감·보호 이름은 알리지 않는다."""

from __future__ import annotations

import pytest

from sensitive_rig import FAKE, fake_home, run

HINT = "혹시 이 파일인가요"


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    fake_home(tmp_path, monkeypatch)
    (tmp_path / "ws").mkdir()


def _put(folder, *names):
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        (folder / name).write_text(FAKE, encoding="utf-8")


def _read(tmp_path, path, **kw):
    return run(tmp_path, "high_only", "읽어줘", ("files_read", {"path": path}), **kw)[1]


def test_read_suggests_at_most_three_names_from_the_same_folder_only(tmp_path):
    _put(tmp_path / "ws" / "docs", "report_final.md", "report_final2.md", "report_fina.md", "report_fin.md", "other.txt")
    _put(tmp_path / "ws" / "docs" / "sub", "reprot_final.md")
    out = _read(tmp_path, "docs/reprot_final.md")
    line = next(x for x in out.splitlines() if HINT in x)
    assert "report_final.md" in line and len(line.split(": ", 1)[1].split(", ")) == 3
    assert "sub/" not in line and "other.txt" not in line
    assert "같은 파일이라는 뜻은 아닙니다" in out and FAKE not in out


def test_edit_also_suggests(tmp_path):
    _put(tmp_path / "ws", "report_final.md")
    args = {"path": "reprot_final.md", "start_line": 1, "end_line": 1, "old_text": "a", "new_text": "b"}
    out = run(tmp_path, "high_only", "고쳐줘", ("files_edit", args))[1]
    assert HINT in out and "report_final.md" in out


def test_secret_and_sensitive_names_are_never_candidates(tmp_path):
    _put(tmp_path / "ws", ".env", ".env.local", "server.key", "server.pem", "id_rsa", "auth.json", "credentials.json",
         "server.kex")
    for wanted, hidden in (("server.ke", ("server.key", "server.pem")), (".envv", (".env",)), ("id_rsaa", ("id_rsa",)),
                           ("auth.jsn", ("auth.json",)), ("credential.json", ("credentials.json",))):
        out = _read(tmp_path, wanted)
        hints = "".join(x for x in out.splitlines() if HINT in x)
        assert not any(name in hints for name in hidden), (wanted, hints)


def test_a_link_is_not_a_candidate(tmp_path):
    from sensitive_rig import link

    link(tmp_path / "ws" / "report_final.md", tmp_path / "home" / ".ssh" / "config")
    assert HINT not in _read(tmp_path, "reprot_final.md")


def test_no_hint_in_a_sensitive_folder(tmp_path):
    _put(tmp_path / "ws" / ".aws", "report_final.md")
    out = _read(tmp_path, ".aws/reprot_final.md")
    assert out.startswith("오류") and HINT not in out


def test_no_hint_outside_the_workspace_even_after_approval(tmp_path):
    _put(tmp_path / "elsewhere", "report_final.md")
    out = _read(tmp_path, (tmp_path / "elsewhere" / "reprot_final.md").as_posix())
    assert out.startswith("오류") and HINT not in out


def test_no_hint_in_the_ohbuba_home(tmp_path, ohbuba_home):
    _put(ohbuba_home / "skills", "report_final.md")
    out = _read(tmp_path, (ohbuba_home / "skills" / "reprot_final.md").as_posix())
    assert HINT not in out


def test_too_many_entries_skip_the_hint(tmp_path, monkeypatch):
    from ohbuba.tools import suggest

    monkeypatch.setattr(suggest, "MAX_ENTRIES", 3)
    _put(tmp_path / "ws", "report_final.md", "a", "b", "c")
    assert HINT not in _read(tmp_path, "reprot_final.md")


def test_nothing_similar_keeps_the_old_error(tmp_path):
    _put(tmp_path / "ws", "zzz.bin")
    out = _read(tmp_path, "report.md")
    assert "파일을 찾을 수 없음" in out and HINT not in out
