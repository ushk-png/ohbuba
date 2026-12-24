"""2F-54 PR 6: 정지 사본이 대화마다 따로 남고(서로 덮어쓰지 않음), 재시작 뒤 멈춘 대화가 모두 안내되며, 옛 이름 사본도 읽힌다.
임시 HOME, 가짜 모델. 대화마다 다른 session_id는 `Session`의 번호를 바꿔 흉내 낸다(두 번째 컨텍스트는 PR 8)."""

from __future__ import annotations

import json
from pathlib import Path

from fakes import FakeClock, make_rig
from ohbuba.channel_commands import NOTHING_TO_STOP, STOP_TEXT, register_channel_commands
from ohbuba.config import ohbuba_home
from ohbuba.gateway.events import USER_MESSAGE, Event, new_session_id
from ohbuba.gateway.hub import Gateway
from ohbuba.gateway.labels import conversation_label
from ohbuba.kernel import restore
from ohbuba.models.fake import text_response
from test_setup import FakeKernel


def paused_dir() -> Path:
    return ohbuba_home() / "paused"


def run_and_pause(rig, text: str, status: str = "paused") -> tuple[str, str]:
    """한 번 돌려 대화 기록을 만들고, 그 대화가 멈춘 것처럼 마지막 실행을 정지로 표시하고 사본을 남긴다."""
    k = rig.kernel
    k.handle(text)
    rig.observer.end_run(rig.observer.start_run(k._session.session_id), status)
    k._save_snapshot()
    return k._session.session_id, k._session.conversation_id


def restarted(tmp_path):
    """재시작: 같은 HOME에서 새 커널을 만든다."""
    folder = tmp_path / "second"
    folder.mkdir(exist_ok=True)
    return make_rig(folder, [text_response("x")])


def switch_identity(k) -> tuple[str, str]:
    """다른 대화(자기 session_id와 대화 번호)로 바뀐 것처럼 만든다."""
    k._session.session_id, k._session.conversation_id = new_session_id(), new_session_id()
    return k._session.session_id, k._session.conversation_id


def test_two_conversations_keep_separate_snapshots_and_each_restart_notice_lists_both(tmp_path):
    rig = make_rig(tmp_path, [text_response("가"), text_response("나")])
    sid_a, cid_a = run_and_pause(rig, "첫 번째 일")
    sid_b, cid_b = switch_identity(rig.kernel)
    run_and_pause(rig, "두 번째 일")
    files = sorted(p.name for p in paused_dir().glob("*.json"))
    assert files == sorted([f"{sid_a}.json", f"{sid_b}.json"])  # 서로 덮어쓰지 않는다
    # 재시작: 같은 HOME에서 새 커널
    rig2 = restarted(tmp_path)
    got = {p.conversation_id: p for p in rig2.kernel.paused_conversations()}
    assert set(got) == {cid_a, cid_b} and all(p.reason == "공급자 문제로 멈춤" for p in got.values())
    notes = rig2.kernel._prefix_notes
    assert notes and notes[-len(restore.notice(list(got.values()))):][0].startswith("재시작 전에 멈춘 대화가 2개")
    assert sum(1 for n in notes if n.startswith("- ")) == 2  # 대화별 한 줄


def test_sequential_conversations_in_one_process_do_not_overwrite_each_others_snapshot(tmp_path):
    rig = make_rig(tmp_path, [text_response("가"), text_response("나")])
    k = rig.kernel
    sid, cid_a = run_and_pause(rig, "A 대화")
    plain = paused_dir() / f"{sid}.json"
    first = plain.read_text(encoding="utf-8")
    k._session.conversation_id = cid_b = new_session_id()  # 같은 프로세스에서 다른 대화(상한 1의 새 대화)
    run_and_pause(rig, "B 대화")
    assert plain.read_text(encoding="utf-8") == first  # A의 사본은 그대로
    other = paused_dir() / f"{sid}-{cid_b}.json"
    assert json.loads(other.read_text(encoding="utf-8"))["conversation_id"] == cid_b
    k._save_snapshot()  # 같은 대화가 다시 멈추면 자기 사본만 갱신한다
    assert sorted(p.name for p in paused_dir().glob("*.json")) == sorted([plain.name, other.name])
    rig2 = restarted(tmp_path)
    assert {p.conversation_id for p in rig2.kernel.paused_conversations()} == {cid_a, cid_b}  # 이름이 달라도 둘 다 읽힌다


def test_old_named_snapshot_is_listed_and_snapshot_files_are_never_changed(tmp_path):
    rig = make_rig(tmp_path, [text_response("가")])
    sid, cid = run_and_pause(rig, "옛 이름 대화")  # 옛 이름 규칙(<session_id>.json)
    path = paused_dir() / f"{sid}.json"
    (paused_dir() / "broken.json").write_text("{깨짐", encoding="utf-8")
    (paused_dir() / "other.json").write_text(json.dumps({"x": 1}), encoding="utf-8")
    before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in paused_dir().glob("*.json")}
    rig2 = restarted(tmp_path)
    assert [p.conversation_id for p in rig2.kernel.paused_conversations()] == [cid] and path.is_file()
    after = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in paused_dir().glob("*.json")}
    assert after == before  # 읽기만 한다: 지우거나 고치거나 이름을 바꾸지 않는다


def test_resumed_deleted_or_limit_paused_cases(tmp_path):
    rig = make_rig(tmp_path, [text_response("가"), text_response("나"), text_response("다"), text_response("라")])
    sid_a, cid_a = run_and_pause(rig, "다시 돌린 대화")
    rig.observer.end_run(rig.observer.start_run(sid_a), "answer")  # 그 뒤에 다시 돌아 끝났다 = 이미 이어 갔다
    sid_b, cid_b = switch_identity(rig.kernel)
    run_and_pause(rig, "지운 대화")
    assert rig.kernel._session_log.trash(cid_b)  # 휴지통으로 보낸 대화는 안내하지 않는다(사본 파일은 그대로 둔다)
    sid_c, cid_c = switch_identity(rig.kernel)
    run_and_pause(rig, "한도로 멈춘 대화", status="limit_paused")
    rig2 = restarted(tmp_path)
    listed = {p.conversation_id: p.reason for p in rig2.kernel.paused_conversations()}
    assert cid_a not in listed and cid_b not in listed  # 이미 이어 간 대화, 휴지통의 대화는 안내하지 않는다
    assert listed[cid_c] == "한도에 닿아 멈춤"


def test_notice_text_counts_conversations_and_snapshots_and_caps_the_list():
    items = [restore.PausedConversation(f"c{i}", f"제목 {i}", "공급자 문제로 멈춤", 2 if i == 0 else 1, 4) for i in range(7)]
    lines = restore.notice(items)
    assert lines[0].startswith("재시작 전에 멈춘 대화가 7개") and "이어가기" in lines[0]
    assert "사본 2개" in lines[1] and "사본" not in lines[2]
    assert lines[-1] == "- 그 밖에 2개" and len(lines) == 1 + restore.MAX_LISTED + 1
    assert restore.notice([]) == []
    assert f"- {conversation_label('제목 0', 'c0')}:" in lines[1]


def test_nothing_is_announced_when_there_is_no_paused_conversation(tmp_path):
    rig = make_rig(tmp_path, [text_response("가")])
    assert rig.kernel.paused_conversations() == [] and not any("재시작 전에" in n for n in rig.kernel._prefix_notes)


# ------------------------------------------------------------------ 텔레그램 /stop 답의 이름 붙임(사용자 요청)
def stop_gateway(ids):
    gw = Gateway(clock=FakeClock())
    register_channel_commands(gw, FakeKernel())
    gw.conversation_fn = lambda: "conv-a"
    gw.conversations_fn = lambda: list(ids)
    gw.title_fn = lambda cid: "첫 번째 대화의 아주 긴 제목" if cid == "conv-a" else ""
    return gw


def test_telegram_stop_answer_has_no_name_with_one_conversation_and_names_it_with_two():
    one = stop_gateway(["conv-a"])
    assert one.commands.get("중지").obj("", channel="telegram") == NOTHING_TO_STOP
    one.submit(Event(USER_MESSAGE, "s", "telegram", "u", {"text": "일해"}))
    assert one.commands.get("중지").obj("", channel="telegram") == STOP_TEXT  # 대화가 하나면 이름 없음
    two = stop_gateway(["conv-a", "conv-b"])
    two.submit(Event(USER_MESSAGE, "s", "telegram", "u", {"text": "일해"}))
    answer = two.commands.get("중지").obj("", channel="telegram")
    assert answer == STOP_TEXT + f" (멈춘 대화: {conversation_label('첫 번째 대화의 아주 긴 제목', 'conv-a')})"
    assert two.stop_requested
