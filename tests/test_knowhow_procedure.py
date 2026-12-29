"""복잡한 작업의 절차를 배워 다시 쓰기: 후보 조건, 초안 재료, 초안 검사. 모델은 가짜다."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from fakes import make_rig
from ohbuba.config import Config, ohbuba_home
from ohbuba.kernel import knowhow_box, knowhow_link, knowhow_procedure, knowhow_record
from ohbuba.knowhow import links
from ohbuba.models.fake import FakeModel, text_response

DAY = "2026-01-02"


def cfg(on=True):
    config = Config()
    config.raw["knowhow_link"]["enabled"] = on
    return config


@pytest.fixture
def rig(tmp_path):
    r = make_rig(tmp_path, [], config=cfg())
    r.kernel._load_memory_prefix()
    return r


def put(rig, run_id, tool, args=None, ok=True):
    """게이트와 커널이 남기는 것과 같은 두 줄."""
    audit, args = rig.kernel._audit, args or {}
    digest = knowhow_record.action_hash(tool, args)
    audit.write("call", run_id=run_id, tool=tool, args=knowhow_record.canonical(args), action_hash=digest)
    audit.write("result", run_id=run_id, tool=tool, action_hash=digest, ok=ok, detail="출력표식 " + tool)


def work(rig, run_id=1):
    put(rig, run_id, "web_fetch", {"url": "https://docs.example.com/mac?token=abc#x"})
    put(rig, run_id, "files_read", {"path": "a.py"})
    put(rig, run_id, "files_edit", {"path": "a.py", "old_text": "본문표식", "new_text": "본문표식2"})
    put(rig, run_id, "shell_run", {"command": "make build"}, ok=False)
    put(rig, run_id, "shell_run", {"command": "cat <<EOF > a.txt\n본문표식3\nEOF"})


def test_all_conditions_make_a_candidate(rig):
    work(rig)
    assert knowhow_record.qualifies(rig.kernel, 1)


@pytest.mark.parametrize("calls", [
    # 도구 4번(계획 도구는 세지 않는다)
    [("web_fetch", True), ("files_edit", True), ("shell_run", True), ("files_read", True), ("intent_set", True),
     ("plan_set", True), ("ledger_record", True)],
    # 검색도 없고 실패는 1번
    [("files_read", True), ("files_read", True), ("files_edit", True), ("shell_run", False), ("files_search", True)],
    # 읽기만 했고 고친 것이 없다(실패한 파일 고치기는 변경이 아니다)
    [("web_fetch", True), ("files_read", True), ("files_read", True), ("files_search", True), ("files_edit", False)],
])
def test_missing_condition(rig, calls):
    for n, (tool, ok) in enumerate(calls):
        put(rig, 1, tool, {"path": str(n)}, ok=ok)
    assert not knowhow_record.qualifies(rig.kernel, 1)


def test_two_failures_replace_the_search_and_denials_do_not_count(rig):
    for n, (tool, ok) in enumerate([("files_read", False), ("files_read", True), ("files_edit", True),
                                    ("shell_run", False), ("files_search", True)]):
        put(rig, 1, tool, {"path": str(n)}, ok=ok)
    assert knowhow_record.qualifies(rig.kernel, 1)
    for n in range(2):  # 거절·보안 거부는 result 줄이 없다
        rig.kernel._audit.write("denial", run_id=2, tool="shell_run", ok=False, detail="거절")
        put(rig, 2, "files_edit", {"path": str(n)})
    for n in range(3):
        put(rig, 2, "files_read", {"path": str(n)})
    assert not knowhow_record.qualifies(rig.kernel, 2)


def test_built_in_search_counts(rig):
    for n in range(4):
        put(rig, 1, "files_read", {"path": str(n)})
    put(rig, 1, "shell_run", {"command": "ls"})
    assert not knowhow_record.qualifies(rig.kernel, 1)
    rig.kernel._audit.write("web_search", run_id=1, tool="web_search", args="질문", detail="search")
    assert knowhow_record.qualifies(rig.kernel, 1)


def test_material_has_commands_and_addresses_but_no_outputs_or_bodies(rig):
    work(rig)
    rig.kernel._audit.write("web_search", run_id=1, tool="web_search", args="질문",
                            detail="open_page url=https://user:pw@example.com/p?q=1")
    text = "\n".join(knowhow_record.material(rig.kernel, 1))
    assert "make build" in text and "cat <<EOF" in text and "https://docs.example.com/mac" in text
    assert "https://example.com/p" in text and "실패" in text
    for marker in ("출력표식", "본문표식", "token=abc", "user:pw"):
        assert marker not in text


def test_clean_hides_personal_values():
    home = str(Path.home())
    dirty = f"{home}/a /Users/someone/b C:\\Users\\someone\\c me@example.com https://u:p@h.io/x?k=1"
    clean = knowhow_record.clean(dirty)
    for marker in ("someone", "me@example.com", "u:p@", "k=1", home):
        assert marker not in clean
    assert knowhow_record.clean("npm i node@18.1") == "npm i node@18.1"


def skill(**change):
    part = {
        "not_for": "not_for: 리눅스 전용 작업", "must": "must: [빌드를 돌려 확인한다]",
        "when": "## 언제 쓰는가\n맥 빌드를 고칠 때.", "when_not": "## 언제 쓰지 않는가\n리눅스 전용 작업.",
        "steps": "## 순서\n1. 읽는다\n2. 고친다\n3. 돌린다", "stuck": "## 막혔을 때\n오류를 읽는다.",
        "check": "## 확인 방법\n빌드를 돌려 확인한다", "env": f"## 확인한 환경\nOS 확인 안 됨, {DAY}",
        "refs": "## 참고한 주소\n- https://docs.example.com/mac", "rule": knowhow_procedure.REUSE_LINE,
    }
    part.update(change)
    head = "\n".join(["---", "name: mac-build", "description: 맥에서 빌드되게 고칠 때",
                      "summary: 맥 빌드 고치기", part["not_for"], part["must"], "---"])
    body = [part[k] for k in ("when", "when_not", "steps", "stuck", "check", "env", "refs", "rule")]
    return head + "\n" + "\n\n".join(x for x in body if x)


def candidate(rig):
    work(rig)
    links.edit_box(ohbuba_home(), lambda items: links.add_candidate(
        items, {"date": DAY, "run_id": 1, "why": "확인됨", "state": "open",
                "project": rig.kernel._knowhow.store.project, "types": [], "exts": []}))


def press(rig, answer, remote=False):
    rig.kernel._model = FakeModel([text_response(answer)])
    return knowhow_box.act(rig.kernel, "box_procedure", {"id": 1}, remote)


def open_rows():
    return [r for r in links.load_box(ohbuba_home()) if r["state"] == "open"]


def test_good_draft_goes_to_review_and_is_not_active(rig):
    candidate(rig)
    got = press(rig, "```markdown\n" + skill() + "\n```")
    store = rig.kernel._skills.store
    assert [d.meta["name"] for d in store.drafts()] == ["mac-build"], got
    assert store.entries() == [] and open_rows() == []
    sent = rig.kernel._model.requests[0]
    assert sent.purpose == "knowhow_procedure_draft" and sent.tools == []
    assert "make build" in sent.messages[1]["content"] and "출력표식" not in sent.messages[1]["content"]


@pytest.mark.parametrize("change", [
    {"not_for": "apps: []"}, {"must": "must: []"}, {"must": "must: [다른 단계]"},
    {"when": ""}, {"when_not": ""}, {"steps": "## 순서\n1. 하나\n2. 둘"}, {"stuck": ""}, {"check": ""},
    {"env": "## 확인한 환경\n어딘가"}, {"refs": ""}, {"rule": ""},
    {"stuck": "## 막혔을 때\n/Users/someone/x 를 본다"}, {"stuck": "## 막혔을 때\nme@example.com 에게 묻는다"},
    {"stuck": "## 막혔을 때\napi_key = 'abcd1234efgh5678'"},
    {"refs": "## 참고한 주소\n- https://docs.example.com/mac?a=1"},
])
def test_bad_draft_is_removed_and_candidate_stays(rig, change):
    candidate(rig)
    got = press(rig, skill(**change))
    assert "초안" in got["message"]
    assert rig.kernel._skills.store.drafts() == [] and len(open_rows()) == 1


def test_remote_off_and_skills_disabled_are_refused(rig):
    candidate(rig)
    assert "이 컴퓨터" in press(rig, skill(), remote=True)["message"]
    rig.kernel._skills.store.settings = type(rig.kernel._skills.store.settings)(enabled=False)
    assert "skills.enabled" in press(rig, skill())["message"]
    rig.kernel._config.raw["knowhow_link"]["enabled"] = False
    assert "꺼져" in press(rig, skill())["message"]
    assert rig.kernel._model.requests == [] and len(open_rows()) == 1


@pytest.mark.parametrize("status,state", [("확인됨", "open"), ("확인 못 함", "seen")])
def test_confirmed_work_is_a_candidate_right_away(rig, status, state):
    work(rig)
    run = SimpleNamespace(run_id=1, link=knowhow_link.State(), verify=SimpleNamespace(steps=[], edited_paths=[]),
                          intent=SimpleNamespace(relation="새 일"), tool_uses=5)
    knowhow_link._record(rig.kernel, run, SimpleNamespace(outcome="answer"), {"items": [{"status": status}]})
    assert [r["state"] for r in links.load_box(ohbuba_home())] == [state]
