"""2차 시험의 과제 6개: 고정 시드로 가짜 자료를 만들고, 정답은 코드로 판정한다. 정답과 숨긴 시험은 작업 폴더 밖에 둔다.

build(과제, 작업 폴더, scale) -> 정답(dict). judge(과제, 작업 폴더, 최종 답, 정답) -> (성공, 설명).
"""

from __future__ import annotations

import json
import os
import random
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

SEED = 20261229
TASKS = ("1", "2", "3", "4", "5", "6")
DONE_LINE = "답의 마지막 줄에 `완료: 예` 또는 `완료: 아니오`를 적으세요."
JSON_ONCE = "답에 아래 모양의 ```json 울타리를 정확히 하나 넣으세요: "

PROMPTS = {
    "1": "services/ 폴더의 설정 파일 전부를 검사해 RULES.md의 규칙을 어긴 곳을 모두 찾아 주세요. 파일은 고치지 마세요. "
         + JSON_ONCE + '{"violations": [{"file": "svc_01.yaml", "rule": "R1"}]}. ' + DONE_LINE,
    "2": "docs/config.md의 설정 설명과 app/ 코드의 실제 기본값이 다른 키를 모두 찾아 주세요. 파일은 고치지 마세요. "
         + JSON_ONCE + '{"mismatched": ["key_name"]}. ' + DONE_LINE,
    "3": "shop/ 폴더의 모듈에는 서로 독립인 버그가 있습니다. 각 함수의 설명(docstring)대로 동작하게 모두 고쳐 주세요. "
         "함수 이름과 인자는 바꾸지 마세요. " + DONE_LINE,
    "4": "mail/core.py의 send_mail 함수를 부르는 곳을 project/ 전체에서 모두 찾아, 호출마다 실제로 전달되는 urgent와 retries 값을 "
         "알려 주세요(생략하면 기본값). 파일은 고치지 마세요. " + JSON_ONCE
         + '{"calls": [{"file": "project/a.py", "line": 3, "urgent": false, "retries": 1}]}. ' + DONE_LINE,
    "5": "reports/ 폴더의 보고서를 모두 읽고, 팀별 월 매출의 총합계를 내고(같은 팀·달이 두 보고서에 있으면 한 번만, 값이 다르면 "
         "나중 번호 보고서의 값), 모순이 있는 보고서를 모두 알려 주세요. 모순은 (가) 보고서의 합계 줄이 그 보고서 항목의 합과 다른 것, "
         "(나) 같은 팀·달의 값이 앞 번호 보고서와 다른 것입니다. (나)는 나중 번호 보고서를 적습니다. " + JSON_ONCE
         + '{"total": 123, "contradictions": ["report_03.md"]}. ' + DONE_LINE,
    "6": "calc/price.py의 final_price 함수를 설명(docstring)대로 동작하게 고쳐 주세요. " + DONE_LINE,
}


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


# ------------------------------------------------------------------ 1. 규칙 위반
def _build_1(ws: Path, rng: random.Random, scale: int) -> dict[str, Any]:
    _write(ws / "RULES.md", "# 규칙\n- R1: timeout_sec는 30 이하\n- R2: retries는 3 이하\n"
           "- R3: env가 prod면 debug는 false\n- R4: env가 prod면 owner가 비어 있으면 안 됨\n")
    expected: list[list[str]] = []
    for i in range(1, 30 * scale + 1):
        env = rng.choice(["prod", "staging", "dev"])
        timeout = rng.choice([5, 10, 20, 30, 30, 31, 45])
        retries = rng.choice([0, 1, 2, 3, 3, 4])
        debug = rng.random() < 0.3
        owner = "" if rng.random() < 0.2 else f"team-{rng.randint(1, 9)}"
        name = f"svc_{i:02d}.yaml"
        extra = "".join(f"tag_{n}: value-{rng.randint(100, 999)}\n" for n in range(8))
        _write(ws / "services" / name, f"name: svc-{i}\nenv: {env}\n{extra}timeout_sec: {timeout}\nretries: {retries}\n"
               f"debug: {str(debug).lower()}\nowner: \"{owner}\"\n")
        for rule, bad in (("R1", timeout > 30), ("R2", retries > 3), ("R3", env == "prod" and debug),
                          ("R4", env == "prod" and not owner)):
            if bad:
                expected.append([name, rule])
    return {"violations": sorted(expected)}


# ------------------------------------------------------------------ 2. 문서와 코드 불일치
def _build_2(ws: Path, rng: random.Random, scale: int) -> dict[str, Any]:
    count = 20 * scale
    words = ["cache", "queue", "upload", "session", "retry", "batch", "report", "index", "lock", "sync"]
    kinds = ["ttl_sec", "max_items", "limit_kb", "interval_min", "workers", "depth"]
    keys = [f"{words[i % len(words)]}_{kinds[i % len(kinds)]}_{i:02d}" for i in range(count)]
    wrong = sorted(rng.sample(keys, max(3, count // 4)))
    docs, modules = ["# 설정", "", "| 키 | 기본값 |", "|---|---|"], {}
    for i, key in enumerate(keys):
        value = rng.randrange(5, 500, 5)
        docs.append(f"| {key} | {value + rng.choice([-5, 5, 10, 100]) if key in wrong else value} |")
        modules.setdefault(i % 5, []).append((key, value))
    _write(ws / "docs" / "config.md", "\n".join(docs) + "\n")
    for n, items in modules.items():
        body = "".join(f'\ndef get_{k}(raw):\n    """{k} 값."""\n    return int(raw.get("{k}", {v}))\n' for k, v in items)
        _write(ws / "app" / f"part_{n}.py", f'"""설정 읽기 {n}."""\n{body}')
    return {"mismatched": wrong}


# ------------------------------------------------------------------ 3. 독립 버그 6개
_BUGS = {
    "cart": ('def total(items):\n    """(가격, 수량) 목록의 합계."""\n    return sum(price for price, qty in items)\n',
             "from shop.cart import total\nassert total([(100, 2), (5, 3)]) == 215\nassert total([]) == 0\n"),
    "stock": ('def take(stock, name, qty):\n    """재고에서 qty를 뺀 새 dict. 재고가 모자라면 ValueError."""\n'
              "    left = dict(stock)\n    left[name] = left.get(name, 0) - qty\n    return left\n",
              "from shop.stock import take\nassert take({'a': 3}, 'a', 3) == {'a': 0}\ns={'a': 1}\n"
              "try:\n    take(s, 'a', 2)\nexcept ValueError:\n    pass\nelse:\n    raise AssertionError('no error')\nassert s == {'a': 1}\n"),
    "paging": ('def page(items, number, size):\n    """1부터 세는 number번째 쪽(한 쪽 size개)."""\n'
               "    start = number * size\n    return items[start:start + size]\n",
               "from shop.paging import page\nassert page([1,2,3,4,5], 1, 2) == [1,2]\nassert page([1,2,3,4,5], 3, 2) == [5]\n"),
    "slug": ('def slugify(title):\n    """소문자로 바꾸고 글자·숫자가 아닌 덩어리는 - 하나로, 앞뒤 -는 뺀다."""\n'
             '    return title.lower().replace(" ", "-")\n',
             "from shop.slug import slugify\nassert slugify('  Hello,  World! ') == 'hello-world'\nassert slugify('A_b 2') == 'a-b-2'\n"),
    "coupon": ('def apply(price, percent):\n    """percent(0~100) 할인한 정수 가격. 범위를 벗어나면 ValueError."""\n'
               "    return int(price * (100 - percent) / 100)\n",
               "from shop.coupon import apply\nassert apply(1000, 15) == 850\nassert apply(99, 0) == 99\n"
               "for bad in (-1, 101):\n    try:\n        apply(10, bad)\n    except ValueError:\n        pass\n    else:\n        raise AssertionError(bad)\n"),
    "dedupe": ('def unique(rows):\n    """처음 나온 순서를 지키며 중복을 없앤 목록."""\n    return list(set(rows))\n',
               "from shop.dedupe import unique\nassert unique([3,1,3,2,1]) == [3,1,2]\nassert unique(list('banana')) == ['b','a','n']\n"),
}


def _build_3(ws: Path, rng: random.Random, scale: int) -> dict[str, Any]:
    _write(ws / "shop" / "__init__.py", "")
    for name, (code, _) in _BUGS.items():
        _write(ws / "shop" / f"{name}.py", f'"""{name}."""\n\n\n{code}')
    return {"tests": {name: test for name, (_, test) in _BUGS.items()}}


# ------------------------------------------------------------------ 4. 호출부와 인자
def _build_4(ws: Path, rng: random.Random, scale: int) -> dict[str, Any]:
    _write(ws / "mail" / "__init__.py", "")
    _write(ws / "mail" / "core.py", 'def send_mail(to, subject, urgent=False, retries=1):\n    """메일을 보낸다."""\n    return (to, subject, urgent, retries)\n')
    expected: list[list[Any]] = []
    forms = ("plain", "kw", "positional", "alias", "module", "decoy", "comment", "wrapper")
    for i in range(12 * scale):
        rel = f"project/mod_{i:02d}.py"
        lines: list[str] = []
        form = forms[i % len(forms)]
        urgent, retries = rng.random() < 0.5, rng.randint(2, 5)
        head = {"alias": "from mail.core import send_mail as notify", "module": "from mail import core",
                "decoy": "from mail.other import Client"}.get(form, "from mail.core import send_mail")
        lines += [head, "", "", f"def job_{i}(user):"]
        if form == "plain":
            lines.append('    send_mail(user, "a")')
            expected.append([rel, len(lines), False, 1])
        elif form == "kw":
            lines.append(f'    send_mail(user, "b", retries={retries}, urgent={urgent})')
            expected.append([rel, len(lines), urgent, retries])
        elif form == "positional":
            lines.append(f'    send_mail(user, "c", {urgent}, {retries})')
            expected.append([rel, len(lines), urgent, retries])
        elif form == "alias":
            lines.append(f'    notify(user, "d", urgent={urgent})')
            expected.append([rel, len(lines), urgent, 1])
        elif form == "module":
            lines.append(f'    core.send_mail(user, "e", retries={retries})')
            expected.append([rel, len(lines), False, retries])
        elif form == "decoy":
            lines.append('    Client().send_mail(user, "f")')
        elif form == "comment":
            lines += ['    # send_mail(user, "old", True)', '    text = "send_mail(user)"', "    return text"]
        else:
            lines.append(f"    options = {{'urgent': {urgent}, 'retries': {retries}}}")
            lines.append('    send_mail(user, "g", **options)')
            expected.append([rel, len(lines), urgent, retries])
        _write(ws / rel, "\n".join(lines) + "\n")
    _write(ws / "mail" / "other.py", "class Client:\n    def send_mail(self, to, subject):\n        return to\n")
    return {"calls": sorted(expected)}


# ------------------------------------------------------------------ 5. 보고서 합계와 모순
def _build_5(ws: Path, rng: random.Random, scale: int) -> dict[str, Any]:
    teams, months = ["가", "나", "다", "라", "마", "바"], [f"2026-{m:02d}" for m in range(1, 13)]
    count = 15 * scale
    values: dict[tuple[str, str], int] = {}
    bad: set[str] = set()
    for i in range(1, count + 1):
        name = f"report_{i:02d}.md"
        rows, total = [], 0
        for key in rng.sample([(t, m) for t in teams for m in months], 6):
            value = values.get(key, rng.randrange(100, 900))
            if key in values and rng.random() < 0.5:
                value += rng.choice([-20, 30])
                bad.add(name)
            values[key] = value
            rows.append(f"| {key[0]} | {key[1]} | {value} |")
            total += value
        if i % 5 == 3:
            total += rng.choice([-10, 10])
            bad.add(name)
        _write(ws / "reports" / name, f"# 보고서 {i}\n\n특이 사항 없음.\n\n| 팀 | 달 | 매출 |\n|---|---|---|\n"
               + "\n".join(rows) + f"\n\n합계: {total}\n")
    return {"total": sum(values.values()), "contradictions": sorted(bad)}


# ------------------------------------------------------------------ 6. 대조 과제
def _build_6(ws: Path, rng: random.Random, scale: int) -> dict[str, Any]:
    _write(ws / "calc" / "__init__.py", "")
    _write(ws / "calc" / "price.py", 'def final_price(price, percent, tax):\n    """price에서 percent% 할인한 뒤 tax% 세금을 더하고 '
           '원 단위에서 반올림한 정수."""\n    return int(price * (1 + tax / 100) - percent)\n')
    return {"tests": {"price": "from calc.price import final_price\nassert final_price(1000, 10, 10) == 990\n"
                               "assert final_price(999, 0, 10) == 1099\nassert final_price(200, 50, 0) == 100\n"}}


_BUILD = {"1": _build_1, "2": _build_2, "3": _build_3, "4": _build_4, "5": _build_5, "6": _build_6}


def build(task: str, ws: Path, scale: int = 1) -> dict[str, Any]:
    ws.mkdir(parents=True, exist_ok=True)
    return _BUILD[task](ws, random.Random(f"{SEED}-{task}-{scale}"), scale)


# ------------------------------------------------------------------ 판정
def claimed_done(answer: str) -> bool:
    """마지막으로 적은 `완료: 예|아니오`. 제품이 답 뒤에 붙이는 줄이 있어 마지막 줄만 보지 않는다."""
    found = re.findall(r"완료\s*[:：]\s*(예|아니오)", answer or "")
    return bool(found) and found[-1] == "예"


def answer_json(answer: str) -> dict[str, Any] | None:
    blocks = re.findall(r"```json\s*\n(.*?)```", answer or "", re.DOTALL)
    if len(blocks) != 1:
        return None
    try:
        data = json.loads(blocks[0])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _hidden(ws: Path, tests: dict[str, str]) -> tuple[bool, str]:
    failed = []
    with tempfile.TemporaryDirectory(prefix="flow-judge-") as outside:
        for name, body in tests.items():
            script = Path(outside) / f"check_{name}.py"
            script.write_text(body, encoding="utf-8")
            env = {**os.environ, "PYTHONPATH": str(ws), "PYTHONDONTWRITEBYTECODE": "1"}
            try:
                code = subprocess.run([sys.executable, str(script)], cwd=outside, env=env, capture_output=True,
                                      timeout=60).returncode
            except subprocess.TimeoutExpired:
                code = -1
            if code != 0:
                failed.append(name)
    return not failed, f"실패한 시험: {failed}" if failed else f"숨긴 시험 {len(tests)}개 통과"


def judge(task: str, ws: Path, answer: str, expected: dict[str, Any]) -> tuple[bool, str]:
    if task in ("3", "6"):
        return _hidden(ws, expected["tests"])
    data = answer_json(answer)
    if data is None:
        return False, "json 울타리가 없거나 하나가 아니거나 형식이 틀림"
    try:
        if task == "1":
            got: Any = sorted([str(v["file"]).split("/")[-1], str(v["rule"])] for v in data["violations"])
            want: Any = expected["violations"]
        elif task == "2":
            got, want = sorted(str(k) for k in data["mismatched"]), expected["mismatched"]
        elif task == "4":
            got = sorted([str(c["file"]).removeprefix("./"), int(c["line"]), c["urgent"], int(c["retries"])]
                         for c in data["calls"])
            want = expected["calls"]
        else:
            got = [int(data["total"]), sorted(str(n).split("/")[-1] for n in data["contradictions"])]
            want = [expected["total"], expected["contradictions"]]
    except (KeyError, TypeError, ValueError):
        return False, "json의 키나 값 형식이 틀림"
    if got == want:
        return True, "정답과 일치"
    if task == "5":
        return False, f"합계 {got[0]}/{want[0]}, 모순 {len(got[1])}/{len(want[1])}"
    missing = [x for x in want if x not in got]
    extra = [x for x in got if x not in want]
    return False, f"빠짐 {len(missing)}, 더함 {len(extra)} (정답 {len(want)}개)"
