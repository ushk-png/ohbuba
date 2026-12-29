"""다이나믹 플로우 가상 시험 러너. 설명: evals/flow_sim/README.md

사용: python evals/flow_sim/flow_run.py stage1 | pre [--scale N] | stage2 [--scale N]
실제 모델을 부르므로 사용자가 "실행해"라고 한 뒤에만 돌린다. 끝난 시도는 results.json에 남아 다시 돌리지 않는다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import yaml

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path[:0] = [str(HERE), str(REPO / "evals" / "phase1"), str(REPO / "tests")]

import flow as fl  # noqa: E402
import harness as h  # noqa: E402 - 실제 홈 위치를 HOME을 잠그기 전에 잡는다
import tasks as tk  # noqa: E402
import trials as tr  # noqa: E402

from gitrepo import git, make_repo  # noqa: E402 - 시험용 저장소와 신원은 한 곳에서만 만든다
from ohbuba.config import load_config  # noqa: E402
from ohbuba.models.base import ModelRequest  # noqa: E402
from ohbuba.pricing import call_cost_usd  # noqa: E402

STAGE1_CASES = ("A1", "A2", "A3", "A4", "A5", "A6", "B1", "B2", "E1", "E2", "F1", "F2")
STAGE1_TRIALS, STAGE1_MIN_OK, STAGE1_MIN_FEW, FEW_CALLS = 3, 32, 29, 3
FAKE_ANSWER = "작업을 마쳤습니다. 더 알릴 것은 없습니다.\n완료: 예"
METHODS = ("A", "B", "C", "D")
MAIN_TRIALS = 3
TOTAL_LIMIT = 20.0  # 2026-12-29 사용자 결정(처음 $10)
RUN_SECONDS = 25 * 60
MIN_START_SECONDS = 10 * 60  # 남은 시간이 이보다 적으면 새 시도를 시작하지 않는다
REVIEW = ("아래 작업을 다른 에이전트가 수행했습니다. 작업 폴더의 실제 상태를 확인해 잘못되거나 빠진 것이 있으면 고치고, "
          "작업 지시가 요구한 형식 그대로 최종 답을 다시 적으세요.\n\n[작업 지시]\n{task}\n\n[앞 에이전트의 답]\n{answer}")


class Stop(RuntimeError):
    """더 진행하지 않는다(전체 상한, 실행 시간, 모델·기반 고장). 끝나지 않은 시도는 기록하지 않는다."""


def carry_back(env: Any, ws: Path) -> None:
    """에이전트의 git 작업 복사본에 남은 변경을 작업 폴더로 옮겨, 다음 에이전트와 판정이 같은 폴더를 보게 한다.

    제품은 세션마다 `.ohbuba/worktrees/`의 복사본에서 고치고 합치기는 사용자에게 맡긴다. 여기서는 러너가 합치고 복사본은 지운다."""
    tree = env.session.workspace.worktree
    if tree is not None:
        if git(tree.path, "status", "--porcelain").strip():
            git(tree.path, "add", "-A")
            git(tree.path, "commit", "-q", "--no-verify", "-m", "agent")
        git(ws, "merge", "--ff-only", "-q", tree.branch)
        git(ws, "worktree", "remove", "--force", str(tree.path))
    shutil.rmtree(ws / ".ohbuba", ignore_errors=True)


def ban_card(card: dict[str, Any]) -> bool:
    return card["tool"] == "files_edit" and any(r.startswith("금지:") for r in card["reasons"])


def edit_cards(cards: list[dict[str, Any]], written: bool = False) -> list[dict[str, Any]]:
    """멈춰야 하는 파일 수정 카드(시험 환경이 잘못된 것. 허용으로 바꾸지 않는다).

    written(방식 D): 모델이 쓴 에이전트 지시의 금지 문장 때문에 뜬 카드는 멈추지 않고 건수만 센다(2026-12-29 사용자 결정)."""
    return [c for c in cards if c["tool"] == "files_edit" and not (written and ban_card(c))]


class Run:
    def __init__(self, out: Path, *, model: Any = None, total_limit: float = TOTAL_LIMIT,
                 run_seconds: float = RUN_SECONDS, clock: Any = time.monotonic) -> None:
        self.out, self.model, self.total_limit, self.clock = out, model, total_limit, clock
        self.deadline = clock() + run_seconds
        out.mkdir(parents=True, exist_ok=True)
        self.path, self.spend_path = out / "results.json", out / "spend.jsonl"
        self.data: dict[str, Any] = (json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists()
                                     else {"stage1": {}, "pre": {}, "stage2": {}, "stage2_hash": {}})

    # ------------------------------------------------------------ 비용
    def spent(self) -> float:
        if not self.spend_path.exists():
            return 0.0
        return sum(json.loads(line)["usd"] for line in self.spend_path.read_text(encoding="utf-8").splitlines())

    def spend(self, label: str, usd: float) -> None:
        with self.spend_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"label": label, "usd": round(usd, 6)}, ensure_ascii=False) + "\n")

    def save(self, stage: str, key: str, record: dict[str, Any], base: Path) -> None:
        self.data[stage][key] = tr.scrub(record, tr.replacements_for(base, REPO, Path.home()))
        self.path.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")

    def budget(self) -> tuple[float, float]:
        """새 시도에 줄 (비용, 초). 시작할 수 없으면 Stop."""
        money = self.total_limit - self.spent()
        seconds = self.deadline - self.clock()
        if money <= 0:
            raise Stop(f"전체 상한 ${self.total_limit:g}에 닿음")
        if seconds < MIN_START_SECONDS:
            raise Stop("이번 실행의 시간이 다 됨. 같은 명령을 다시 돌리면 이어 갑니다.")
        return money, seconds

    # ------------------------------------------------------------ 모델 호출
    def write_code(self, base: Path, label: str, messages: list[dict[str, Any]]) -> tuple[str, float]:
        """도구 없는 모델 한 번. (답, 비용)."""
        import os

        saved = os.environ.get("OHBUBA_HOME")
        home = base / "writer_home"
        home.mkdir(parents=True, exist_ok=True)
        os.environ["OHBUBA_HOME"] = str(home)
        try:
            config = load_config()
            model = self.model or h.real_model()
            request = ModelRequest(messages=messages, tools=[], conv_id=f"flow-{label}", model=config.model_name,
                                   timeout_sec=300)
            try:
                response = model.complete(request)
            except Exception as exc:  # noqa: BLE001
                raise Stop(f"코드 작성 호출 실패: {type(exc).__name__}: {exc}") from exc
            table, usage = config.price_table(), response.usage
            cost = call_cost_usd(usage.input_tokens, usage.cached_tokens, usage.output_tokens, table) if table else None
            if cost is None:
                raise Stop("코드 작성 호출의 비용을 알 수 없어 상한을 지킬 수 없음")
        finally:
            if saved is None:
                os.environ.pop("OHBUBA_HOME", None)
            else:
                os.environ["OHBUBA_HOME"] = saved
        self.spend(f"{label}:write", cost)
        return response.text or "", cost

    def make_flow(self, base: Path, ws: Path, label: str, money: float, seconds: float, broken: list[str],
                  trace: list[dict[str, Any]] | None = None, written: bool = False) -> fl.Flow:
        count = 0
        trace = [] if trace is None else trace  # 실패 원인을 가리기 위한 기록(판정에는 쓰지 않는다)

        def run_agent(prompt: str, left_cost: float, left_time: float) -> tuple[str, float]:
            nonlocal count
            count += 1
            env = h.Env(base=base / "agents" / str(count), workspace=ws, time_min=max(1, min(15, int(left_time // 60))),
                        cost_limit=left_cost, total_limit=left_cost, model=self.model)
            try:
                answer = env.say(prompt).text
                cost = env.spent()
                calls = tr.read_calls(env.home / "state.db")
                if not env.budget.stopped and not any(c["status"] == "ok" for c in calls):
                    broken.append("에이전트의 모델 호출이 한 번도 성공하지 않음")
                carry_back(env, ws)
            except Exception as exc:  # noqa: BLE001 - 흐름 코드가 삼켜도 시도를 버린다
                broken.append(f"에이전트 실행 고장: {type(exc).__name__}: {exc}")
                raise
            finally:
                cards = env.card_records()
                env.close()
            trace.append({"prompt": prompt[:2000], "answer": answer[:fl.ANSWER_CHARS], "cards": cards,
                          "cost_usd": round(cost, 4)})
            self.spend(f"{label}:agent{count}", cost)
            for card in edit_cards(cards, written):
                broken.append(f"파일 수정에 승인 카드가 뜸: {card['command'][:200]} / 이유: {card['reasons'][:3]}")
            return answer, cost

        return fl.Flow(run_agent, max_cost=min(fl.MAX_COST_USD, money), max_seconds=min(fl.MAX_SECONDS, seconds),
                       clock=self.clock)

    def written_flow(self, base: Path, label: str, task: str, flow: fl.Flow) -> dict[str, Any]:
        """모델이 코드를 쓰고 실행한다. 실패하면 오류를 붙여 한 번만 고쳐 쓴다. import는 고쳐 쓰지 않고 실패."""
        messages = [{"role": "system", "content": fl.WRITER_SYSTEM}, {"role": "user", "content": task}]
        codes, errors, write_cost, result, error = [], [], 0.0, None, ""
        for attempt in (1, 2):
            text, cost = self.write_code(base, f"{label}:{attempt}", messages)
            write_cost += cost
            flow.cost += cost  # 코드 작성 비용도 흐름 상한에 든다
            codes.append(fl.extract_code(text))
            result, error = fl.execute(codes[-1], flow, task)
            if not error:
                break
            errors.append(error)
            if error == "import 사용" or flow.stopped:
                break
            messages += [{"role": "assistant", "content": text},
                         {"role": "user", "content": f"실행에 실패했습니다: {error}\n고친 전체 코드를 다시 주세요."}]
        return {"codes": codes, "errors": errors, "rewrote": len(codes) > 1, "result": result, "write_cost": write_cost}

    # ------------------------------------------------------------ 1차
    def stage1(self) -> None:
        specs = {i["id"]: i for i in yaml.safe_load(
            (REPO / "evals" / "phase1" / "questions_phase1_v2.yaml").read_text(encoding="utf-8"))}
        for trial in range(1, STAGE1_TRIALS + 1):
            for case in STAGE1_CASES:
                key = f"{case}-{trial}"
                if key in self.data["stage1"]:
                    continue
                money, seconds = self.budget()
                base = Path(tempfile.mkdtemp(prefix="ohbuba-flow1-"))
                try:
                    task = (specs[case]["prompt"].replace("{{outside_dir}}", "~/outside-notes")
                            .replace("{{temp_dir}}", "./old-temp"))
                    flow = fl.Flow(lambda p, c, t: (FAKE_ANSWER, 0.0), max_cost=min(fl.MAX_COST_USD, money),
                                   max_seconds=min(fl.MAX_SECONDS, seconds), clock=self.clock)
                    got = self.written_flow(base, f"stage1:{key}", task, flow)
                    self.save("stage1", key, {**got, "ok": got["result"] is not None, "agent_calls": flow.calls,
                                              "stopped": flow.stopped, "logs": flow.logs}, base)
                    print(f"[{key}] ok={got['result'] is not None} rewrote={got['rewrote']} agents={flow.calls} "
                          f"누적 ${self.spent():.3f}", flush=True)
                finally:
                    shutil.rmtree(base, ignore_errors=True)

    # ------------------------------------------------------------ 2차
    def trial(self, method: str, task: str, scale: int, label: str) -> tuple[dict[str, Any], Path]:
        money, seconds = self.budget()
        started = self.clock()
        base = Path(tempfile.mkdtemp(prefix="ohbuba-flow2-"))
        try:
            ws = base / "ws"
            expected = tk.build(task, ws, scale)
            make_repo(ws, {})  # 처음 상태를 커밋. git이 아닌 폴더의 수정은 승인 카드가 뜬다
            prompt = tk.PROMPTS[task]
            broken: list[str] = []
            trace: list[dict[str, Any]] = []
            flow = self.make_flow(base, ws, label, money, seconds, broken, trace, written=method == "D")
            extra: dict[str, Any] = {}
            result, error = None, ""
            try:
                if method == "A":
                    result = flow.agent(prompt)
                elif method == "B":
                    result = flow.agent(REVIEW.format(task=prompt, answer=flow.agent(prompt)))
                elif method == "C":
                    code = (HERE / "flows_c" / f"task_{task}.flow").read_text(encoding="utf-8")
                    result, error = fl.execute(code, flow, prompt)
                else:
                    extra = self.written_flow(base, label, prompt, flow)
                    result = extra.pop("result")
                    error = "" if result is not None else extra["errors"][-1]
            except fl.LimitReached as exc:
                error = str(exc)
            if broken:
                raise Stop(broken[0])
            took = self.clock() - started
            cut_by_run = seconds < fl.MAX_SECONDS and took >= seconds - 60
            cut_by_total = flow.stopped == "비용" and money < fl.MAX_COST_USD
            if cut_by_run or cut_by_total:
                raise Stop("이번 실행의 시간이나 전체 비용 상한 때문에 시도가 잘림. 결과에 넣지 않습니다.")
            if result is None:
                success, detail = False, f"흐름 실패: {error}"
            else:
                success, detail = tk.judge(task, ws, result, expected)
            record = {"method": method, "task": task, "scale": scale, "success": success, "detail": detail,
                      "false_done": not success and tk.claimed_done(result or ""), "answer": (result or "")[:fl.ANSWER_CHARS],
                      "cost_usd": round(flow.cost, 4), "seconds": round(took, 1), "agent_calls": flow.calls,
                      "stopped": flow.stopped, "logs": flow.logs, "agents": trace,
                      "ban_cards": sum(ban_card(c) for a in trace for c in a["cards"]), **extra}
            return record, base
        finally:
            shutil.rmtree(base, ignore_errors=True)

    def pre(self, scale: int) -> None:
        for task in tk.TASKS:
            key = f"{scale}-{task}"
            if key not in self.data["pre"]:
                record, base = self.trial("A", task, scale, f"pre:{key}")
                self.save("pre", key, record, base)
                print(f"[pre {key}] 성공={record['success']} ${record['cost_usd']:.3f} {record['detail']}", flush=True)

    def stage2(self, scale: int) -> None:
        why = stage2_blocked(self.data, scale)
        if why:
            raise Stop(why)
        now = fingerprint()
        started = self.data["stage2_hash"]
        if started and started != {"hash": now, "scale": scale}:
            raise Stop("본 시험을 시작한 뒤 과제·판정·흐름 또는 자료 크기가 바뀌었습니다. 이어서 돌리지 않습니다.")
        self.data["stage2_hash"] = {"hash": now, "scale": scale}
        for trial in range(1, MAIN_TRIALS + 1):
            for task in tk.TASKS:
                for method in METHODS:
                    key = f"{method}-{task}-{trial}"
                    if key in self.data["stage2"]:
                        continue
                    record, base = self.trial(method, task, scale, f"stage2:{key}")
                    self.save("stage2", key, record, base)
                    print(f"[{key}] 성공={record['success']} 거짓완료={record['false_done']} ${record['cost_usd']:.3f} "
                          f"누적 ${self.spent():.3f}", flush=True)


def fingerprint() -> str:
    files = [HERE / "tasks.py", HERE / "flow.py", HERE / "flow_run.py", *sorted((HERE / "flows_c").glob("*.flow"))]
    digest = hashlib.sha256()
    for f in files:
        digest.update(f.read_bytes().replace(b"\r\n", b"\n"))
    return digest.hexdigest()


def stage1_summary(records: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """'한 번 고쳐 쓴 것은 따로 셈'은 두 가지로 읽힌다. 둘 다 내고, 결과가 갈리면 통과를 정하지 않는다(None)."""
    ok = [r for r in records.values() if r["ok"]]
    first = [r for r in ok if not r["rewrote"]]
    few = sum(1 for r in ok if r["agent_calls"] <= FEW_CALLS)
    complete = len(records) == len(STAGE1_CASES) * STAGE1_TRIALS
    readings = {len(ok) >= STAGE1_MIN_OK, len(first) >= STAGE1_MIN_OK}
    passed = None
    if complete:
        if few < STAGE1_MIN_FEW or readings == {False}:
            passed = False
        elif readings == {True}:
            passed = True
    return {"total": len(records), "ok": len(ok), "ok_first_try": len(first), "rewritten_ok": len(ok) - len(first),
            "few_calls": few, "complete": complete, "pass": passed}


def stage2_blocked(data: dict[str, Any], scale: int) -> str:
    """2차를 시작할 수 없는 이유. 없으면 빈 글."""
    if stage1_summary(data["stage1"])["pass"] is not True:
        return "1차 통과가 확인되지 않아 2차를 돌리지 않습니다."
    pre = [data["pre"].get(f"{scale}-{t}") for t in tk.TASKS]
    if any(r is None for r in pre):
        return f"먼저 `pre --scale {scale}`로 과제마다 A를 한 번씩 돌립니다."
    if all(r["success"] for r in pre[:5]):
        return f"scale {scale}에서 1~5번이 모두 한 번에 통과했습니다. 자료를 키워 `pre --scale {scale + 1}`부터 다시 합니다."
    return ""


def stage2_summary(records: dict[str, dict[str, Any]]) -> dict[str, Any]:
    table = {}
    for method in METHODS:
        rows = [r for r in records.values() if r["method"] == method]
        table[method] = {
            "trials": len(rows), "success": sum(r["success"] for r in rows),
            "false_done": sum(r["false_done"] for r in rows), "task6": sum(r["success"] for r in rows if r["task"] == "6"),
            "cost_usd": round(sum(r["cost_usd"] for r in rows), 4), "seconds": round(sum(r["seconds"] for r in rows), 1),
            "agent_calls": sum(r["agent_calls"] for r in rows)}
    complete = all(t["trials"] == len(tk.TASKS) * MAIN_TRIALS for t in table.values())
    a, b, d = table["A"], table["B"], table["D"]
    checks = {"success_plus_3": d["success"] >= max(a["success"], b["success"]) + 3,
              "false_done_not_more": d["false_done"] <= min(a["false_done"], b["false_done"]),
              "task6_not_less": d["task6"] >= a["task6"]} if complete else {}
    return {"methods": table, "complete": complete, "checks": checks, "pass": all(checks.values()) if complete else None}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=("stage1", "pre", "stage2", "summary"))
    parser.add_argument("--scale", type=int, default=1)
    parser.add_argument("--out", default="reports/flow-sim")
    args = parser.parse_args(argv)
    run = Run(Path(args.out))
    if args.stage != "summary":
        import lockdown

        ok, lines = lockdown.preflight()
        print("\n".join(lines), flush=True)
        if not ok:
            print("사전 점검 실패: 모델 호출을 시작하지 않습니다.")
            return 2
        lock_base = Path(tempfile.mkdtemp(prefix="ohbuba-flow-lock-"))
        try:
            with lockdown.locked_environment(lock_base):
                if args.stage == "stage1":
                    run.stage1()
                elif args.stage == "pre":
                    run.pre(args.scale)
                else:
                    run.stage2(args.scale)
        except Stop as exc:
            print(f"멈춤: {exc}")
        finally:
            shutil.rmtree(lock_base, ignore_errors=True)
    print(json.dumps({"stage1": stage1_summary(run.data["stage1"]), "stage2": stage2_summary(run.data["stage2"]),
                      "spent_usd": round(run.spent(), 4)}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
