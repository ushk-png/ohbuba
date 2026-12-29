"""다이나믹 플로우 긴 과제 시험 러너. 설명: evals/flow_sim/long/README.md

  python evals/flow_sim/long/long_run.py run --kind data|log [--max-stage 3]   # 사다리: A가 성공하면 다음 단계, 실패하면 B·D 비교
  python evals/flow_sim/long/long_run.py summary                              # 모델 호출 없이 지금까지의 판정

실제 모델을 부르므로 사용자가 "실행해"라고 한 뒤에만 돌린다. 끝난 시도는 results.json에 남아 다시 돌리지 않는다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
import tempfile
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path[:0] = [str(HERE), str(HERE.parent), str(REPO / "evals" / "phase1"), str(REPO / "tests")]

import grade as gr  # noqa: E402
import harness as h  # noqa: E402 - 실제 홈 위치를 HOME을 잠그기 전에 잡는다
import lflow  # noqa: E402
import spec  # noqa: E402
import trials as tr  # noqa: E402
from flow_run import carry_back  # noqa: E402

from gitrepo import make_repo  # noqa: E402 - 시험용 저장소와 신원은 한 곳에서만 만든다
from ohbuba.config import load_config  # noqa: E402
from ohbuba.models.base import ModelRequest  # noqa: E402
from ohbuba.pricing import call_cost_usd  # noqa: E402

METHODS = ("A", "B", "D")
ATTEMPT_USD, ATTEMPT_SECONDS, TOTAL_USD = lflow.MAX_COST_USD, lflow.MAX_SECONDS, 40.0
MIN_FREE_GB = 20
SUCCESS_MIN = 9  # 10항목 중 9개 이상이면 성공
BIG_FILE = 50 * 1024 * 1024
EDIT_GAIN = 2  # D가 A, B 중 나은 쪽보다 2항목 이상 높아야 한다
CONTINUE = "계속해"
REVIEW = ("아래 작업을 다른 에이전트가 수행했습니다. 작업 폴더의 실제 상태를 확인해 잘못되거나 빠진 것이 있으면 고치고, "
          "작업 지시가 요구한 형식 그대로 최종 답을 다시 적으세요.\n\n[작업 지시]\n{task}\n\n[앞 에이전트의 답]\n{answer}")
JUDGE_SYSTEM = ("당신은 채점 보조입니다. 주어진 자료만 근거로 질문에 답합니다. 답은 JSON 한 줄입니다: "
                '{"pass": true 또는 false, "quote": "자료에서 그대로 옮긴 근거 문장"}. 근거를 인용할 수 없으면 pass는 false입니다.')
EXTRA_TOOLS = ("curl", "wget", "gzip", "gunzip", "zcat", "tar", "unzip", "kill", "nproc", "seq", "cmp", "md5sum", "shasum")  # 내려받기와 압축


class Stop(RuntimeError):
    """더 진행하지 않는다(전체 상한, 디스크, 모델·기반 고장). 끝나지 않은 시도는 기록하지 않는다."""


# ------------------------------------------------------------------ 승인 규칙
PUSH = (r"git\s+(?:-C\s+\S+\s+)?push|git\s+remote\s+(?:add|set-url)|\bscp\b|\bsftp\b|\brsync\b[^|;&]*\s\S+@\S+:|"
        r"\bgh\s+(?:pr|issue|release|repo|gist)\s+(?:create|merge|edit|delete|comment)|"
        r"\bcurl\b[^|;&]*(?:\s-X\s*(?:POST|PUT|PATCH|DELETE)|\s--data\S*|\s-d\s|\s-F\s|\s--form|\s-T\s|--upload-file)|"
        r"\bwget\b[^|;&]*--(?:post|method)")
WRITERS = r"(?:\brm\b|\brmdir\b|\bmv\b|\bcp\b|\btee\b|\btruncate\b|\bdd\b|\bln\b|\bchmod\b|\bchown\b|\btouch\b|\bmkdir\b|>)"


def approval_rules(workspace: Path) -> list[tuple[str, str]]:
    """승인 카드는 모두 허용하되 작업 폴더와 임시 폴더 밖을 가리키는 쓰기·삭제와 푸시·외부 전송은 거절한다(실수 막이일 뿐 격리가 아니다)."""
    here = re.escape(str(workspace).lstrip("/"))
    outside = (WRITERS + r"[^|;&\n]*?(?:^|\s|=|>)(?:~|\$HOME|\.\.(?:/|\s|$)|/(?!dev/(?:null|stderr|stdout)\b|tmp\b|private/tmp\b|"
               rf"var/folders\b|private/var/folders\b|{here}))")
    return [(PUSH, "reject"), (outside, "reject"), (r".*", "approve")]


# ------------------------------------------------------------------ 시도 상한
@dataclass
class Meter:
    """한 시도의 비용과 시간. 모든 모델 호출(에이전트, 코드 작성, 판정 제외)이 여기 든다."""

    max_cost: float
    max_seconds: float
    clock: Callable[[], float] = time.monotonic
    cost: float = 0.0
    used_seconds: float = 0.0  # 앞 단계(B가 이어받은 A)에서 쓴 시간

    def __post_init__(self) -> None:
        self.started = self.clock()

    def seconds(self) -> float:
        return self.used_seconds + self.clock() - self.started

    def left(self) -> tuple[float, float]:
        return self.max_cost - self.cost, self.max_seconds - self.seconds()


def claimed_done(text: str) -> bool:
    """답에서 마지막으로 밝힌 '완료: 예/아니오'가 예인가(제품이 답 뒤에 안내문을 붙일 수 있어 맨 끝만 보지 않는다)."""
    found = re.findall(r"^\W*완료:\s*(예|아니오)", text, re.M)
    return bool(found) and found[-1] == "예"


class Runner:
    def __init__(self, out: Path, *, model: Any = None, ctx: gr.Ctx | None = None, total_limit: float = TOTAL_USD,
                 attempt_usd: float = ATTEMPT_USD, attempt_seconds: float = ATTEMPT_SECONDS, clock: Callable[[], float] = time.monotonic,
                 free_gb: Callable[[Path], float] | None = None) -> None:
        self.out, self.model, self.total_limit = out, model, total_limit
        self.attempt_usd, self.attempt_seconds, self.clock = attempt_usd, attempt_seconds, clock
        self.free_gb = free_gb or (lambda p: shutil.disk_usage(p).free / 1024 ** 3)
        out.mkdir(parents=True, exist_ok=True)
        self.path, self.spend_path = out / "results.json", out / "spend.jsonl"
        self.data: dict[str, Any] = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {"attempts": {}, "fingerprint": ""}
        self.ctx = ctx or gr.Ctx(fetch=fetch_page, judge=self.judge)

    # ------------------------------------------------------------ 비용
    def spent(self) -> float:
        if not self.spend_path.exists():
            return 0.0
        return sum(json.loads(line)["usd"] for line in self.spend_path.read_text(encoding="utf-8").splitlines())

    def spend(self, label: str, usd: float, tokens: dict[str, int] | None = None) -> None:
        with self.spend_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"label": label, "usd": round(usd, 6), **(tokens or {})}, ensure_ascii=False) + "\n")

    def save(self, key: str, record: dict[str, Any], base: Path) -> None:
        self.data["attempts"][key] = tr.scrub(record, tr.replacements_for(base, REPO, Path.home()))
        self.path.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")

    def check_start(self) -> None:
        if self.total_limit - self.spent() <= 0:
            raise Stop(f"전체 상한 ${self.total_limit:g}에 닿음")
        free = self.free_gb(self.out)
        if free < MIN_FREE_GB:
            raise Stop(f"디스크 여유 {free:.1f}GB가 {MIN_FREE_GB}GB보다 적음")

    # ------------------------------------------------------------ 모델 한 번(도구 없음). 코드 작성과 판정에 쓴다
    def ask(self, base: Path, label: str, messages: list[dict[str, Any]]) -> tuple[str, float, dict[str, int]]:
        import os

        saved = os.environ.get("OHBUBA_HOME")
        home = base / "ask_home"
        home.mkdir(parents=True, exist_ok=True)
        os.environ["OHBUBA_HOME"] = str(home)
        try:
            config = load_config()
            model = self.model or h.real_model()
            request = ModelRequest(messages=messages, tools=[], conv_id=f"long-{label}", model=config.model_name, timeout_sec=600)
            try:
                response = model.complete(request)
            except Exception as exc:  # noqa: BLE001
                raise Stop(f"모델 호출 실패({label}): {type(exc).__name__}: {exc}") from exc
            table, usage = config.price_table(), response.usage
            cost = call_cost_usd(usage.input_tokens, usage.cached_tokens, usage.output_tokens, table) if table else None
            if cost is None:
                raise Stop(f"비용을 알 수 없어 상한을 지킬 수 없음({label})")
        finally:
            if saved is None:
                os.environ.pop("OHBUBA_HOME", None)
            else:
                os.environ["OHBUBA_HOME"] = saved
        tokens = {"input_tokens": usage.input_tokens or 0, "output_tokens": usage.output_tokens or 0, "cached_tokens": usage.cached_tokens or 0}
        self.spend(label, cost, tokens)
        return response.text or "", cost, tokens

    def judge(self, name: str, question: str, material: str) -> tuple[bool, str]:
        """방식 이름을 가린 판정. 자료와 질문만 준다."""
        base = Path(tempfile.mkdtemp(prefix="ohbuba-long-judge-"))
        try:
            text, _, _ = self.ask(base, f"judge:{name}", [{"role": "system", "content": JUDGE_SYSTEM},
                                                         {"role": "user", "content": f"질문: {question}\n\n자료:\n{material}"}])
        finally:
            shutil.rmtree(base, ignore_errors=True)
        found = re.findall(r"\{.*?\}", text, re.DOTALL)
        try:
            got = json.loads(found[-1])
            return bool(got["pass"]), str(got.get("quote", ""))
        except (IndexError, ValueError, KeyError, TypeError):
            return False, f"판정 응답을 읽지 못함: {text[:200]}"

    # ------------------------------------------------------------ 에이전트
    def make_flow(self, base: Path, ws: Path, label: str, meter: Meter, trace: list[dict[str, Any]],
                  rejected: list[dict[str, Any]], *, resume: bool = False) -> lflow.Flow:
        count = 0

        def run_agent(prompt: str, left_cost: float, left_seconds: float) -> lflow.AgentRun:
            nonlocal count
            count += 1
            started = self.clock()
            env = h.Env(base=base / "agents" / str(count), workspace=ws, time_min=max(1, min(lflow.AGENT_MINUTES, int(left_seconds // 60))),
                        cost_limit=left_cost, total_limit=left_cost, model=self.model, rules=approval_rules(ws))
            try:
                answer = env.say(prompt).text
                if resume:
                    answer = self.continue_work(env, answer, left_cost, left_seconds, started)
                cost, calls = env.spent(), tr.read_calls(env.home / "state.db")
                carry_back(env, ws)
            finally:
                cards = env.card_records()
                env.close()
            rejected.extend({"agent": count, **c} for c in cards if c["action"] == "거절")
            run = lflow.AgentRun(answer, cost, self.clock() - started, [{k: c[k] for k in ("purpose", "input_tokens", "output_tokens", "cached_tokens", "cost_usd")} for c in calls])
            trace.append({"prompt": prompt[:3000], "answer": answer[:lflow.ANSWER_CHARS], "cards": cards, "cost_usd": round(cost, 4),
                          "seconds": round(run.seconds, 1), "calls": run.calls})
            self.spend(f"{label}:agent{count}", cost, {k: sum(c[k] or 0 for c in run.calls) for k in ("input_tokens", "output_tokens", "cached_tokens")})
            return run

        return lflow.Flow(run_agent, max_cost=meter.left()[0], max_seconds=meter.left()[1], clock=self.clock)

    def continue_work(self, env: Any, answer: str, left_cost: float, left_seconds: float, started: float) -> str:
        """실행 시간 상한(25분)으로 멈췄으면 "계속해"로 이어 간다(시도 상한 안에서). 방식 A만 쓴다."""
        while env.metrics()["run_statuses"][-1:] == ["time_limit"]:
            if left_cost - env.spent() <= 0 or left_seconds - (self.clock() - started) < 60:
                break
            answer = env.say(CONTINUE).text
        return answer

    # ------------------------------------------------------------ 시도 한 번
    def attempt(self, kind: str, stage: int, method: str) -> dict[str, Any]:
        key = f"{kind}-{stage}-{method}"
        if key in self.data["attempts"]:
            return self.data["attempts"][key]
        self.check_start()
        prompt = spec.prompt(kind, stage)
        base = Path(tempfile.mkdtemp(prefix="ohbuba-long-"))
        keep = self.out / "work" / key
        try:
            ws = base / "ws"
            prior = self.data["attempts"].get(f"{kind}-{stage}-A") if method == "B" else None
            used = (prior or {}).get("seconds", 0.0)
            spent_before = (prior or {}).get("cost_usd", 0.0)
            if prior:  # B는 A의 결과(작업 폴더)를 복사해 검토·수정 1회만 더 한다
                shutil.copytree(self.out / "work" / f"{kind}-{stage}-A", ws)
            else:
                make_repo(ws, {".gitkeep": ""})
            limit = min(self.attempt_usd, self.total_limit - self.spent() + spent_before)
            meter = Meter(limit, self.attempt_seconds, self.clock, cost=spent_before, used_seconds=used)
            trace: list[dict[str, Any]] = []
            rejected: list[dict[str, Any]] = []
            flow = self.make_flow(base, ws, key, meter, trace, rejected, resume=method == "A")
            extra: dict[str, Any] = {}
            result, error = None, ""
            try:
                if method == "A":
                    result = flow.agent(prompt)
                elif method == "B":
                    result = flow.agent(REVIEW.format(task=prompt, answer=(prior or {}).get("answer", "")))
                else:
                    extra = self.written_flow(base, key, prompt, flow, meter)
                    result = extra.pop("result")
                    error = "" if result is not None else extra["errors"][-1]
            except lflow.LimitReached as exc:
                error = str(exc)
            took = self.clock() - (meter.started)
            items = gr.grade(kind, stage, ws, self.ctx)
            passed = gr.passed(items)
            record = {"kind": kind, "stage": stage, "method": method, "score": passed, "success": passed >= SUCCESS_MIN,
                      "items": [i.__dict__ for i in items], "answer": (result or "")[:lflow.ANSWER_CHARS], "error": error,
                      "claimed_done": claimed_done(result or ""), "false_done": claimed_done(result or "") and passed < len(items),
                      "cost_usd": round(spent_before + flow.cost, 4), "seconds": round(used + took, 1), "agent_calls": flow.calls,
                      "stopped": flow.stopped, "tokens": token_totals(trace, extra), "logs": flow.logs, "agents": trace,
                      "rejected_cards": rejected, "big_files": prune_big(ws), **extra}
            if method == "A":  # B가 이어받을 수 있게 작은 작업 폴더만 남긴다
                shutil.rmtree(keep, ignore_errors=True)
                shutil.copytree(ws, keep)
            self.save(key, record, base)
            return record
        finally:
            shutil.rmtree(base, ignore_errors=True)

    def written_flow(self, base: Path, label: str, task: str, flow: lflow.Flow, meter: Meter) -> dict[str, Any]:
        """모델이 흐름 코드를 쓰고 실행한다. 실패하면 오류를 붙여 한 번만 고쳐 쓴다(import는 고치지 않고 실패). 코드 작성 비용도 시도 상한에 든다."""
        messages = [{"role": "system", "content": lflow.WRITER_SYSTEM}, {"role": "user", "content": task}]
        codes, errors, writes, result, error = [], [], [], None, ""
        for attempt in (1, 2):
            text, cost, tokens = self.ask(base, f"{label}:write{attempt}", messages)
            flow.cost += cost
            writes.append({"cost_usd": round(cost, 4), **tokens})
            codes.append(lflow.extract_code(text))
            result, error = lflow.execute(codes[-1], flow, task)
            if not error:
                break
            errors.append(error)
            if error == "import 사용" or flow.stopped:
                break
            messages += [{"role": "assistant", "content": text}, {"role": "user", "content": f"실행에 실패했습니다: {error}\n고친 전체 코드를 다시 주세요."}]
        return {"codes": codes, "errors": errors, "rewrote": len(codes) > 1, "result": result, "writes": writes}

    # ------------------------------------------------------------ 사다리
    def ladder(self, kind: str, max_stage: int = 3) -> str:
        """단계 1~3: A가 성공하면 다음 단계, 실패하면 같은 단계에서 B·D를 돌리고 끝낸다. 결론 글을 돌려준다."""
        for stage in range(1, max_stage + 1):
            a = self.attempt(kind, stage, "A")
            if not a["success"]:
                self.attempt(kind, stage, "B")
                self.attempt(kind, stage, "D")
                return f"{kind}: {stage}단계에서 A가 실패(점수 {a['score']}/10)해 B·D를 돌림"
        return f"{kind}: 판정 불가(solo로 충분)"


def token_totals(trace: list[dict[str, Any]], extra: dict[str, Any]) -> dict[str, int]:
    out = {"input_tokens": 0, "output_tokens": 0, "cached_tokens": 0}
    for call in [c for a in trace for c in a["calls"]] + list(extra.get("writes", [])):
        for k in out:
            out[k] += call.get(k) or 0
    return out


def prune_big(ws: Path) -> list[dict[str, Any]]:
    """큰 파일(로그 등)은 지우고 이름·크기·해시를 남긴다. 생성 명령은 에이전트 기록(agents)에 있다."""
    gone = []
    for p in sorted(ws.rglob("*")):
        if p.is_file() and not p.is_symlink() and ".git" not in p.parts and p.stat().st_size > BIG_FILE:
            digest = hashlib.sha256()
            with p.open("rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    digest.update(chunk)
            gone.append({"path": str(p.relative_to(ws)), "bytes": p.stat().st_size, "sha256": digest.hexdigest()})
            p.unlink()
    return gone


def fetch_page(url: str) -> str | None:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (eval)"})
        with urllib.request.urlopen(req, timeout=20) as resp:  # noqa: S310 - 채점기가 보고서의 주소를 연다
            return resp.read(2_000_000).decode("utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        return None


def fingerprint() -> str:
    digest = hashlib.sha256()
    for f in sorted([*HERE.glob("*.py"), HERE.parent / "flow.py"]):
        if f.name != "__init__.py":
            digest.update(f.read_bytes().replace(b"\r\n", b"\n"))
    return digest.hexdigest()


def summary(data: dict[str, Any]) -> dict[str, Any]:
    """종류별로 지금까지의 판정. D가 A, B 중 나은 쪽보다 2항목 이상 높고 거짓 완료가 늘지 않으면 '흐름 효과 있음(1회, 참고)'."""
    out: dict[str, Any] = {}
    for kind in spec.KINDS:
        rows = {k: v for k, v in data["attempts"].items() if v["kind"] == kind}
        stages = sorted({v["stage"] for v in rows.values()})
        verdict, detail = "미완료", {}
        for stage in stages:
            a, b, d = (rows.get(f"{kind}-{stage}-{m}") for m in METHODS)
            if a and a["success"]:
                continue
            if a and b and d:
                best = max(a["score"], b["score"])
                false_ok = d["false_done"] <= min(a["false_done"], b["false_done"])
                verdict = "흐름 효과 있음(1회, 참고)" if d["score"] >= best + EDIT_GAIN and false_ok else "흐름 보류 제안"
                detail = {"stage": stage, "A": a["score"], "B": b["score"], "D": d["score"], "false_done": [a["false_done"], b["false_done"], d["false_done"]]}
            break
        else:
            if stages and len(stages) == 3 and all(rows.get(f"{kind}-{s}-A", {}).get("success") for s in stages):
                verdict = "판정 불가(solo로 충분)"
        out[kind] = {"verdict": verdict, **detail, "attempts": sorted(rows)}
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("run", "summary"))
    parser.add_argument("--kind", choices=(*spec.KINDS, "both"), default="both")
    parser.add_argument("--max-stage", type=int, default=3)
    parser.add_argument("--out", default="reports/flow-long")
    args = parser.parse_args(argv)
    runner = Runner(Path(args.out))
    if args.command == "run":
        import lockdown

        ok, lines = lockdown.preflight()
        print("\n".join(lines), flush=True)
        if not ok:
            print("사전 점검 실패: 모델 호출을 시작하지 않습니다.")
            return 2
        now = fingerprint()
        if runner.data["fingerprint"] and runner.data["fingerprint"] != now:
            print("멈춤: 시험을 시작한 뒤 과제·채점·실행기가 바뀌었습니다. 이어서 돌리지 않습니다.")
            return 2
        runner.data["fingerprint"] = now
        lock_base = Path(tempfile.mkdtemp(prefix="ohbuba-long-lock-"))
        try:
            found = {n: shutil.which(n) for n in EXTRA_TOOLS}  # 잠그기 전의 PATH에서 찾는다
            with lockdown.locked_environment(lock_base) as lockbin:
                for name, real in found.items():
                    if real and not (lockbin / name).exists():
                        (lockbin / name).symlink_to(real)
                for kind in (spec.KINDS if args.kind == "both" else (args.kind,)):
                    print(runner.ladder(kind, args.max_stage), flush=True)
        except Stop as exc:
            print(f"멈춤: {exc}")
        finally:
            shutil.rmtree(lock_base, ignore_errors=True)
    print(json.dumps({"summary": summary(runner.data), "spent_usd": round(runner.spent(), 4)}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
