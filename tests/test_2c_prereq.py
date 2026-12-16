"""Rev 2.9 선행 수정: P2 기록 DB 권한 600, P3 읽기 경로 판정(링크 해석·구성요소 비교·OS별 대소문자). 모델 없음.
P1(묶음 삭제 승인·거절)은 PR #40의 tests/test_rev25_review_followup.py가 확인한다."""

from __future__ import annotations

import os
import stat
import sys

import pytest

from ohbuba.dbconn import SharedDb
from ohbuba.safety.audit import AuditLog
from ohbuba.safety.pathcheck import is_within
from ohbuba.safety.paths import inside

posix_only = pytest.mark.skipif(os.name == "nt", reason="Windows에는 권한 비트가 없다(P2는 Windows 미적용)")


def mode(path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


@posix_only
def test_p2_new_and_existing_state_db_and_wal_shm_files_are_600(tmp_path):
    new = tmp_path / "new.db"
    db = SharedDb(new)
    db.execute("CREATE TABLE t (x)")
    db.execute("INSERT INTO t VALUES (1)")
    assert mode(new) == 0o600
    for suffix in ("-wal", "-shm"):
        extra = tmp_path / ("new.db" + suffix)
        if extra.exists():
            assert mode(extra) == 0o600, suffix
    db.close()
    old = tmp_path / "old.db"
    old.write_bytes(b"")
    os.chmod(old, 0o644)
    (tmp_path / "old.db-wal").write_bytes(b"")
    os.chmod(tmp_path / "old.db-wal", 0o644)  # 이미 있는 wal도 열 때 고친다
    db2 = SharedDb(old)
    db2.execute("CREATE TABLE t (x)")
    assert mode(old) == 0o600 and mode(tmp_path / "old.db-wal") == 0o600
    db2.close()
    audit = AuditLog(tmp_path / "audit.db", "s1")  # 감사 표를 쓰는 실제 객체도 같다
    assert mode(tmp_path / "audit.db") == 0o600
    audit.close()


def test_p3_links_are_followed_components_are_compared_and_case_follows_the_os(tmp_path):
    ws, outside = tmp_path / "ws", tmp_path / "outside"
    ws.mkdir()
    outside.mkdir()
    (outside / "secret.txt").write_text("x", encoding="utf-8")
    (tmp_path / "build").mkdir()
    (tmp_path / "build_old").mkdir()
    home = str(tmp_path / "home")
    # 구성요소 단위: build와 build_old는 다르다
    assert is_within(tmp_path / "build" / "a", tmp_path / "build") is True
    assert is_within(tmp_path / "build_old" / "a", tmp_path / "build") is False
    assert inside(str(tmp_path / "build_old"), str(tmp_path / "build"), home=home) is False
    assert inside("../outside/secret.txt", str(ws), home=home) is False  # 상대 경로로 나감
    # 링크: 작업 폴더 안의 링크가 밖을 가리키면 밖이다(없는 뒷부분도 링크 쪽 실제 경로로 판정)
    try:
        (ws / "link").symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("이 환경은 심볼릭 링크를 만들 수 없음")
    assert inside("link/secret.txt", str(ws), home=home) is False
    assert inside("link/not-yet.txt", str(ws), home=home) is False
    if os.name != "nt":  # `링크/..`: POSIX는 링크를 따라간 뒤 접는다. Windows는 운영체제가 글자로 먼저 접어서 이 구별이 없다
        assert inside("link/../ws/a.txt", str(ws), home=home) is True and inside("link/../outside/x", str(ws), home=home) is False
    (ws / "real").mkdir()
    assert inside("real/a.txt", str(ws), home=home) is True and inside(str(ws), str(ws), home=home) is True
    # 대소문자: Linux는 구분, macOS·Windows는 구분하지 않는다(OS별 분기를 양쪽 모두 직접 확인)
    # (디스크에 없는 경로로 확인한다: 대소문자 비구분 파일 시스템에서는 실제 경로를 풀 때 이미 같은 글자로 돌아온다)
    assert is_within("/Zz/build/a", "/zz/build", case_sensitive=True) is False
    assert is_within("/Zz/build/a", "/zz/build", case_sensitive=False) is True
    expected_here = not sys.platform.startswith("linux")
    assert is_within("/Zz/Qq/a", "/zz/qq") is expected_here  # 디스크에 없는 경로: 이 OS의 기본 규칙


def test_p3_reading_through_a_link_that_points_outside_shows_the_outside_read_card(tmp_path):
    from fakes import ScriptedApprover, make_rig
    from ohbuba.models.fake import text_response, tool_response

    ws, outside = tmp_path / "ws", tmp_path / "outside"
    ws.mkdir()
    outside.mkdir()
    (outside / "secret.txt").write_text("바깥 파일\n", encoding="utf-8")
    (ws / "inner.txt").write_text("안쪽 파일\n", encoding="utf-8")
    try:
        (ws / "link").symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("이 환경은 심볼릭 링크를 만들 수 없음")
    approver = ScriptedApprover(False)
    rig = make_rig(tmp_path, [tool_response(("files_read", {"path": "inner.txt"})),
                              tool_response(("files_read", {"path": "link/secret.txt"})), text_response("끝")],
                   approver=approver, workspace_root=ws)
    rig.kernel.handle("읽어줘")
    assert len(approver.cards) == 1  # 안쪽 파일은 카드 없이, 링크로 나가는 파일만 카드
    assert "작업 공간 밖 읽기: link/secret.txt" in "".join(approver.cards[0].reasons)
