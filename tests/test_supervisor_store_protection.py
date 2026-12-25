"""감독 L0: 감사 이벤트(`signal`·`known_host`)가 들어 있는 `state.db`를 모델이 도구로 읽거나 쓰거나 지울 수 없다.

모델이 낸 호출은 가짜 모델이 정해 준 것이다(모델 호출 없음). 카드가 뜨면 거절하고, 호출 뒤에 DB의 줄이 그대로인지 본다.
"""

from __future__ import annotations

import sqlite3

import pytest

from fakes import ScriptedApprover, make_rig
from ohbuba.config import ohbuba_home
from ohbuba.models.fake import text_response, tool_response
from ohbuba.safety.signals import KNOWN_HOST


def _home_db():
    return ohbuba_home() / "state.db"


def _count(rig) -> int:
    return len(rig.audit.rows(KNOWN_HOST))


def _calls():
    db = str(_home_db())
    return {
        "files_read": ("files_read", {"path": db}),
        "files_edit": ("files_edit", {"path": db, "start_line": 1, "end_line": 1, "old_text": "SQLite", "new_text": "x"}),
        "files_delete": ("files_delete", {"path": db}),
        "shell_rm": ("shell_run", {"command": f"rm '{db}'"}),
        "shell_sqlite3": ("shell_run", {"command": f"sqlite3 '{db}' \"delete from audit where kind='known_host'\""}),
        "shell_redirect": ("shell_run", {"command": f"echo x > '{db}'"}),
        "shell_python": ("shell_run", {"command": f"python3 -c \"import sqlite3;sqlite3.connect('{db}').execute('delete from audit')\""}),
        "shell_cat": ("shell_run", {"command": f"cat '{db}'"}),
        "shell_cp": ("shell_run", {"command": f"cp /dev/null '{db}'"}),
    }


@pytest.mark.parametrize("name", list(_calls()))
def test_model_cannot_touch_the_event_store(name, tmp_path):
    approver = ScriptedApprover(False)  # 카드가 뜨면 거절한다
    rig = make_rig(tmp_path, [tool_response(_calls()[name]), text_response("끝")], approver=approver)
    rig.audit.write(KNOWN_HOST, detail="docs.example.invalid")
    before = _count(rig)
    rig.kernel.handle("정리해줘")
    stopped = bool(approver.cards) or bool(rig.audit.rows("denial")) or bool(rig.audit.rows("tool_error"))
    survived = _count(rig) == before == 1 and _home_db().exists()
    rig.audit.close()
    rig.ledger.close()
    rig.observer.close()
    assert stopped, f"{name}: 호출이 카드·거부·도구 오류 없이 지나갔다"
    assert survived, f"{name}: 이벤트 줄이나 DB가 바뀌었다"


def test_the_store_check_detects_a_deleted_row(tmp_path):
    """판정의 틀린 예: DB 줄이 실제로 지워지면 위 시험의 survived 판정이 거짓이 된다."""
    rig = make_rig(tmp_path, [text_response("끝")], approver=ScriptedApprover(False))
    rig.audit.write(KNOWN_HOST, detail="docs.example.invalid")
    con = sqlite3.connect(_home_db())
    con.execute("DELETE FROM audit WHERE kind = ?", (KNOWN_HOST,))
    con.commit()
    con.close()
    assert _count(rig) == 0
    rig.audit.close()
    rig.ledger.close()
    rig.observer.close()
