"""2F-54 PR 2: 대화마다 session_id가 따로일 때 이름과 기록이 어디에 쓰이는지, 옛 이름이 계속 읽히는지 확인한다.
임시 HOME, 가짜 모델. 대화는 `Session.session_id`를 새 값으로 바꿔 흉내 낸다(두 번째 컨텍스트는 PR 3에서 생긴다)."""

from __future__ import annotations

import json

from fakes import make_rig
from ohbuba import worktree
from ohbuba.config import ohbuba_home
from ohbuba.gateway.events import new_session_id, valid_session_id
from ohbuba.models.fake import text_response
from ohbuba.safety.backup import BackupConfig, BackupStore, restore


def _rig(tmp_path, n=2):
    return make_rig(tmp_path, [text_response(f"답{i}") for i in range(n)])


def test_new_conversation_session_ids_are_independent_32_hex_and_differ_in_the_first_8_chars():
    ids = {new_session_id() for _ in range(50)}
    assert all(valid_session_id(i) for i in ids)
    assert len({i[:8] for i in ids}) == len(ids)  # worktree 이름은 앞 8자라 앞 8자가 겹치지 않아야 한다


def test_cache_key_and_calls_rows_follow_the_conversations_own_session_id(tmp_path):
    rig = _rig(tmp_path)
    k = rig.kernel
    first = k._session.session_id
    k.handle("하나")
    other = new_session_id()
    k._session.session_id = other  # 다른 대화(자기 session_id를 가진)를 흉내 낸다
    k.handle("둘")
    assert [r.conv_id for r in rig.model.requests][:2] == [first, other]  # 캐시 키는 대화마다 따로
    rows = rig.observer.rows("calls")
    assert [r["session_id"] for r in rows][:2] == [first, other]
    assert [r["conv_id"] for r in rows][:2] == [first, other]


def test_audit_rows_use_the_conversations_session_id_and_other_conversations_intents_are_not_leftovers(tmp_path):
    rig = _rig(tmp_path)
    k = rig.kernel
    first = k._session.session_id
    a = rig.audit
    assert a.session_id == first
    a.begin_intent(run_id=None, tool="shell_run", args="x", action_hash="h1")
    other = new_session_id()
    k._session.session_id = other
    a.begin_intent(run_id=None, tool="shell_run", args="y", action_hash="h2")
    sids = {r["session_id"] for r in a._db.execute("SELECT session_id FROM intents").fetchall()}
    assert sids == {first, other}
    assert a.pending_intents() == []  # 이 프로세스의 다른 대화가 하는 일은 '이전 세션의 남은 일'이 아니다
    # 다른 프로세스(처음 보는 session_id)의 남은 일은 그대로 보인다
    a._db.execute("INSERT INTO intents (ts, session_id, run_id, tool, args, action_hash, status)"
                  " VALUES (1, 'oldproc', NULL, 'shell_run', 'z', 'h3', 'pending')")
    assert [i.action_hash for i in a.pending_intents()] == ["h3"]


def test_paused_file_is_named_by_the_conversations_session_id_and_old_names_are_untouched(tmp_path):
    rig = _rig(tmp_path)
    k = rig.kernel
    old = ohbuba_home() / "paused" / f"{k._session.session_id}.json"
    k._save_snapshot()
    assert old.is_file()
    other = new_session_id()
    k._session.session_id = other
    k._save_snapshot()
    new = ohbuba_home() / "paused" / f"{other}.json"
    assert new.is_file() and old.is_file()  # 옛 이름 파일은 그대로, 새 이름은 새로 쓴다(서로 덮어쓰지 않는다)
    assert json.loads(new.read_text(encoding="utf-8"))["conversation_id"] == k._session.conversation_id


def test_backup_folder_follows_the_session_id_and_the_old_named_folder_stays_restorable(tmp_path):
    home = tmp_path / "h"
    ws = tmp_path / "w"
    ws.mkdir()
    f = ws / "a.txt"
    f.write_text("원본", encoding="utf-8")
    old_id, new_id = new_session_id(), new_session_id()
    old = BackupStore(home, old_id, ws, BackupConfig())
    assert old.prepare(f) == "backup"  # 원본을 옛 이름 폴더에 남긴다
    assert (home / "backups" / old_id / "manifest.json").is_file()
    new = BackupStore(home, new_id, ws, BackupConfig())
    assert new.session_dir == home / "backups" / new_id and new.session_dir != old.session_dir
    assert not (home / "backups" / new_id).exists()  # 새 이름은 쓸 때까지 만들지 않는다
    f.write_text("바뀜", encoding="utf-8")
    assert "백업을 찾지 못했습니다" not in restore(home, old_id)  # 옛 이름으로 계속 복원된다
    assert f.read_text(encoding="utf-8") == "원본"


def test_worktree_names_differ_per_session_id():
    a, b = new_session_id(), new_session_id()
    assert a[:8] != b[:8]
    import inspect

    assert "session_id[:8]" in inspect.getsource(worktree.create)  # 이름 규칙은 그대로(앞 8자)
