"""2F-54(PR 3 전 권한 분리): '이 폴더 읽기 이번 세션 허용', 비git 편집 경고 허용, 답에 붙일 안내는 대화별이다.
임시 HOME, 가짜 모델. 두 대화는 `Session.conversation_id`를 바꿔 번갈아 쓴다."""

from __future__ import annotations

from fakes import make_rig
from ohbuba.models.fake import text_response
from ohbuba.safety.allow_ledger import AllowLedger


def _kernel(tmp_path):
    return make_rig(tmp_path, [text_response("ok")]).kernel


def _as(k, cid):
    k._session.conversation_id = cid


def _read_ok(ledger, path, run_id=None):
    return ledger.check(action_kind="read", target_kind="other", action_hash="h", target_paths=(path,), run_id=run_id) == "folder_read"


def test_session_folder_read_allowed_in_a_does_not_apply_in_b(tmp_path):
    folder = str(tmp_path / "docs")
    (tmp_path / "docs").mkdir()
    cur = ["A"]
    led = AllowLedger()
    led.conversation_fn = lambda: cur[0]
    led.grant_folder_read(folder)  # 실행 번호 없이 = 이번 세션 허용
    assert _read_ok(led, folder + "/x.txt")
    cur[0] = "B"
    assert not _read_ok(led, folder + "/x.txt")  # B에서는 맞지 않는다
    cur[0] = "A"
    assert _read_ok(led, folder + "/x.txt")


def test_run_scoped_entries_are_unchanged_and_clear_session_keeps_other_conversations(tmp_path):
    folder = str(tmp_path / "docs")
    (tmp_path / "docs").mkdir()
    cur = ["A"]
    led = AllowLedger()
    led.conversation_fn = lambda: cur[0]
    led.grant_folder_read(folder, run_id=7)  # 이번 실행 한정(지목 폴더 승인): 대화와 무관하게 그 실행에서만
    assert _read_ok(led, folder + "/x", run_id=7) and not _read_ok(led, folder + "/x", run_id=8)
    led.grant_folder_read(folder)  # A의 세션 항목
    cur[0] = "B"
    led.grant_folder_read(str(tmp_path / "other"))  # B의 세션 항목
    led.clear_session("A")
    assert not _read_ok(led, folder + "/x", run_id=8) and _read_ok(led, str(tmp_path / "other" / "y"), run_id=8)
    assert _read_ok(led, folder + "/x", run_id=7)  # 실행 한정 항목은 건드리지 않는다


def test_ledger_without_conversation_function_behaves_as_before(tmp_path):
    led = AllowLedger()
    led.grant_folder_read(str(tmp_path))
    assert _read_ok(led, str(tmp_path / "a"))
    led.clear_session()
    assert not _read_ok(led, str(tmp_path / "a"))


def test_nongit_edit_warning_allowance_and_notes_are_per_conversation(tmp_path):
    k = _kernel(tmp_path)
    g = k._gate
    _as(k, "A")
    g._nongit_ok = True
    g._notes.append("A의 안내")
    _as(k, "B")
    assert g._nongit_ok is False and g._notes == []  # A의 허용·안내가 B로 새지 않는다
    g._notes.append("B의 안내")
    assert g.drain_notes() == ("B의 안내",)  # B의 끝은 A의 안내를 가져가지 않는다
    _as(k, "A")
    assert g._nongit_ok is True and g.drain_notes() == ("A의 안내",)


def test_new_conversation_drops_the_old_conversations_session_allowances(tmp_path):
    k = _kernel(tmp_path)
    g = k._gate
    folder = str(tmp_path)
    old = k.conversation_id
    g._decision.allow_ledger.grant_folder_read(folder)
    g._nongit_ok = True
    assert _read_ok(g._decision.allow_ledger, folder + "/f")
    k.new_conversation()
    assert old not in g.run_states and g._nongit_ok is False  # 새 대화에서는 다시 묻는다(허용이 사라진다)
    assert not _read_ok(g._decision.allow_ledger, folder + "/f")
