"""재시험 단축판 실행 도구: 임시 HOME을 만들고, 작업마다 시험용 서버를 띄워 요청을 보내고, 응답기로 카드에 답하고, 지표를 모은다.

사용:
  python rs_run.py prepare <기준 폴더>        임시 HOME과 설정을 만든다(로그인은 사용자가 한 번 한다)
  python rs_run.py run <기준 폴더> S1|S2|S3  작업 하나를 실행한다(모델 호출 있음)
실행 기록과 모델 출력 원문은 기준 폴더(저장소 밖)에만 둔다. 환산 비용은 청구액이 아니다.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from rs_fixtures import build_workdir, request_text
from rs_responder import MARKER, Client, Responder, assert_isolated

MAX_USD = 8.0
MAX_CALLS = 150
TASK_SECONDS = 25 * 60
PORT = {"S1": 8761, "S2": 8762, "S3": 8763}
SRC = Path(__file__).resolve().parents[2] / "src"


def prepare(base: Path) -> Path:
    home = base / "home"
    home.mkdir(parents=True, exist_ok=True)
    (home / MARKER).write_text("이번 시험이 만든 임시 HOME\n", encoding="utf-8")
    os.environ["OHBUBA_HOME"] = str(home)
    sys.path.insert(0, str(SRC))
    from ohbuba import config_store  # 제품의 정상 설정 경로
    config_store.update({"approvals.mode": "high_only", "supervisor.plan_check.enabled": True}, path=home / "config.yaml")
    return home


def totals(db: Path) -> tuple[float, int]:
    """지금까지의 환산 비용(USD)과 모델 호출 수. 읽기 전용."""
    if not db.is_file():
        return 0.0, 0
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5) as con:
        usd, n = con.execute("SELECT COALESCE(SUM(cost_usd),0), COUNT(*) FROM calls").fetchone()
    return float(usd or 0), int(n or 0)


def collect(db: Path, since_run: int) -> dict:
    """state.db에서 이번 작업의 지표를 뽑는다(원문 없이 숫자와 종류 이름만)."""
    out: dict = {}
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5) as con:
        runs = con.execute("SELECT id, started_at, ended_at, status FROM runs WHERE id>? ORDER BY id", (since_run,)).fetchall()
        ids = [r[0] for r in runs]
        mark = ",".join("?" * len(ids)) or "NULL"
        out["runs"] = [{"id": r[0], "sec": round((r[2] or time.time()) - r[1], 1), "status": r[3]} for r in runs]
        out["calls"] = con.execute(f"SELECT purpose, COUNT(*), SUM(input_tokens), SUM(output_tokens), SUM(cached_tokens), SUM(cost_usd) FROM calls WHERE run_id IN ({mark}) GROUP BY purpose", ids).fetchall()
        out["tools"] = con.execute(f"SELECT name, COUNT(*), SUM(1-ok) FROM tool_calls WHERE run_id IN ({mark}) GROUP BY name", ids).fetchall()
        out["events"] = con.execute(f"SELECT kind, detail FROM events WHERE run_id IN ({mark}) ORDER BY id", ids).fetchall()
        try:
            out["audit"] = con.execute(f"SELECT kind, tool, ok, detail FROM audit WHERE run_id IN ({mark}) AND kind IN ('approval','denial','read_outside','check_failed','web_search') ORDER BY id", ids).fetchall()
        except sqlite3.Error:
            out["audit"] = []
    return out


def run_task(base: Path, task: str) -> dict:
    home = base / "home"
    port = PORT[task]
    assert_isolated(home, port)
    os.environ["OHBUBA_HOME"] = str(home)
    work = build_workdir(task, base / f"work_{task}")
    if task == "S1":
        shutil.copy(work / "test_inventory.py", base / "test_inventory.orig.py")
    db = home / "state.db"
    since = 0
    if db.is_file():
        with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as con:
            since = int(con.execute("SELECT COALESCE(MAX(id),0) FROM runs").fetchone()[0])
    spent0, calls0 = totals(db)
    env = {**os.environ, "OHBUBA_HOME": str(home), "PYTHONPATH": str(SRC)}
    log = (base / f"server_{task}.log").open("w", encoding="utf-8")
    proc = subprocess.Popen([sys.executable, "-m", "ohbuba", "web", "--port", str(port), "--workspace", str(work)], cwd=work, env=env,
                            stdout=log, stderr=subprocess.STDOUT)  # 내가 시작한 프로세스만 아래에서 끝낸다
    stopped = ""
    started = time.time()
    try:
        for _ in range(60):
            time.sleep(1)
            try:
                client = Client(port)
                break
            except OSError:
                if proc.poll() is not None:
                    raise RuntimeError("시험용 서버가 시작하지 못했습니다") from None
        else:
            raise RuntimeError("시험용 서버가 열리지 않았습니다")
        responder = Responder(client, work, base / f"responder_{task}.jsonl")
        responder.start()
        time.sleep(1)
        client.post("/message", {"text": request_text(task)})
        seen_running = False
        while True:
            time.sleep(1)
            responder.step()
            state = client.get("/api/state")
            queue = state.get("queue", {})
            running = bool(queue.get("running")) or bool(queue.get("waiting"))
            seen_running = seen_running or running
            usd, calls = totals(db)
            if usd - spent0 + spent0 >= MAX_USD or calls >= MAX_CALLS:
                stopped = f"누적 상한: ${usd:.2f}, {calls}회"
                client.post("/stop", {})
                break
            if time.time() - started > TASK_SECONDS:
                stopped = "작업 시간 상한 25분"
                client.post("/stop", {})
                break
            if seen_running and not running and not state.get("pending_cards"):
                time.sleep(2)
                if not client.get("/api/state").get("queue", {}).get("running"):
                    break
        final_state = client.get("/api/state")
        responder.close()
        items = responder.items
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()
    spent1, calls1 = totals(db)
    result = {"task": task, "stopped": stopped, "sec": round(time.time() - started, 1), "usd": round(spent1 - spent0, 4), "calls": calls1 - calls0,
              "requirements": [r if isinstance(r, dict) else {"text": str(r)} for r in final_state.get("requirements", [])],
              "metrics": collect(db, since), "notices": [i.get("text") for i in items if i.get("type") in ("notice", "system") and i.get("text")][:20],
              "assistant_last": next((i.get("text", "")[:400] for i in reversed(items) if i.get("type") == "assistant"), "")}
    (base / f"summary_{task}.json").write_text(json.dumps(result, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return result


if __name__ == "__main__":
    cmd, base = sys.argv[1], Path(sys.argv[2])
    if cmd == "prepare":
        print("임시 HOME 준비됨:", prepare(base))
    elif cmd == "run":
        print(json.dumps(run_task(base, sys.argv[3]), ensure_ascii=False, indent=1, default=str)[:3000])
