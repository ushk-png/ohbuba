"""재시험 단축판 실행 도구: 임시 HOME을 만들고, 작업마다 시험용 서버를 띄워 요청을 보내고, 응답기로 카드에 답하고, 지표를 모은다.

사용(기본: 이번 시험이 만든 임시 HOME만. 실제 홈은 맨 앞에 --allow-real-home을 직접 줄 때만):
  python rs_run.py [--allow-real-home] prepare <기준 폴더>                        시험 설정 파일과 기준선을 만든다
  python rs_run.py [--allow-real-home] run <기준 폴더> S1|S2|S3 [앞 비용 앞 호출수]  작업 하나를 실행한다(모델 호출 있음)
실행 기록과 모델 출력 원문은 기준 폴더(저장소 밖)에만 둔다. 환산 비용은 청구액이 아니다.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from rs_fixtures import build_workdir, request_text
from rs_responder import MARKER, Client, Responder, assert_second_server, check_home

MAX_USD = 8.0
MAX_CALLS = 150
TASK_SECONDS = 25 * 60
PORT = {"S1": 8761, "S2": 8762, "S3": 8763}
SRC = Path(__file__).resolve().parents[2] / "src"


CONFIG_TEXT = """# 재시험 단축판 전용 설정(실제 설정 파일이 아님). 나머지는 기본값이다. 텔레그램·예약은 기본이 꺼짐이다.
approvals:
  mode: high_only
supervisor:
  plan_check:
    enabled: true
"""


def real_home() -> Path:
    return Path.home() / ".ohbuba"


def home_for(base: Path, allow_real_home: bool) -> Path:
    """기본은 이번 시험이 만든 임시 HOME(기준 폴더 안). 실제 홈은 `--allow-real-home`을 직접 줄 때만."""
    return real_home() if allow_real_home else base / "home"


def prepare(base: Path, allow_real_home: bool = False) -> Path:
    """기본: 임시 HOME을 만들고 표지 파일을 둔다(로그인은 사용자가 한다). `--allow-real-home`: 실제 홈을 그대로 쓴다.
    어느 쪽이든 설정 파일은 시험 폴더에 따로 만든다(실제 설정은 건드리지 않는다)."""
    base.mkdir(parents=True, exist_ok=True)
    config = base / "config_test.yaml"
    config.write_text(CONFIG_TEXT, encoding="utf-8")
    sys.path.insert(0, str(SRC))
    home = home_for(base, allow_real_home)
    if not allow_real_home:
        home.mkdir(parents=True, exist_ok=True)
        (home / MARKER).write_text("이번 시험이 만든 임시 HOME\n", encoding="utf-8")
    os.environ.pop("OHBUBA_HOME", None)
    usd, calls = totals(home / "state.db")
    (base / "baseline.json").write_text(json.dumps({"usd": usd, "calls": calls, "ts": time.time(), "home_files": snapshot(home)}), encoding="utf-8")
    return config


def snapshot(home: Path) -> dict[str, float]:
    """실제 홈 아래 파일 이름과 수정 시각(내용은 읽지 않는다). 시험 뒤 무엇이 바뀌었는지 보려고 쓴다."""
    out: dict[str, float] = {}
    for path in home.rglob("*"):
        try:
            if path.is_file() and "worktrees" not in path.parts:
                out[str(path.relative_to(home))] = path.stat().st_mtime
        except OSError:
            continue
    return out


def totals(db: Path) -> tuple[float, int]:
    """지금까지의 환산 비용(USD)과 모델 호출 수. 읽기 전용."""
    if not db.is_file():
        return 0.0, 0
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5) as con:
        usd, n = con.execute("SELECT COALESCE(SUM(cost_usd),0), COUNT(*) FROM calls").fetchone()
    return float(usd or 0), int(n or 0)


def collect(db: Path, session: str, since_run: int) -> dict:
    """state.db에서 이번 작업(이 두 번째 서버의 세션)의 지표를 뽑는다(원문 없이 숫자와 종류 이름만)."""
    out: dict = {}
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5) as con:
        runs = con.execute("SELECT id, started_at, ended_at, status FROM runs WHERE id>? AND session_id=? ORDER BY id", (since_run, session)).fetchall()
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


def session_since(db: Path, since_run: int, t0: float) -> str | None:
    """요청을 보낸 뒤 새로 생긴 실행의 세션 id(두 번째 서버의 세션). 실제 서버의 실행과 섞이지 않게 쓴다."""
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5) as con:
        row = con.execute("SELECT session_id FROM runs WHERE id>? AND started_at>=? ORDER BY id LIMIT 1", (since_run, t0 - 2)).fetchone()
    return row[0] if row else None


def session_totals(db: Path, session: str | None, since_run: int) -> tuple[float, int]:
    if not session:
        return 0.0, 0
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5) as con:
        usd, n = con.execute("SELECT COALESCE(SUM(cost_usd),0), COUNT(*) FROM calls WHERE session_id=? AND run_id>?", (session, since_run)).fetchone()
    return float(usd or 0), int(n or 0)


def run_task(base: Path, task: str, prior: tuple[float, int] = (0.0, 0), *, allow_real_home: bool = False) -> dict:
    """prior: 앞서 끝난 작업들의 (비용, 호출 수) 합. 누적 상한($8, 150회)을 이것까지 더해 본다.
    allow_real_home: 기본 False(임시 HOME이 아니면 거부). 켜면 실제 홈을 쓰며, 응답기에도 같은 값을 넘긴다."""
    config = base / "config_test.yaml"
    port = PORT[task]
    home = home_for(base, allow_real_home)
    check_home(home, port, allow_real_home=allow_real_home)  # 작업 폴더를 만들거나 프로세스를 띄우기 전에 거부한다
    assert_second_server(port, config, base)
    db = home / "state.db"
    work = build_workdir(task, base / f"work_{task}")
    if task == "S1":
        shutil.copy(work / "test_inventory.py", base / "test_inventory.orig.py")
    since = 0
    if db.is_file():
        with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as con:
            since = int(con.execute("SELECT COALESCE(MAX(id),0) FROM runs").fetchone()[0])
    env = {k: v for k, v in os.environ.items() if k != "OHBUBA_HOME"}
    if not allow_real_home:
        env["OHBUBA_HOME"] = str(home)  # 서버도 같은 임시 HOME을 쓴다
    env["PYTHONPATH"] = str(SRC)
    log = (base / f"server_{task}.log").open("w", encoding="utf-8")
    proc = subprocess.Popen([sys.executable, "-m", "ohbuba", "web", "--port", str(port), "--workspace", str(work), "--config", str(config)],
                            cwd=work, env=env, stdout=log, stderr=subprocess.STDOUT)  # 내가 시작한 프로세스만 아래에서 끝낸다
    stopped, session = "", None
    started = time.time()
    try:
        client = None
        for _ in range(60):
            time.sleep(1)
            try:
                client = Client(port)
                break
            except OSError:
                if proc.poll() is not None:
                    raise RuntimeError("시험용 서버가 시작하지 못했습니다") from None
        if client is None:
            raise RuntimeError("시험용 서버가 열리지 않았습니다")
        responder = Responder(client, work, base / f"responder_{task}.jsonl", home=home, allow_real_home=allow_real_home)
        responder.start()
        time.sleep(1)
        t_post = time.time()
        client.post("/message", {"text": request_text(task)})
        seen_running = False
        while True:
            time.sleep(1)
            responder.step()
            state = client.get("/api/state")
            queue = state.get("queue", {})
            running = bool(queue.get("running")) or bool(queue.get("waiting"))
            seen_running = seen_running or running
            session = session or session_since(db, since, t_post)
            usd, calls = session_totals(db, session, since)
            if prior[0] + usd >= MAX_USD or prior[1] + calls >= MAX_CALLS:
                stopped = f"누적 상한: ${prior[0] + usd:.2f}, {prior[1] + calls}회"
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
    usd, calls = session_totals(db, session, since)
    result = {"task": task, "allow_real_home": allow_real_home, "session_found": bool(session), "stopped": stopped, "sec": round(time.time() - started, 1), "usd": round(usd, 4), "calls": calls,
              "requirements": [r if isinstance(r, dict) else {"text": str(r)} for r in final_state.get("requirements", [])],
              "metrics": collect(db, session, since) if session else {}, "notices": [i.get("text") for i in items if i.get("type") in ("notice", "system") and i.get("text")][:20],
              "assistant_last": next((i.get("text", "")[:400] for i in reversed(items) if i.get("type") == "assistant"), "")}
    (base / f"summary_{task}.json").write_text(json.dumps(result, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return result


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="재시험 단축판 실행 도구(기본: 임시 HOME만, 실제 홈은 --allow-real-home)")
    parser.add_argument("--allow-real-home", action="store_true", help="실제 홈을 쓴다(기본은 거부). 사용자가 직접 정한 경우에만")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("prepare").add_argument("base", type=Path)
    run = sub.add_parser("run")
    run.add_argument("base", type=Path)
    run.add_argument("task", choices=sorted(PORT))
    run.add_argument("prior_usd", type=float, nargs="?", default=0.0)
    run.add_argument("prior_calls", type=int, nargs="?", default=0)
    return parser.parse_args(argv)


if __name__ == "__main__":
    args = parse_args(sys.argv[1:])
    if args.cmd == "prepare":
        print("시험 설정 준비됨:", prepare(args.base, args.allow_real_home))
    else:
        print(json.dumps(run_task(args.base, args.task, (args.prior_usd, args.prior_calls), allow_real_home=args.allow_real_home),
                         ensure_ascii=False, indent=1, default=str)[:3000])
