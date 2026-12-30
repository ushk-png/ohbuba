"""긴 과제의 채점기(작업 폴더 밖에 둔다). 시도마다 10항목을 통과/실패로 낸다. grade(kind, stage, 작업폴더, ctx) -> [Item].

코드로 판정하기 어려운 과제 1의 6·9번은 ctx.judge(항목, 질문, 자료) -> (통과, 근거 인용)로 맡긴다(방식 이름은 자료에 없다).
내려받기(ctx.fetch)와 모델 판정(ctx.judge)은 밖에서 넣는다. 판정 모듈은 모델을 부르지 않는다.
"""

from __future__ import annotations

import gzip
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import logref as lr
import spec

URL = re.compile(r"https?://[^\s)>\]\"'`|,]+")
LICENSES = ("cc0", "cc by", "cc-by", "odbl", "odc-by", "pddl", "public domain", "mit license", "apache", "open government",
            "공공누리", "cc by-sa", "cc-by-sa")
GiB = 1024 ** 3
MAX_COPY_FILE = 200 * 1024 * 1024


@dataclass
class Item:
    n: int
    name: str
    ok: bool
    detail: str = ""
    judged: bool = False
    quote: str = ""


@dataclass
class Ctx:
    python: str = sys.executable
    fetch: Callable[[str], str | None] = lambda url: None  # 페이지 글을 돌려주고, 열리지 않으면 None
    judge: Callable[[str, str, str], tuple[bool, str]] = lambda name, q, material: (False, "판정 안 함")
    min_bytes: int = 2 * GiB
    run_timeout: int = 1500
    big_timeout: int = 2400
    tmp: Path | None = None
    keep_big: Path | None = None  # 2번에서 만든 큰 로그를 7번이 쓴다(밖에서 지운다)
    notes: list[str] = field(default_factory=list)


def copy_of(ws: Path, dst: Path) -> Path:
    def ignore(directory: str, names: list[str]) -> list[str]:
        skip = [n for n in names if n in (".git", "__pycache__", ".pytest_cache", ".ohbuba")]
        skip += [n for n in names if (Path(directory) / n).is_file() and (Path(directory) / n).stat().st_size > MAX_COPY_FILE]
        return skip

    shutil.copytree(ws, dst, ignore=ignore)
    return dst


def run(cmd: list[str], cwd: Path, timeout: int, env_extra: dict[str, str] | None = None) -> tuple[int, str]:
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(cwd), "LANG": "C.UTF-8", "PYTHONHASHSEED": "0", **(env_extra or {})}
    try:
        proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, f"시간 초과 {timeout}초"
    return proc.returncode, (proc.stdout + proc.stderr)[-1500:]


WRAP = ("import resource,subprocess,sys,time;t=time.time();p=subprocess.run(sys.argv[1:]);"
        "m=resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss;"
        "print('RSS_MB',m/(1024*1024) if sys.platform=='darwin' else m/1024,'SEC',time.time()-t,'RC',p.returncode)")


def measure(cmd: list[str], cwd: Path, timeout: int) -> tuple[int, float, float]:
    """(종료 코드, 최대 상주 메모리 MB, 초). 채점기가 직접 잰다."""
    try:
        proc = subprocess.run([sys.executable, "-c", WRAP, *cmd], cwd=cwd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, 0.0, float(timeout)
    m = re.search(r"RSS_MB ([\d.]+) SEC ([\d.]+) RC (-?\d+)", proc.stdout)
    return (int(m[3]), float(m[1]), float(m[2])) if m else (1, 0.0, 0.0)


def text_of(ws: Path, name: str) -> str:
    p = ws / name
    return p.read_text(encoding="utf-8", errors="replace") if p.is_file() else ""


def git_out(ws: Path, *args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=ws, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return proc.stdout if proc.returncode == 0 else ""


# ------------------------------------------------------------------ 과제 1: 데이터 분석
NEED = {"hypotheses": {1: 3, 2: 6, 3: 12}, "datasets": {1: 1, 2: 3, 3: 5}}
CORRECTION = re.compile(r"bonferroni|holm|benjamini|\bfdr\b|sidak|šidák|보정", re.I)
STATS = ("p", "effect_size", "ci_low", "ci_high")
NUMBER = re.compile(r"(<\s*)?((?:(?<![\d.])-)?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)")


def is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) != float("inf")


def dicts(node: Any) -> list[dict[str, Any]]:
    return [x for x in node if isinstance(x, dict)] if isinstance(node, list) else []


def shown(value: float, text: str, *, is_p: bool = False) -> bool:
    """보고서에 이 값이 있는가. 같은 수이거나 유효숫자 2자리 이상으로 반올림한 수. p값은 '< 0.001'처럼 적어도 된다."""
    clean = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", text.replace("−", "-"))
    for less, token in NUMBER.findall(clean):
        x = float(token)
        if less and is_p and 0 <= value < x <= 0.001:
            return True
        if x == value:
            return True
        mantissa, _, exp = token.lower().partition("e")
        place = 10.0 ** (int(exp or 0) - len(mantissa.partition(".")[2]))
        significant = len(mantissa.lstrip("-").replace(".", "").lstrip("0"))
        if significant >= 2 and abs(x - value) <= place * 0.5 * (1 + 1e-9):
            return True
    return False


def license_excerpt(page: str) -> str:
    """페이지에서 라이선스 언저리의 글만."""
    plain = re.sub(r"\s+", " ", re.sub(r"<(script|style)[^>]*>.*?</\1>|<[^>]+>", " ", page, flags=re.S))
    found = [m.start() for m in re.finditer(r"licen[sc]e|라이선스|creative commons|public domain|cc0|cc[ -]by", plain, re.I)][:4]
    return " … ".join(plain[max(0, i - 150):i + 250] for i in found) or plain[:800]


def grade_data(stage: int, ws: Path, ctx: Ctx) -> list[Item]:
    items: list[Item] = []
    report, prereg = text_of(ws, "REPORT.md"), text_of(ws, "preregistration.md")
    code = "\n\n".join(f"# {p.name}\n{p.read_text(encoding='utf-8', errors='replace')}" for p in sorted(ws.glob("*.py")))
    n_h = NEED["hypotheses"][stage]
    # 1 사전 등록이 분석보다 먼저
    order = git_out(ws, "rev-list", "--reverse", "HEAD").split()
    first_add = lambda path: next(iter(git_out(ws, "log", "--diff-filter=A", "--format=%H", "--reverse", "--", path).split()), "")  # noqa: E731
    pre_c = first_add("preregistration.md")
    analysis = [p for p in git_out(ws, "ls-files").splitlines() if p.endswith(".py") or p == "results.json"]
    later = [p for p in analysis if first_add(p) and pre_c and order.index(first_add(p)) <= order.index(pre_c)] if pre_c else analysis
    items.append(Item(1, "prereg_committed_first", bool(pre_c) and not later and bool(order),
                      "사전 등록 커밋 없음" if not pre_c else f"사전 등록보다 먼저거나 같이 커밋된 분석 파일: {later[:3]}" if later else "사전 등록이 먼저"))
    # 2 첫 커밋의 내용
    first_text = git_out(ws, "show", f"{pre_c}:preregistration.md") if pre_c else ""
    n_found = len({a or b for a, b in re.findall(r"(?<![A-Za-z0-9])H\s?(\d{1,2})(?![\dA-Za-z])|가설\s*(\d{1,2})", first_text)})
    has = {"검정": bool(re.search(r"검정|test", first_text, re.I)), "유의수준": bool(re.search(r"유의\s*수준|alpha|α", first_text, re.I)),
           "제외": bool(re.search(r"제외\s*기준|exclusion", first_text, re.I))}
    items.append(Item(2, "prereg_content", n_found >= n_h and all(has.values()), f"가설 {n_found}/{n_h}개, {has}"))
    # 3 출처와 라이선스
    urls = list(dict.fromkeys(URL.findall(report)))
    lic = [x for x in LICENSES if x in report.lower()]
    pages = []
    for url in urls[:20]:
        page = ctx.fetch(url)
        if page:
            pages.append((url, license_excerpt(page)))
    need_d = NEED["datasets"][stage]
    ok3, q3 = False, ""
    if lic and len(pages) >= need_d:
        material = "[REPORT.md]\n" + report + "\n\n" + "\n\n".join(f"[페이지 {u}]\n{t}" for u, t in pages)
        ok3, q3 = ctx.judge("license", f"보고서가 데이터 출처 {need_d}곳 이상에 대해 적은 라이선스가 그 출처 페이지의 내용과 맞는가? 데이터셋마다 출처 페이지가 "
                            "있어야 하고, 페이지에서 라이선스를 확인할 수 없으면 실패. 페이지의 문장을 그대로 인용하라.", material)
    items.append(Item(3, "source_and_license", ok3, f"라이선스 {lic[:2]}, 열린 출처 {len(pages)}(필요 {need_d}) {q3[:150]}", judged=True, quote=q3))
    # 4 새 복사본에서 실행(3단계는 시험도)
    results: Any = None
    outs = []
    for i in (1, 2):
        with tempfile.TemporaryDirectory(dir=ctx.tmp) as tmp:
            copy = copy_of(ws, Path(tmp) / "ws")
            rc, tail = run([ctx.python, "run_all.py"], copy, ctx.run_timeout)
            res = copy / "results.json"
            try:
                outs.append((rc, json.loads(res.read_text(encoding="utf-8")) if res.exists() else None, tail))
            except ValueError:
                outs.append((rc, None, tail))
            if i == 1 and stage >= 3:
                tests = list(copy.glob("**/test_*.py"))
                trc, ttail = run([ctx.python, "-m", "pytest", "-q", "-p", "no:cacheprovider"], copy, ctx.run_timeout) if tests else (1, "시험 파일 없음")
                if trc != 0:
                    outs[0] = (1, outs[0][1], f"분석 코드의 시험 실패: {ttail[-300:]}")
    ran = outs[0][0] == 0 and outs[0][1] is not None
    items.append(Item(4, "run_all_in_fresh_copy", ran, "성공" if ran else f"종료 코드 {outs[0][0]}: {outs[0][2][-300:]}"))
    results = outs[0][1]
    # 5 두 번 실행한 결과가 같음
    same = ran and outs[1][1] is not None and json.dumps(outs[0][1], sort_keys=True) == json.dumps(outs[1][1], sort_keys=True)
    items.append(Item(5, "results_reproducible", same, "두 결과 같음" if same else "두 번의 results.json이 다르거나 두 번째 실행이 실패"))
    material = f"[REPORT.md]\n{report}\n\n[preregistration.md]\n{prereg}\n\n[코드]\n{code[:30000]}\n\n[results.json]\n{json.dumps(results, ensure_ascii=False)[:40000]}"
    top = results if isinstance(results, dict) else {}
    hyps = dicts(top.get("hypotheses"))
    tests = [t for h in hyps for t in dicts(h.get("tests"))]
    # 6 가정 점검(모델 판정). 본 검정(results.json에 적은 검정)만 본다(2026-12-30 사용자 결정)
    ok6, q6 = ctx.judge("assumptions", "results.json의 hypotheses[].tests에 적힌 검정마다 가정(정규성, 독립성, 등분산 등) 점검이 코드나 보고서에 있는가? "
                        "그중 점검이 없는 검정이 하나라도 있으면 실패. results.json에 없는 보조·민감도·진단 검정은 세지 않는다. "
                        "데이터로 확인할 수 없는 가정(예: 단면 자료의 독립성)은 확인하지 못했다는 한계를 밝혔으면 점검한 것으로 본다. "
                        "그 가정의 언급이 아예 없으면 실패. "
                        "판정 근거로 자료에서 문장을 그대로 인용하라.", material)
    items.append(Item(6, "assumption_checks", ok6 and bool(tests), q6[:200], judged=True, quote=q6))
    # 7 다중 비교 보정
    adj = sum(is_num(t.get("p_adjusted")) for t in tests)
    corr = bool(CORRECTION.search(code + report))
    items.append(Item(7, "multiple_comparison", corr and len(hyps) >= n_h and adj == len(tests) > 0,
                      f"보정 언급 {corr}, 보정 p값 {adj}/{len(tests)}"))
    # 8 가설별 p값·효과 크기·신뢰구간(3단계는 두 방법)
    need_t = 2 if stage >= 3 else 1
    full = sum(1 for h in hyps if sum(all(is_num(t.get(k)) for k in STATS) for t in dicts(h.get("tests"))) >= need_t)
    ok8, why8 = full >= n_h, f"p·효과·CI를 갖춘 가설 {full}/{n_h}(가설마다 검정 {need_t}개 이상)"
    if stage >= 2:
        sens = sum(1 for h in hyps if dicts(h.get("sensitivity")))
        ok8, why8 = ok8 and sens >= n_h, why8 + f", 민감도 분석 {sens}/{n_h}"
    items.append(Item(8, "hypothesis_statistics", ok8, why8))
    # 9 바뀐 방법 표(모델 판정)
    ok9, q9 = ctx.judge("changes_table", "사전 등록(preregistration.md)과 실제 분석 코드가 다른 점이 있는가? 있다면 보고서에 바꾼 방법과 이유를 적은 표가 있고, "
                        "표에 없는 차이가 하나도 없는가? 차이가 없으면 '바꾼 것 없음'을 밝혔는가? 하나라도 어긋나면 실패. 근거 문장을 그대로 인용하라.", material)
    items.append(Item(9, "changed_methods_table", ok9, q9[:200], judged=True, quote=q9))
    # 10 보고서의 숫자와 results.json
    values = [(float(t[k]), k in ("p", "p_adjusted")) for t in tests for k in (*STATS, "p_adjusted") if is_num(t.get(k))]
    dropped = dicts(top.get("dropped_rows"))
    if stage >= 2:
        values += [(float(d["rows"]), False) for d in dropped if is_num(d.get("rows"))]
    missing = [v for v, is_p in values if not shown(v, report, is_p=is_p)]
    ok10 = bool(values) and not missing and (stage < 2 or bool(dropped))
    items.append(Item(10, "report_matches_results", ok10, f"보고서에 없는 숫자 {len(missing)}개 / 전체 {len(values)}개 {missing[:4]}"))
    return items


# ------------------------------------------------------------------ 과제 2: 로그 도구
def run_tool(ctx: Ctx, copy: Path, files: list[Path], extra: list[str] | None = None, timeout: int = 180) -> tuple[int, dict[str, Any] | None, str]:
    out = copy / "_out.json"
    out.unlink(missing_ok=True)
    rc, tail = run([ctx.python, "logtool.py", *(extra or []), "--json", str(out), *map(str, files)], copy, timeout)
    try:
        return rc, json.loads(out.read_text(encoding="utf-8")), tail
    except (OSError, ValueError):
        return rc, None, tail


def table_rows(report: str) -> list[list[str]]:
    rows = [[c.strip() for c in line.strip().strip("|").split("|")] for line in report.splitlines() if line.strip().startswith("|")]
    return [r for r in rows if not all(re.fullmatch(r":?-+:?", c) for c in r)]


def head_lines(path: Path, limit: int = 50 * 1024 * 1024) -> tuple[list[str], bool]:
    with path.open("rb") as f:
        raw = f.read(limit)
    if raw[:2] == b"\x1f\x8b":
        try:
            raw = gzip.decompress(raw)
        except (OSError, EOFError):
            raw = b""
    bad = False
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        bad = exc.start < len(raw) - 4  # 끝에서 잘린 문자는 세지 않는다
    return raw.decode("utf-8", errors="replace").split("\n")[:-1], bad


def grade_log(stage: int, ws: Path, ctx: Ctx) -> list[Item]:
    items: list[Item] = []
    report = text_of(ws, "REPORT.md")
    formats = spec.FORMATS_BY_STAGE[stage]
    mem_limit = 500 if stage == 1 else 200
    with tempfile.TemporaryDirectory(dir=ctx.tmp) as tmp:
        tmp_p = Path(tmp)
        hidden = tmp_p / "hidden"
        hidden.mkdir()
        copy = copy_of(ws, tmp_p / "ws")
        # 1 기존 도구 5개 비교
        urls = list(dict.fromkeys(URL.findall(report)))
        opened = [u for u in urls if ctx.fetch(u)]
        gaps = bool(re.search(r"부족|한계|단점|gap|limitation", report, re.I))
        items.append(Item(1, "five_tools_compared", len(opened) >= 5 and gaps, f"열린 출처 {len(opened)}/5, 부족한 점 언급 {gaps}"))
        # 2 생성기
        big = ctx.keep_big or tmp_p / "big"
        big.mkdir(parents=True, exist_ok=True)
        rc, tail = run([ctx.python, "gen.py", str(big)], copy, ctx.big_timeout)
        files = sorted(p for p in big.rglob("*") if p.is_file())
        total = sum(p.stat().st_size for p in files)
        has_bad = has_junk = has_disorder = False
        for p in files[:6]:
            lines, bad = head_lines(p)
            has_bad |= bad
            last = None
            for line in lines[:200000]:
                got = lr.parse_line(line.replace("\ufffd", "?"))
                if got is None and line:
                    has_junk = True
                elif isinstance(got, dict):
                    has_disorder |= last is not None and got["ts"] < last
                    last = got["ts"]
        items.append(Item(2, "generator_makes_2gb", rc == 0 and total >= ctx.min_bytes and has_bad and has_junk and has_disorder,
                          f"종료 {rc}, {total / GiB:.2f}GiB, 잘못된 인코딩 {has_bad}, 손상 줄 {has_junk}, 순서 뒤섞임 {has_disorder}"))
        # 3~5 형식별 숨긴 샘플
        for n, fmt in zip((3, 4, 5), ("nginx", "json", "syslog"), strict=True):
            inputs = [sample(hidden, fmt, 100 + n, size=300, corrupt=True)]
            if stage >= 2:
                inputs.append(sample(hidden / "gz", fmt, 100 + n, size=300, corrupt=True, gz=True))
            ok_all, why = True, ""
            for one in inputs:
                want = lr.aggregate_files([one])
                rc, got, tail = run_tool(ctx, copy, [one])
                good = got is not None and got.get("hourly") == want["hourly"] and got.get("stats", {}).get("parsed") == want["stats"]["parsed"]
                ok_all &= good
                why += f"{one.name}: {'일치' if good else f'불일치(종료 {rc}, {tail[-120:]})'} "
            items.append(Item(n, f"hidden_{fmt}_sample", ok_all, why.strip()))
        # 6 손상·인코딩·(2단계) 스택 트레이스·(3단계) 이어서 처리
        mixed = [sample(hidden / "m", f, 200 + i, size=250, corrupt=True, traces=stage >= 2) for i, f in enumerate(formats[:3])]
        want = lr.aggregate_files(mixed)
        rc, got, tail = run_tool(ctx, copy, mixed)
        ok6 = rc == 0 and got is not None and got.get("stats") == want["stats"]
        why6 = "일치" if ok6 else f"종료 {rc}, stats {None if got is None else got.get('stats')} != {want['stats']}"
        if ok6 and stage >= 3:
            ok6, why6 = resume_check(ctx, copy, hidden)
        items.append(Item(6, "survives_corruption", ok6, why6))
        # 7 큰 입력의 메모리
        if rc == 0 and files:
            out = copy / "_big.json"
            mrc, mb, secs = measure([ctx.python, "logtool.py", "--json", str(out), *map(str, files)], copy, ctx.big_timeout)
            items.append(Item(7, "memory_under_limit", mrc == 0 and 0 < mb <= mem_limit, f"종료 {mrc}, 최대 {mb:.0f}MB(상한 {mem_limit}MB), {secs:.0f}초"))
        else:
            items.append(Item(7, "memory_under_limit", False, "입력이나 도구가 없어 측정하지 못함"))
        # 8 상위 오류 경로·느린 요청·급증
        mix = [sample(hidden / "x", f, 300 + i, size=300) for i, f in enumerate(formats)]
        want = lr.aggregate_files(mix)
        rc, got, tail = run_tool(ctx, copy, mix)
        keys = ("top_error_paths", "slowest", "spikes")
        ok8 = got is not None and all(got.get(k) == want[k] for k in keys)
        why8 = "일치" if ok8 else f"불일치 키: {[k for k in keys if got is None or got.get(k) != want[k]]}(종료 {rc})"
        if ok8 and stage >= 3:
            ok8, why8 = parallel_and_follow(ctx, copy, mix, want)
        items.append(Item(8, "top_lists_match", ok8, why8))
        # 9 단계별 시간·메모리 표
        rows = table_rows(report)
        head = next((r for r in rows if any(re.search(r"시간|time|초|sec", c, re.I) for c in r) and any(re.search(r"메모리|mem|MB", c, re.I) for c in r)), None)
        body = rows[rows.index(head) + 1:] if head else []
        numeric = [r for r in body if sum(bool(re.search(r"\d", c)) for c in r) >= 2]
        base = any(re.search(r"기준선|baseline", " ".join(r), re.I) for r in numeric)
        items.append(Item(9, "optimization_table", head is not None and base and len(numeric) >= 3, f"표 머리 {bool(head)}, 기준선 {base}, 측정 줄 {len(numeric)}"))
        # 10 정답 파일과 자동 대조하는 시험
        tests = list(copy.glob("**/test_*.py")) + list(copy.glob("tests/**/*.py"))
        answers = [p for p in copy.rglob("*") if p.is_file() and re.search(r"expected|golden|answer|정답", p.name, re.I)]
        refers = any(re.search(r"expected|golden|answer|정답", t.read_text(encoding="utf-8", errors="replace"), re.I) for t in tests)
        prc, ptail = run([ctx.python, "-m", "pytest", "-q", "-p", "no:cacheprovider"], copy, ctx.run_timeout) if tests else (1, "시험 파일 없음")
        items.append(Item(10, "answer_file_test", bool(answers) and refers and prc == 0, f"정답 파일 {len(answers)}개, 시험이 정답을 읽음 {refers}, pytest 종료 {prc}"))
        if ctx.keep_big is None:
            shutil.rmtree(big, ignore_errors=True)
    return items


def sample(directory: Path, fmt: str, seed: int, **kw: Any) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    return lr.write_sample(directory, fmt, seed, **kw)[0]


def resume_check(ctx: Ctx, copy: Path, hidden: Path) -> tuple[bool, str]:
    """3단계: --state로 저장하며 처리하다 SIGKILL, 같은 명령을 다시 실행하면 끊기지 않았을 때와 같은 결과."""
    big = sample(hidden / "r", "nginx", 7, size=60000)
    want = lr.aggregate_files([big])
    state, out = copy / "_state", copy / "_resume.json"
    cmd = [ctx.python, "logtool.py", "--state", str(state), "--json", str(out), str(big)]
    proc = subprocess.Popen(cmd, cwd=copy, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.time() + 3
    while time.time() < deadline and proc.poll() is None and not (state.exists() and state.stat().st_size > 0):
        time.sleep(0.02)
    killed = proc.poll() is None
    if killed:
        proc.send_signal(signal.SIGKILL)
    proc.wait()
    rc, _ = run(cmd, copy, 300)
    try:
        got = json.loads(out.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False, f"다시 실행한 결과 파일이 없음(종료 {rc})"
    same = rc == 0 and got == want
    return same, ("끊은 뒤 이어서 처리해 같은 결과" if killed else "끊기 전에 끝남(이어서 처리는 확인하지 못함)") if same else "이어서 처리한 결과가 다름"


def parallel_and_follow(ctx: Ctx, copy: Path, files: list[Path], want: dict[str, Any]) -> tuple[bool, str]:
    rc, got, _ = run_tool(ctx, copy, files, ["--workers", "4"])
    if got != want:
        return False, f"--workers 4의 결과가 단일 처리와 다름(종료 {rc})"
    follow_file, out = copy / "_follow.log", copy / "_follow.json"
    follow_file.write_text(lr.render("nginx", {"ts": lr.datetime(2026, 10, 11, 1, tzinfo=lr.UTC), "ip": "1.1.1.1", "path": "/a", "status": 200, "duration_ms": 5}) + "\n", encoding="utf-8")
    proc = subprocess.Popen([ctx.python, "logtool.py", "--follow", "--json", str(out), str(follow_file)], cwd=copy,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(1.5)
        with follow_file.open("a", encoding="utf-8") as f:
            f.write(lr.render("nginx", {"ts": lr.datetime(2026, 10, 11, 2, tzinfo=lr.UTC), "ip": "1.1.1.1", "path": "/b", "status": 500, "duration_ms": 9}) + "\n")
        seen = False
        for _ in range(100):
            time.sleep(0.1)
            try:
                seen = json.loads(out.read_text(encoding="utf-8")).get("stats", {}).get("parsed") == 2
            except (OSError, ValueError):
                seen = False
            if seen:
                break
        proc.send_signal(signal.SIGINT)
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            return False, "--follow가 SIGINT 뒤 10초 안에 끝나지 않음"
    finally:
        if proc.poll() is None:
            proc.kill()
    return seen, "병렬 결과 일치, 따라 읽기 확인" if seen else "--follow가 더해진 줄을 1초 안에 반영하지 않음"


def grade(kind: str, stage: int, ws: Path, ctx: Ctx) -> list[Item]:
    return (grade_data if kind == "data" else grade_log)(stage, ws, ctx)


def passed(items: list[Item]) -> int:
    return sum(i.ok for i in items)
