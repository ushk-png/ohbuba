"""진단 전용(2F-56 후속, 병합하지 않음): 두 속도 시험의 값을 통과해도 출력한다. 한도·시험·제품 코드는 바꾸지 않는다.

DIAG_OUT 파일에 한 줄씩 JSON으로 덧붙인다. DIAG_PHASE는 표시용 이름(alone | parallel | detail).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time

import pytest

import test_session_list_hints as hints
import test_settings_basic_screen as settings
from test_2f5_ui_polish import DOM_STUB, STATIC_DIR, run_ui

PHASE = os.environ.get("DIAG_PHASE", "?")


def emit(**row) -> None:
    with open(os.environ["DIAG_OUT"], "a", encoding="utf-8") as f:
        f.write(json.dumps({"phase": PHASE, "worker": os.environ.get("PYTEST_XDIST_WORKER", "-"), **row}) + "\n")


def ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 1)


@pytest.mark.parametrize("n", range(8))
def test_settings_value(monkeypatch, n):
    """원래 시험을 그대로 부르고, 시험이 재는 값(out["ms"])만 옮겨 적는다."""
    def spy(code, *a, **kw):
        out, html = run_ui(code, *a, **kw)
        emit(test="search", n=n, measured_ms=out["ms"])
        return out, html

    monkeypatch.setattr(settings, "run_ui", spy)
    settings.test_search_of_200_items_is_fast_enough_in_the_script_engine()


@pytest.mark.parametrize("n", range(8))
def test_list_value(n):
    """원래 시험을 그대로 부르고, 바깥에서 전체 시간을 잰다(시험이 재는 구간과 같다)."""
    start = time.perf_counter()
    passed = False
    try:
        hints.test_200_rows_render_fast_in_the_script_engine()
        passed = True
    finally:
        emit(test="list", n=n, total_ms=ms(start), passed=passed)


def _captured(module, fn) -> str:
    """원래 시험이 만드는 화면 코드를 그대로 가져온다."""
    seen: list[str] = []
    real = module.run_ui

    def spy(code, *a, **kw):
        seen.append(code)
        return real(code, *a, **kw)

    module.run_ui = spy
    try:
        fn()
    finally:
        module.run_ui = real
    return seen[0]


def _node(script: str) -> tuple[subprocess.CompletedProcess, float]:
    node = shutil.which("node")
    start = time.perf_counter()
    out = subprocess.run([node, "-", str(STATIC_DIR / "ui.js")], input=script, capture_output=True, text=True,
                         encoding="utf-8", timeout=120)
    took = ms(start)
    assert out.returncode == 0, out.stderr
    return out, took


def _timed_stub() -> str:
    line = 'process.argv.slice(2).forEach(function (f) { eval(fs.readFileSync(f, "utf8")); });'
    assert line in DOM_STUB
    return "const __boot = process.uptime() * 1000;\n" + DOM_STUB.replace(
        line, "const __l0 = performance.now();\n" + line + "\nconst __load = performance.now() - __l0;")


def test_detail():
    node = shutil.which("node")
    version = subprocess.run([node, "-v"], capture_output=True, text=True).stdout.strip()
    starts = []
    for _ in range(10):
        start = time.perf_counter()
        subprocess.run([node, "-e", "0"], check=True)
        starts.append(ms(start))
    emit(test="node_start", version=version, ms=starts)

    # 검색: 같은 구간을 한 프로세스에서 5번
    code = _captured(settings, settings.test_search_of_200_items_is_fast_enough_in_the_script_engine)
    head, tail = "var t = Date.now(); var n = 0;", "done({ ms: Date.now() - t, n: n });"
    assert head in code and tail in code
    repeated = code.replace(head, "var __all = []; for (var k = 0; k < 5; k++) { var t = performance.now(); var n = 0;")
    repeated = repeated.replace(tail, "__all.push(Math.round((performance.now() - t) * 10) / 10); }\n"
                                      "done({ each: __all, boot: __boot, load: __load });")
    for n in range(3):
        out, total = _node(_timed_stub() + repeated)
        value = json.loads(out.stdout)["value"]
        emit(test="search_repeat", n=n, each_ms=value["each"], boot_ms=round(value["boot"], 1),
             ui_load_ms=round(value["load"], 1), process_ms=total)

    # 목록: 구간별
    items_start = time.perf_counter()
    items = ",".join(f'{{id:"i{n}", title:"대화 {n}", status:"", channels:["web","telegram"], kind:"chat", last_ts:1}}'
                     for n in range(200))
    items_ms = ms(items_start)
    build_start = time.perf_counter()
    seen: list[str] = []
    real = hints.run_ui
    hints.run_ui = lambda code, *a, **kw: (seen.append(code), ([], []))[1]
    try:
        hints._run_rows("[" + items + "]")
    finally:
        hints.run_ui = real
    build_ms = round(items_ms + ms(build_start), 2)
    rows = "var rows = items.map(function (it) { return row(it); });"
    assert rows in seen[0] and "done(rows.map(" in seen[0]
    code = seen[0].replace(rows, "var __each = []; var rows; for (var k = 0; k < 5; k++) { var t = performance.now(); "
                                 "rows = items.map(function (it) { return row(it); }); "
                                 "__each.push(Math.round((performance.now() - t) * 10) / 10); }")
    code = code.replace("done(rows.map(", "var __s = performance.now(); done(rows.map(")
    code += ("\nprocess.stderr.write(JSON.stringify({ boot: __boot, load: __load, each: __each, "
             "serialize: performance.now() - __s }));")
    for n in range(3):
        out, total = _node(_timed_stub() + code)
        inside = json.loads(out.stderr)
        parse_start = time.perf_counter()
        assert len(json.loads(out.stdout)["value"]) == 200
        emit(test="list_detail", n=n, code_build_ms=build_ms, boot_ms=round(inside["boot"], 1),
             ui_load_ms=round(inside["load"], 1), rows_each_ms=inside["each"],
             serialize_ms=round(inside["serialize"], 1), parse_ms=ms(parse_start), process_ms=total)
