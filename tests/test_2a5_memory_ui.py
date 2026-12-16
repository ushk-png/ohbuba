"""2A-5: 원격 보기 제한, 웹 기억 탭 처리부, doctor 기억 점검, 설정 버전."""

from __future__ import annotations

import os
import sys

import pytest

from fakes import make_rig
from ohbuba.commands import handle_command
from ohbuba.config import Config, ohbuba_home
from ohbuba.config_schema import CONFIG_VERSION, defaults
from ohbuba.gateway.web.run import memory_api
from ohbuba.memory.doctor import memory_checks
from ohbuba.models.fake import text_response
from ohbuba.sessionlog import SessionLog

SAID = "나는 존댓말 답변을 선호해"


def rig_with(tmp_path, n=7, cfg=None):
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    rig = make_rig(tmp_path, [text_response("x")], workspace_root=ws, config=cfg)
    for i in range(n):
        rig.kernel._memory.save(f"존댓말 선호 {i} " + "가" * 100, scope="user", evidence=SAID, observed=bool(i % 2),
                                user_texts=[SAID])
    return rig


def test_telegram_view_is_truncated_limited_and_read_mostly(tmp_path):
    rig = rig_with(tmp_path)
    run = lambda line: handle_command(line, rig.kernel, rig.observer, "telegram")  # noqa: E731
    listing = run("/기억")
    assert "기억 7개" in listing and "…" in listing and "가" * 100 not in listing
    assert all(len(row) < 200 for row in listing.splitlines())
    found = run("/기억 검색 존댓말")
    assert found.count("[m-") == 5 and "이 컴퓨터에서만" in found
    for blocked in ("/기억 수정 m-x 새 내용", "/기억 모드 off", "/기억 새로고침", "/기억 프로젝트 연결 /a"):
        assert "이 컴퓨터" in run(blocked)
    eid = rig.kernel._memory.store.active()[0].id
    assert "삭제했습니다" in run(f"/기억 삭제 {eid}") and "되살렸습니다" in run("/기억 되돌리기")
    # 로컬에서는 전체가 보인다
    assert "가" * 100 in handle_command("/기억", rig.kernel, rig.observer, "cli")


def test_remote_view_off_hides_list_and_search_remotely_only(tmp_path):
    cfg = Config()
    cfg.raw["memory"]["remote_view"] = False
    rig = rig_with(tmp_path, 2, cfg)
    assert "보여 주지 않도록" in handle_command("/기억", rig.kernel, rig.observer, "telegram")
    assert "보여 주지 않도록" in handle_command("/기억 검색 존댓말", rig.kernel, rig.observer, "telegram")
    assert "기억 2개" in handle_command("/기억", rig.kernel, rig.observer, "web")


def test_web_memory_tab_list_filter_search_edit_delete_undo(tmp_path):
    rig = rig_with(tmp_path, 4)
    k = rig.kernel
    allv = memory_api(k, {"op": "list"}, False)
    assert len(allv["items"]) == 4 and allv["editable"] and allv["mode"] == "auto"
    obs = memory_api(k, {"op": "list", "kind": "관찰, 미확인"}, False)["items"]
    assert obs and all(i["kind"] == "관찰, 미확인" for i in obs)
    assert len(memory_api(k, {"op": "list", "q": "존댓말"}, False)["items"]) == 4
    first = allv["items"][0]["id"]
    assert "수정했습니다" in memory_api(k, {"op": "update", "id": first, "text": "새 내용입니다"}, False)["message"]
    assert "삭제했습니다" in memory_api(k, {"op": "delete", "id": first}, False)["message"]
    assert "되살렸습니다" in memory_api(k, {"op": "undo"}, False)["message"]
    assert "저장 모드를 off" in memory_api(k, {"op": "mode", "mode": "off"}, False)["message"]
    remote = memory_api(k, {"op": "list"}, True)
    assert not remote["editable"] and all(len(i["text"]) <= 81 for i in remote["items"])
    assert "이 컴퓨터" in memory_api(k, {"op": "update", "id": first, "text": "x"}, True)["message"]


def test_web_static_has_the_memory_tab():
    from ohbuba.gateway.web.server import static_dir
    html = (static_dir() / "index.html").read_text(encoding="utf-8")
    js = (static_dir() / "app.js").read_text(encoding="utf-8")
    assert 'id="panel-memory"' in html and "/api/memory" in js


def levels(checks):
    return {name: lv for lv, name, _, _ in checks}


def test_doctor_memory_checks_ok_broken_and_rebuild(tmp_path):
    home = ohbuba_home()
    raw = defaults()
    assert levels(memory_checks(home, raw))["세션 색인"] == "ok"  # 아직 기록 없음
    rig = rig_with(tmp_path, 2)
    rig.kernel.handle("안녕")
    got = levels(memory_checks(home, raw))
    assert got["세션 색인"] == "ok" and got["기억 파일 형식"] == "ok" and got["기억 변경 기록"] == "ok"
    if sys.platform != "win32":
        assert got["기억 파일 권한"] == "ok"
        os.chmod(home / "memory" / "user.md", 0o644)
        assert levels(memory_checks(home, raw))["기억 파일 권한"] == "warn"
    path = home / "memory" / "user.md"
    path.write_text(path.read_text(encoding="utf-8") + "\n깨진 줄\n", encoding="utf-8")
    assert levels(memory_checks(home, raw))["기억 파일 형식"] == "warn"
    log = rig.kernel._session_log  # 실행 중인 ohbuba의 연결로 어긋난 행을 만든다
    log._db.execute("INSERT INTO messages(ts, session_id, project, project_path, role, text, indexed) "
                   "VALUES (9e9, 's', 'p', 'p', 'user', '고아 기록', 1)")
    log._db.execute("COMMIT")
    assert levels(memory_checks(home, raw))["세션 색인"] == "warn"
    assert levels(memory_checks(home, raw, rebuild=True))["세션 색인"] == "ok"
    off = defaults()
    off["memory"]["enabled"] = False
    assert [c[1] for c in memory_checks(home, off)] == ["기억"]


def test_old_sessions_are_reported(tmp_path):
    home = ohbuba_home()
    log = SessionLog(home / "state.db")
    log.record("s", "p", "user", "아주 오래된 이야기", ts=1.0)
    log.index_pending()
    log._db.close()
    names = [c[1] for c in memory_checks(home, defaults())]
    assert "오래된 세션 기록" in names


def test_config_version_bumped_and_remote_view_default():
    assert CONFIG_VERSION == 12 and defaults()["memory"]["remote_view"] is True


@pytest.mark.parametrize("bad", [0, -3])
def test_bad_numeric_limits_fall_back_to_defaults(bad):
    from ohbuba.memory.manager import MemorySettings
    s = MemorySettings.from_raw({"memory": {"max_entries": bad, "max_entry_chars": bad, "max_saves_per_day": bad}})
    assert (s.max_entries, s.max_entry_chars, s.max_saves_per_day) == (200, 300, 20)
