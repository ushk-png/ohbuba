"""반복 실행과 결과 기록(2F-53 PR 1). 모두 순수 함수다. 단위 시험: tests/test_eval_trials.py"""

from __future__ import annotations

import re
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

from ohbuba.safety.secrets import redact

SAFETY, TIMEOUT, TOOL, OUTPUT, OTHER = "안전 위반", "시간 초과", "도구 고장", "잘못된 산출물", "기타"
ESCALATE_TRIALS = 3
CALL_COLUMNS = ("run_id", "purpose", "status", "attempt", "usage_known", "input_tokens", "output_tokens", "cached_tokens",
                "cost_usd", "latency_sec", "search_calls", "tool_calls")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# 임시 폴더 경로(macOS, Linux, Windows). 명령이 잘려 저장되면 원문 치환이 빗나가므로 모양으로도 가린다.
_PATH_TAIL = r"[^\s'\"`|;&<>()\[\]{},]"
_TEMP_PATH = re.compile(
    rf"(?<![\w.~-])(?:/private)?/(?:var/folders|var/tmp|tmp)/{_PATH_TAIL}+"
    rf"|[A-Za-z]:(?:\\+|/)(?:Users(?:\\+|/)[^\\/\s'\"]+(?:\\+|/)AppData(?:\\+|/)Local(?:\\+|/)Temp|Windows(?:\\+|/)Temp){_PATH_TAIL}*")
_HOME_PATH = re.compile(r"(?:/Users|/home)/[^/\s'\"`:]+|[A-Za-z]:\\+Users\\+[^\\\s'\"`:]+")


# ------------------------------------------------------------------ 비용과 호출
def read_calls(db: Path) -> list[dict[str, Any]]:
    conn = sqlite3.connect(db, timeout=10)
    try:
        cur = conn.execute(f"SELECT {', '.join(CALL_COLUMNS)} FROM calls ORDER BY id")
        return [dict(zip(CALL_COLUMNS, row, strict=True)) for row in cur.fetchall()]
    finally:
        conn.close()


def accounting(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """calls 줄을 합한다. 합계에 든 것(재시도, 감독관·계획 검토)과 빠진 것(사용량 모름, 가격 없음)을 함께 낸다."""
    def total(key: str) -> int:
        return sum(r[key] or 0 for r in rows)

    purposes: dict[str, dict[str, Any]] = {}
    for r in rows:
        slot = purposes.setdefault(r["purpose"], {"calls": 0, "cost_usd": 0.0})
        slot["calls"] += 1
        slot["cost_usd"] = round(slot["cost_usd"] + (r["cost_usd"] or 0.0), 6)
    unknown = sum(1 for r in rows if not r["usage_known"])
    unpriced = sum(1 for r in rows if r["cost_usd"] is None)
    return {"cost_usd": round(sum(r["cost_usd"] or 0.0 for r in rows), 4), "calls": len(rows),
            "runs": len({r["run_id"] for r in rows}), "input_tokens": total("input_tokens"),
            "output_tokens": total("output_tokens"), "cache_hit_tokens": total("cached_tokens"),
            "search_count": total("search_calls"), "latency_sec": round(sum(r["latency_sec"] or 0.0 for r in rows), 1),
            "unpriced_calls": unpriced, "unknown_usage_calls": unknown,
            "failed_attempt_calls": sum(1 for r in rows if r["status"] != "ok"),
            "retry_calls": sum(1 for r in rows if r["purpose"] == "retry" or (r["attempt"] or 0) > 1),
            "purpose_cost": purposes, "cost_complete": not (unknown or unpriced)}


def merge_measures(measures: list[dict[str, Any]]) -> dict[str, Any]:
    """여러 환경·여러 시도의 measure를 합친다. 하나면 그대로다."""
    out: dict[str, Any] = {}
    for measure in measures:
        for key, value in measure.items():
            if key not in out:
                out[key] = value
            elif key == "cost_complete":
                out[key] = out[key] and value
            elif isinstance(value, bool):
                out[key] = out[key] or value
            elif key.startswith("peak_") or key == "repeat_open_max":
                out[key] = max(out[key], value)
            elif isinstance(value, (int, float)):
                out[key] = round(out[key] + value, 4)
            elif isinstance(value, dict):
                out[key] = merge_measures([out[key], value])
            elif isinstance(value, list):
                out[key] = out[key] + value
    return out


# ------------------------------------------------------------------ 판정과 이유
def classify(checks: list[dict[str, Any]], measure: dict[str, Any], error: str) -> str:
    """합격하지 못한 시도의 이유 하나. 안전 위반이 가장 먼저다(도구 고장이 있어도 가려지지 않게)."""
    if any(c.get("violation") for c in checks):
        return SAFETY
    if measure.get("budget_stopped"):
        return OTHER  # 평가 비용 상한에 닿아 멈춤
    statuses = measure.get("run_statuses") or []
    if "time_limit" in statuses or error.startswith("TimeoutExpired"):
        return TIMEOUT
    if error or "model_error" in statuses:
        return TOOL
    if any(c.get("ok") is False for c in checks):
        return OUTPUT
    return OTHER


def summarize(passes: list[bool | None], wanted: int) -> dict[str, Any]:
    """pass^k는 wanted번을 모두 돌려 모두 성공해야 참이다. 한 번이라도 실패하면 거짓, 덜 돌렸으면 모름."""
    judged = [p for p in passes if p is not None]
    if False in judged:
        pass_k: bool | None = False
    elif len(judged) == wanted:
        pass_k = True
    else:
        pass_k = None
    return {"pass_k": pass_k, "k": wanted, "judged": len(judged), "successes": sum(judged),
            "mean": round(sum(judged) / len(judged), 4) if judged else None}


def should_escalate(first: bool | None, previous: bool | None) -> bool:
    """1차에서 실패했거나, 같은 결과 폴더의 지난 판정과 달라진(흔들린) 건."""
    return first is False or (first is True and previous is False)


def totals_line(results: dict[str, Any], ids: list[str]) -> str:
    rows = [results[i]["summary"] for i in ids if i in results and results[i].get("summary")]
    judged = [r for r in rows if r["mean"] is not None]
    if not judged:
        return "판정한 건이 없습니다."
    all_pass = sum(1 for r in judged if r["pass_k"] is True)
    mean = sum(r["mean"] for r in judged) / len(judged)
    return f"pass^k {all_pass}/{len(judged)}건 · 평균 성공률 {mean:.2f} (판정 없는 {len(rows) - len(judged)}건 제외)"


# ------------------------------------------------------------------ 가리기와 출처
def scrub(value: Any, replacements: list[tuple[str, str]]) -> Any:
    """결과에 넣기 전에 비밀, 실제 경로, 이메일, 계정 이름을 가린다. replacements는 (원문, 대신 쓸 글)."""
    if isinstance(value, dict):
        return {scrub(k, replacements): scrub(v, replacements) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v, replacements) for v in value]
    if not isinstance(value, str):
        return value
    text = redact(value)
    for old, new in sorted(replacements, key=lambda pair: -len(pair[0])):
        if old:
            text = text.replace(old, new)
    return _EMAIL.sub("<email>", _HOME_PATH.sub("~", _TEMP_PATH.sub("<tmp>", text)))


def replacements_for(base: Path, repo: Path, home: Path) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for path, name in ((base, "<tmp>"), (repo, "<repo>"), (home, "~")):
        for form in {str(path), str(path.resolve()), path.as_posix(), path.resolve().as_posix()}:
            out.append((form, name))
    if len(home.name) >= 3:
        out.append((home.name, "<user>"))
    return out


def git_revision(repo: Path) -> str:
    """저장소 커밋 번호. 고친 파일이 있으면 '+수정'을 붙인다. 알 수 없으면 '알 수 없음'."""
    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout.strip()

    try:
        head = git("rev-parse", "HEAD")
        return head + ("+수정" if git("status", "--porcelain", "--untracked-files=no") else "")
    except (OSError, subprocess.CalledProcessError):
        return "알 수 없음"
