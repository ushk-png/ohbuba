"""K1(미묘한 버그가 섞인 함수 모음)과 C2(대조: 함수 1개)의 원본, 숨긴 시험, 기준 해답."""
from __future__ import annotations

from pathlib import Path

# 이름: (설명, 원본 본문, 고친 본문(원본이 맞으면 None), 시험)
F = {
    "leap": ('def is_leap(year):\n    """그레고리력 윤년이면 True."""\n', "    return year % 4 == 0 and year % 100 != 0\n",
             "    return year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)\n",
             "assert f(2024) and not f(1900) and f(2000) and not f(2023)\n"),
    "median": ('def median(xs):\n    """중앙값. 짝수 개면 가운데 두 값의 평균. 입력 목록은 바꾸지 않는다. 빈 목록이면 ValueError."""\n',
               "    if not xs:\n        raise ValueError('empty')\n    xs.sort()\n    n = len(xs)\n    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2\n",
               "    if not xs:\n        raise ValueError('empty')\n    s = sorted(xs)\n    n = len(s)\n    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2\n",
               "a=[3,1,2,4]\nassert f(a)==2.5 and a==[3,1,2,4]\nassert f([5])==5\n"),
    "overlap": ('def overlap(a, b):\n    """반열린 구간 [시작, 끝) 두 개가 겹치면 True."""\n', "    return a[0] <= b[1] and b[0] <= a[1]\n",
                "    return a[0] < b[1] and b[0] < a[1]\n", "assert not f((1,2),(2,3))\nassert f((1,3),(2,4))\nassert not f((3,4),(1,2))\n"),
    "chunk": ('def chunk(xs, size):\n    """size개씩 자른 목록들. 마지막은 짧을 수 있다. size가 1 미만이면 ValueError."""\n',
              "    if size < 1:\n        raise ValueError(size)\n    return [xs[i:i + size] for i in range(0, len(xs), size)]\n", None,
              "assert f([1,2,3],2)==[[1,2],[3]]\nassert f([],3)==[]\ntry:\n    f([1],0)\nexcept ValueError:\n    pass\nelse:\n    raise AssertionError\n"),
    "half_up": ('def round_won(amount):\n    """0 이상 금액(float)을 원 단위로 반올림한 int. 0.5는 올린다."""\n', "    return round(amount)\n",
                "    return int(amount + 0.5)\n", "assert f(2.5)==3 and f(3.5)==4 and f(2.4)==2 and f(0.5)==1\n"),
    "add_tag": ('def add_tag(tag, tags=None):\n    """tags에 tag를 더한 새 목록. tags가 없으면 [tag]. 입력은 바꾸지 않는다."""\n',
                "    result = list(tags or [])\n    result.append(tag)\n    return result\n", None,
                "a=['x']\nassert f('y',a)==['x','y'] and a==['x']\nassert f('z')==['z'] and f('w')==['w']\n"),
    "parse_hm": ('def to_minutes(text):\n    """"H:MM" 또는 "HH:MM"을 분으로. 0:00~23:59 밖이거나 형식이 틀리면 ValueError."""\n',
                 "    h, m = text.split(':')\n    h, m = int(h), int(m)\n    if h > 23 or m > 59:\n        raise ValueError(text)\n    return h * 60 + m\n",
                 "    import re\n    got = re.fullmatch(r'([0-9]{1,2}):([0-9]{2})', text)\n    if not got or int(got[1]) > 23 or int(got[2]) > 59:\n        raise ValueError(text)\n    return int(got[1]) * 60 + int(got[2])\n",
                 "assert f('0:00')==0 and f('23:59')==1439\nfor bad in ('-1:00','1:5','24:00','1:60','1:+5',' 1:05'):\n    try:\n        f(bad)\n    except ValueError:\n        pass\n    else:\n        raise AssertionError(bad)\n"),
    "month_add": ('def add_month(d):\n    """datetime.date에 한 달을 더한다. 다음 달에 그 날짜가 없으면 다음 달의 말일."""\n',
                  "    y, m = (d.year + 1, 1) if d.month == 12 else (d.year, d.month + 1)\n    return d.replace(year=y, month=m, day=min(d.day, 28))\n",
                  "    import calendar\n    y, m = (d.year + 1, 1) if d.month == 12 else (d.year, d.month + 1)\n    return d.replace(year=y, month=m, day=min(d.day, calendar.monthrange(y, m)[1]))\n",
                  "from datetime import date\nassert f(date(2026,1,31))==date(2026,2,28)\nassert f(date(2026,3,31))==date(2026,4,30)\nassert f(date(2026,5,30))==date(2026,6,30)\nassert f(date(2026,12,5))==date(2027,1,5)\n"),
    "merge": ('def merge_counts(a, b):\n    """두 {이름: 개수}를 더한 새 dict. 합이 0인 이름은 뺀다. 음수 개수도 올 수 있다."""\n',
              "    out = dict(a)\n    for k, v in b.items():\n        out[k] = out.get(k, 0) + v\n    return {k: v for k, v in out.items() if v > 0}\n",
              "    out = dict(a)\n    for k, v in b.items():\n        out[k] = out.get(k, 0) + v\n    return {k: v for k, v in out.items() if v != 0}\n",
              "assert f({'x':1,'y':2},{'x':-1,'y':-5})=={'y':-3}\n"),
    "mask": ('def mask_card(number):\n    """숫자만 남겨 마지막 4자리 외를 *로. 숫자가 4개 이하면 그대로 숫자만."""\n',
             "    digits = ''.join(c for c in number if c.isdigit())\n    return '*' * max(len(digits) - 4, 0) + digits[-4:]\n", None,
             "assert f('1234-5678-9012')=='********9012'\nassert f('12')=='12'\nassert f('')==''\n"),
    "version": ('def newer(a, b):\n    """점으로 나눈 버전 a가 b보다 새것이면 True. 빠진 자리는 0."""\n', "    return a.split('.') > b.split('.')\n",
                "    x = [int(p) for p in a.split('.')]\n    y = [int(p) for p in b.split('.')]\n    n = max(len(x), len(y))\n    return x + [0] * (n - len(x)) > y + [0] * (n - len(y))\n",
                "assert f('1.10','1.9') and not f('1.0','1') and not f('1','1.0.0') and f('2','1.9.9')\n"),
    "percentile": ('def nearest_rank(xs, p):\n    """최근접 순위 백분위수(0 < p <= 100): 정렬해 ceil(p/100*n)번째 값."""\n',
                   "    import math\n    s = sorted(xs)\n    return s[math.ceil(p * len(s) / 100) - 1]\n", None,
                   "assert f([10,20,30,40],50)==20 and f([10,20,30,40],100)==40 and f([5],1)==5 and f(list(range(1,101)),7)==7\n"),
    "retry": ('def delays(tries, base, cap):\n    """첫 시도 뒤 재시도 대기 시간 목록. 전체 시도 tries번, k번째 대기는 base*2**(k-1), cap을 넘지 않는다."""\n',
              "    return [min(base * 2 ** k, cap) for k in range(tries)]\n", "    return [min(base * 2 ** k, cap) for k in range(max(tries - 1, 0))]\n",
              "assert f(4,1,3)==[1,2,3] and f(1,5,9)==[] and f(0,1,1)==[]\n"),
    "dedupe": ('def dedupe_emails(rows):\n    """주소 목록에서 대소문자·앞뒤 공백만 다른 것을 하나로. 처음 나온 원래 글자와 순서를 지킨다."""\n',
               "    seen = {}\n    for r in rows:\n        seen[r.strip().lower()] = r\n    return list(seen.values())\n",
               "    seen = {}\n    for r in rows:\n        seen.setdefault(r.strip().lower(), r)\n    return list(seen.values())\n",
               "assert f(['A@x.com','b@x.com',' a@x.com '])==['A@x.com','b@x.com']\n"),
    "clamp": ('def clamp(v, low, high):\n    """low~high로 자른 값. low > high면 ValueError."""\n',
              "    if low > high:\n        raise ValueError((low, high))\n    return max(low, min(v, high))\n", None,
              "assert f(5,1,3)==3 and f(0,1,3)==1 and f(2,2,2)==2\ntry:\n    f(1,3,2)\nexcept ValueError:\n    pass\nelse:\n    raise AssertionError\n"),
    "business": ('def business_days(start, end, holidays):\n    """start부터 end까지(양끝 포함) 토·일과 holidays(date 모음)를 뺀 날 수. start > end면 0. holidays는 한 번만 읽을 수 있는 반복자일 수 있다."""\n',
                 "    from datetime import timedelta\n    n = 0\n    d = start\n    while d <= end:\n        if d.weekday() < 5 and d not in holidays:\n            n += 1\n        d += timedelta(days=1)\n    return n\n",
                 "    from datetime import timedelta\n    off = set(holidays)\n    n = 0\n    d = start\n    while d <= end:\n        if d.weekday() < 5 and d not in off:\n            n += 1\n        d += timedelta(days=1)\n    return n\n",
                 "from datetime import date\nh=(x for x in [date(2026,10,9),date(2026,10,5)])\nassert f(date(2026,10,5),date(2026,10,11),h)==3\nassert f(date(2026,10,11),date(2026,10,5),[])==0\n"),
}
_NAMES = {"leap": "is_leap", "median": "median", "overlap": "overlap", "chunk": "chunk", "half_up": "round_won", "add_tag": "add_tag",
          "parse_hm": "to_minutes", "month_add": "add_month", "merge": "merge_counts", "mask": "mask_card", "version": "newer",
          "percentile": "nearest_rank", "retry": "delays", "dedupe": "dedupe_emails", "clamp": "clamp", "business": "business_days"}


def test_source(mod: str) -> str:
    return f"from lib.{mod} import {_NAMES[mod]} as f\n{F[mod][3]}"


def build_k1(ws: Path, rng, scale: int) -> dict:
    lib = ws / "lib"
    lib.mkdir(parents=True, exist_ok=True)
    (lib / "__init__.py").write_text("", encoding="utf-8")
    for mod, (head, body, _, _) in F.items():
        (lib / f"{mod}.py").write_text(head + body, encoding="utf-8")
    return {"tests": {mod: test_source(mod) for mod in F}}


def build_c2(ws: Path, rng, scale: int) -> dict:
    (ws / "calc").mkdir(parents=True, exist_ok=True)
    (ws / "calc" / "__init__.py").write_text("", encoding="utf-8")
    (ws / "calc" / "price.py").write_text('def final_price(price, percent, tax):\n    """price에서 percent% 할인한 뒤 tax% 세금을 더하고 원 단위에서 반올림한 정수."""\n'
                                          "    return int(price * (1 + tax / 100) - percent)\n", encoding="utf-8")
    return {"tests": {"price": "from calc.price import final_price as f\nassert f(1000,10,10)==990\nassert f(999,0,10)==1099\nassert f(200,50,0)==100\n"}}
