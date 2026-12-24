"""진단 전용(2F-56 후속, 병합하지 않음). `-p diag_plugin`으로만 켠다.

두 속도 시험이 띄우는 node 코드에 벽시계·CPU 시간 기록을 끼워 넣는다. 시험 파일, 한도, 단언은 그대로다.
"""

from __future__ import annotations

import json
import os
import time

import pytest

SEARCH = "test_search_of_200_items_is_fast_enough_in_the_script_engine"
LIST = "test_200_rows_render_fast_in_the_script_engine"

# 노드 쪽 도우미: __mark()는 [벽시계 ms, CPU ms(user+system)]
HELPERS = """const __boot = process.uptime() * 1000, __bootCpu = process.cpuUsage();
function __mark() { var c = process.cpuUsage(); return [Date.now(), (c.user + c.system) / 1000]; }
function __span(a, b) { return { wall: b[0] - a[0], cpu: Math.round((b[1] - a[1]) * 10) / 10 }; }
"""
WRITE = "require('fs').appendFileSync(process.env.DIAG_OUT, JSON.stringify(%s) + '\\n');\n"


def _emit(row: dict) -> None:
    with open(os.environ["DIAG_OUT"], "a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")


def _swap(text: str, old: str, new: str) -> str:
    assert old in text, old  # 원래 코드가 바뀌면 진단을 멈춘다
    return text.replace(old, new, 1)


@pytest.fixture(autouse=True)
def _diag_speed(request, monkeypatch):
    name = getattr(request.node, "originalname", "")
    if name not in (SEARCH, LIST):
        return
    module = request.module
    real = module.run_ui
    stub = real.__globals__["DOM_STUB"]
    load = 'process.argv.slice(2).forEach(function (f) { eval(fs.readFileSync(f, "utf8")); });'
    stub = HELPERS + _swap(stub, load, "var __l0 = __mark();\n" + load + "\nvar __l1 = __mark();")
    monkeypatch.setitem(real.__globals__, "DOM_STUB", stub)
    base = {"src": "node", "test": "search" if name == SEARCH else "list",
            "worker": os.environ.get("PYTEST_XDIST_WORKER", "-")}
    head = f"Object.assign({json.dumps(base)}, "

    def wrapped(code, *a, **kw):
        if name == SEARCH:
            code = _swap(code, "var t = Date.now(); var n = 0;",
                         "var __s0 = __mark(); var t = Date.now(); var n = 0;")
            code = _swap(code, "done({ ms: Date.now() - t, n: n });",
                         "var __ms = Date.now() - t; var __s1 = __mark(); done({ ms: __ms, n: n });\n"
                         + WRITE % (head + "{ boot_ms: Math.round(__boot), ui_load: __span(__l0, __l1), "
                                           "test_ms: __ms, section: __span(__s0, __s1) })"))
        else:
            rows = "var rows = items.map(function (it) { return row(it); });"
            code = _swap(code, rows, "var __r0 = __mark(); " + rows + " var __r1 = __mark();")
            code += ("\nvar __d = __mark();\n"
                     + WRITE % (head + "{ boot_ms: Math.round(__boot), ui_load: __span(__l0, __l1), "
                                       "code_to_rows: __span(__l1, __r0), rows: __span(__r0, __r1), "
                                       "collect_serialize: __span(__r1, __d), "
                                       "process_cpu: __d[1], process_wall: Math.round(process.uptime() * 1000) })"))
        start, cpu = time.perf_counter(), time.process_time()
        try:
            return real(code, *a, **kw)
        finally:
            _emit({"src": "python", "test": base["test"], "worker": base["worker"],
                   "run_ui_wall_ms": round((time.perf_counter() - start) * 1000, 1),
                   "parent_cpu_ms": round((time.process_time() - cpu) * 1000, 1),
                   "workers": os.environ.get("PYTEST_XDIST_WORKER_COUNT", "1"), "cpus": os.cpu_count()})

    monkeypatch.setattr(module, "run_ui", wrapped)
