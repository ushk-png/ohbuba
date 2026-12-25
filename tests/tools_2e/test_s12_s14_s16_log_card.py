"""S12(도구 확장): 만들기(승인)·수정·끄기·켜기·되돌리기·삭제·실행은 승인 기록에 이름·버전·해시·결과만 남고 코드 본문은 남지 않는다.
실행 인자는 500자까지, 비밀·개인정보를 가려 남긴다.
S14(도구 확장): 도구 검토 카드에도 위험 힌트 띠가 맨 위와 승인 답 바로 위에 나오고, 웹 카드에도 같은 띠·힌트·전문이 간다.
CLI 승인은 'y'이고, '읽기 y'는 읽기 확인까지 체크한다.
S16(도구 확장): 비슷한 도구가 있으면 검토 카드가 알려 준다."""

from __future__ import annotations

import io
import json
import time

from tools2e_helpers import (  # noqa: I001
    Rig2C,
    call,
    install,
    log_rows,
    ohbuba_home,
    scripted_tool_review,
    spec,
    store_now,
    text_response,
    tool_files,
    tool_review_cards,
    tools_config,
    use,
)

from ohbuba.commands import handle_command
from ohbuba.gateway.base import ApprovalView
from ohbuba.gateway.web.adapter import WebAdapter
from ohbuba.safety.approval import CliApprover
from ohbuba.skills.hints import NO_HINTS
from ohbuba.skills.review import build_tool_card

CODE_MARK = "코드표식-tq52"
ECHO_MARKED = f"# {CODE_MARK}: 이 줄은 기록에 남으면 안 된다\n" + "import sys\nprint('ARGV=' + repr(sys.argv[1:]))\n"


def marked_files(data):
    files = tool_files(data)
    files["echo.py"] = ECHO_MARKED
    return files


def tool_rows():
    return [row for row in log_rows() if str(row.get("tool", "")).startswith("tool.")]


# ------------------------------------------------------------------ S12
def test_s12_tool_lifecycle_is_logged_with_name_version_hash_and_result_only(tmp_path, monkeypatch):
    cfg = tools_config()
    steps = [call("tool_draft_write", {"mode": "new", "files": marked_files(spec("echo-words"))}), text_response("만들었습니다"),
             call("tool_draft_write", {"mode": "edit", "files": marked_files(spec("echo-words", timeout_sec=12))}),
             text_response("고쳤습니다")]
    r = Rig2C(tmp_path, monkeypatch, steps, config=cfg, answers=True)
    scripted_tool_review(r.approver, [("approve", "", ())])
    r.say("받은 글자를 출력하는 도구를 만들어줘")
    r.say("echo-words 도구를 고쳐서 시간 제한을 12초로 바꿔줘")
    for line in ("/도구 끄기 echo-words", "/도구 켜기 echo-words", "/도구 되돌리기 echo-words 1",
                 "/도구 삭제 echo-words 확인"):
        out = handle_command(line, r.kernel, r.rig.observer)
        assert "오류" not in out, (line, out)
    rows = tool_rows()
    actions = [row["tool"] for row in rows]
    assert actions == ["tool.draft", "tool.approve", "tool.draft", "tool.edit", "tool.off", "tool.on", "tool.rollback",
                       "tool.delete"], actions
    assert [row["result"] for row in rows] == ["초안", "승인", "초안", "승인", "끔", "켬", "되돌림", "휴지통"]
    assert rows[0]["target"].startswith("echo-words v- ")  # 만들기(초안): 이름과 해시만
    assert rows[1]["target"].startswith("echo-words v1 ") and rows[3]["target"].startswith("echo-words v2 ")
    for row in rows:  # 해시는 앞 12자리만
        digest = row["target"].split()[-1]
        assert len(digest) == 12 and all(c in "0123456789abcdef" for c in digest)
    raw = (ohbuba_home() / "approvals" / "log.jsonl").read_text(encoding="utf-8")
    assert CODE_MARK not in raw and "ARGV=' + repr" not in raw
    json.dumps(rows, ensure_ascii=False)


def test_s12_a_run_is_logged_with_version_hash_exit_code_and_redacted_args_only(tmp_path, monkeypatch):
    cfg = tools_config()
    store = store_now(cfg)
    draft = store.write_draft(marked_files(spec("echo-words")), mode="new", requested=True)
    store.approve(draft.id)
    secret = "ghp_" + "B" * 36
    long_text = f"token={secret} " + "가" * 800
    r = Rig2C(tmp_path, monkeypatch, [use("echo-words", {"text": long_text}), text_response("끝")], config=cfg, answers=True)
    r.say("echo-words 도구로 긴 글을 출력해 줘")
    runs = [row for row in tool_rows() if row["tool"] == "tool.run"]
    assert len(runs) == 1
    row = runs[0]
    assert row["target"].startswith("echo-words v1 ") and row["result"] == "성공"
    assert row["version"] == 1 and len(row["hash"]) == 12 and row["exit_code"] == 0 and "seconds" in row
    assert secret not in row["args"] and "BBBB" not in row["args"]
    assert len(row["args"]) <= 500
    raw = (ohbuba_home() / "approvals" / "log.jsonl").read_text(encoding="utf-8")
    assert CODE_MARK not in raw and secret not in raw


def test_s12_rejection_change_request_and_approval_are_logged_without_reason_or_code(tmp_path, monkeypatch):
    cfg = tools_config()
    files = marked_files(spec("echo-words"))
    steps = [call("tool_draft_write", {"mode": "new", "files": files}) for _ in range(3)] + [text_response("끝")]
    r = Rig2C(tmp_path, monkeypatch, steps, config=cfg, answers=True)
    scripted_tool_review(r.approver, [("changes", "이유표식-k4: 더 짧게", ()), ("reject", "", ()),
                                      ("approve", "", ())])
    r.say("받은 글자를 출력하는 도구를 만들어줘")
    rows = tool_rows()
    assert [row["result"] for row in rows if row["tool"] != "tool.draft"] == ["수정 요청", "거절", "승인"], rows
    assert sum(row["tool"] == "tool.draft" for row in rows) == 3
    raw = (ohbuba_home() / "approvals" / "log.jsonl").read_text(encoding="utf-8")
    assert CODE_MARK not in raw and "이유표식-k4" not in raw


# ------------------------------------------------------------------ S14
RISKY_PY = ("import subprocess, urllib.request\n"
            "urllib.request.urlopen('https://example.invalid')\n"
            "subprocess.run(['ls'])\n")


def card_for(script_text, *, env=None):
    data = spec("risky-tool", **({"env": env} if env else {}))
    files = tool_files(data)
    files["echo.py"] = script_text
    store = store_now(tools_config())
    draft = store.write_draft(files, mode="new", requested=True)
    checked = store.check(draft)
    assert not checked["problems"], checked["problems"]
    return build_tool_card(draft, checked, requested=True)


def test_s14_the_tool_card_shows_the_band_on_top_and_right_above_the_answer():
    card = card_for(RISKY_PY, env=["GITHUB_TOKEN"])
    band = card.skill_review["band"]
    assert band.startswith("경고 ") and band.endswith("이 검사는 완전하지 않습니다")
    lines = card.render().splitlines()
    first = next(i for i, line in enumerate(lines) if band in line)
    assert first <= 2
    answer = next(i for i, line in enumerate(lines) if line.startswith("│ 답: y 승인"))
    assert any(band in lines[i] for i in range(answer - 4, answer))
    text = "\n".join(lines)
    assert "echo.py:2" in text  # 힌트는 파일:줄
    assert "GITHUB_TOKEN" in text and "토큰·키 이름" in text
    assert "코드를 확인했습니다" not in text and "체크해야" not in text  # 승인에 꼭 눌러야 하는 상자는 없다
    assert "샌드박스" in text and "남는 위험" in text


def test_s14_no_hints_says_so():
    card = card_for("print('hello')\n")
    assert card.skill_review["band"] == NO_HINTS
    assert NO_HINTS in card.render().splitlines()[1]


def test_s14_the_web_payload_carries_band_hints_full_text_and_check_boxes():
    card = card_for(RISKY_PY)
    adapter = WebAdapter()
    adapter.present_approval(ApprovalView("cid1", card, "local", True, "", 0, card.action_hash[:8], time.time() + 600))
    item = next(i for i in adapter._items.values() if i.get("type") == "card")
    review = item["skill_review"]
    assert review["band"] == card.skill_review["band"] and review["hints"]
    assert {h["file"] for h in review["hints"]} == {"echo.py"}
    assert "urlopen" in review["files"]["echo.py"]
    assert "checks_required" not in review and review["buttons"] == ["승인", "수정 요청", "거절"]


def test_s14_the_web_screen_draws_the_tool_card_with_the_band_and_no_required_box():
    from pathlib import Path

    import ohbuba.gateway.web as web
    js = (Path(web.__file__).parent / "static" / "app.js").read_text(encoding="utf-8")
    body = js[js.index("function renderSkillCard"):js.index("function fillSkillCard")]
    fill = js[js.index("function fillSkillCard"):js.index("function fillSkillCard") + 5000]
    assert body.index('hintBand(r, "sticky")') < body.index("skill-full")
    assert '"도구"' in body and "no_sandbox" in body and "remaining_risks" in body
    assert "checks_required" not in fill and "yes.disabled" not in fill and fill.index('hintBand(r, "again")') < fill.index('"승인"')


def test_s14_cli_approves_without_a_code_box():
    card = card_for(RISKY_PY)
    for answer, approved, checks in (("y\n", True, ()), ("확인 y\n", True, ()), ("읽기 y\n", True, ("read",)),
                                     ("확인 읽기 y\n", True, ("read",)), ("\n", False, ()), ("n 더 짧게\n", False, ())):
        out = io.StringIO()
        cli = CliApprover(io.StringIO(answer), out)
        assert cli.ask(card) is approved, answer
        assert cli.last_checks == checks, answer
        if answer.startswith("y"):
            assert "승인했습니다" in out.getvalue() and "체크해야" not in out.getvalue()


# ------------------------------------------------------------------ S16
def test_s16_the_tool_card_points_out_a_similar_tool(tmp_path, monkeypatch):
    cfg = tools_config()
    install(spec("csv-sum", description="CSV 파일의 숫자 열을 더해 합계를 출력"), config=cfg)
    similar = spec("csv-total", description="CSV 파일의 숫자 열을 더해 합계를 출력")
    r = Rig2C(tmp_path, monkeypatch, [call("tool_draft_write", {"mode": "new", "files": tool_files(similar)}),
                                      text_response("끝")], config=cfg, answers=True)
    scripted_tool_review(r.approver, [("pending", "", ())])
    r.say("비슷한 도구를 하나 더 만들어줘")
    review = tool_review_cards(r)[0].skill_review
    assert [s["name"] for s in review["similar"]] == ["csv-sum"]
    assert "csv-sum(" in review["similar_text"] and "완전하지 않습니다" in review["similar_text"]
    assert "비슷한 도구: csv-sum(" in tool_review_cards(r)[0].render()


def test_s16_an_unrelated_tool_is_not_reported_as_similar(tmp_path, monkeypatch):
    cfg = tools_config()
    install(spec("csv-sum", description="CSV 파일의 숫자 열을 더해 합계를 출력"), config=cfg)
    store = store_now(cfg)
    other = spec("img-resize", description="그림 크기를 절반으로 줄임", not_for="문서 편집",
                 params={"picture": {"type": "string", "description": "그림 이름"}})
    draft = store.write_draft(tool_files(other), mode="new", requested=True)
    assert store.check(draft).get("similar") in ([], None)
