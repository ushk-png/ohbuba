"""Rev 1.4 F3: 같은 응답의 같은 도구·같은 폴더 승인 카드를 한 장으로 묶는다."""

from __future__ import annotations

from fakes import ScriptedApprover, make_rig
from gitrepo import make_repo, use_fixture_identity
from ohbuba.config import Config
from ohbuba.models.fake import text_response, tool_response


def _repo(tmp_path, monkeypatch, names, other=()):
    use_fixture_identity(monkeypatch)
    files = {f"logs/{n}": "x\n" for n in names}
    files.update({f"{o}": "y\n" for o in other})
    return make_repo(tmp_path / "repo", files)


def _delete(path):
    return ("files_delete", {"path": path})


def test_eleven_deletes_in_one_folder_make_one_card(tmp_path, monkeypatch):
    names = [f"f{i}.tmp" for i in range(11)]
    repo = _repo(tmp_path, monkeypatch, names)
    approver = ScriptedApprover(True)
    rig = make_rig(tmp_path, [tool_response(*[_delete(f"logs/{n}") for n in names]), text_response("지웠습니다")],
                   workspace_root=repo, approver=approver)
    rig.kernel.handle("임시 파일을 정리해줘")  # 규칙 변경(2-C): 경로를 적으면 요청 출처로 인정돼 묶음 카드 대신 묶음 알림이 된다
    assert len(approver.cards) == 1
    card = approver.cards[0]
    assert "11건" in card.title and all(f"logs/{n}" in card.command_text for n in names)
    assert rig.sink.responses[0].outcome == "answer"
    wt = rig.session.workspace.worktree.effective_root
    assert not any((wt / "logs" / n).exists() for n in names)  # 작업 복사본에서 모두 지워짐
    assert all((repo / "logs" / n).exists() for n in names)  # 원본은 그대로


def test_card_lists_at_most_fifty_then_counts_the_rest(tmp_path, monkeypatch):
    names = [f"f{i:03d}.tmp" for i in range(53)]
    repo = _repo(tmp_path, monkeypatch, names)
    approver = ScriptedApprover(True)
    rig = make_rig(tmp_path, [tool_response(*[_delete(f"logs/{n}") for n in names]), text_response("끝")],
                   workspace_root=repo, approver=approver)
    rig.kernel.handle("지워")
    text = approver.cards[0].command_text
    assert "외 3개" in text and "f049" in text and "f050" not in text


def test_different_folders_or_tools_are_not_batched(tmp_path, monkeypatch):
    repo = _repo(tmp_path, monkeypatch, ["a.tmp", "b.tmp"], other=["docs/c.tmp", "docs/d.tmp"])
    approver = ScriptedApprover(True)
    rig = make_rig(tmp_path, [
        tool_response(_delete("logs/a.tmp"), _delete("docs/c.tmp"), ("files_read", {"path": "logs/b.tmp"})),
        text_response("끝")], workspace_root=repo, approver=approver)
    rig.kernel.handle("지워")
    assert len(approver.cards) == 2 and all("묶음" not in c.title for c in approver.cards)


def test_rejecting_a_batch_runs_nothing_and_logs_denials(tmp_path, monkeypatch):
    names = ["a.tmp", "b.tmp", "c.tmp"]
    repo = _repo(tmp_path, monkeypatch, names)
    approver = ScriptedApprover(False)
    rig = make_rig(tmp_path, [tool_response(*[_delete(f"logs/{n}") for n in names]), text_response("안 지움")],
                   workspace_root=repo, approver=approver)
    rig.kernel.handle("지워")
    assert len(approver.cards) == 1
    assert rig.session.workspace.worktree is None or all(
        (rig.session.workspace.worktree.effective_root / "logs" / n).exists() for n in names)
    rows = [r for r in rig.audit.rows() if r["tool"] == "files_delete"]
    assert [r["kind"] for r in rows].count("denial") == 3 and not [r for r in rows if r["kind"] == "result"]


def test_target_outside_the_approved_list_gets_a_new_card(tmp_path, monkeypatch):
    repo = _repo(tmp_path, monkeypatch, ["a.tmp", "b.tmp", "c.tmp"])
    approver = ScriptedApprover(True)
    rig = make_rig(tmp_path, [
        tool_response(_delete("logs/a.tmp"), _delete("logs/b.tmp")),
        tool_response(_delete("logs/c.tmp")),  # 다음 응답의 대상은 목록 밖: 새 카드
        text_response("끝")], workspace_root=repo, approver=approver)
    rig.kernel.handle("지워")
    assert len(approver.cards) == 2 and "묶음" in approver.cards[0].title and "묶음" not in approver.cards[1].title


def test_batch_counts_as_one_toward_the_approval_cap(tmp_path, monkeypatch):
    # 허브의 상한 계산은 ask 호출 수이므로, 묶음은 ask 한 번 = 1건이다
    names = [f"f{i}.tmp" for i in range(11)]
    repo = _repo(tmp_path, monkeypatch, names)
    asks = []

    class Counting(ScriptedApprover):
        def ask(self, card):
            asks.append(card)
            return True

    rig = make_rig(tmp_path, [tool_response(*[_delete(f"logs/{n}") for n in names]), text_response("끝")],
                   workspace_root=repo, approver=Counting(True), config=Config())
    rig.kernel.handle("지워")
    assert len(asks) == 1
