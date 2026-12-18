"""점검 B(문서·비용·데이터 안전) 수정 시험. 항목 번호는 점검 보고서의 번호(S=데이터, C=비용, D=문서)."""

from __future__ import annotations

from fakes import make_rig
from ohbuba.memory.store import CONFIRMED, Entry, MemoryStore
from ohbuba.models.fake import text_response

# --- S1: 손으로 고친 기억 파일 줄을 다음 저장 때 지우지 않는다 ------------------------------------


def _entry(eid: str, text: str) -> Entry:
    return Entry(eid, CONFIRMED, "2026-12-18 10:00", "s1", text, "user")


def test_s1_manual_lines_survive_add_and_remove(tmp_path):
    store = MemoryStore(tmp_path / "home", "p1")
    store.add(_entry("m-000001", "존댓말 선호"))
    path = store.path("user")
    manual = ["# 내 메모: 이 파일은 손으로도 고친다", "회의는 오전이 좋음", "\t- 탭으로 들여쓴 항목", "  들여쓴 고아 줄"]
    path.write_text("\n".join(manual) + "\n" + path.read_text(encoding="utf-8"), encoding="utf-8")

    store.add(_entry("m-000002", "짧은 설명 선호"))
    store.remove("m-000001")
    store.add(_entry("m-000003", "세 번째"))

    text = path.read_text(encoding="utf-8")
    for line in manual:
        assert text.count(line) == 1, line  # 남아 있고, 저장할 때마다 늘어나지도 않는다
    again = MemoryStore(tmp_path / "home", "p1")
    assert [e.id for e in again.load("user")] == ["m-000002", "m-000003"]
    assert [e.text for e in again.load("user")] == ["짧은 설명 선호", "세 번째"]  # 고아 줄이 본문으로 섞이지 않는다


def test_s1_previous_version_is_backed_up(tmp_path):
    store = MemoryStore(tmp_path / "home", "p1")
    store.add(_entry("m-000001", "첫 기억"))
    before = store.path("user").read_text(encoding="utf-8")
    store.add(_entry("m-000002", "둘째 기억"))
    assert store.path("user").with_name("user.md.bak").read_text(encoding="utf-8") == before


def test_s1_clean_file_has_no_kept_section(tmp_path):
    store = MemoryStore(tmp_path / "home", "p1")
    store.add(_entry("m-000001", "첫 기억"))
    store.add(_entry("m-000002", "둘째 기억"))
    assert "지우지 않고 남겨" not in store.path("user").read_text(encoding="utf-8")


# --- C1: /정리·[새 대화] 뒤에는 직전 대화의 맥락 크기로 상한을 판정하지 않는다 ----------------------


def test_c1_new_conversation_forgets_previous_context_size(tmp_path):
    rig = make_rig(tmp_path, [text_response("새 대화의 답입니다.")])
    rig.session.last_input_tokens = 130_000  # 상한(120,000)을 넘은 직전 대화
    rig.kernel.tidy()
    assert rig.session.last_input_tokens is None
    rig.kernel.handle("안녕")
    assert rig.sink.responses[-1].outcome == "answer"
    assert len(rig.model.requests) == 1
