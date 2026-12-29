"""전후 비교의 실행(부모 쪽). [비교 실행]을 누를 때만 시작한다. 모델, 외부 글, 예약, 원격, 감독관은 시작하지 못한다.

순서: 바꾼 방법의 5문제를 전후 3번씩 → 새로 실패해 보이는 문제만 바꾼 쪽 3번 더 → 나아졌을 때만 다른 방법의 문제.
다른 방법의 문제는 저장된 바꾸기 전 결과(없으면 고르는 3번)로 통과하는 것만 고르고, 판정에 쓰는 바꾸기 전 결과는
고른 문제를 새로 3번 돌린 것이다. 고르는 데 쓴 결과는 판정과 기록에 다시 합치지 않는다(같은 결과로 고르고 비교하면 쏠린다).
시도마다 새 임시 폴더와 임시 OHBUBA_HOME, 잠근 PATH와 임시 HOME에서 작업 프로세스를 띄운다. 모델 호출은 여기서
대신 하고, 부를 때마다 실제 기록에 purpose=compare로 남긴다. 1회·월·하루 상한은 부르기 전에 확인한다.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

import ohbuba
from ohbuba.compare import lockdown, method_lines, proto, verdict
from ohbuba.compare.store import LOCK, Store
from ohbuba.config import ohbuba_home
from ohbuba.context import estimate_messages_tokens
from ohbuba.dbconn import fetchall, fetchone
from ohbuba.fileio import write_private
from ohbuba.kernel import intent, intent_hooks
from ohbuba.models.base import Usage
from ohbuba.pricing import call_cost_usd
from ohbuba.sessionlog import project_id

PURPOSE = "compare"
SESSION = "compare"
MAIN_PROBLEMS = 5
REUSE_DAYS = 14
OUTPUT_RESERVE = 8_000  # 호출 전 예상에 잡는 출력 토큰
SEARCH_RESERVE = 10
TRIAL_TIMEOUT_SEC = 900
RUN_LIMIT_USD, MONTH_LIMIT_USD = 5.0, 30.0
PLATFORM = sys.platform  # 시험에서 바꿔 끼운다
_DROP_CONFIG = {"telegram", "web", "schedule", "apps", "connectors", "mcp", "skills", "history", "compare",
                "approvals", "attachments", "folders", "safety", "notify"}


class Refused(Exception):
    """화면에 보일 이유."""


class _Stop(Exception):
    """상한이나 중지로 비교 전체를 멈춘다."""


def supported() -> str:
    """실모델 비교를 할 수 없는 까닭. 할 수 있으면 빈 글."""
    return "" if PLATFORM == "darwin" else "실모델 비교는 macOS에서만 해요. 여기서는 문제 담기와 기록만 됩니다."


def settings(raw: dict[str, Any]) -> tuple[bool, float, float]:
    """(켜짐, 1회 상한, 월 상한)."""
    block = raw.get("compare") if isinstance(raw.get("compare"), dict) else {}

    def money(key: str, default: float) -> float:
        value = block.get(key, default)
        ok = isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0
        return float(value) if ok else default

    return bool(block.get("enabled", False)), money("run_limit_usd", RUN_LIMIT_USD), \
        money("month_limit_usd", MONTH_LIMIT_USD)


# ------------------------------------------------------------------ 비용
def month_start(now: float) -> float:
    return datetime.fromtimestamp(now).replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp()


def month_spent(kernel: Any) -> float:
    row = fetchone(kernel._observer.db,
        "SELECT COALESCE(SUM(cost_usd), 0) AS s FROM calls WHERE started_at >= ? AND purpose = ?",
        (month_start(kernel._clock.time()), PURPOSE))
    return float(row["s"])


def settle_leftovers(kernel: Any) -> None:
    """지난번에 강제 종료돼 비용을 옮기지 못한 호출은 잡아 둔 예상 비용으로 기록한다."""
    store = Store(ohbuba_home())
    with LOCK:
        rows = store.rows(store.spend_path)
        if not rows:
            return
        run_id = kernel._observer.start_run(SESSION)
        for row in rows:
            _record(kernel, run_id, row.get("model", ""), row.get("ts", kernel._clock.time()), 0.0, Usage(),
                    float(row.get("estimate") or 0.0), "interrupted")
        kernel._observer.end_run(run_id, PURPOSE)
        store.spend_path.unlink(missing_ok=True)


def _record(kernel: Any, run_id: int, model: str, started: float, latency: float, usage: Usage, cost: float,
            status: str = "ok") -> None:
    kernel._observer.record_call(run_id=run_id, session_id=SESSION, conv_id=SESSION, purpose=PURPOSE, model=model,
                                 started_at=started, latency_sec=latency, usage=usage, tool_calls=0, slow=False,
                                 cost_usd=cost, status=status)


class Spender:
    """비교 하나의 호출 관문: 상한 확인 → 잡아 두기 → 호출 → 실제 기록."""

    def __init__(self, kernel: Any, run_limit: float, month_limit: float, stop: threading.Event) -> None:
        self.kernel, self.run_limit, self.month_limit, self.stop = kernel, run_limit, month_limit, stop
        self.spent = 0.0
        self.why = ""
        self.run_id = kernel._observer.start_run(SESSION)

    def _estimate(self, request: Any) -> float:
        table = self.kernel._config.price_table()
        tokens = estimate_messages_tokens([*request.messages, *request.tools])
        cost = call_cost_usd(tokens, 0, OUTPUT_RESERVE, table) or 0.0
        if request.web_search:
            cost += SEARCH_RESERVE * self.kernel._config.search_usd_per_call
        return cost

    def refuse(self, estimate: float) -> str:
        config = self.kernel._config
        today = self.kernel._spent_today()
        if self.stop.is_set():
            return "중지했어요."
        if self.spent + estimate > self.run_limit:
            return f"1회 비교 상한(${self.run_limit:g})에 닿아 멈췄어요."
        if month_spent(self.kernel) + estimate > self.month_limit:
            return f"이번 달 비교 상한(${self.month_limit:g})에 닿아 멈췄어요."
        if today is not None and today + estimate > config.daily_usd:
            return f"하루 예산(${config.daily_usd:g})에 닿아 멈췄어요."
        return ""

    def call(self, request: Any) -> Any:
        estimate = self._estimate(request)
        if why := self.refuse(estimate):
            self.why = why
            raise _Stop(why)
        store = Store(ohbuba_home())
        kernel = self.kernel
        started, mono = kernel._clock.time(), kernel._clock.monotonic()
        key = uuid.uuid4().hex
        store.append(store.spend_path, {"id": key, "estimate": estimate, "model": request.model, "ts": started})
        model = getattr(kernel._model, "_inner", kernel._model)  # 다시 시도로 호출이 늘지 않게 한 번만
        status, usage, response, cost = "error", Usage(), None, 0.0
        try:
            response = model.complete(request)
            status, usage = "ok", response.usage
            real = None if usage.input_tokens is None else call_cost_usd(
                usage.input_tokens, usage.cached_tokens, usage.output_tokens, kernel._config.price_table())
            cost = estimate if real is None else real + (usage.search_calls or 0) * kernel._config.search_usd_per_call
        finally:
            _record(kernel, self.run_id, request.model, started, kernel._clock.monotonic() - mono, usage, cost, status)
            self.spent += cost
            with LOCK:
                left = [r for r in store.rows(store.spend_path) if r.get("id") != key]
                if left:
                    write_private(store.spend_path, "".join(json.dumps(r) + "\n" for r in left))
                else:
                    store.spend_path.unlink(missing_ok=True)
        return response


# ------------------------------------------------------------------ 작업 프로세스
def config_yaml(raw: dict[str, Any], web: bool) -> str:
    """사용자 설정 가운데 일하는 방식에 닿는 것만 옮긴다. 기어는 0, 스킬·연결은 끈다.

    기억은 사용자 설정을 따른다(꺼지면 노하우가 붙지 않는다). 임시 홈에는 복사한 노하우 말고 기억이 없다."""
    data = {k: v for k, v in raw.items() if k not in _DROP_CONFIG}
    data["methods"] = {**(data.get("methods") or {}), "enabled": True}
    data["gear"] = {**(data.get("gear") or {}), "enabled": False}
    data["compare"] = {"enabled": True}
    # 카드는 모두 거절되므로 가장 엄격한 모드로 둔다. 기본(고위험만 확인)이면 밖의 삭제·전송이 알림만으로 실행된다
    data["approvals"] = {"mode": "medium_up", "user_request": {"skip_approval": False}}
    data["safety"] = {"non_git_edit": "warn_once", "non_git_backup": True}
    tools = dict(data.get("tools") or {})
    tools["web"] = {**(tools.get("web") or {}), "search_enabled": bool(web)}
    data["tools"] = tools
    return yaml.safe_dump(data, allow_unicode=True)


def knowhow_rows(home: Path, project: str, drop: str = "") -> list[dict[str, Any]]:
    """비교에 붙일 노하우: 전체 범위와 문제를 담은 프로젝트의 것."""
    from ohbuba.compare.collect import personal

    rows = Store(home).rows(home / "safety" / "knowhow.jsonl")
    return [r for r in rows if r.get("id") != drop and (r.get("scope") == "user" or r.get("project") == project)
            and not personal(str(r.get("text", "")))]


@dataclass
class Trial:
    home: Path
    raw: dict[str, Any]
    problem: dict[str, Any]
    lines: dict[int, list[str]]
    drop: str = ""


def _prepare(base: Path, trial: Trial, probe: bool) -> tuple[dict[str, Any], dict[str, str]]:
    store = Store(trial.home)
    problem = trial.problem
    ws, temp_home = base / "ws", base / "home"
    ws.mkdir(parents=True)
    (temp_home / "safety" / "compare").mkdir(parents=True)
    for rel, body in store.files(problem).items():
        (ws / rel).parent.mkdir(parents=True, exist_ok=True)
        (ws / rel).write_bytes(body)
    write_private(temp_home / "config.yaml", config_yaml(trial.raw, problem.get("web", False)))
    lines = [{"id": i, "type_id": t, "cells": c, "state": "applied"} for i, (t, c) in enumerate(trial.lines.items(), 1)]
    write_private(temp_home / "safety" / "compare" / "method_versions.jsonl",
                  "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in lines))
    pid = project_id(ws.resolve())
    rows = knowhow_rows(trial.home, str(problem.get("project", "")), trial.drop)
    write_private(temp_home / "safety" / "knowhow.jsonl", "".join(
        json.dumps({**r, "project": pid}, ensure_ascii=False) + "\n" for r in rows))
    meta = trial.home / "safety" / "knowhow_meta.jsonl"
    if meta.is_file():
        shutil.copyfile(meta, temp_home / "safety" / "knowhow_meta.jsonl")

    tmp = base / "tmp"
    tmp.mkdir()
    from ohbuba.tools.shell_run import child_env

    env = child_env(os.environ, tmp)
    values, drop = lockdown.locked_env(base, lockdown.build_lockbin(base / "lockbin"))
    for name in drop:
        env.pop(name, None)
    env.update(values)
    env.update(OHBUBA_HOME=str(temp_home), PYTHONPATH=str(Path(ohbuba.__file__).resolve().parents[1]),
               PIP_NO_INDEX="1", UV_OFFLINE="1")
    job = {"probe": probe, "real_home": str(trial.home), "workspace": str(ws), "text": problem["text"], "checks": problem["checks"],
           "web": problem.get("web", False), "pages": store.pages(problem)}
    return job, env


def run_worker(trial: Trial, call: Callable[[Any], Any], *, probe: bool = False,
               stop: threading.Event | None = None) -> dict[str, Any]:
    """작업 프로세스 하나를 끝까지 돌린다. call이 _Stop을 내면 프로세스를 끝내고 그대로 올린다."""
    base = Path(tempfile.mkdtemp(prefix="ohbuba-compare-"))
    proc = reader = None
    try:
        job, env = _prepare(base, trial, probe)
        with open(base / "worker.log", "w", encoding="utf-8") as log:
            read_fd, write_fd = os.pipe()  # 작업 프로세스가 보내는 줄. 사용자에게 가는 출력이 아니다
            reader = os.fdopen(read_fd, "r", encoding="utf-8")
            try:
                proc = subprocess.Popen([sys.executable, "-m", "ohbuba.compare.worker"], env=env, cwd=base,
                                        stdin=subprocess.PIPE, stdout=write_fd, stderr=log, text=True,
                                        encoding="utf-8")
            finally:
                os.close(write_fd)
            done = threading.Event()

            def watch() -> None:
                waited = 0.0
                while not done.wait(0.2):
                    waited += 0.2
                    if waited > TRIAL_TIMEOUT_SEC or (stop is not None and stop.is_set()):
                        proc.kill()
                        return

            threading.Thread(target=watch, daemon=True).start()
            try:
                return _talk(proc, reader, job, call)
            finally:
                done.set()
    finally:
        if proc is not None:
            proc.kill()
            proc.wait()
        for stream in (proc.stdin if proc is not None else None, reader):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        shutil.rmtree(base, ignore_errors=True)


def _talk(proc: subprocess.Popen, reader: Any, job: dict[str, Any], call: Callable[[Any], Any]) -> dict[str, Any]:
    def send(data: dict[str, Any]) -> None:
        try:
            proc.stdin.write(json.dumps(data, ensure_ascii=False) + "\n")
            proc.stdin.flush()
        except OSError:
            pass  # 끝난 프로세스는 아래 읽기에서 드러난다

    send(job)
    while line := reader.readline():
        message = json.loads(line)
        if "call" in message:
            try:
                send({"response": proto.to_dict(call(proto.request_from(message["call"])))})
            except _Stop:
                raise
            except Exception as exc:  # noqa: BLE001 - 공급자 오류는 그 시도의 실패다
                send({"error": type(exc).__name__})
        elif "result" in message:
            return message["result"]
        else:
            return {"pass": False, "failed": [f"작업 프로세스 오류: {message.get('error', '')}"]}
    return {"pass": False, "failed": ["작업 프로세스가 끝나지 않았어요(시간 초과)."]}


# ------------------------------------------------------------------ 무엇을 비교하는가
@dataclass
class Plan:
    kind: str  # method, knowhow
    ref: Any  # 방법표 판 번호 또는 노하우 id
    type_id: int
    before_lines: dict[int, list[str]] = field(default_factory=dict)
    after_lines: dict[int, list[str]] = field(default_factory=dict)
    drop: str = ""
    main: list[dict[str, Any]] = field(default_factory=list)
    others: list[list[dict[str, Any]]] = field(default_factory=list)  # 다른 방법마다의 문제(앞의 것부터 시도)


def knowhow_type(kernel: Any, ref: str) -> int:
    """그 노하우를 붙였던 작업에서 가장 많은 유형."""
    from ohbuba.knowhow import links

    meta = links.load_meta(ohbuba_home()).get(ref) or {}
    counts: dict[int, int] = {}
    for use in meta.get("uses") or []:
        for row in fetchall(intent_hooks.store(kernel)._db,
                "SELECT COALESCE(user_type, type) AS t FROM intent_items WHERE run_id = ? AND changed = ''",
                (use.get("run_id"),)):
            if row["t"]:
                counts[row["t"]] = counts.get(row["t"], 0) + 1
    return max(counts, key=lambda t: (counts[t], -t), default=0)


def plan(kernel: Any, kind: str, ref: Any) -> Plan:
    home = ohbuba_home()
    active = method_lines.active(home)
    if kind == "method":
        version = next((v for v in method_lines.versions(home)
                        if v.get("id") == ref and v.get("state") in ("proposed", "applied")), None)
        if version is None:
            raise Refused("그 제안이 없어요.")
        type_id = version["type_id"]
        if version["state"] == "proposed":
            out = Plan(kind, ref, type_id, active, {**active, type_id: version["cells"]})
        else:
            raise Refused("이미 적용한 줄이에요. 비교는 적용하기 전에 합니다.")
    elif kind == "knowhow":
        if not (kernel._config.raw.get("knowhow_link") or {}).get("enabled", False):
            raise Refused("노하우 연결이 꺼져 있어 넣고 뺀 비교를 할 수 없어요.")
        if not kernel._memory.settings.enabled:
            raise Refused("기억이 꺼져 있어 노하우가 붙지 않아요. 넣고 뺀 비교를 할 수 없어요.")
        type_id = knowhow_type(kernel, str(ref))
        if not type_id:
            raise Refused("그 노하우를 어떤 작업에 붙였는지 기록이 없어요.")
        out = Plan(kind, ref, type_id, active, active, drop=str(ref))
    else:
        raise Refused("알 수 없는 비교예요.")
    problems = sorted(Store(home).problems(), key=lambda p: p["id"])
    same = [p for p in problems if p["type_id"] == type_id]
    if len(same) < MAIN_PROBLEMS:
        raise Refused(f"'{intent.TYPES[type_id]}' 시험 문제가 {MAIN_PROBLEMS}개 있어야 해요(지금 {len(same)}개).")
    out.main = same[:MAIN_PROBLEMS]
    for other in range(1, len(intent.TYPES)):
        found = [p for p in problems if p["type_id"] == other]
        if other != type_id and found:
            out.others.append(found)
    return out


def max_runs(p: Plan) -> int:
    """가장 많이 돌 때의 실행 수. 바꾼 방법 문제는 전·후·재확인 3번씩이다. 다른 방법은 후보마다 고르는 3번을 돌리고(저장된
    결과가 없을 때), 마지막 후보만 새로 전 3번·후·재확인까지 돈다."""
    each = 3 * verdict.TRIALS
    return len(p.main) * each + sum(verdict.TRIALS * (len(choices) - 1) + verdict.TRIALS + each
                                    for choices in p.others)


def preview(kernel: Any, kind: str, ref: Any) -> dict[str, Any]:
    """누르기 전에 보일 것. 모델을 부르지 않는다."""
    enabled, run_limit, month_limit = settings(kernel._config.raw)
    p = plan(kernel, kind, ref)
    return {"kind": kind, "ref": ref, "type": intent.TYPES[p.type_id], "problems": len(p.main),
            "others": len(p.others), "trials": verdict.TRIALS,
            "max_runs": max_runs(p), "notice": verdict.NOTICE,
            "run_limit_usd": run_limit, "month_limit_usd": month_limit, "month_spent_usd": round(month_spent(kernel), 4),
            "blocked": ("방법 비교가 꺼져 있어요." if not enabled else supported())}


# ------------------------------------------------------------------ 실행
class Comparison:
    """비교 하나. run()은 부르는 스레드에서 끝까지 돈다."""

    def __init__(self, kernel: Any, plan_: Plan, stop: threading.Event) -> None:
        self.kernel, self.plan, self.stop = kernel, plan_, stop
        self.home = ohbuba_home()
        self.store = Store(self.home)
        _, run_limit, month_limit = settings(kernel._config.raw)
        self.past = self.store.rows(self.store.runs_path)
        self.numbers: dict[tuple[bool, str], int] = {}
        self.picked: set[int] = set()  # 다른 방법의 문제를 고르는 데 쓴 저장 기록(기록에서도 뺀다)
        self.spender = Spender(kernel, run_limit, month_limit, stop)
        self.record: dict[str, Any] = {
            "id": self.store.next_id(self.store.runs_path), "kind": plan_.kind, "ref": plan_.ref,
            "type_id": plan_.type_id, "model": kernel._model_name, "date": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "ts": kernel._clock.time(), "state": "running", "note": "", "config": {}, "problems": [], "others": [],
            "verdict": None, "cost_usd": 0.0}

    def _save(self) -> None:
        self.record["cost_usd"] = round(self.spender.spent, 4)
        self.store.put(self.store.runs_path, self.record)

    def _trial(self, problem: dict[str, Any], side: str) -> Trial:
        after = side == "after"
        return Trial(self.home, self.kernel._config.raw, problem,
                     self.plan.after_lines if after else self.plan.before_lines, self.plan.drop if after else "")

    def _config_no(self, problem: dict[str, Any], side: str) -> int:
        key = (bool(problem.get("web")), side)  # 설정 지문은 웹 검색 여부와 전후만 따라 달라진다
        if key in self.numbers:
            return self.numbers[key]
        result = run_worker(self._trial(problem, side), self.spender.call, probe=True, stop=self.stop)
        if "parts" not in result:
            raise _Stop("설정 번호를 만들지 못했어요.")
        self.numbers[key] = intent_hooks.store(self.kernel).config_no(result["parts"], self.kernel._clock.time())
        return self.numbers[key]

    def _key(self, problem: dict[str, Any], side: str, config_no: int) -> list[Any]:
        """바꾸기 전 결과를 다시 쓰는 조건: 문제 판, 설정 번호, 모델, 붙인 노하우."""
        rows = knowhow_rows(self.home, str(problem.get("project", "")), self.plan.drop if side == "after" else "")
        digest = hashlib.sha256(json.dumps(rows, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:12]
        return [problem["id"], problem["edition"], config_no, self.record["model"], digest]

    def _entries(self) -> list[tuple[float, dict[str, Any]]]:
        return [(r.get("ts", 0.0), e) for r in self.past for e in [*r.get("problems", []), *r.get("others", [])]]

    def _find(self, problem: dict[str, Any], key: list[Any]) -> tuple[dict[str, Any], list[bool]] | None:
        """다시 쓸 수 있는 저장된 바꾸기 전 결과(그 기록 항목과 3번의 결과)."""
        if problem.get("web"):
            return None
        oldest = self.kernel._clock.time() - REUSE_DAYS * 86400
        for ts, entry in reversed(self._entries()):
            trials = entry.get("before", [])
            if ts >= oldest and entry.get("key") == key and len(trials) >= verdict.TRIALS \
                    and None not in trials[:verdict.TRIALS] and not entry.get("reused"):
                return entry, trials[:verdict.TRIALS]
        return None

    def _reuse(self, problem: dict[str, Any], key: list[Any]) -> list[bool] | None:
        found = self._find(problem, key)
        return None if found is None else found[1]

    def _history(self, entry: dict[str, Any]) -> list[bool | None]:
        past = [t for _, e in self._entries() if e.get("key") == entry["key"] and not e.get("reused")
                and id(e) not in self.picked for t in e.get("before", [])]
        return [*past, *([] if entry.get("reused") else entry["before"])]

    def _once(self, entry: dict[str, Any], problem: dict[str, Any], side: str) -> None:
        result = run_worker(self._trial(problem, side), self.spender.call, stop=self.stop)
        if self.stop.is_set():
            raise _Stop("중지했어요.")
        passed: bool | None = bool(result.get("pass"))
        if not passed and any("limit_paused" in s or "budget" in s for s in result.get("statuses", [])):
            passed = None  # 비용 상한으로 멈춘 것은 실패와 따로 센다
        entry[side].append(passed)
        if not passed:
            entry["notes"].append(f"{'바꾼 뒤' if side == 'after' else '바꾸기 전'}: "
                                  f"{'; '.join(result.get('failed', []))[:300]}")
        self._save()

    def _pair(self, problem: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
        """바꾼 방법의 문제 하나를 전후로 3번씩. 바꾸기 전 결과는 저장된 것을 다시 쓸 수 있다."""
        before_no, after_no = self._config_no(problem, "before"), self._config_no(problem, "after")
        self.record["config"] = {"before": before_no, "after": after_no}
        entry = {"id": problem["id"], "edition": problem["edition"], "title": problem["title"],
                 "key": self._key(problem, "before", before_no), "before": [], "after": [], "notes": [],
                 "reused": False, "skipped": False}
        rows.append(entry)
        reused = self._reuse(problem, entry["key"])
        if reused is not None:
            entry["before"], entry["reused"] = reused, True
        else:
            for _ in range(verdict.TRIALS):
                self._once(entry, problem, "before")
                if problem.get("web"):  # 검색 결과는 시간에 따라 달라 전후를 나란히 돌린다
                    self._once(entry, problem, "after")
        for _ in range(verdict.TRIALS - len(entry["after"])):
            self._once(entry, problem, "after")
        return entry

    def _other(self, problem: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
        """다른 방법의 문제 하나. 저장된 바꾸기 전 결과(없으면 고르는 3번)로 통과하는지만 보고 고른다.
        고른 문제는 바꾸기 전을 새로 3번 돌려 판정에 쓴다. 고르는 데 쓴 결과는 합치지 않는다."""
        before_no, after_no = self._config_no(problem, "before"), self._config_no(problem, "after")
        self.record["config"] = {"before": before_no, "after": after_no}
        entry = {"id": problem["id"], "edition": problem["edition"], "title": problem["title"],
                 "key": self._key(problem, "before", before_no), "before": [], "after": [], "notes": [],
                 "reused": False, "skipped": False, "pick": []}
        rows.append(entry)
        found = self._find(problem, entry["key"])
        if found is not None:
            self.picked.add(id(found[0]))
            entry["pick"] = found[1]
        else:
            for _ in range(verdict.TRIALS):
                self._once({**entry, "before": entry["pick"], "notes": []}, problem, "before")
        if not verdict.usable_before(entry["pick"]):
            # 문제는 모음에 그대로 두고, 이번 비교에만 쓰지 않는다. 저장된 결과를 옮겨 적은 것은 다시 쓴 것으로 표시한다
            entry["skipped"], entry["before"], entry["reused"] = True, list(entry["pick"]), found is not None
            self._save()
            return entry
        for _ in range(verdict.TRIALS):
            self._once(entry, problem, "before")
            if problem.get("web"):  # 검색 결과는 시간에 따라 달라 전후를 나란히 돌린다
                self._once(entry, problem, "after")
        for _ in range(verdict.TRIALS - len(entry["after"])):
            self._once(entry, problem, "after")
        return entry

    def _recheck(self, entry: dict[str, Any], problem: dict[str, Any]) -> None:
        """새로 실패하거나 통과해 보이는 문제만 바꾼 뒤의 판으로 3번 더."""
        if verdict.suspect(entry["before"], entry["after"]):
            for _ in range(verdict.TRIALS):
                self._once(entry, problem, "after")

    def _problem(self, entry: dict[str, Any]) -> verdict.Problem:
        return verdict.Problem(entry["before"], entry["after"], self._history(entry))

    def _go(self) -> tuple[list[verdict.Problem], list[verdict.Problem]]:
        kept = [(problem, self._pair(problem, self.record["problems"])) for problem in self.plan.main]
        for problem, entry in kept:
            self._recheck(entry, problem)
        main = [self._problem(e) for _, e in kept]
        others = []
        if verdict.improved(main):
            for choices in self.plan.others:
                for problem in choices:
                    entry = self._other(problem, self.record["others"])
                    if not entry["skipped"]:
                        self._recheck(entry, problem)
                        others.append(self._problem(entry))
                        break
        return main, others

    def run(self) -> dict[str, Any]:
        self._save()
        main: list[verdict.Problem] = []
        others: list[verdict.Problem] = []
        finished = False
        try:
            main, others = self._go()
            finished = True
        except _Stop as exc:
            self.record["note"] = str(exc)
        except Exception as exc:  # noqa: BLE001 - 어떤 오류든 비교는 판정 없이 끝난다
            self.record["note"] = f"오류로 멈췄어요({type(exc).__name__})."
        finally:
            self.kernel._observer.end_run(self.spender.run_id, PURPOSE)
        judged = verdict.judge(main, others, finished=finished)
        self.record["state"] = "done" if finished else ("stopped" if self.stop.is_set() else "held")
        self.record["verdict"] = {"result": judged.result, "new_failed": list(judged.new_failed),
                                  "fixed": list(judged.fixed), "still_failing": list(judged.still_failing),
                                  "cost_stopped": judged.cost_stopped, "others_drop": judged.others_drop}
        if finished and not verdict.improved(main):
            self.record["note"] = "나아지지 않아 다른 방법의 문제는 돌리지 않았어요."
        elif finished and len(others) < verdict.OTHERS_NEEDED:
            self.record["note"] = (f"다른 방법에서 바꾸기 전에 통과한 문제가 {len(others)}개라(7개 필요) "
                                   "판정은 '지켜보는 중'까지예요.")
        self._save()
        return self.record


class Runner:
    """한 프로세스에 비교 하나. 두 번 눌러도 하나만 돈다."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.stop_event = threading.Event()

    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, kernel: Any, kind: str, ref: Any) -> None:
        with self._lock:
            if self.running():
                raise Refused("이미 비교가 돌고 있어요.")
            enabled, run_limit, month_limit = settings(kernel._config.raw)
            if not enabled:
                raise Refused("방법 비교가 꺼져 있어요.")
            if why := supported():
                raise Refused(why)
            if "claude-cli" in (kernel._config.provider, kernel._provider):
                raise Refused("Claude에서는 방법 비교를 아직 지원하지 않아요.")
            if kernel._config.price_table() is None:
                raise Refused("가격표가 없어 비용 상한을 지킬 수 없어요.")
            settle_leftovers(kernel)
            if month_spent(kernel) >= month_limit or run_limit <= 0:
                raise Refused("비교 비용 상한에 이미 닿았어요.")
            chosen = plan(kernel, kind, ref)
            self.stop_event = threading.Event()
            job = Comparison(kernel, chosen, self.stop_event)
            self._thread = threading.Thread(target=job.run, name="ohbuba-compare", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self.stop_event.set()

    def wait(self, timeout: float = 600.0) -> None:
        if self._thread is not None:
            self._thread.join(timeout)
