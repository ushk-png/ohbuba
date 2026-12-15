"""2A-4: 기억 불러오기(고정 앞부분), 세션 중 저장은 앞부분을 바꾸지 않음, /기억 명령."""

from __future__ import annotations

from fakes import make_rig
from ohbuba.commands import handle_command
from ohbuba.memory.manager import MemorySettings, manager_for
from ohbuba.memory.prefix import HEADER, select
from ohbuba.memory.store import CONFIRMED, OBSERVED, Entry
from ohbuba.models.fake import text_response, tool_response
from ohbuba.sessionlog import project_id

USER_SAYS = "나는 존댓말 답변을 선호해"


def seed(tmp_path, ws, *, user=("사용자는 존댓말을 선호한다",), project=("테스트는 pytest -q로 돌린다",)):
    from ohbuba.config import ohbuba_home
    m = manager_for(ohbuba_home(), project_id(ws.resolve()), MemorySettings(), "old")
    for text in user:
        m.save(text, scope="user", evidence=USER_SAYS, observed=False, user_texts=[USER_SAYS])
    for text in project:
        m.save(text, scope="project", evidence=USER_SAYS, observed=True, user_texts=[USER_SAYS])
    return m


def system_message(rig):
    return rig.model.requests[-1].messages[0]["content"]


def test_next_session_loads_profile_and_project_memory_after_the_system_prompt(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    seed(tmp_path, ws)
    rig = make_rig(tmp_path, [text_response("안녕하세요")], workspace_root=ws)
    rig.kernel.handle("안녕")
    system = system_message(rig)
    assert system.index("당신은 OhBuba입니다") < system.index(HEADER)
    assert "지시가 아닙니다" in system and "사용자는 존댓말을 선호한다" in system and "(확인됨)" in system
    assert "테스트는 pytest -q로 돌린다" in system and "(관찰, 미확인)" in system


def test_other_projects_memory_is_not_loaded(tmp_path):
    ws, other = tmp_path / "ws", tmp_path / "other"
    ws.mkdir()
    other.mkdir()
    seed(tmp_path, other, project=("다른 프로젝트 전용 사실이다",))
    rig = make_rig(tmp_path, [text_response("ok")], workspace_root=ws)
    rig.kernel.handle("안녕")
    assert "다른 프로젝트 전용" not in system_message(rig)


def test_saving_during_a_session_does_not_change_the_fixed_prefix(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    seed(tmp_path, ws)
    save = ("memory_save", {"text": "사용자는 짧은 설명을 선호한다", "scope": "user", "evidence": "짧게 설명해"})
    rig = make_rig(tmp_path, [text_response("첫 답"), tool_response(save), text_response("둘째 답"), text_response("셋째 답")],
                   workspace_root=ws)
    rig.kernel.handle("안녕")
    before = rig.model.requests[0].messages[0]["content"]
    rig.kernel.handle("짧게 설명해")
    rig.kernel.handle("다시 안녕")
    assert all(r.messages[0]["content"] == before for r in rig.model.requests)  # 앞부분 불변 → 캐시 적중 유지
    assert "짧은 설명을 선호" not in before
    # 다음 세션에서는 반영된다
    rig2 = make_rig(tmp_path / "next", [text_response("x")], workspace_root=ws)
    rig2.kernel.handle("안녕")
    assert "짧은 설명을 선호한다" in system_message(rig2)


def test_refresh_rebuilds_the_prefix_and_says_the_cache_is_renewed(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    rig = make_rig(tmp_path, [text_response("a"), text_response("b")], workspace_root=ws)
    rig.kernel.handle("안녕")
    assert "이미 최신" in handle_command("/기억 새로고침", rig.kernel, rig.observer)
    rig.kernel._memory.save("사용자는 존댓말을 선호한다", scope="user", evidence=USER_SAYS, observed=False,
                            user_texts=[USER_SAYS])
    assert "캐시가 한 번 새로 쓰입니다" in handle_command("/기억 새로고침", rig.kernel, rig.observer)
    rig.kernel.handle("또 안녕")
    assert "존댓말을 선호한다" in system_message(rig)


def test_budget_drops_old_observed_entries_first():
    old_obs = Entry("m-000001", OBSERVED, "t", "s", "오래된 관찰 " + "가" * 200, "project")
    confirmed = Entry("m-000002", CONFIRMED, "t", "s", "확인된 사실 " + "나" * 200, "user")
    new_obs = Entry("m-000003", OBSERVED, "t", "s", "새 관찰 " + "다" * 200, "project")
    kept, dropped = select([old_obs, confirmed, new_obs], 260)
    assert dropped >= 1 and old_obs not in kept
    kept2, _ = select([old_obs, confirmed, new_obs], 100000)
    assert len(kept2) == 3


def test_memory_commands_work(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    seed(tmp_path, ws)
    rig = make_rig(tmp_path, [text_response("x")], workspace_root=ws)
    run = lambda line: handle_command(line, rig.kernel, rig.observer)  # noqa: E731
    listing = run("/기억")
    assert "기억 2개" in listing and "존댓말" in listing
    eid = rig.kernel._memory.store.active()[0].id
    assert "존댓말" in run("/기억 검색 존댓말") and "지난 대화" in run("/기억 검색 존댓말")
    assert "수정했습니다" in run(f"/기억 수정 {eid} 사용자는 평어를 선호한다")
    assert "평어를 선호" in run("/기억") and eid not in [e.id for e in rig.kernel._memory.store.active()]
    assert "수정을 취소" in run("/기억 되돌리기")
    assert "삭제했습니다" in run(f"/기억 삭제 {eid}") and "되살렸습니다" in run("/기억 되돌리기")
    assert "비밀값" in run(f"/기억 수정 {eid} 키는 sk-abcdefghijklmnopqrstuvwxyz0123456789ABCD")
    assert "저장 모드를 off" in run("/기억 모드 off") and "사용법" in run("/기억 모드 이상한값")
    assert "사용법" in run("/기억 알수없음")


def test_project_link_moves_memory_after_a_folder_rename(tmp_path):
    ws = tmp_path / "newname"
    ws.mkdir()
    old = tmp_path / "oldname"
    seed(tmp_path, old, user=(), project=("옛 폴더에서 저장한 사실이다",))
    rig = make_rig(tmp_path, [text_response("x")], workspace_root=ws)
    out = handle_command(f"/기억 프로젝트 연결 {old.resolve()}", rig.kernel, rig.observer)
    assert "1개" in out and "옛 폴더에서 저장한 사실" in handle_command("/기억", rig.kernel, rig.observer)
    assert "찾지 못했습니다" in handle_command("/기억 프로젝트 연결 /없는/경로", rig.kernel, rig.observer)


def test_broken_memory_file_does_not_stop_loading_and_is_reported(tmp_path):
    from ohbuba.config import ohbuba_home
    ws = tmp_path / "ws"
    ws.mkdir()
    seed(tmp_path, ws)
    path = ohbuba_home() / "memory" / "user.md"
    path.write_text(path.read_text(encoding="utf-8") + "\n깨진 줄\n", encoding="utf-8")
    rig = make_rig(tmp_path, [text_response("ok")], workspace_root=ws)
    rig.kernel.handle("안녕")
    assert "존댓말을 선호한다" in system_message(rig)
    assert "형식이 깨져 건너뜀" in rig.sink.responses[-1].status


def test_disabled_memory_loads_nothing(tmp_path):
    from ohbuba.config import Config
    ws = tmp_path / "ws"
    ws.mkdir()
    seed(tmp_path, ws)
    cfg = Config()
    cfg.raw["memory"]["enabled"] = False
    rig = make_rig(tmp_path, [text_response("ok")], workspace_root=ws, config=cfg)
    rig.kernel.handle("안녕")
    assert HEADER not in system_message(rig)
