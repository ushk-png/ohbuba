"""data/*.json에서 보고서의 표(마크다운)를 만든다. 사용: python make_tables.py > data/tables.md"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

D = Path(__file__).parent / "data"
KEEP, WORSE, WATCH, UNK, HELD = "유지", "나빠짐", "지켜보는 중", "차이 모름", "비교 보류"
ORDER = (KEEP, WORSE, WATCH, UNK, HELD)
PNAME = {"0.5": "0.5", "0.7": "0.7", "0.9": "0.9", "1.0": "1.0", "mixed": "섞임"}


def load(name: str) -> dict:
    return json.loads((D / f"{name}.json").read_text(encoding="utf-8"))


def pct(cell: dict, key: str) -> float:
    return 100 * cell["counts"].get(key, 0) / cell["reps"]


def row(cells: list[str]) -> str:
    return "| " + " | ".join(cells) + " |"


def flag(value: float, bad: bool) -> str:
    return f"**{value:.2f}** ⚠" if bad and value > 5 else f"{value:.2f}"


def t_aa() -> str:
    out = []
    data = load("aa")
    for hist, title in ((9, "바꾸기 전 판의 기록이 쌓여 있음(9번)"), (0, "기록 없음(처음)")):
        out += [f"\n**{title}** (각 {data['reps']}번, %)\n", row(["성공 확률", "문제 수", "늘었다/유지", "나빠졌다", "지켜보는 중", "차이 모름", "비교 보류"]),
                row(["---"] * 7)]
        for c in data["results"]:
            if c["cfg"]["hist"] != hist:
                continue
            worse = pct(c, WORSE)
            out.append(row([PNAME[c["cfg"]["p"]], str(c["cfg"]["n"]), flag(pct(c, KEEP), True), f"{worse:.2f}" + (" ‡" if worse > 5 else ""),
                            f"{pct(c, WATCH):.2f}", f"{pct(c, UNK):.2f}", f"{pct(c, HELD):.2f}"]))
    return "\n".join(out)


def t_aa_worse() -> str:
    data = load("aa")
    out = [row(["성공 확률", "문제 수", "나빠졌다 %", "그중 다른 방법 통과 횟수 5번 이상 줆", "그중 새 실패 2개 이상·비용 중단", "다른 방법을 돌린 %"]), row(["---"] * 6)]
    for c in data["results"]:
        if c["cfg"]["hist"] != 9 or c["cfg"]["p"] == "1.0":
            continue
        n = c["notes"]
        out.append(row([PNAME[c["cfg"]["p"]], str(c["cfg"]["n"]), f"{pct(c, WORSE):.2f}",
                        f"{100 * n.get('다른 방법 통과 횟수가 5번 이상 줆', 0) / c['reps']:.2f}",
                        f"{100 * n.get('새 실패 2개 이상 또는 비용 중단', 0) / c['reps']:.2f}",
                        f"{100 * n.get('다른 방법 문제를 돌림', 0) / c['reps']:.2f}"]))
    return "\n".join(out)


def t_diff() -> str:
    data = load("diff")
    out = []
    by = defaultdict(dict)
    for c in data["results"]:
        k = c["cfg"]
        by[(k["hist"], k["p"], k["delta"])][k["n"]] = c
    for hist, title in ((9, "기록이 쌓여 있음"), (0, "기록 없음")):
        out += [f"\n**{title}: 맞게 판정한 %**(올렸으면 '늘었다/유지', 내렸으면 '나빠졌다'). 괄호는 정반대로 판정한 %\n",
                row(["성공 확률", "바뀐 폭", "5문제", "7문제", "16문제", "30문제"]), row(["---"] * 6)]
        for p in ("0.5", "0.7", "0.9", "1.0", "mixed"):
            for delta in (0.1, 0.2, 0.3, -0.1, -0.2, -0.3):
                cells = by.get((hist, p, delta))
                if not cells:
                    continue
                line = [PNAME[p], f"{delta * 100:+.0f}%p"]
                for n in (5, 7, 16, 30):
                    c = cells[n]
                    right, wrong = (KEEP, WORSE) if delta > 0 else (WORSE, KEEP)
                    line.append(f"{pct(c, right):.1f} ({flag(pct(c, wrong), delta < 0)})")
                out.append(row(line))
    return "\n".join(out)


def t_diff_detail() -> str:
    """5문제(제품이 실제로 도는 크기)의 판정 전체 분포."""
    data = load("diff")
    out = [row(["기록", "성공 확률", "바뀐 폭", "늘었다/유지", "나빠졌다", "지켜보는 중", "차이 모름", "비교 보류"]), row(["---"] * 8)]
    for c in data["results"]:
        k = c["cfg"]
        if k["n"] != 5 or k["hist"] != 9:
            continue
        out.append(row(["있음", PNAME[k["p"]], f"{k['delta'] * 100:+.0f}%p", *[f"{pct(c, key):.1f}" for key in ORDER]]))
    return "\n".join(out)


def t_variants() -> str:
    data = load("variants")
    out = []
    by = defaultdict(dict)
    for c in data["results"]:
        k = c["cfg"]
        by[(k["p"], k["delta"])][k["variant"]] = c
    names = ["기본", "재확인 뺌", "재사용 뺌", "다른 방법 7종", "다른 방법 5종", "다른 방법 3종", "다른 방법 0종", "다른 방법 7개 조건 뺌"]
    out += [row(["성공 확률", "바뀐 폭", "변형", "늘었다/유지", "나빠졌다", "지켜보는 중", "차이 모름", "비교 보류", "평균 실행 수"]), row(["---"] * 9)]
    for (p, delta), cells in sorted(by.items(), key=lambda kv: (kv[0][0], -kv[0][1])):
        for name in names:
            c = cells.get(name)
            if not c:
                continue
            mean = sum(int(r) * v for r, v in c["runs"].items()) / c["reps"]
            out.append(row([PNAME[p], f"{delta * 100:+.0f}%p", name, *[f"{pct(c, key):.2f}" for key in ORDER], f"{mean:.1f}"]))
    return "\n".join(out)


def t_pair() -> str:
    data = load("pair")
    out = [row(["성공 확률", "재사용", "첫 비교 '늘었다' %", "둘째 비교 '늘었다' %", "둘 다 %", "독립이면 둘 다 %", "배수"]), row(["---"] * 7)]
    for c in data["results"]:
        n = c["reps"]
        a, b, both = c["first"] / n, c["second"] / n, c["both"] / n
        out.append(row([PNAME[c["cfg"]["p"]], "켬" if c["cfg"]["reuse"] else "뺌", f"{100 * a:.3f}", f"{100 * b:.3f}", f"{100 * both:.3f}",
                        f"{100 * a * b:.4f}", f"{both / (a * b):.1f}" if a * b else "-"]))
    return "\n".join(out)


def runs_stats(cell: dict) -> tuple[float, int, int, int]:
    pairs = sorted((int(k), v) for k, v in cell["runs"].items())
    total = sum(v for _, v in pairs)
    mean = sum(k * v for k, v in pairs) / total
    acc, p95 = 0, 0
    for k, v in pairs:
        acc += v
        if acc >= 0.95 * total:
            p95 = k
            break
    return mean, p95, pairs[-1][0], total


def held_share(cell: dict, per_run: float, cap: float) -> float:
    total = sum(cell["runs"].values())
    over = sum(v for k, v in cell["runs"].items() if int(k) * per_run > cap)
    return 100 * over / total


def t_caps() -> str:
    aa = load("aa")
    out = [row(["문제 수", "미리보기의 실행 수 상한 (문제+다른 방법 7)×9", "관측 평균", "95%", "관측 최대"]), row(["---"] * 5)]
    for n in (5, 7, 16, 30):
        c = next(c for c in aa["results"] if c["cfg"]["n"] == n and c["cfg"]["p"] == "mixed" and c["cfg"]["hist"] == 9)
        mean, p95, mx, _ = runs_stats(c)
        out.append(row([str(n), str((n + 7) * 9), f"{mean:.1f}", str(p95), str(mx)]))
    data = load("cap")
    out += ["", row(["문제 수", "한 번 돌릴 때 비용(가정)", "비교 보류 % (상한 $5)", "나머지 판정 중 '늘었다' %"]), row(["---"] * 4)]
    for c in sorted(data["results"], key=lambda c: (c["cfg"]["n"], c["cfg"]["cost"])):
        k = c["cfg"]
        out.append(row([str(k["n"]), f"${k['cost']:.2f}", f"{pct(c, HELD):.2f}", f"{pct(c, KEEP):.2f}"]))
    return "\n".join(out)


if __name__ == "__main__":
    for title, fn in (("T1", t_aa), ("T1b", t_aa_worse), ("T2", t_diff), ("T2b", t_diff_detail), ("T3", t_variants), ("T3b", t_pair), ("T4", t_caps)):
        try:
            print(f"<!-- {title} -->\n{fn()}\n")
        except FileNotFoundError:
            print(f"<!-- {title}: 데이터 없음 -->\n")
