"""7단계: 웹을 거친 후보함(켜기·끄기, 후보, 승인, 초안, 넓히기, 평가와 지목). 모델은 가짜다."""

from __future__ import annotations

import json

import pytest

from ohbuba.config import ohbuba_home
from ohbuba.kernel import knowhow_box, knowhow_link
from ohbuba.kernel.intent import TYPES
from ohbuba.knowhow import links, match
from ohbuba.knowhow.store import KnowhowStore
from ohbuba.models.fake import FakeModel, text_response, tool_response
from test_settings_basic_screen import post
from test_usability import _close, _stack

FIX = TYPES.index("고치기")


@pytest.fixture
def stack(tmp_path, ohbuba_home, monkeypatch):
    s = _stack(tmp_path, ohbuba_home, [], monkeypatch, telegram=False)
    yield s
    _close(s)


def script(s, *steps):
    s.kernel._model = FakeModel(list(steps))
    return s.kernel._model


def switch(s, value):
    status, got = post(s, "/api/config", {"changes": {"knowhow_link.enabled": value}})
    assert status == 200 and got.get("applied_keys") == ["knowhow_link.enabled"] and not got["restart"], (status, got)
    s.kernel.new_conversation()


def screen(s):
    return json.loads(s.req("GET", "/api/memory")[1])


# 후보 조건(도구 5번 이상, 실패 2번, shell_run)을 채우는 일. 실제 도구가 돈다
WORK = (("files_read", {"path": "no-a.py"}), ("files_read", {"path": "no-b.py"}),
        ("files_search", {"pattern": "a"}), ("files_search", {"pattern": "b"}), ("shell_run", {"command": "echo ok"}))


def ask(s, text="타임아웃 고쳐 줘"):
    model = script(s, tool_response(("intent_set", {"relation": "새 일",
                                                    "items": [{"goal": "타임아웃", "type": "고치기"}]})),
                   tool_response(*WORK), text_response("끝"))
    s.kernel.handle(text)
    return model


def last_run(s):
    return s.observer.db.execute("SELECT run_id FROM intent_records ORDER BY run_id DESC LIMIT 1").fetchone()[0]


def test_off_has_no_box_and_on_off_round_trip(stack):
    assert "box" not in screen(stack)
    assert post(stack, "/api/memory", {"op": "box_save", "id": 1, "text": "몰래"})[1]["message"].startswith("노하우 연결이 꺼져")
    switch(stack, True)
    assert screen(stack)["box"]["candidates"] == []
    switch(stack, False)
    assert "box" not in screen(stack)


def test_good_rating_makes_a_candidate_that_only_the_save_button_stores(stack):
    switch(stack, True)
    ask(stack)
    store = stack.kernel._knowhow.store
    assert screen(stack)["box"]["candidates"] == [] and store.items() == []  # 평가 전에는 후보가 아니다
    post(stack, "/api/rating", {"run_id": last_run(stack), "item_id": 0, "rating": "good"})
    model = script(stack)
    (c,) = screen(stack)["box"]["candidates"]
    assert c["why"] == "좋았어요" and c["goals"] == ["타임아웃"] and c["types"] == [FIX]
    assert model.requests == [] and store.items() == []  # 후보를 쌓고 보는 데 모델을 부르지 않는다
    saved_box = links.box_path(ohbuba_home()).read_text(encoding="utf-8")
    assert "타임아웃" not in saved_box  # 요청 글은 저장하지 않는다

    status, _ = post(stack, "/api/memory", {"op": "box_save", "id": c["id"], "text": "몰래"}, csrf=False)
    assert status == 403 and store.items() == []
    bad = post(stack, "/api/memory", {"op": "box_save", "id": c["id"], "text": "~/work/a 를 본다"})[1]
    assert "저장하지 않았어요" in bad["message"] and store.items() == []

    post(stack, "/api/memory", {"op": "box_save", "id": c["id"], "text": "고치기 전에 재현 시험을 쓴다",
                                "types": [FIX], "words": "타임아웃", "exts": "py", "avoid": "급해"})
    (item,) = store.items()
    assert item.scope == "project"
    row = links.load_meta(ohbuba_home())[item.id]
    assert (row["types"], row["words"], row["exts"], row["avoid"]) == ([FIX], ["타임아웃"], ["py"], ["급해"])
    box = screen(stack)
    assert box["box"]["candidates"] == [] and box["knowhow"][0]["note"] == "지켜보는 중 0/10"


def test_simple_answer_with_good_rating_is_not_a_candidate(stack):
    switch(stack, True)
    script(stack, tool_response(("intent_set", {"relation": "새 일", "items": [{"goal": "인사", "type": "고치기"}]})),
           text_response("끝"))
    stack.kernel.handle("이게 뭐야")
    post(stack, "/api/rating", {"run_id": last_run(stack), "item_id": 0, "rating": "good"})
    assert screen(stack)["box"]["candidates"] == []


def test_procedure_draft_uses_the_real_run_record(stack):
    switch(stack, True)
    ask(stack)
    post(stack, "/api/rating", {"run_id": last_run(stack), "item_id": 0, "rating": "good"})
    (c,) = screen(stack)["box"]["candidates"]
    model = script(stack, text_response("형식이 아닌 답"))
    status, got = post(stack, "/api/memory", {"op": "box_procedure", "id": c["id"]}, csrf=False)
    assert status == 403 and model.requests == []
    got = post(stack, "/api/memory", {"op": "box_procedure", "id": c["id"]})[1]
    sent = model.requests[0].messages[1]["content"]
    assert "shell_run [성공] command=echo ok" in sent and "files_read [실패] path=no-a.py" in sent
    assert "검사를 통과하지 못했어요" in got["message"] and len(screen(stack)["box"]["candidates"]) == 1


def test_remote_cannot_approve(stack):
    switch(stack, True)
    assert "이 컴퓨터" in knowhow_box.act(stack.kernel, "box_save", {"id": 1, "text": "x"}, True)["message"]


def test_draft_calls_the_model_once_and_stores_nothing(stack):
    switch(stack, True)
    ask(stack)
    post(stack, "/api/rating", {"run_id": last_run(stack), "item_id": 0, "rating": "good"})
    (c,) = screen(stack)["box"]["candidates"]
    model = script(stack, text_response("고치기 전에 재현 시험을 쓴다"))
    got = post(stack, "/api/memory", {"op": "box_draft", "id": c["id"]})[1]
    assert got["draft"] == "고치기 전에 재현 시험을 쓴다" and len(model.requests) == 1
    assert "타임아웃" in model.requests[0].messages[1]["content"] and model.requests[0].tools == []
    assert stack.kernel._knowhow.store.items() == []
    post(stack, "/api/memory", {"op": "box_dismiss", "id": c["id"]})
    assert screen(stack)["box"]["candidates"] == []


def test_correction_is_a_candidate_but_a_one_off_fact_is_not(stack, tmp_path):
    switch(stack, True)
    for said in ("이름은 그게 아니라 이거야", "배포 전에 시험을 돌리지 않았잖아, 고쳐"):
        script(stack, tool_response(("intent_set", {"relation": "정정", "items": [{"goal": "다시", "type": "고치기"}]}),
                                    *WORK), text_response("끝"))
        stack.kernel.handle(said)
    assert [c["why"] for c in screen(stack)["box"]["candidates"]] == ["결과를 고친 부분"]


def test_widen_is_offered_for_two_projects_and_keeps_the_originals(stack):
    switch(stack, True)
    for project in ("alpha", "beta"):
        KnowhowStore(ohbuba_home(), project).add("태그를 먼저 만든다", scope="project")
    (offer,) = screen(stack)["box"]["widen"]
    post(stack, "/api/memory", {"op": "box_widen", "key": offer["key"]})
    everything = stack.kernel._knowhow.store.all_projects()
    assert sorted(i.scope for i in everything) == ["project", "project", "user"]
    assert screen(stack)["box"]["widen"] == []


def test_widen_can_be_declined_and_different_lines_are_not_offered(stack):
    switch(stack, True)
    KnowhowStore(ohbuba_home(), "alpha").add("태그를 먼저 만든다", scope="project")
    KnowhowStore(ohbuba_home(), "beta").add("표는 세 열까지", scope="project")
    assert screen(stack)["box"]["widen"] == []
    KnowhowStore(ohbuba_home(), "beta").add("태그를 먼저 만든다.", scope="project")
    (offer,) = screen(stack)["box"]["widen"]
    post(stack, "/api/memory", {"op": "box_widen_no", "key": offer["key"]})
    assert screen(stack)["box"]["widen"] == []


def test_applied_knowhow_can_be_blamed_from_the_rating(stack):
    item = stack.kernel._knowhow.store.add("한 줄", scope="project")
    switch(stack, True)
    ask(stack)
    run_id = last_run(stack)
    status, _ = post(stack, "/api/rating", {"run_id": run_id, "item_id": 0, "rating": "bad",
                                            "reasons": ["방법이 나쁨"], "knowhow": [item.id]})
    assert status == 200 and links.load_meta(ohbuba_home())[item.id]["blamed"] == [run_id]


def test_unused_and_suspect_are_only_suggested(stack):
    item = stack.kernel._knowhow.store.add("한 줄", scope="project")
    switch(stack, True)
    links.edit_meta(ohbuba_home(), item.id, lambda row: row.update(blamed=[1, 2], uses=[{"run_id": 1, "date": "2026-01-01"}]))
    (tidy,) = screen(stack)["box"]["tidy"]
    assert tidy["note"].startswith("의심") and stack.kernel._knowhow.store.items()
    assert match.PER_REQUEST == 2 and knowhow_link.pool(stack.kernel)
