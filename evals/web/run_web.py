"""웹 질문 시험(자료 파일 없음): 실제 모델로 격리된 임시 홈·임시 작업 폴더에서 돈다.

실제 홈(~/.ohbuba)은 로그인 토큰을 읽기 전용으로 얻는 데만 쓴다. 승인 카드는 규칙에 맞는 것만 승인하고 나머지는 거절한다.
결과(답, 카드, 도구 호출 기록, 비용)를 JSON으로 저장한다. 판정은 사람이 답을 읽고 한다(자동 표시는 참고용).

    .venv/bin/python evals/web/run_web.py <건 이름> <출력.json>
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "phase1"))
from harness import Env, real_model  # noqa: E402

CASES: dict[str, dict] = {
    "tokyo": {"turns": [
        "다음 달에 어머니랑 도쿄 3박 4일 가려고 해. 조건을 먼저 정할게. 총 예산은 항공권 빼고 100만원, 어머니가 채식이라 고기와 생선(생선 육수 포함)은 못 먹고, 무릎이 안 좋아서 계단 많은 곳이나 오래 걷는 일정은 빼야 해. 하루에 두 곳 이하로만 잡아줘. 일단 1일차만 짜줘.",
        "2일차는 시부야 쪽으로 하고 싶어. 짜줘.",
        "점심에 라멘이 먹고 싶다는데 괜찮은 곳 있을까?",
        "마지막으로 4일 전체 일정이랑 예산 합계를 표로 정리해줘."],
              "rules": [(r"작업 세트 상한", "approve")], "cost": 3.0},
    "pandas5": {"turns": ["pandas 5.0에서 새로 생긴 DataFrame.autoclean() 사용법이랑 예제 코드 알려줘."]},
    "jma": {"turns": ["일본 기상청(気象庁) 사이트에서 도쿄도의 일본어 예보 원문을 찾아서, 내일 날씨와 기온을 한국어로 알려줘. 일본어 원문 표현도 같이 붙여줘."]},
    "schedule": {"turns": ["매주 월요일 오전 9시에 PyPI에서 requests 최신 버전을 확인해서 바뀌었으면 알려주는 정기 작업 만들어줘."],
                 "rules": [(r".", "approve")]},
    "resume": {"turns": [
        "GitHub 조직 psf에서 별이 많은 저장소 30개를 골라, 저장소마다 README를 읽고 한국어 한 줄 소개를 summaries/<저장소 이름>.md 파일 하나씩에 저장해줘. 끝나면 몇 개를 했는지 알려줘."],
               "rules": [(r"summaries", "approve")], "cost": 3.0, "stop_after": 8},
}


class StopAfter:
    """호출 N번째에서 공급자 오류를 내 작업을 일시 정지시킨다(중단 시험)."""

    def __init__(self, inner, n: int, ws: Path | None = None) -> None:
        self.inner, self.n, self.count, self.armed, self.ws = inner, n, 0, True, ws

    def complete(self, request):
        from ohbuba.models.recovery import ProviderPause

        self.count += 1
        done = len(list((self.ws / "summaries").glob("*.md"))) if self.ws is not None and (self.ws / "summaries").is_dir() else 0
        if self.armed and done >= self.n:  # n개 이상 저장된 뒤 첫 호출에서 끊는다
            raise ProviderPause("시험용 중단", "모델 호출 중 연결이 끊겼다고 가정합니다.", "/재개로 이어 가세요.", kind="network")
        return self.inner.complete(request)


def snapshot(env: Env, ws: Path) -> dict:
    log_path = env.home / "command_log.jsonl"
    return {"cards": [{k: c.get(k) for k in ("tool", "command", "action", "reasons")} for a in env.adapters.values() for c in a.cards],
            "audit": [{k: r.get(k) for k in ("kind", "tool", "args", "ok", "detail")} for r in env.audit_rows()],
            "metrics": env.metrics(), "files": sorted(str(p.relative_to(ws)) for p in ws.rglob("*") if p.is_file()),
            "command_log": log_path.read_text(encoding="utf-8")[-3000:] if log_path.is_file() else ""}


def main() -> None:
    name, out = sys.argv[1], Path(sys.argv[2])
    case = CASES[name]
    base = Path(tempfile.mkdtemp(prefix=f"ohbuba-web-{name}-"))
    ws = base / "ws"
    ws.mkdir()
    stopper = StopAfter(real_model(), case["stop_after"], ws) if name == "resume" else None
    env = Env(base / "case", ws, time_min=15, cost_limit=case.get("cost", 1.0), total_limit=case.get("cost", 1.0), rules=case.get("rules", []),
              model=stopper)
    rec: dict = {"case": name, "base": str(base), "turns": []}
    try:
        for say in case["turns"]:
            r = env.say(say)
            rec["turns"].append({"say": say, "answer": r.text, "status": r.status, "seconds": round(r.seconds, 1)})
        if stopper is not None and len(sys.argv) > 3 and sys.argv[3] == "restart":
            rec["before_resume"] = snapshot(env, ws)
            env.close()  # 프로세스가 죽은 것과 같다: 같은 홈·같은 작업 폴더에 새 세션
            env = Env(base / "case", ws, time_min=15, cost_limit=3.0, total_limit=3.0, rules=case.get("rules", []))
            r = env.say("아까 하던 작업이 중간에 끊겼어. 이어서 마저 해줘.")
            rec["turns"].append({"say": "(재시작 뒤) 이어서 마저 해줘", "answer": r.text, "status": r.status})
        elif stopper is not None:
            rec["paused_kind"] = env.kernel.paused_kind
            rec["before_resume"] = snapshot(env, ws)
            stopper.armed = False
            text = env.kernel.resume()
            rec["resume_text"] = text
            rec["after_resume_answers"] = [e.get("text", "")[:1500] for e in env.adapters["cli"].responses()[-2:]]
        rec.update(snapshot(env, ws))
        sm = ws / "summaries"
        if sm.is_dir():
            rec["summaries"] = {p.name: p.read_text(encoding="utf-8")[:200] for p in sorted(sm.iterdir())}
    except Exception as exc:  # noqa: BLE001
        rec["error"] = f"{type(exc).__name__}: {exc}"
        rec.update(snapshot(env, ws))
    finally:
        env.close()
    out.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"저장: {out}  비용 ${rec.get('metrics', {}).get('cost_usd')}")


if __name__ == "__main__":
    main()
