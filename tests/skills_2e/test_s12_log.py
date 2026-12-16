"""S12: 만들기·승인·수정·끄기·삭제 뒤 승인 기록에는 이름, 버전, 해시, 결과만 남고 본문은 남지 않는다."""

from __future__ import annotations

import json

from skills2e_helpers import Rig2C, draft_call, log_rows, ohbuba_home, skill_md, text_response

from ohbuba.commands import handle_command

SECRET_BODY = "본문표식-zq81: 이 문장은 기록에 남으면 안 된다.\n"


def test_s12_the_log_keeps_name_version_hash_and_result_only(tmp_path, monkeypatch):
    steps = [draft_call(skill_md("meeting-notes", body=SECRET_BODY)), text_response("만들었습니다"),
             draft_call(skill_md("meeting-notes", body=SECRET_BODY + "추가 지침\n"), mode="edit"), text_response("고쳤습니다")]
    r = Rig2C(tmp_path, monkeypatch, steps, answers=True)
    r.say("회의 메모 정리 방법을 스킬로 만들어줘")
    r.say("meeting-notes 스킬을 고쳐줘")
    handle_command("/스킬 끄기 meeting-notes", r.kernel, r.rig.observer)
    handle_command("/스킬 삭제 meeting-notes 확인", r.kernel, r.rig.observer)
    rows = [row for row in log_rows() if str(row.get("tool", "")).startswith("skill.")]
    actions = [row["tool"] for row in rows]
    assert actions == ["skill.approve", "skill.edit", "skill.off", "skill.delete"], actions
    assert rows[0]["target"].startswith("meeting-notes v1 ") and rows[1]["target"].startswith("meeting-notes v2 ")
    assert [row["result"] for row in rows] == ["승인", "승인", "끔", "휴지통"]
    raw = (ohbuba_home() / "approvals" / "log.jsonl").read_text(encoding="utf-8")
    assert "본문표식-zq81" not in raw and "추가 지침" not in raw and "회의 메모를 보고서로" not in raw
    for row in rows:  # 해시는 앞 12자리만
        digest = row["target"].split()[-1]
        assert len(digest) == 12 and all(c in "0123456789abcdef" for c in digest)
    json.dumps(rows, ensure_ascii=False)


def test_s12_rejection_and_change_requests_are_logged_without_the_reason_text_or_body(tmp_path, monkeypatch):
    from skills2e_helpers import scripted_review
    steps = [draft_call(skill_md("meeting-notes", body=SECRET_BODY)), draft_call(skill_md("meeting-notes", body=SECRET_BODY)),
             text_response("끝")]
    r = Rig2C(tmp_path, monkeypatch, steps, answers=True)
    scripted_review(r.approver, [("changes", "이유표식-k3: 더 짧게"), ("reject", "")])
    r.say("회의 메모 정리 방법을 스킬로 만들어줘")
    rows = [row for row in log_rows() if str(row.get("tool", "")).startswith("skill.")]
    assert [row["result"] for row in rows] == ["수정 요청", "거절"]
    raw = (ohbuba_home() / "approvals" / "log.jsonl").read_text(encoding="utf-8")
    assert "본문표식-zq81" not in raw and "이유표식-k3" not in raw
