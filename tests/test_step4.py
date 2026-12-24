"""4단계: 프로필, 완료 검사, 검토, 정리, 실패 사례 재생."""

from __future__ import annotations

import copy

import pytest

from fakes import make_rig
from gitrepo import make_repo, use_fixture_identity
from ohbuba.checks.constraints import classify_instruction, path_error
from ohbuba.checks.judges import BUILTIN, CitationInput, judge_citations
from ohbuba.checks.registry import CheckRegistry, RegistrationError
from ohbuba.checks.runtime import BoundChecks
from ohbuba.cli import main
from ohbuba.config import Config
from ohbuba.context import TailState, assemble
from ohbuba.kernel.exit import StatusInfo, finish
from ohbuba.kernel.session import build_system_prompt
from ohbuba.models.fake import FakeModel, text_response, tool_response


def test_register_rejects_missing_or_wrong_examples():
    registry = CheckRegistry()
    with pytest.raises(RegistrationError):
        registry.register("없는예", lambda _item: None, good=[], bad=["x"])
    with pytest.raises(RegistrationError):
        registry.register("정답인데실패", lambda item: "실패", good=["ok"], bad=["bad"])
    with pytest.raises(RegistrationError):
        registry.register("오답을놓침", lambda _item: None, good=["ok"], bad=["bad"])


def test_builtin_checks_are_registered_with_examples():
    assert BUILTIN.names() == ("scope", "command", "citations", "web_citations", "citation_format")


def test_citation_examples_cover_five_each():
    source = (
        "알파 문장은 파일에 있다. 베타 문장은 파일에 있다. 감마 문장은 파일에 있다. "
        "델타 문장은 파일에 있다. 엡실론 문장은 파일에 있다."
    )
    good = [
        "알파 문장은 파일에 있다.",
        "베타 문장은 파일에 있다.",
        "감마 문장은 파일에 있다.",
        "델타 문장은 파일에 있다.",
        "엡실론 문장은 파일에 있다.",
    ]
    bad = [
        "없는 문장입니다.",
        "오메가 문장은 파일에 있다.",
        "파일에 없는 다른 주장.",
        "베타 문장은 없습니다.",
        "엡실론은 추측입니다.",
    ]
    for sentence in good:
        assert judge_citations(CitationInput(f"「인용: {sentence}」", (source,))) is None
    for sentence in bad:
        assert judge_citations(CitationInput(f"「인용: {sentence}」", (source,))) is not None


def test_both_profiles_stay_in_the_prefix(tmp_path):
    prompt = build_system_prompt()
    assert "프로필: 코더" in prompt and "프로필: 일반" in prompt
    assert "[모드" not in prompt
    conv = [{"role": "user", "content": "안녕"}]
    coder = assemble(system_prompt=prompt, tools=[], conversation=conv, tail=TailState(profile="coder"))
    general = assemble(system_prompt=prompt, tools=[], conversation=conv, tail=TailState(profile="general"))
    assert coder.messages[:-1] == general.messages[:-1]
    assert coder.messages[-1] != general.messages[-1]
    assert "coder" in coder.messages[-1]["content"]
    assert "general" in general.messages[-1]["content"]


def test_profile_switch_changes_only_the_tail(tmp_path):
    rig = make_rig(tmp_path, [text_response("코더"), text_response("일반")])
    rig.kernel.handle("하나")
    first = rig.model.requests[0].messages
    assert rig.kernel.set_profile("general").startswith("현재 프로필: general")
    rig.kernel.handle("둘")
    second = rig.model.requests[1].messages
    assert first[0] == second[0]
    assert first[-1] != second[-1]
    assert "general" in second[-1]["content"]


def test_exit_does_not_deliver_until_checks_pass(tmp_path):
    attempts = []

    def check(_session):
        attempts.append(1)
        return "아직" if len(attempts) == 1 else None

    rig = make_rig(tmp_path, [text_response("끝났다"), text_response("이제 됨")], checks=[check])
    blocked = finish(
        rig.sink, "answer", StatusInfo(0, 0, 0.0, None, False), text="나가면 안 됨", checks_cleared=False
    )
    assert blocked is None and rig.sink.responses == []
    rig.kernel.handle("x")
    assert [item.text for item in rig.sink.responses] == ["이제 됨"]


def test_retry_stops_at_three_and_same_failure_stops_earlier(tmp_path):
    def always(_session):
        return "같은 실패"

    rig = make_rig(tmp_path, [text_response("1"), text_response("2"), text_response("3"), text_response("4")],
                   checks=[always])
    rig.kernel.handle("x")
    assert len(rig.model.requests) == 2  # 한 번 재시도 후 같은 실패라 멈춤
    assert rig.sink.responses[0].outcome == "error"
    assert "검사 실패" in rig.sink.responses[0].text

    seen = {"n": 0}

    def rotating(_session):
        seen["n"] += 1
        return f"실패 {seen['n']}"

    rig = make_rig(tmp_path, [text_response(str(i)) for i in range(6)], checks=[rotating])
    rig.kernel.handle("x")
    assert len(rig.model.requests) == 4  # 처음 1번 + 재시도 3번
    assert "재시도가 상한" in rig.sink.responses[-1].text


def test_forbidden_path_fails_and_allowed_path_passes(tmp_path, monkeypatch):
    use_fixture_identity(monkeypatch)
    repo = make_repo(tmp_path / "repo", {
        "src/app.py": "value = 1\n",
        "config/app.yaml": "a: 1\n",
        "tests/test_app.py": "def test_ok():\n    assert True\n",
    })
    rig = make_rig(
        tmp_path,
        [
            tool_response(("files_edit", {
                "path": "config/app.yaml", "start_line": 1, "end_line": 1,
                "old_text": "a: 1", "new_text": "a: 2",
            })),
            text_response("고쳤습니다"),
            text_response("범위 안에서 고쳤습니다"),
        ],
        workspace_root=repo,
    )
    rig.kernel.completion_checks = BoundChecks(rig.ledger, 60).as_list()
    rig.ledger.add_user_instruction("금지 config")
    rig.kernel.handle("config를 고쳐")
    assert rig.sink.responses[0].outcome == "error"
    assert "금지된 경로" in rig.sink.responses[0].text

    rig = make_rig(
        tmp_path,
        [
            tool_response(("files_edit", {
                "path": "src/app.py", "start_line": 1, "end_line": 1,
                "old_text": "value = 1", "new_text": "value = 2",
            })),
            text_response("고쳤습니다"),
        ],
        workspace_root=repo,
    )
    rig.kernel.completion_checks = BoundChecks(rig.ledger, 60).as_list()
    rig.ledger.add_user_instruction("금지 config")
    rig.ledger.add_user_instruction("허용 src")
    rig.ledger.add_user_instruction("테스트 tests/test_app.py")
    rig.kernel.handle("값을 고쳐")
    assert rig.sink.responses[0].outcome == "answer"
    assert rig.sink.responses[0].text.startswith("검사 통과")
    assert "고쳤습니다" in rig.sink.responses[0].text  # 모델의 설명도 함께 보인다


def test_general_citation_uses_read_text(tmp_path):
    stopped = Config()
    stopped.raw["limits"]["check_retries"] = 0
    rig = make_rig(
        tmp_path,
        [
            tool_response(("files_read", {"path": "note.txt"})),
            text_response("합계가 있습니다. 「인용: 합계는 2다 | 출처: note.txt」"),
        ],
    )
    (rig.workspace_root / "note.txt").write_text("합계는 2다\n", encoding="utf-8")
    rig.session.profile = "general"
    rig.kernel.completion_checks = BoundChecks(rig.ledger, 30).as_list()
    rig.kernel.handle("합계를 말해")
    assert rig.sink.responses[0].outcome == "answer"

    rig = make_rig(
        tmp_path,
        [tool_response(("files_read", {"path": "note.txt"})), text_response("추측입니다. 「인용: 없는 문장」")],
        config=stopped,
    )
    (rig.workspace_root / "note.txt").write_text("합계는 2다\n", encoding="utf-8")
    rig.session.profile = "general"
    rig.kernel.completion_checks = BoundChecks(rig.ledger, 30).as_list()
    rig.kernel.handle("말해")
    assert rig.sink.responses[0].outcome == "error"


def test_tidy_keeps_plan_and_artifacts_but_instructions_stay_with_their_conversation(tmp_path):
    rig = make_rig(tmp_path, [text_response("첫 답")])
    rig.ledger.add_user_instruction("말은 짧게")
    rig.kernel._session.plan = __import__("ohbuba.context", fromlist=["Plan"]).Plan("목표", ("남음",), 0)
    rig.kernel._env.artifacts.record("a.py", "수정")
    rig.kernel.handle("안녕")
    assert rig.kernel.tidy().startswith("대화를 비웠습니다")
    assert rig.session.conversation == []
    tail = rig.kernel._tail()
    assert tail.instructions == ()  # 2F-54 PR 8a-2: 지시·결정은 그 대화의 것이라 새 대화(/정리)에서는 비어 있다
    assert tail.plan is not None and tail.plan.goal == "목표"
    assert tail.artifacts == ("a.py(수정)",)


def test_review_once_pass_does_not_edit_and_revise_does(tmp_path, monkeypatch):
    use_fixture_identity(monkeypatch)
    repo = make_repo(tmp_path / "repo", {
        "src/app.py": "value = 1\n",
        "tests/test_app.py": "def test_ok():\n    assert True\n",
    })
    pass_model = FakeModel([text_response(
        "기준: 범위\n판정: PASS\n인용: 없음\n이유: 문제 없음\n수정: 없음"
    )])
    rig = make_rig(tmp_path, pass_model._steps, workspace_root=repo)
    rig.model = pass_model
    rig.kernel._model = pass_model
    notice = rig.kernel.review()
    assert notice is None
    assert rig.sink.responses[0].outcome == "answer"
    assert "PASS" in rig.sink.responses[0].text
    assert (repo / "src" / "app.py").read_text(encoding="utf-8") == "value = 1\n"
    again = rig.kernel.review()
    assert again is not None and "1번" in again
    assert len(pass_model.requests) == 1

    revise_steps = [
        text_response("기준: 값\n판정: REVISE\n인용: value = 1\n이유: 2가 필요\n수정: 2로"),
        tool_response(("files_read", {"path": "src/app.py"})),
        tool_response(("files_edit", {
            "path": "src/app.py", "start_line": 1, "end_line": 1,
            "old_text": "value = 1", "new_text": "value = 2",
        })),
        text_response("고쳤습니다"),
    ]
    rig = make_rig(tmp_path, revise_steps, workspace_root=repo)
    rig.kernel.completion_checks = BoundChecks(rig.ledger, 60).as_list()
    rig.ledger.add_user_instruction("테스트 tests/test_app.py")
    assert rig.kernel.review() is None
    edited = repo / ".ohbuba" / "worktrees"
    assert any(
        path.name == "app.py" and "value = 2" in path.read_text(encoding="utf-8")
        for path in edited.rglob("app.py")
    )


def test_replay_blocks_a_missing_check(tmp_path, monkeypatch):
    use_fixture_identity(monkeypatch)
    repo = make_repo(tmp_path / "repo", {"src/app.py": "value = 1\n"})
    rig = make_rig(
        tmp_path,
        [tool_response(("files_edit", {
            "path": "src/app.py", "start_line": 1, "end_line": 1,
            "old_text": "value = 1", "new_text": "value = 2",
        })), text_response("끝")],
        workspace_root=repo,
    )
    run = rig.observer.start_run(rig.session.session_id)
    rig.observer.add_user_fix(run, "값이 1이었다", "tests/test_missing.py")
    rig.kernel.handle("고쳐")
    blob = "\n".join(str(m.get("content")) for m in rig.session.conversation)
    assert "재생을 통과하지 못해" in blob


def test_replay_allows_edit_when_the_check_passes(tmp_path, monkeypatch):
    use_fixture_identity(monkeypatch)
    repo = make_repo(tmp_path / "repo", {
        "src/app.py": "value = 1\n",
        "tests/test_app.py": "def test_ok():\n    assert True\n",
    })
    rig = make_rig(
        tmp_path,
        [tool_response(("files_edit", {
            "path": "src/app.py", "start_line": 1, "end_line": 1,
            "old_text": "value = 1", "new_text": "value = 2",
        })), text_response("끝")],
        workspace_root=repo,
    )
    run = rig.observer.start_run(rig.session.session_id)
    rig.observer.add_user_fix(run, "값이 1이었다", "tests/test_app.py")
    rig.kernel.handle("고쳐")
    assert "재생을 통과하지 못해" not in "".join(
        str(m.get("content")) for m in rig.session.conversation if m["role"] == "tool"
    )


def test_instruction_grammar():
    assert classify_instruction("금지 config") == ("금지", "config")
    assert classify_instruction("허용 src") == ("허용", "src")
    assert classify_instruction("테스트 tests/test_app.py::test_ok") == ("테스트", "tests/test_app.py::test_ok")
    assert classify_instruction("화면") == ("화면", "")
    assert classify_instruction("말은 짧게") is None
    assert path_error("../x") is not None
    assert path_error("/etc/passwd") is not None
    assert path_error("src/app.py") is None


def test_cli_profile_option_and_replay_without_cases(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    root.mkdir()
    monkeypatch.chdir(root)
    import io

    out, err = io.StringIO(), io.StringIO()
    replies = [text_response("안녕하세요.")]
    code = main(["--profile", "general", "run", "안녕"], model_factory=lambda _cfg: FakeModel(replies),
                stdin=io.StringIO(""), stdout=out, stderr=err)
    assert code == 0
    assert "(도구 없이 답함: 근거 미확인)" in out.getvalue()

    out = io.StringIO()
    assert main(["replay"], stdout=out, stdin=io.StringIO(""), stderr=io.StringIO()) == 0
    assert "재생할 실패 사례가 없습니다" in out.getvalue()


def test_config_copy_does_not_share_limits():
    raw = copy.deepcopy(Config().raw)
    raw["limits"]["check_retries"] = 1
    assert Config().limit("check_retries") == 3
    assert Config(raw).limit("check_retries") == 1


# ---- 일반 프로필 인용 검사: 읽은 산출물이 없으면 해당 없음, 있으면 인용 하나 이상 + 전부 원문에 있음
SRC = "합계는 2다. 평균은 3이다."


@pytest.mark.parametrize("answer,sources,passes", [
    ("2+2는 4입니다.", (), True),  # 읽은 것 없음 → 해당 없음
    ("각주만.[^1]", (), True),
    ("「인용: 가짜」", (), True),  # 읽은 게 없으면 인용 규칙 자체가 적용되지 않는다
    ("합계입니다. 「인용: 합계는 2다.」", (SRC,), True),
    ("「인용: 합계는 2다.」 「인용: 평균은 3이다.」", (SRC,), True),
    ("인용이 없는 주장입니다.", (SRC,), False),  # 읽었는데 인용이 하나도 없음
    ("「인용: 합계는 2다.」 「인용: 없는 문장입니다.」", (SRC,), False),  # 하나라도 못 찾으면 실패
    ("「인용: 합계는 2다.」[^1]", (SRC,), False),  # 모델이 만든 각주
    ("", (SRC,), False),
    ("「인용: 」", (SRC,), False),
])
def test_citation_check_rules(answer, sources, passes):
    assert (judge_citations(CitationInput(answer, sources)) is None) is passes


def _general_rig(tmp_path, steps, **kw):
    rig = make_rig(tmp_path, steps, **kw)
    rig.session.profile = "general"
    rig.kernel.completion_checks = BoundChecks(rig.ledger, 30).as_list()
    return rig


NOTE = "(도구 없이 답함: 근거 미확인)"


def test_exit_adds_note_to_answers_without_read_artifacts(tmp_path):
    rig = _general_rig(tmp_path, [text_response("4입니다.")])
    rig.kernel.handle("2+2는?")
    reply = rig.sink.responses[0]
    assert reply.outcome == "answer" and reply.text.startswith("4입니다.") and reply.text.rstrip().endswith(NOTE)


def test_no_note_when_artifacts_were_read_and_cited(tmp_path):
    rig = _general_rig(tmp_path, [tool_response(("files_read", {"path": "note.txt"})),
                                  text_response("합계입니다. 「인용: 합계는 2다 | 출처: note.txt」")])
    (rig.workspace_root / "note.txt").write_text("합계는 2다\n", encoding="utf-8")
    rig.kernel.handle("합계는?")
    assert rig.sink.responses[0].outcome == "answer" and NOTE not in rig.sink.responses[0].text


def test_read_artifacts_do_not_carry_over_to_the_next_turn(tmp_path):
    rig = _general_rig(tmp_path, [tool_response(("files_read", {"path": "note.txt"})),
                                  text_response("합계입니다. 「인용: 합계는 2다 | 출처: note.txt」"), text_response("그냥 답합니다.")])
    (rig.workspace_root / "note.txt").write_text("합계는 2다\n", encoding="utf-8")
    rig.kernel.handle("합계는?")
    rig.kernel.handle("다른 질문")
    first, second = rig.sink.responses
    assert NOTE not in first.text
    assert second.outcome == "answer" and NOTE in second.text  # 이번 턴에는 읽은 것이 없다


def test_prefetched_files_count_as_read_artifacts(tmp_path):
    rig = _general_rig(tmp_path, [text_response("합계입니다. 「인용: 합계는 2다 | 출처: note.txt」")])
    (rig.workspace_root / "note.txt").write_text("합계는 2다\n", encoding="utf-8")
    rig.kernel.handle("note.txt의 합계는?")
    reply = rig.sink.responses[0]
    assert reply.outcome == "answer" and NOTE not in reply.text


def test_prefetched_file_with_a_wrong_quote_is_caught(tmp_path):
    stopped = Config()
    stopped.raw["limits"]["check_retries"] = 0
    rig = _general_rig(tmp_path, [text_response("「인용: 지어낸 문장」")], config=stopped)
    (rig.workspace_root / "note.txt").write_text("합계는 2다\n", encoding="utf-8")
    rig.kernel.handle("note.txt의 합계는?")
    assert rig.sink.responses[0].outcome == "error"


def test_note_is_not_added_to_the_coder_profile_or_to_errors(tmp_path):
    rig = make_rig(tmp_path, [text_response("안녕하세요.")])
    rig.kernel.handle("안녕")
    assert NOTE not in rig.sink.responses[0].text


def test_finish_adds_the_note_only_when_asked():
    from fakes import RecordingSink

    status = StatusInfo(0, 0, 0.0, None, False)
    sink = RecordingSink()
    finish(sink, "answer", status, text="답", unverified=True)
    finish(sink, "answer", status, text="답")
    assert NOTE in sink.responses[0].text and NOTE not in sink.responses[1].text


def test_finish_picks_the_note_by_whether_tools_were_used():
    from fakes import RecordingSink
    from ohbuba.kernel.exit import TOOLS_UNVERIFIED_NOTE

    status = StatusInfo(0, 0, 0.0, None, False)
    sink = RecordingSink()
    finish(sink, "answer", status, text="a", unverified=True, tools_used=True)
    finish(sink, "answer", status, text="b", unverified=True, tools_used=False)
    finish(sink, "answer", status, text="c", unverified=False, tools_used=True)
    first, second, third = (r.text for r in sink.responses)
    assert TOOLS_UNVERIFIED_NOTE in first and NOTE not in first
    assert NOTE in second and TOOLS_UNVERIFIED_NOTE not in second
    assert NOTE not in third and TOOLS_UNVERIFIED_NOTE not in third


# ---- 경로 비교: 점으로 시작하는 폴더
@pytest.mark.parametrize("changed,forbidden,allowed,fails", [
    (("github/a.yml",), (".github",), (), False),  # 점 없는 다른 폴더는 막지 않는다
    ((".github/a.yml",), (".github",), (), True),
    ((".github/a.yml",), (), (".github",), False),
    (("github/a.yml",), (), (".github",), True),  # 허용은 점 있는 폴더만
    (("./src/a.py",), ("src",), (), True),  # 앞의 ./ 는 지운다
    ((".env",), (".env",), (), True),
    (("env",), (".env",), (), False),
    ((".hidden/x",), (".hidden/x",), (), True),
])
def test_dot_folders_are_compared_exactly(changed, forbidden, allowed, fails):
    from ohbuba.checks.judges import ScopeInput, judge_scope

    assert (judge_scope(ScopeInput(changed, forbidden, allowed)) is not None) is fails


# ---- 바이트코드 캐시는 커밋, 패치, 푸시에 섞이지 않는다
def test_bytecode_caches_stay_out_of_commits_and_patches(tmp_path, monkeypatch):
    from gitrepo import git
    from ohbuba import worktree
    from ohbuba.gitutil import SubprocessGit

    use_fixture_identity(monkeypatch)
    repo = make_repo(tmp_path / "r", {"a.py": "x = 1\n"})
    git_runner = SubprocessGit()
    wt = worktree.create(git_runner, repo, "abcdef123456")
    (wt.path / "a.py").write_text("x = 2\n", encoding="utf-8")
    cache = wt.path / "__pycache__"
    cache.mkdir()
    (cache / "a.cpython-313.pyc").write_bytes(b"\x00junk")
    (wt.path / "b.pyc").write_bytes(b"\x00junk")

    patch = worktree.make_patch(git_runner, wt, "abcdef123456")
    assert patch is not None and patch.files == 1 and "pyc" not in patch.text and "__pycache__" not in patch.text
    assert worktree.autocommit(git_runner, wt, "m").committed
    assert git(wt.path, "ls-files").split() == ["a.py"]
    assert git(wt.path, "status", "--porcelain").strip() == ""


def test_only_bytecode_changes_are_not_a_change(tmp_path, monkeypatch):
    from ohbuba import worktree
    from ohbuba.gitutil import SubprocessGit

    use_fixture_identity(monkeypatch)
    repo = make_repo(tmp_path / "r", {"a.py": "x = 1\n"})
    wt = worktree.create(SubprocessGit(), repo, "abcdef123456")
    (wt.path / "__pycache__").mkdir()
    (wt.path / "__pycache__" / "a.pyc").write_bytes(b"\x00")
    assert worktree.make_patch(SubprocessGit(), wt, "abcdef123456") is None
    result = worktree.autocommit(SubprocessGit(), wt, "m")
    assert not result.committed and result.error is None


def test_tracked_pyc_is_not_hidden_by_the_local_exclude(tmp_path, monkeypatch):
    from gitrepo import git
    from ohbuba import worktree
    from ohbuba.gitutil import SubprocessGit

    use_fixture_identity(monkeypatch)
    repo = make_repo(tmp_path / "r", {"a.py": "x = 1\n"})
    (repo / "keep.pyc").write_bytes(b"1")
    git(repo, "add", "-f", "keep.pyc")
    git(repo, "commit", "-q", "-m", "tracked pyc")
    wt = worktree.create(SubprocessGit(), repo, "abcdef123456")
    (wt.path / "keep.pyc").write_bytes(b"2")  # 이미 추적 중인 파일의 변경은 그대로 보인다
    patch = worktree.make_patch(SubprocessGit(), wt, "abcdef123456")
    assert patch is not None and patch.files == 1


def test_child_processes_do_not_write_bytecode(tmp_path):
    from ohbuba.checks.runner import run_module
    from ohbuba.tools.shell_run import child_env

    assert child_env({}, tmp_path)["PYTHONDONTWRITEBYTECODE"] == "1"
    (tmp_path / "helper.py").write_text("VALUE = 1\n", encoding="utf-8")
    (tmp_path / "test_x.py").write_text("import helper\n\ndef test_x():\n    assert helper.VALUE == 1\n", encoding="utf-8")
    ok, _summary = run_module("pytest", ["-q", "-p", "no:cacheprovider", "test_x.py"], tmp_path, 60)
    assert ok and not list(tmp_path.rglob("*.pyc"))
