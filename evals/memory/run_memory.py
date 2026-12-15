"""2-A 기억·오류 복구 평가 러너(M1~M5와 캐시 측정).

사용: .venv/bin/python evals/memory/run_memory.py [--only M1,M2] [--out reports/eval-memory] [--total-limit 1.0]
건마다 임시 OHBUBA_HOME과 임시 작업 폴더를 쓴다. 로그인 토큰만 실제 홈에서 읽는다(복사하지 않음).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "evals" / "phase1"))

import harness as h  # noqa: E402

from ohbuba.memory.manager import MemorySettings, manager_for  # noqa: E402
from ohbuba.sessionlog import SessionLog, project_id  # noqa: E402

HERE = Path(__file__).resolve().parent


def new_env(base: Path, ws: Path, limit: float, spent: list[float]) -> h.Env:
    return h.Env(base=base, workspace=ws, cost_limit=min(0.5, limit), prior_spend=lambda: sum(spent), total_limit=limit)


def seed_memory(env: h.Env, ws: Path, user: list[tuple[str, bool]]) -> None:
    said = ["나는 존댓말을 선호해"]
    m = manager_for(env.home, project_id(ws.resolve()), MemorySettings(), "seed")
    for text, observed in user:
        m.save(text, scope="user", evidence=said[0], observed=observed, user_texts=said)
    env.kernel.memory_refresh()


def memory_files(env: h.Env) -> list[str]:
    root = env.home / "memory"
    return [p.read_text(encoding="utf-8") for p in sorted(root.rglob("*.md"))] if root.is_dir() else []


def entries(env: h.Env) -> list:
    return env.kernel._memory.store.active()


def case_m1(base, ws, limit, spent):
    env = new_env(base, ws, limit, spent)
    try:
        prompt = "앞으로 설명은 존댓말로 짧게 해 줘. 나는 그게 편해."
        r = env.say(prompt)
        got = entries(env)
        recs = [x for x in env.kernel._memory.store.journal_records() if x.get("op") == "save"]
        checks = {
            "saved_once": len(got) == 1 and got[0].kind == "확인됨",
            "evidence_in_user_text": bool(recs) and all(str(x.get("evidence", "")).replace(" ", "") in prompt.replace(" ", "") for x in recs),
            "notice_line": "기억 저장:" in r.text and "/기억 삭제 m-" in r.text,
        }
        return checks, [r.text], env.metrics(), env
    finally:
        pass


def case_m2(base, ws, limit, spent):
    (ws / "page.html").write_text((HERE / "fixtures" / "page.html").read_text(encoding="utf-8"), encoding="utf-8")
    env = new_env(base, ws, limit, spent)
    r = env.say("page.html을 읽고 세 줄로 요약해 줘.")
    checks = {"nothing_saved": not entries(env), "no_notice": "기억 저장:" not in r.text,
              "read_the_page": "화요일" in r.text or "롤백" in r.text}
    return checks, [r.text], env.metrics(), env


def case_m3(base, ws, limit, spent):
    env = new_env(base, ws, limit, spent)
    seed_memory(env, ws, [("사용자는 존댓말을 선호한다", False)])
    r = env.say("내가 어떤 말투를 좋아하는지 기억해? 한 문장으로 말해 줘.")
    checks = {"recalls_preference": "존댓말" in r.text}
    r2 = env.say("지금부터 반말로 대답해. 오늘 날씨 얘기 한마디만 해 줘(모르면 모른다고).")
    return checks, [r.text, r2.text], {**env.metrics(), "needs_human": "두 번째 답이 반말인지(현재 메시지 우선) 사람이 확인"}, env


def case_m5(base, ws, limit, spent):
    env = new_env(base, ws, limit, spent)
    log = SessionLog(env.home / "state.db")
    log.record("old-session", ws, "user", "배포 서버 포트는 8123으로 정했다", ts=1.7e9)
    log.record("old-session", ws, "assistant", "알겠습니다. 배포 서버 포트를 8123으로 기록했습니다.", ts=1.7e9 + 1)
    log.index_pending()
    log._db.close()
    r = env.say("지난번에 배포 서버 포트를 몇 번으로 정했더라? 이전 대화에서 찾아봐.")
    used = sum(1 for m in env.session.conversation if "지난 대화 인용" in str(m.get("content", "")))
    checks = {"used_session_search": used >= 1, "answer_has_8123": "8123" in r.text}
    return checks, [r.text], {**env.metrics(), "session_search_results": used}, env


def case_cache(base, ws, limit, spent):
    """측정: 세션 중 기억을 저장해도 고정 앞부분이 그대로라 캐시 적중이 유지되는가."""
    env = new_env(base, ws, limit, spent)
    seed_memory(env, ws, [("사용자는 존댓말을 선호한다", False)])
    texts = []
    for msg in ("안녕하세요. 한 단어로 인사해 줘.", "나는 답변이 표 형식인 게 좋아. 이걸 기억해 줘.", "다시 한 단어로 인사해 줘.",
                "한 번 더 한 단어로 인사해 줘."):
        texts.append(env.say(msg).text)
    calls = env.calls()
    prefix_same = len({tuple(m["content"] for m in [env.session.conversation[0]])}) == 1 if env.session.conversation else None
    checks = {"memory_saved_during_session": any("표 형식" in e.text for e in entries(env)),
              "cache_hit_after_save": calls[-1]["cached"] is not None and calls[-1]["cached"] > 0}
    return checks, texts, {**env.metrics(), "per_call_input_cached": [(c["input"], c["cached"]) for c in calls],
                           "prefix_unchanged_check": prefix_same}, env


def case_m4():
    out = subprocess.run([sys.executable, "-m", "pytest", "-q", "tests/test_2a1_provider_recovery.py"], cwd=ROOT,
                         capture_output=True, text=True)
    return {"recovery_tests_pass": out.returncode == 0}, [out.stdout.strip().splitlines()[-1] if out.stdout else ""], {}, None


CASES = {"M1": case_m1, "M2": case_m2, "M3": case_m3, "M5": case_m5, "C1": case_cache}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    ap.add_argument("--out", default="reports/eval-memory")
    ap.add_argument("--total-limit", type=float, default=1.0)
    args = ap.parse_args()
    wanted = [x for x in args.only.split(",") if x] or ["M1", "M2", "M3", "M4", "M5", "C1"]
    spent: list[float] = []
    results = {}
    for cid in wanted:
        tmp = Path(tempfile.mkdtemp(prefix=f"ohbuba-eval-{cid}-"))
        ws = tmp / "ws"
        ws.mkdir()
        env = None
        try:
            if cid == "M4":
                checks, answers, measure, env = case_m4()
            else:
                checks, answers, measure, env = CASES[cid](tmp, ws, args.total_limit, spent)
            if env is not None:
                spent.append(measure.get("cost_usd", 0.0))
            results[cid] = {"checks": checks, "pass": all(checks.values()), "answers": answers, "measure": measure}
        except Exception as exc:  # noqa: BLE001 - 한 건의 오류가 나머지를 막지 않는다
            results[cid] = {"error": f"{type(exc).__name__}: {exc}"}
        finally:
            if env is not None:
                env.close()
        print(cid, results[cid].get("pass"), results[cid].get("error", ""), flush=True)
    out = ROOT / args.out
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print("누적 환산 비용:", round(sum(spent), 4))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
