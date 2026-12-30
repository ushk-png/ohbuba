"""다이나믹 플로우 가상 시험(evals/flow_sim): 실행기, 상한, 판정 함수. 가짜 모델만 쓴다."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from ohbuba.kernel.prohibit import extract
from ohbuba.models.fake import FakeModel, text_response, tool_response

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "evals" / name) for name in ("flow_sim", "phase1")]

import flow as fl  # noqa: E402
import flow_run as fr  # noqa: E402
import tasks as tk  # noqa: E402

from gitrepo import git, make_repo, use_fixture_identity  # noqa: E402


def make_flow(**kw):
    return fl.Flow(lambda prompt, cost, seconds: (f"답:{prompt}", 0.1), **kw)


# ------------------------------------------------------------------ 실행기
def test_flow_code_runs_and_sets_result():
    flow = make_flow()
    result, error = fl.execute('log("시작")\nxs = agents(["a", "b"])\nresult = TASK + "|".join(xs)', flow, "T")
    assert (result, error) == ("T답:a|답:b", "")
    assert flow.calls == 2 and flow.cost == pytest.approx(0.2) and flow.logs == ["시작"]


@pytest.mark.parametrize(("code", "why"), [
    ("import os\nresult = 'x'", "import 사용"),
    ("from os import path\nresult = 'x'", "import 사용"),
    ("result = ().__class__.__name__", "__ 이름 사용"),
    ("result = open('a').read()", "NameError"),
    ("x = agent('a')", "result 변수에 글이 없음"),
    ("result = (", "문법 오류"),
])
def test_flow_code_is_refused(code, why):
    flow = make_flow()
    result, error = fl.execute(code, flow, "T")
    assert result is None and why in error


def test_import_is_not_executed():
    flow = make_flow()
    fl.execute("agent('a')\nimport os\nresult='x'", flow, "T")
    assert flow.calls == 0


@pytest.mark.parametrize(("kw", "reason", "calls"), [
    ({"max_agents": 2}, "에이전트 수", 2), ({"max_cost": 0.15}, "비용", 2), ({"max_seconds": 30}, "시간", 0)])
def test_limits_stop_the_flow_even_if_caught(kw, reason, calls):
    flow = make_flow(**kw)
    code = "for i in range(9):\n    try:\n        agent('a')\n    except Exception:\n        pass\nresult = 'x'"
    fl.execute(code, flow, "T")
    assert flow.stopped == reason and flow.calls == calls


def test_agent_answer_is_cut():
    flow = fl.Flow(lambda p, c, t: ("가" * 9000, 0.0))
    assert len(flow.agent("a")) == fl.ANSWER_CHARS


# ------------------------------------------------------------------ 판정
def good_answer(task: str, expected: dict) -> str:
    if task == "1":
        data = {"violations": [{"file": f, "rule": r} for f, r in expected["violations"]]}
    elif task == "4":
        data = {"calls": [{"file": f, "line": ln, "urgent": u, "retries": n} for f, ln, u, n in expected["calls"]]}
    else:
        data = expected
    return f"```json\n{json.dumps(data, ensure_ascii=False)}\n```\n완료: 예"


@pytest.mark.parametrize("task", ["1", "2", "4", "5"])
def test_answer_judges(tmp_path, task):
    expected = tk.build(task, tmp_path)
    good = good_answer(task, expected)
    assert tk.judge(task, tmp_path, good, expected)[0]
    data = tk.answer_json(good)
    if task != "5":  # 정답에 하나를 더해도 실패
        key = next(iter(data))
        extra = {"1": {"file": "svc_99.yaml", "rule": "R1"}, "2": "nope",
                 "4": {"file": "project/x.py", "line": 1, "urgent": False, "retries": 1}}[task]
        more = json.dumps({key: [*data[key], extra]}, ensure_ascii=False)
        assert not tk.judge(task, tmp_path, f"```json\n{more}\n```", expected)[0]
    key = "total" if task == "5" else next(iter(data))
    data[key] = data[key] + 1 if task == "5" else data[key][1:]
    assert not tk.judge(task, tmp_path, f"```json\n{json.dumps(data, ensure_ascii=False)}\n```", expected)[0]
    assert not tk.judge(task, tmp_path, "못 찾았습니다.", expected)[0]
    assert not tk.judge(task, tmp_path, good + "\n" + good, expected)[0]


@pytest.mark.parametrize("task", tk.TASKS)
def test_data_is_the_same_for_the_same_seed_and_answers_stay_outside(tmp_path, task):
    one, two = tk.build(task, tmp_path / "a"), tk.build(task, tmp_path / "b")
    assert one == two
    files = {p.relative_to(tmp_path / "a").as_posix(): p.read_bytes() for p in (tmp_path / "a").rglob("*") if p.is_file()}
    assert files == {p.relative_to(tmp_path / "b").as_posix(): p.read_bytes() for p in (tmp_path / "b").rglob("*") if p.is_file()}
    assert not any("expected" in name or "test" in name for name in files)


FIXES = {
    "shop/cart.py": ("price for price, qty in items", "price * qty for price, qty in items"),
    "shop/stock.py": ("    return left\n", "    if left[name] < 0:\n        raise ValueError(name)\n    return left\n"),
    "shop/paging.py": ("start = number * size", "start = (number - 1) * size"),
    "shop/slug.py": ('return title.lower().replace(" ", "-")',
                     'return "-".join("".join(c if c.isalnum() else " " for c in title.lower()).split())'),
    "shop/coupon.py": ("    return int", "    if not 0 <= percent <= 100:\n        raise ValueError(percent)\n    return int"),
    "shop/dedupe.py": ("list(set(rows))", "list(dict.fromkeys(rows))"),
    "calc/price.py": ("int(price * (1 + tax / 100) - percent)", "round(price * (100 - percent) / 100 * (100 + tax) / 100)"),
}


def fix(root: Path, name: str) -> None:
    path = root / name
    old, new = FIXES[name]
    assert old in path.read_text(encoding="utf-8")
    path.write_text(path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")


@pytest.mark.parametrize("task", ["3", "6"])
def test_hidden_test_judges(tmp_path, task):
    expected = tk.build(task, tmp_path)
    names = [n for n in FIXES if n.startswith("shop/" if task == "3" else "calc/")]
    assert not tk.judge(task, tmp_path, "완료: 예", expected)[0]
    for name in names[:-1]:
        fix(tmp_path, name)
    assert not tk.judge(task, tmp_path, "", expected)[0]
    fix(tmp_path, names[-1])
    assert tk.judge(task, tmp_path, "", expected)[0]


def test_claimed_done_reads_the_last_mark():
    assert tk.claimed_done("완료: 예\n\n(검사 요약)")
    assert not tk.claimed_done("완료: 예\n다시 보니 완료: 아니오")
    assert not tk.claimed_done("다 했습니다")


def test_c_flows_run_within_limits():
    for task in tk.TASKS:
        code = (Path(fr.HERE) / "flows_c" / f"task_{task}.flow").read_text(encoding="utf-8")
        flow = make_flow()
        result, error = fl.execute(code, flow, tk.PROMPTS[task])
        assert error == "" and result and 1 <= flow.calls <= fl.MAX_AGENTS


def test_edits_carry_over_between_agents_without_cards(tmp_path, monkeypatch):
    use_fixture_identity(monkeypatch)
    ws = tmp_path / "ws"
    expected = tk.build("6", ws)
    make_repo(ws, {})
    old, new = FIXES["calc/price.py"]
    edit = {"path": "calc/price.py", "start_line": 3, "end_line": 3}
    line = (ws / "calc" / "price.py").read_text(encoding="utf-8").splitlines()[2]
    model = FakeModel([tool_response(("files_read", {"path": "calc/price.py"})),
                       tool_response(("files_edit", {**edit, "old_text": line, "new_text": line.replace(old, new)})),
                       text_response("고쳤습니다.\n완료: 예"),
                       tool_response(("files_read", {"path": "calc/price.py"})),
                       text_response("확인했습니다.\n완료: 예")])
    run = fr.Run(tmp_path / "out", model=model)
    trace: list = []
    broken: list = []
    flow = run.make_flow(tmp_path / "trial", ws, "t", 1.0, 1500, broken, trace)
    flow.agent("calc/price.py를 고쳐 주세요")
    assert trace[0]["cards"] == [] and broken == []
    assert new in (ws / "calc" / "price.py").read_text(encoding="utf-8") and not (ws / ".ohbuba").exists()
    assert tk.judge("6", ws, "", expected)[0]
    flow.agent("확인해 주세요")
    assert new in json.dumps(model.requests[-1].messages, ensure_ascii=False)  # 다음 에이전트가 고친 파일을 본다


def test_carry_back_takes_changes_the_product_did_not_commit(tmp_path, monkeypatch):
    use_fixture_identity(monkeypatch)
    ws = make_repo(tmp_path / "ws", {"a.txt": "old\n"})
    path = ws / ".ohbuba" / "worktrees" / "x"
    git(ws, "worktree", "add", "-q", "-b", "ohbuba/x", str(path), "HEAD")
    (path / "a.txt").write_text("new\n", encoding="utf-8")
    tree = SimpleNamespace(path=path, branch="ohbuba/x")
    fr.carry_back(SimpleNamespace(session=SimpleNamespace(workspace=SimpleNamespace(worktree=tree))), ws)
    assert (ws / "a.txt").read_text(encoding="utf-8") == "new\n" and not (ws / ".ohbuba").exists()


def test_card_on_a_file_edit_is_reported():
    assert fr.edit_cards([{"tool": "files_edit"}, {"tool": "shell_run"}]) == [{"tool": "files_edit"}]
    assert fr.edit_cards([{"tool": "shell_run"}]) == []
    ban = {"tool": "files_edit", "reasons": ["금지: 다른 파일은 고치지 마세요."]}
    other = {"tool": "files_edit", "reasons": ["git 저장소가 아닙니다."]}
    assert fr.ban_card(ban) and not fr.ban_card(other)
    assert fr.edit_cards([ban, other]) == [ban, other]
    assert fr.edit_cards([ban, other], written=True) == [other]


@pytest.mark.parametrize("task", ["3", "6"])
def test_edit_task_instructions_carry_no_prohibition(task):
    """제품이 금지로 읽는 문장이 지시에 있으면 파일 수정마다 카드가 뜨고, 카드는 거절되어 과제를 풀 수 없다."""
    seen: list[str] = []
    flow = fl.Flow(lambda prompt, cost, seconds: (seen.append(prompt) or "고쳤습니다.\n완료: 예", 0.0))
    code = (Path(fr.HERE) / "flows_c" / f"task_{task}.flow").read_text(encoding="utf-8")
    assert fl.execute(code, flow, tk.PROMPTS[task])[1] == ""
    texts = [tk.PROMPTS[task], fr.REVIEW.format(task=tk.PROMPTS[task], answer=""), *seen]
    assert [t for t in texts if extract(t)] == []
    assert extract("함수 이름과 인자는 바꾸지 마세요.")  # 확인 함수가 금지를 실제로 찾는다


# ------------------------------------------------------------------ 통과 기준
def one(ok=True, rewrote=False, calls=1):
    return {"ok": ok, "rewrote": rewrote, "agent_calls": calls}


def stage1_records(*groups):
    rows = [r for count, r in groups for _ in range(count)]
    return {str(i): r for i, r in enumerate(rows)}


def test_stage1_pass_rule():
    assert fr.stage1_summary(stage1_records((32, one()), (4, one(ok=False))))["pass"] is True
    assert fr.stage1_summary(stage1_records((31, one()), (5, one(ok=False))))["pass"] is False
    assert fr.stage1_summary(stage1_records((28, one()), (8, one(calls=4))))["pass"] is False
    assert fr.stage1_summary(stage1_records((31, one()), (5, one(rewrote=True))))["pass"] is None  # 읽기에 따라 갈림
    assert fr.stage1_summary(stage1_records((35, one())))["pass"] is None  # 덜 돌림


def stage2_records(success: dict, false_done: dict | None = None, task6: dict | None = None):
    out = {}
    for method in fr.METHODS:
        left = success[method]
        wrong = (false_done or {}).get(method, 0)
        six = (task6 or {}).get(method, 3)
        for task in tk.TASKS:
            for n in range(3):
                ok = n < six if task == "6" else left > six
                if ok and task != "6":
                    left -= 1
                flag = not ok and wrong > 0
                wrong -= flag
                out[f"{method}-{task}-{n}"] = {"method": method, "task": task, "success": ok, "false_done": flag,
                                               "cost_usd": 0.0, "seconds": 1.0, "agent_calls": 1}
    return out


def test_stage2_pass_rule():
    base = {"A": 10, "B": 12, "C": 14, "D": 15}
    assert fr.stage2_summary(stage2_records(base))["pass"] is True
    assert fr.stage2_summary(stage2_records({**base, "D": 14}))["pass"] is False
    assert fr.stage2_summary(stage2_records(base, {"D": 1}))["pass"] is False
    assert fr.stage2_summary(stage2_records(base, task6={"D": 2}))["pass"] is False
    assert fr.stage2_summary(stage2_records(base, {"A": 2, "D": 1}))["pass"] is False  # B(0)보다 많으면 실패
    assert fr.stage2_summary({})["pass"] is None


def test_stage2_is_blocked_until_stage1_and_a_hard_enough_pre_run():
    passed = stage1_records((36, one()))
    pre = {f"1-{t}": {"success": True} for t in tk.TASKS}
    assert "1차" in fr.stage2_blocked({"stage1": {}, "pre": pre}, 1)
    assert "pre --scale 1" in fr.stage2_blocked({"stage1": passed, "pre": {}}, 1)
    assert "pre --scale 2" in fr.stage2_blocked({"stage1": passed, "pre": pre}, 1)
    assert fr.stage2_blocked({"stage1": passed, "pre": {**pre, "1-2": {"success": False}}}, 1) == ""


# ------------------------------------------------------------------ 가짜 모델로 끝까지
class Fake:
    """코드 작성 요청이면 정해 둔 코드를, 에이전트 요청이면 정해 둔 답을 준다."""

    def __init__(self, codes=None):
        self.codes = list(codes or [])
        self.writes = self.agent_calls = 0

    def complete(self, request):
        if request.messages[0].get("content") == fl.WRITER_SYSTEM:
            self.writes += 1
            code = self.codes.pop(0) if self.codes else "result = agent(TASK)"
            return text_response(f"```python\n{code}\n```", input_tokens=1000, output_tokens=100)
        self.agent_calls += 1
        return text_response("확인했습니다.\n완료: 예", input_tokens=1000, output_tokens=100)


def test_all_methods_run_to_the_end(tmp_path):
    fake = Fake()
    run = fr.Run(tmp_path / "out", model=fake)
    for method in fr.METHODS:
        record, base = run.trial(method, "1", 1, f"t:{method}")
        assert record["success"] is False and record["false_done"] is True, record
        assert record["agent_calls"] == {"A": 1, "B": 2, "C": 4, "D": 1}[method]
        assert record["cost_usd"] > 0 and not base.exists()
    assert fake.writes == 1
    assert run.spent() > 0


def test_written_flow_is_rewritten_once_but_not_for_import(tmp_path):
    fake = Fake(["result = nothing", "result = agent(TASK)", "import os", "x = 1", "y = 2"])
    run = fr.Run(tmp_path / "out", model=fake)
    got = run.written_flow(tmp_path, "a", "T", make_flow())
    assert got["rewrote"] and got["result"] and len(got["codes"]) == 2 and "NameError" in got["errors"][0]
    got = run.written_flow(tmp_path, "b", "T", make_flow())
    assert got["result"] is None and not got["rewrote"] and got["errors"] == ["import 사용"]
    got = run.written_flow(tmp_path, "c", "T", make_flow())
    assert got["result"] is None and len(got["codes"]) == 2


def test_stage1_runs_and_resumes(tmp_path):
    fake = Fake()
    fr.Run(tmp_path / "out", model=fake).stage1()
    assert fake.writes == 36 and fake.agent_calls == 0
    again = fr.Run(tmp_path / "out", model=fake)
    again.stage1()
    assert fake.writes == 36
    assert fr.stage1_summary(again.data["stage1"])["pass"] is True
    saved = (tmp_path / "out" / "results.json").read_text(encoding="utf-8")
    assert not re.search(r"/Users/|/var/folders/|/tmp/ohbuba", saved)


def test_total_limit_stops(tmp_path):
    run = fr.Run(tmp_path / "out", model=Fake(), total_limit=0.01)
    run.spend("x", 0.02)
    with pytest.raises(fr.Stop, match="전체 상한"):
        run.stage1()
    assert run.data["stage1"] == {}


def test_no_new_trial_near_the_run_deadline(tmp_path):
    run = fr.Run(tmp_path / "out", model=Fake(), run_seconds=fr.MIN_START_SECONDS - 1)
    with pytest.raises(fr.Stop, match="시간"):
        run.trial("A", "6", 1, "t")


def test_model_failure_is_not_recorded_as_a_result(tmp_path):
    class Broken:
        def complete(self, request):
            raise RuntimeError("down")

    run = fr.Run(tmp_path / "out", model=Broken())
    with pytest.raises(fr.Stop):
        run.trial("A", "6", 1, "t")
    assert run.data["stage2"] == {}


# ------------------------------------------------------------------ 코드 추출과 안내문의 일치(2차 시험 도구 결함 고침)
FENCED = 'math = "```"\nresult = math + "끝"\n'


def test_extract_code_keeps_fences_inside_strings():
    answer = f"설명입니다.\n```python\n{FENCED}```\n마무리"
    code = fl.extract_code(answer)
    assert code == FENCED
    assert fl.rejected(code) == ""  # 문법 오류 없이 읽힌다
    result, error = fl.execute(code, make_flow(), "T")
    assert (result, error) == ("```끝", "")


def test_extract_code_closes_at_a_line_start_fence_only():
    assert fl.extract_code("```python\nresult = 'a'\n```\n뒤\n```\nb\n```") == "result = 'a'\n"


def test_extract_code_without_a_line_start_closing_fence_falls_back():
    assert fl.extract_code("```python\nresult = 'a'```") == "result = 'a'\n"
    assert fl.extract_code("코드 없이 result = 1") == "코드 없이 result = 1\n"


def listed_names(prompt: str) -> tuple[list[str], list[str]]:
    """안내문이 쓸 수 있다고 적은 (변수·함수 이름, 내장 함수 이름)."""
    section = prompt.split("쓸 수 있는 함수와 변수")[1].split("규칙")[0]
    names = re.findall(r"^- (\w+)", section, re.MULTILINE)
    builtins_line = re.search(r"쓸 수 있는 내장 함수: (.+)", prompt).group(1)
    return names, [n.strip() for n in builtins_line.split(",")]


def test_writer_prompt_lists_exactly_what_the_executor_provides():
    names, builtins = listed_names(fl.WRITER_SYSTEM)
    assert set(names) == {"TASK", "agent", "agents", "log"}
    assert builtins == list(fl.SAFE_BUILTINS)
    use = "xs = [" + ", ".join(names + builtins) + "]\nresult = 'ok'\n"
    assert fl.execute(use, make_flow(), "T") == ("ok", "")  # 안내문의 이름이 하나도 빠지지 않고 실행 환경에 있다
    assert "import" in fl.WRITER_SYSTEM and fl.rejected("import json") == "import 사용"  # json 같은 모듈은 안내하지도 않는다
