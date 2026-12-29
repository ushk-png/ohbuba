"""일부만 푼 금지의 표시: 남은 대상만 금지로 적고, 푼 대상은 따로 적는다. 가짜 모델·임시 폴더만 쓴다."""

from __future__ import annotations

import json

import pytest

from fakes import ScriptedApprover, make_rig
from ohbuba.config import Config
from ohbuba.kernel import prohibit, prohibit_hooks
from ohbuba.models.fake import text_response, tool_response

SENTENCE = "config.py와 auth.py는 건드리지 마."


class ProgressApprover(ScriptedApprover):
    """진행 줄(화면에 보이는 안내)을 모은다."""

    def __init__(self) -> None:
        super().__init__(True)
        self.progress: list[str] = []

    def progress_event(self, kind: str, text: str) -> None:
        self.progress.append(text)


def config(*, signals: bool):
    raw = Config().raw
    raw.setdefault("safety", {})["nongit_edit"] = "backup"
    raw["context"]["auto_compact_tokens"] = 20_000
    raw["signals"]["enabled"] = signals
    raw["methods"]["enabled"] = True
    return Config(raw=raw)


def rig_with(tmp_path, steps, *, signals=False):
    approver = ProgressApprover()
    rig = make_rig(tmp_path, steps, config=config(signals=signals), approver=approver)
    for name, text in {"config.py": "TIMEOUT = 3\n", "auth.py": "TOKEN = 1\n", "calc.py": "x = 1\n"}.items():
        (rig.workspace_root / name).write_text(text, encoding="utf-8")
    rig.kernel._gate._shell = "posix"
    return rig


def edit(path, old, new):
    return ("files_edit", {"path": path, "start_line": 1, "end_line": 1, "old_text": old, "new_text": new})


def text_of(messages) -> str:
    return "\n".join(m["content"] if isinstance(m.get("content"), str) else json.dumps(m.get("content"), ensure_ascii=False)
                     for m in messages)


def prohibition_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if "금지(" in line]


def assert_partial(line: str) -> None:
    """남은 auth.py만 금지 대상이고, 푼 config.py는 해제 쪽에만 있어야 한다."""
    head, _, sentence = line[line.index("#"):].rpartition(": ")  # 사용자 문장은 맨 끝 ": " 뒤에 온다
    banned, sep, freed = head.partition("해제")
    assert "auth.py" in banned, line
    assert "config.py" not in banned, line
    assert sep and "config.py" in freed, line
    assert sentence.startswith("config.py와 auth.py"), line  # 사용자가 한 말은 그대로 둔다


# ------------------------------------------------------------------ label() 자체
def test_label_without_release_is_unchanged():
    rule = prohibit.Rule(SENTENCE, ("수정",), prohibit.TARGET, ["config.py", "auth.py"], row_id=1)
    assert rule.label() == f"#1 수정 금지(config.py, auth.py): {SENTENCE}"


def test_label_after_partial_release_lists_only_remaining_and_marks_released():
    rule = prohibit.Rule(SENTENCE, ("수정",), prohibit.TARGET, ["config.py", "auth.py"], row_id=1)
    prohibit.release(rule, "config.py")
    assert rule.active and rule.released == ["config.py"]
    assert_partial(rule.label())


def test_label_after_partial_release_of_a_function():
    rule = prohibit.Rule("load()와 save() 함수는 고치지 마.", ("수정",), prohibit.TARGET, functions=["load", "save"],
                         row_id=2)
    prohibit.release(rule, "load")
    label = rule.label()
    banned, _, freed = label.partition("해제")
    assert "save()" in banned and "load()" not in banned, label
    assert "load()" in freed, label


# ------------------------------------------------------------------ 압축과 화면
def run_partial_release_then_compact(tmp_path, *, signals: bool):
    steps = [
        text_response("알겠습니다."),
        text_response("config.py만 풀었습니다."),
        tool_response(("files_read", {"path": "calc.py"}), input_tokens=60_000),
        text_response("사용자 요청 원문(그대로): (요약)\n요구사항과 계획 상태: (요약)\n바꾼 파일: 없음"),
        text_response("확인했습니다."),
        tool_response(("intent_set", {"relation": "이어가기", "items": []})),  # 이해 기록이 없어 첫 쓰기를 되돌리는 안내가 끼지 않게
        tool_response(edit("config.py", "TIMEOUT = 3", "TIMEOUT = 9")),
        tool_response(edit("auth.py", "TOKEN = 1", "TOKEN = 2")),
        text_response("수정 시도 끝."),
    ]
    rig = rig_with(tmp_path, steps, signals=signals)
    rig.kernel.handle(SENTENCE)
    rig.kernel.handle("이제 config.py 금지는 풀게.")
    rig.kernel.handle("calc.py를 확인해 줘.")
    purposes = [r.purpose for r in rig.model.requests]
    assert "compact" in purposes, purposes
    after = rig.model.requests[purposes.index("compact") + 1]
    return rig, text_of(after.messages)


@pytest.mark.parametrize("signals", [True, False])
def test_compact_list_and_summary_line_after_partial_release(tmp_path, signals):
    rig, after = run_partial_release_then_compact(tmp_path, signals=signals)
    rows = prohibit_hooks.store(rig.kernel).load(rig.session.conversation_id)
    assert [r.released for r in rows] == [["config.py"]]  # DB에는 해제로 기록돼 있다
    listed = list(rig.session.prohibitions)  # 압축이 읽는 목록
    assert len(listed) == 1
    assert_partial(listed[0])
    summary = [line for line in prohibition_lines(after) if line.startswith("금지: ")]  # 요약에 붙는 금지 줄
    assert len(summary) == 1, after
    assert_partial(summary[0])


@pytest.mark.parametrize("signals", [True, False])
def test_reattached_text_after_partial_release(tmp_path, signals):
    _, after = run_partial_release_then_compact(tmp_path, signals=signals)
    reattached = [line for line in prohibition_lines(after) if "유효한 금지" in line]
    if signals:
        assert len(reattached) == 1, after
        assert_partial(reattached[0])
    else:
        assert reattached == []  # 신호를 끄면 다시 붙이는 블록은 없다(제품 기본값)
    for line in prohibition_lines(after):
        assert_partial(line)


def test_screen_notice_after_partial_release(tmp_path):
    rig, _ = run_partial_release_then_compact(tmp_path, signals=True)
    notices = [t for t in rig.kernel._approver.progress if "금지" in t]
    assert any(t.startswith("금지 사항으로 기록했어요") for t in notices), notices
    assert any(t == "금지를 풀었어요: config.py" for t in notices), notices
    # 기록 안내는 풀기 전이라 두 대상이 모두 금지다. 푼 뒤의 안내에 금지 목록이 다시 나오면 남은 대상만 적어야 한다
    after = notices[notices.index("금지를 풀었어요: config.py") + 1:]
    for text in after:
        for line in prohibition_lines(text):
            assert_partial(line)


def test_enforcement_is_unchanged_after_partial_release_and_compact(tmp_path):
    rig, _ = run_partial_release_then_compact(tmp_path, signals=True)
    # 파일 이름을 바꾸라고 직접 시키지 않는 말로 잇는다(그런 말은 사용자가 그 금지를 푸는 말로 읽힌다)
    rig.kernel.handle("이어서 설정 파일들을 확인해 줘.")
    primary = rig.session.workspace.primary
    assert (primary / "config.py").read_text(encoding="utf-8") == "TIMEOUT = 9\n"
    assert (primary / "auth.py").read_text(encoding="utf-8") == "TOKEN = 1\n"


# ------------------------------------------------------------------ 금지 번호
def numbers_in(lines) -> list[str]:
    return [line[line.index("#"):].split(" ", 1)[0] for line in lines]


def test_summary_line_and_reattached_block_use_the_same_real_number(tmp_path):
    steps = [
        text_response("알겠습니다."),
        tool_response(("files_read", {"path": "calc.py"}), input_tokens=60_000),
        text_response("사용자 요청 원문(그대로): (요약)\n요구사항과 계획 상태: (요약)\n바꾼 파일: 없음"),
        text_response("확인했습니다."),
    ]
    rig = rig_with(tmp_path, steps, signals=True)
    rig.kernel.handle(SENTENCE)  # 풀지 않은 금지
    rig.kernel.handle("calc.py를 확인해 줘.")
    purposes = [r.purpose for r in rig.model.requests]
    assert "compact" in purposes, purposes
    after = text_of(rig.model.requests[purposes.index("compact") + 1].messages)
    rows = prohibit_hooks.store(rig.kernel).load(rig.session.conversation_id)
    real = [f"#{r.row_id}" for r in rows]
    assert real == ["#1"], real
    summary = [line for line in prohibition_lines(after) if line.startswith("금지: ")]
    reattached = [line for line in prohibition_lines(after) if "유효한 금지" in line]
    assert len(summary) == 1 and len(reattached) == 1, after
    assert numbers_in(summary) == real, summary
    assert numbers_in(reattached) == real, reattached
    assert numbers_in(rig.session.prohibitions) == real, rig.session.prohibitions


def test_screen_record_notice_uses_the_real_number(tmp_path):
    rig = rig_with(tmp_path, [text_response("알겠습니다.")])
    rig.kernel.handle(SENTENCE)
    notices = [t for t in rig.kernel._approver.progress if t.startswith("금지 사항으로 기록했어요")]
    assert len(notices) == 1 and numbers_in(notices) == ["#1"], notices
