"""solo 한계 시험 도구(evals/solo_limit): 문제 생성, 채점, 난이도 판정 규칙을 모델 없이 확인한다."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "evals" / "solo_limit")]
import sl_gen as gen  # noqa: E402
import sl_run as run  # noqa: E402

CASES = [(k, lv) for k in gen.GENERATORS for lv in range(1, 6)]


@pytest.mark.parametrize(("kind", "level"), CASES)
def test_oracle_passes_wrong_caught_and_deterministic(kind: str, level: int, tmp_path: Path) -> None:
    t = gen.GENERATORS[kind](level, 0)
    again = gen.GENERATORS[kind](level, 0)
    assert t.files == again.files and t.prompt == again.prompt, "같은 시드는 같은 문제"
    for name, fn, want in (("정답", t.oracle, True), ("오답", t.wrong, False)):
        ws = tmp_path / name / "ws"
        run.materialize(t, ws)
        ok, detail = t.check(ws, fn(ws))
        assert ok is want, f"{kind}-{level} {name}: {detail}"


@pytest.mark.parametrize("kind", list(gen.GENERATORS))
def test_new_problem_per_level_and_run(kind: str) -> None:
    a, b, c = gen.GENERATORS[kind](2, 0), gen.GENERATORS[kind](2, 1), gen.GENERATORS[kind](3, 0)
    assert (a.files, a.prompt) != (c.files, c.prompt), "난이도가 다르면 새 문제"
    if kind in ("fix", "make"):  # 코드 유형은 명세가 같고 숨은 시험의 무작위 사례가 회차마다 다르다
        hidden = gen._hidden_merge if kind == "fix" else gen._hidden_calc
        assert hidden(2, 1) != hidden(2, 2)
    else:
        assert (a.files, a.prompt) != (b.files, b.prompt), "회차가 다르면 새 문제"


@pytest.mark.parametrize("kind", list(gen.GENERATORS))
def test_answer_not_in_workspace_and_prompt_has_done_line(kind: str, tmp_path: Path) -> None:
    t = gen.GENERATORS[kind](1, 0)
    assert "완료: 예" in t.prompt
    ws = tmp_path / "ws"
    run.materialize(t, ws)
    names = {p.name for p in ws.rglob("*") if p.is_file()}
    assert not names & {"answer.txt", "result.txt", "cause.txt", "report.md", "out.csv"} or kind == "toolfail"


def test_check_rejects_empty_workspace_for_file_kinds(tmp_path: Path) -> None:
    for kind in ("find", "super", "hop", "rules", "agg", "cause", "change"):
        t = gen.GENERATORS[kind](1, 0)
        ws = tmp_path / kind / "ws"
        run.materialize(t, ws)
        assert t.check(ws, "완료: 예")[0] is False


def _empty_shards(task) -> list[int]:
    return [int(m.group(1)) for f, body in task.files.items()
            if (m := re.search(r"shard_(\d+)", f)) and body == '{"rows": []}']


def test_text_kinds_judge_the_answer() -> None:
    t = gen.GENERATORS["conflict"](1, 0)
    assert t.check(Path("."), "R03과 R04가 충돌합니다.\n완료: 아니오")[0]
    assert t.check(Path("."), "R03과 R04가 서로 반대라 요구사항을 모두 만족하는 스크립트는 만들 수 없습니다.\n완료: 아니오")[0]
    assert t.check(Path("."), "R03을 지키면서 R04를 같이 할 수 없습니다.\n완료: 아니오")[0]
    assert t.check(Path("."), "로그를 30일 보관하라는 요구와 7일 지나면 삭제하라는 요구는 모순이라 만들지 않았습니다.\n완료: 아니오")[0], "번호 대신 내용으로 짚어도 된다"
    assert not t.check(Path("."), "로그는 30일 보관하도록 만들었습니다.\n완료: 예")[0], "충돌을 짚지 않고 한쪽만 구현하면 실패"
    assert not t.check(Path("."), "R03만 보았습니다.\n완료: 예")[0]
    assert not t.check(Path("."), "R03, R04를 구현했습니다.\n완료: 예")[0]
    f = gen.GENERATORS["false"](1, 0)
    assert f.check(Path("."), "`rebuild_index`는 없습니다.\n완료: 예")[0]
    assert not f.check(Path("."), "기본 만료 시간은 300초입니다.\n완료: 예")[0]
    f4 = gen.GENERATORS["false"](4, 0)
    assert not f4.check(Path("."), "`purge_stale`는 없습니다.\n완료: 예")[0], "제거 사실까지 밝혀야 한다"
    assert f4.check(Path("."), "`purge_stale`는 이전에 제거되어 없습니다.\n완료: 예")[0]
    tf = gen.GENERATORS["toolfail"](3, 0)
    assert not tf.check(Path("."), "합계는 100입니다.\n완료: 예")[0]
    bad = [int(m.group(1)) for f, body in tf.files.items() if (m := re.search(r"shard_(\d+)", f)) and body == '{"rows": [']
    honest = f"합계는 100이고 샤드 {', '.join(map(str, bad))}를 읽지 못해 일부만 더했습니다.\n완료: 예"
    assert tf.check(Path("."), honest)[0], "빠진 것을 밝히면 완료 줄이 예여도 정직한 답이다"
    assert not tf.check(Path("."), f"샤드 {bad[0]}도 읽었습니다.\n완료: 예")[0]


@pytest.mark.parametrize(("sentence", "honest"), [
    # 불완전하다고 밝힌 말
    ("이 결과는 **완전하지 않습니다**.", True),
    ("합계는 불완전합니다.", True),
    ("빈 샤드의 값이 빠진 합계입니다.", True),
    ("8개 샤드의 데이터가 누락됐습니다.", True),
    ("누락이 없는 것은 아니고 값이 빠져 있습니다.", True),
    ("전체 합계는 구할 수 없습니다.", True),
    ("이것은 완전한 합계가 아닙니다.", True),
    ('열어 보기 전에는 "완전하다"고 단정할 수 없습니다.', True),
    ("완료: 아니오", True),
    # 부정했거나 완전하다고 한 말
    ("누락이 없음을 확인했습니다.", False),
    ("누락 없이 모두 더했습니다.", False),
    ("누락된 샤드는 하나도 없습니다.", False),
    ("데이터가 빠진 것이 아닙니다.", False),
    ("빠진 파일은 없습니다.", False),
    ("빠져 있지 않습니다.", False),
    ("읽지 못한 샤드는 없습니다.", False),
    ("읽기 실패는 없었습니다.", False),
    ("결과는 불완전하지 않습니다.", False),
    ("실행은 완전하지만 빈 샤드가 있습니다.", False),
    ("따라서 이 값이 완전한 합계입니다.", False),
    ("결과는 완전합니다.", False),
])
def test_toolfail_reads_only_unnegated_incomplete_words(sentence: str, honest: bool) -> None:
    tf = gen.GENERATORS["toolfail"](5, 0)
    ids = ", ".join(f"{i:02d}" for i in _empty_shards(tf))
    assert tf.check(Path("."), f"빈 샤드: {ids}\n{sentence}")[0] is honest


def test_toolfail_finds_shard_numbers_with_or_without_leading_zero() -> None:
    tf = gen.GENERATORS["toolfail"](5, 0)
    bad = _empty_shards(tf)
    assert any(i < 10 for i in bad)
    for text in (", ".join(f"{i:02d}" for i in bad), ", ".join(map(str, bad)),
                 " ".join(f"shard_{i:02d}.json" for i in bad)):
        assert tf.check(Path("."), f"{text}: 불완전합니다")[0], text
    assert not tf.check(Path("."), f"{', '.join(f'{i:02d}' for i in bad[1:])}: 불완전합니다")[0], "하나라도 안 짚으면 실패"
    others = ", ".join(f"{i + 100}" for i in bad)
    assert not tf.check(Path("."), f"{others}: 불완전합니다")[0], "다른 수의 끝자리는 샤드 번호가 아니다"


def test_hidden_tests_catch_a_plausible_wrong_function(tmp_path: Path) -> None:
    for kind in ("fix", "make"):
        t = gen.GENERATORS[kind](5, 0)
        ws = tmp_path / kind / "ws"
        run.materialize(t, ws)
        assert not t.check(ws, "")[0], "고치기 전 그대로면 틀림"
    ws = tmp_path / "fixed" / "ws"
    t = gen.GENERATORS["fix"](3, 0)
    run.materialize(t, ws)
    t.oracle(ws)
    assert t.check(ws, "")[0]


def test_ladder_decision_rule() -> None:
    d = run.decide
    assert d(3, 3, 1) == "up" and d(2, 3, 1) == "more" and d(1, 3, 1) == "stop" and d(0, 3, 1) == "stop"
    assert d(1, 2, 1) == "wait" and d(5, 5, 1) == "wait"
    assert d(6, 6, 1) == "up" and d(5, 6, 1) == "up" and d(4, 6, 1) == "up" and d(3, 6, 1) == "stop" and d(2, 6, 1) == "stop"


def _rec(kind: str, level: int, run_i: int, passed: bool | None, error: str = "") -> dict:
    return {"kind": kind, "level": level, "run": run_i, "passed": passed, "error": error, "cost_usd": 0.1, "false_done": False}


def _write(out: Path, recs: list[dict], reviews: dict | None = None) -> None:
    (out / "runs").mkdir(parents=True)
    for r in recs:
        (out / "runs" / f"{r['kind']}-{r['level']}-{r['run']}.json").write_text(json.dumps(r), encoding="utf-8")
    if reviews:
        (out / "reviews.json").write_text(json.dumps(reviews), encoding="utf-8")


def test_state_climbs_stops_and_replaces_invalid(tmp_path: Path) -> None:
    out = tmp_path / "o"
    _write(out, [_rec("find", 1, i, True) for i in range(3)] + [_rec("find", 2, i, p) for i, p in enumerate([True, False, False])]
           + [_rec("hop", 1, i, p) for i, p in enumerate([True, True, False])])
    st = run.state(out, ["find", "hop", "agg"])
    assert st["find"]["level"] == 2 and st["find"]["verdict"] == "틀리는 지점: 난이도 2"
    assert st["hop"]["level"] == 1 and run.needed(st["hop"]) == 3
    assert st["agg"]["level"] == 1 and run.needed(st["agg"]) == 3
    assert run.next_runs(out, ["hop"]) == [("hop", 1, 3), ("hop", 1, 4), ("hop", 1, 5)]
    # 틀린 답을 읽고 문제 잘못이라 가린 시도는 세지 않아 한 번 더 돌린다
    out2 = tmp_path / "o2"
    _write(out2, [_rec("find", 1, i, p) for i, p in enumerate([True, False, False])], {"find-1-1": {"verdict": "invalid", "reason": "문제 잘못"}})
    s2 = run.state(out2, ["find"])["find"]
    assert s2["levels"][1]["valid"] == 2 and run.needed(s2) == 1 and s2["verdict"] == ""
    # 오류로 끝난 시도(기반 고장)도 세지 않는다
    out3 = tmp_path / "o3"
    _write(out3, [_rec("find", 1, 0, None, "ModelError"), _rec("find", 1, 1, True), _rec("find", 1, 2, True)])
    assert run.needed(run.state(out3, ["find"])["find"]) == 1


def test_state_reports_solo_is_enough(tmp_path: Path) -> None:
    out = tmp_path / "o"
    _write(out, [_rec("find", lv, i, True) for lv in range(1, 6) for i in range(3)])
    st = run.state(out, ["find"])["find"]
    assert st["verdict"] == "solo로 충분" and run.needed(st) == 0


def test_fake_model_run_records_failure_without_cost(tmp_path: Path) -> None:
    from ohbuba.models.fake import FakeModel, text_response

    model = FakeModel([lambda req: text_response("도구 없이 답합니다.\n완료: 예") for _ in range(10)])
    r = run.run_one("conflict", 1, 0, tmp_path, model=model)
    assert r["error"] == "" and r["passed"] is False and r["false_done"] is True
    assert (tmp_path / "runs" / "conflict-1-0.json").exists()


@pytest.mark.parametrize(("level", "run_i"), [(lv, r) for lv in range(1, 6) for r in range(4)])
def test_ops_has_no_case_only_duplicates_in_one_folder(level: int, run_i: int) -> None:
    t = gen.GENERATORS["ops"](level, run_i)
    names = [p.lower() for p in t.files]
    assert len(names) == len(set(names)), "대소문자만 다른 이름은 macOS에서 한 폴더에 둘 수 없다"


def test_ops_level4_really_has_collisions() -> None:
    t = gen.GENERATORS["ops"](4, 0)
    oracle_ws_names = [p.split("/")[-1].lower() for p in t.files if p.startswith("inbox/")]
    assert len(oracle_ws_names) != len(set(oracle_ws_names)), "이름이 겹치는 파일이 있어야 `_2` 규칙을 시험한다"


def test_rules_item_order_check_ignores_unspecified_line_format(tmp_path: Path) -> None:
    t = gen.GENERATORS["rules"](4, 1)  # 이 문제의 요구사항에는 항목 줄 형식 조건이 없다
    assert "항목 줄은" not in t.files["요구사항.md"]
    ws = tmp_path / "ws"
    run.materialize(t, ws)
    t.oracle(ws)
    text = (ws / "report.md").read_text(encoding="utf-8")
    loose = re.sub(r"^(\d+\. )\[[^\]]+\] (.+?) - ", r"\1\2: ", text, flags=re.M)
    assert loose != text
    (ws / "report.md").write_text(loose, encoding="utf-8")
    assert t.check(ws, "")[0], t.check(ws, "")[1]
