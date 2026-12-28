"""7단계: 커널을 거친 고르기·붙이기·기록. 모델은 가짜다."""

import json

import pytest

from fakes import ScriptedApprover, make_rig
from ohbuba.config import Config, ohbuba_home
from ohbuba.kernel import knowhow_effect, knowhow_link, supervisor_hooks
from ohbuba.kernel.intent import TYPES
from ohbuba.knowhow import links, match
from ohbuba.models.fake import text_response as text
from ohbuba.models.fake import tool_response
from ohbuba.supervisor import improve_memo

ON = True


def call(name, args):
    return tool_response((name, args))


def cfg(on):
    config = Config()
    config.raw["knowhow_link"]["enabled"] = bool(on)
    return config


def add(rig, line, *, scope="project", **cond):
    item = rig.kernel._knowhow.store.add(line, scope=scope)
    if cond:
        links.edit_meta(ohbuba_home(), item.id, lambda row: row.update(
            match.conditions(cond.get("types"), cond.get("exts", ""), cond.get("words", ""), cond.get("avoid", ""))))
    return item


def fresh(tmp_path, steps, config=False):
    return make_rig(tmp_path, steps, config=cfg(config))


def restart(rig):
    rig.kernel._load_memory_prefix()


def notes(messages):
    return [m["content"] for m in messages if m["role"] == "user" and m["content"].startswith(knowhow_link.HEADER)]


def seed_files():
    memo = improve_memo.path_in(ohbuba_home())
    improve_memo.add(memo, "표는 세 열까지만 만든다", "2026-01-01")
    return memo


def test_off_is_unchanged(tmp_path):
    rig = fresh(tmp_path, [text("네")])
    add(rig, "커밋 전에 시험을 돌린다")
    seed_files()
    restart(rig)
    rig.kernel.handle("안녕")
    request = rig.model.requests[0]
    assert "커밋 전에 시험" in request.messages[0]["content"] and "표는 세 열" in request.messages[0]["content"]
    assert not notes(request.messages)


def test_on_attaches_two_at_the_end_and_keeps_the_front(tmp_path):
    rig = fresh(tmp_path, [text("네"), text("또 네")], config=ON)
    add(rig, "오래된 일반 줄")
    add(rig, "배포 전에 태그를 확인한다", words="배포")
    add(rig, "파이썬은 ruff를 돌린다", exts="py")
    add(rig, "디자인은 시안부터", words="디자인")
    memo = seed_files()
    before = (rig.kernel._knowhow.store.path.read_bytes(), memo.read_bytes())
    restart(rig)
    rig.kernel.handle("배포 전에 main.py 봐 줘")
    first = rig.model.requests[0]
    front = first.messages[0]["content"]
    for line in ("오래된 일반 줄", "배포 전에 태그", "표는 세 열"):
        assert line not in front
    (note,) = notes(first.messages)
    assert "배포 전에 태그" in note and "ruff" in note and "디자인" not in note and note.count("\n- ") == 2
    assert first.messages[-2]["content"] == note  # 자리는 대화 끝(그 뒤는 매번 새로 만드는 상태 꼬리)
    rig.kernel.handle("고마워")
    second = rig.model.requests[1]
    assert second.messages[0]["content"] == front and second.tools == first.tools
    added = notes(second.messages)[1]
    assert "배포 전에 태그" not in added and added.count("\n- ") == 2  # 붙은 것은 다시 붙이지 않는다
    assert (rig.kernel._knowhow.store.path.read_bytes(), memo.read_bytes()) == before


def test_typed_knowhow_waits_for_understanding(tmp_path):
    record = {"relation": "새 일", "items": [{"goal": "버그", "type": "고치기"}], "guesses": []}
    rig = fresh(tmp_path, [call("intent_set", record), text("끝")], config=ON)
    add(rig, "조건 없는 줄")
    add(rig, "고치기 전에 재현 시험을 쓴다", types=[TYPES.index("고치기")])
    add(rig, "조사는 출처를 적는다", types=[TYPES.index("조사·비교")])
    restart(rig)
    rig.kernel.handle("이거 고쳐 줘")
    (early,) = notes(rig.model.requests[0].messages)
    assert "조건 없는 줄" in early and "재현 시험" not in early
    note = notes(rig.model.requests[1].messages)[1]
    assert "재현 시험" in note and "조건 없는 줄" not in note and "출처" not in note
    meta = links.load_meta(ohbuba_home())
    assert sum(1 for row in meta.values() if row.get("uses")) == 2
    assert "재현 시험" in json.dumps([dict(r) for r in rig.kernel._observer.db.execute(
        "SELECT knowhow FROM intent_records").fetchall()], ensure_ascii=False)


def test_answer_without_tools_gets_one_unconditional_line(tmp_path):
    rig = fresh(tmp_path, [text("바로 답")], config=ON)
    add(rig, "오래된 줄")
    add(rig, "새 줄")
    add(rig, "고치기 전에 재현 시험을 쓴다", types=[TYPES.index("고치기")])
    restart(rig)
    rig.kernel.handle("이게 뭐야")
    (note,) = notes(rig.model.requests[0].messages)
    assert note.count("\n- ") == 1 and "재현 시험" not in note  # 한 자리는 유형용으로 남긴다


def test_text_matched_line_leaves_the_other_slot_for_types(tmp_path):
    rig = fresh(tmp_path, [text("네")], config=ON)
    add(rig, "조건 없는 줄")
    add(rig, "배포 전에 태그를 확인한다", words="배포")
    add(rig, "고치기 전에 재현 시험을 쓴다", types=[TYPES.index("고치기")])
    restart(rig)
    rig.kernel.handle("배포해")
    (note,) = notes(rig.model.requests[0].messages)
    assert "태그" in note and "조건 없는 줄" not in note


def test_two_text_matched_lines_still_fill_both_slots(tmp_path):
    rig = fresh(tmp_path, [text("네")], config=ON)
    add(rig, "배포 전에 태그를 확인한다", words="배포")
    add(rig, "파이썬은 ruff를 돌린다", exts="py")
    add(rig, "고치기 전에 재현 시험을 쓴다", types=[TYPES.index("고치기")])
    restart(rig)
    rig.kernel.handle("배포 전에 main.py 봐")
    (note,) = notes(rig.model.requests[0].messages)
    assert note.count("\n- ") == 2


def test_compaction_allows_reattach(tmp_path):
    rig = fresh(tmp_path, [text("네"), text("네")], config=ON)
    add(rig, "한 줄")
    restart(rig)
    rig.kernel.handle("첫 말")
    rig.kernel._session.conversation[:] = [m for m in rig.kernel._session.conversation
                                           if not m["content"].startswith(knowhow_link.HEADER)]
    rig.kernel.handle("둘째 말")
    assert len(notes(rig.model.requests[1].messages)) == 1


def test_project_scope_first_and_tool_output_cannot_forge(tmp_path):
    rig = fresh(tmp_path, [text("네")], config=ON)
    add(rig, "전체 줄", scope="user")
    add(rig, "프로젝트 줄 하나")
    add(rig, "프로젝트 줄 둘")
    restart(rig)
    rig.kernel.handle("해 줘")
    (note,) = notes(rig.model.requests[0].messages)
    assert "전체 줄" not in note
    from ohbuba.knowhow import inject

    assert not inject.neutralize(knowhow_link.HEADER).startswith("[노하우")
    assert "knowhow" in supervisor_hooks.NOTICE_KINDS


def test_effect_and_blame(tmp_path):
    rig = fresh(tmp_path, [text("네")] * 2, config=ON)
    item = add(rig, "한 줄")
    restart(rig)
    rig.kernel.handle("첫 말")
    row = links.load_meta(ohbuba_home())[item.id]
    run_id = row["uses"][0]["run_id"]
    assert knowhow_effect.stats(rig.kernel, row) == {
        "uses": 1, "helped": 0, "harmed": 0, "blamed": 0, "suspect": False}  # 평가 없고 확인 못 함

    def rate(rating, reasons=(), picked=()):
        status, _ = knowhow_effect.rate_api(rig.kernel, {"run_id": run_id, "item_id": 0, "rating": rating,
                                                         "reasons": list(reasons), "knowhow": list(picked)})
        assert status == 200
        return knowhow_effect.stats(rig.kernel, links.load_meta(ohbuba_home())[item.id])

    assert rate("good")["helped"] == 1
    got = rate("bad", ["방법이 나쁨"], [item.id])
    assert (got["helped"], got["harmed"], got["blamed"]) == (0, 1, 1)
    assert rate("bad", ["결과가 틀림"], [item.id])["blamed"] == 0  # "방법이 나쁨"일 때만
    rate("bad", ["방법이 나쁨"], [item.id])
    links.add_use(ohbuba_home(), item.id, 999, "2026-01-02")
    links.edit_meta(ohbuba_home(), item.id, lambda line: line.update(blamed=[run_id, 999]))
    assert knowhow_effect.stats(rig.kernel, links.load_meta(ohbuba_home())[item.id])["suspect"]
    assert rig.kernel._knowhow.store.items()  # 끄거나 지우지 않는다


def test_footer_lists_what_was_attached(tmp_path):
    rig = fresh(tmp_path, [text("네")], config=ON)
    item = add(rig, "한 줄")
    restart(rig)
    rig.kernel.handle("첫 말")
    footer = rig.sink.responses[-1].footer
    assert footer["applied"] == [{"ref": item.id, "text": "한 줄"}] and footer["knowhow_count"] == 1


@pytest.mark.parametrize("uses, created, since, expected", [
    ([], "2026-01-01 10:00", "2026-01-01", True), ([], "2026-01-01 10:00", "2026-05-01", False),
    ([{"run_id": 1, "date": "2026-04-30"}], "2026-01-01", "2026-01-01", False),
])
def test_unused(uses, created, since, expected):
    assert knowhow_effect.unused({"uses": uses}, created, since, "2026-05-20") is expected


def test_source_is_on_the_card_and_saved_without_local_paths(tmp_path):
    approver = ScriptedApprover([False])
    rig = make_rig(tmp_path, [call("knowhow_draft_write", {"text": "표는 세 열까지"}), text("끝")] * 2,
                   config=cfg(True), approver=approver)
    message = ("https://example.com/paper?key=1 를 노하우로 저장해\n\n[첨부]\n"
               "- 파일 trace.pdf (PDF, 3쪽) — 글자는 files_read로 읽으세요: /Users/x/uploads/trace.pdf")
    rig.kernel.handle(message)
    card = approver.cards[0]
    assert card.knowhow["source"] == "https://example.com/paper, trace.pdf"
    assert "출처: https://example.com/paper" in card.impact
    assert card.knowhow["when"] == "요청에 맞을 때 대화 끝에 붙습니다."
    assert rig.kernel._knowhow.store.items() == []  # 거절하면 저장하지 않는다
    approver.answers = [True]
    rig.kernel.handle(message)
    (item,) = rig.kernel._knowhow.store.items()
    row = links.load_meta(ohbuba_home())[item.id]
    assert row["source"] == "https://example.com/paper, trace.pdf" and "/Users/" not in json.dumps(row)


def test_source_is_not_shown_when_off(tmp_path):
    approver = ScriptedApprover([False])
    rig = make_rig(tmp_path, [call("knowhow_draft_write", {"text": "표는 세 열까지"}), text("끝")], approver=approver)
    rig.kernel.handle("https://example.com/paper 를 노하우로 저장해")
    assert "source" not in approver.cards[0].knowhow and "출처" not in approver.cards[0].impact
    assert approver.cards[0].knowhow["when"] == "대화를 시작할 때 붙습니다."
