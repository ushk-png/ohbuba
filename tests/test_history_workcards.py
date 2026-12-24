"""2F-46: 대화 기록을 열면 그 대화에서 만들거나 갱신한 작업카드가 함께 온다(읽기 전용, 지금 상태).

가짜 모델과 격리된 HOME에서만 돈다. 실모델·실제 홈 접근 없음.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from fakes import make_rig
from ohbuba import history, workbench
from ohbuba.models.fake import text_response, tool_response

STATIC = Path(__file__).resolve().parents[1] / "src" / "ohbuba" / "gateway" / "web" / "static"


def _talk(tmp_path, name, steps):
    (tmp_path / name).mkdir()
    rig = make_rig(tmp_path / name, steps)
    rig.kernel.handle("작업카드로 정리해줘")
    return rig.kernel


def _open(kernel, cid, *, local=True):
    status, body = history.api(kernel, None, "open", {"id": cid}, local=local)
    assert status == 200
    return body


def _titles(body):
    by_id = {t["id"]: t["title"] for t in workbench.load()["tasks"]}
    return [by_id[i] for i in body.get("workcards", [])]


def test_cards_created_and_updated_in_a_conversation_show_up_and_other_conversations_do_not(ohbuba_home, tmp_path):
    k1 = _talk(tmp_path, "one", [tool_response(("workbench_create", {"title": "카드 하나"})), text_response("끝")])
    first_id = workbench.load()["tasks"][0]["id"]
    # 다른 대화가 카드 하나를 갱신하고 새 카드 둘을 만든다
    k2 = _talk(tmp_path, "two", [tool_response(("workbench_update", {"id": first_id, "log": "했다"})),
                                  tool_response(("workbench_create", {"title": "카드 둘"})), text_response("끝")])
    k3 = _talk(tmp_path, "three", [text_response("카드 없음")])
    assert {t["title"] for t in workbench.load()["tasks"]} == {"카드 하나", "카드 둘"}
    first = _open(k1, k1.conversation_id)
    assert _titles(first) == ["카드 하나"] and first["workcards_gone"] == 0  # 다른 대화의 카드 둘은 안 보인다
    second = _open(k2, k2.conversation_id)
    assert sorted(_titles(second)) == ["카드 둘", "카드 하나"]  # 갱신한 카드와 새로 만든 카드
    assert _open(k3, k3.conversation_id)["workcards"] == []
    updated = next(t for t in workbench.load()["tasks"] if t["title"] == "카드 하나")
    assert any("했다" in e["text"] for e in updated["log"])  # 지금 상태(갱신 내용)가 카드에 있다


def test_a_conversation_without_cards_is_unchanged_and_has_no_empty_group(ohbuba_home, tmp_path):
    k = _talk(tmp_path, "plain", [text_response("그냥 답")])
    body = _open(k, k.conversation_id)
    assert body["workcards"] == [] and body["workcards_gone"] == 0
    js = (STATIC / "workbench.js").read_text(encoding="utf-8")
    assert "if (!ids || (!ids.length && !gone)) return Promise.resolve();" in js  # 빈 묶음·빈 제목을 만들지 않는다


def test_deleted_cards_are_hidden_and_counted_and_opening_still_works(ohbuba_home, tmp_path):
    k = _talk(tmp_path, "gone", [tool_response(("workbench_create", {"title": "곧 지울 카드"})), text_response("끝")])
    cid = k.conversation_id
    keep = workbench.apply("create", {"title": "남길 카드"})["tasks"][-1]["id"]
    workbench.apply("chat", {"id": keep, "conversation_id": cid})  # 사용자가 이 대화에 연결한 카드
    gone_id = next(t["id"] for t in workbench.load()["tasks"] if t["title"] == "곧 지울 카드")
    assert sorted(_titles(_open(k, cid))) == ["곧 지울 카드", "남길 카드"]
    workbench.apply("trash", {"id": gone_id})
    body = _open(k, cid)
    assert _titles(body) == ["남길 카드"] and body["workcards_gone"] == 1
    data = workbench.load()
    data["tasks"] = [t for t in data["tasks"] if t["id"] != gone_id]  # 저장소에서 아예 사라진 경우
    workbench.save(data)
    body = _open(k, cid)
    assert _titles(body) == ["남길 카드"] and body["workcards_gone"] == 1


def test_opening_history_writes_nothing_and_keeps_user_edited_values(ohbuba_home, tmp_path):
    k = _talk(tmp_path, "edit", [tool_response(("workbench_create", {"title": "고칠 카드", "goal": "처음 목표"})),
                                  text_response("끝")])
    tid = workbench.load()["tasks"][0]["id"]
    workbench.apply("update", {"id": tid, "summary": "내가 고친 현황"})
    store = workbench.path()
    before = (store.read_bytes(), store.stat().st_mtime_ns)
    body = _open(k, k.conversation_id)
    assert _titles(body) == ["고칠 카드"]
    assert (store.read_bytes(), store.stat().st_mtime_ns) == before  # 카드 저장소에 쓰기 0
    shown = next(t for t in workbench.load()["tasks"] if t["id"] == tid)
    assert shown["summary"] == "내가 고친 현황"


def test_remote_viewers_get_no_card_ids_and_no_model_tool_or_write_path_was_added(ohbuba_home, tmp_path):
    k = _talk(tmp_path, "lan", [tool_response(("workbench_create", {"title": "비공개 카드"})), text_response("끝")])
    body = _open(k, k.conversation_id, local=False)
    assert "workcards" not in body and "비공개 카드" not in json.dumps(body, ensure_ascii=False)
    from ohbuba.tools.registry import default_registry
    names = list(default_registry().names)
    assert [n for n in names if "workbench" in n or "workcard" in n or "history" in n] == [
        "workbench_find", "workbench_create", "workbench_update"]  # 대화 기록·카드 관련 모델 도구는 늘지 않았다
    assert history.READ_OPS == frozenset({"list", "trash", "search", "open", "stats"})  # 읽기 op 목록도 그대로


def test_five_hundred_cards_only_the_open_conversation_is_resolved(ohbuba_home, tmp_path):
    k = _talk(tmp_path, "many", [tool_response(("workbench_create", {"title": "내 카드"})), text_response("끝")])
    data = workbench.load()
    for n in range(499):
        t = workbench._new_task(f"남의 카드 {n}", "", "ohbuba")
        data["tasks"].append(t)
    workbench.save(data)
    start = time.perf_counter()
    body = _open(k, k.conversation_id)
    assert _titles(body) == ["내 카드"] and time.perf_counter() - start < 2.0


def test_screen_reuses_the_card_bar_look_and_is_read_only():
    js = (STATIC / "workbench.js").read_text(encoding="utf-8")
    fill = js[js.index("window.OhbubaWorkcards"):js.index("applyPanel();\n  read(false)")]
    assert 'el("button", "wc-bar")' in fill and "openDetail(t.id)" in fill  # 대화창 카드 바와 같은 구성 요소·같은 열기
    assert not re.search(r"post\(|send\(|\.apply\(", fill)  # 쓰기 호출 없음
    assert "현재 상태" in fill and "삭제된 카드" in fill
    hist = (STATIC / "history.js").read_text(encoding="utf-8")
    assert "OhbubaWorkcards.fill(wc, r.workcards, r.workcards_gone)" in hist
    assert 'id="cv-workcards"' in (STATIC / "index.html").read_text(encoding="utf-8")
