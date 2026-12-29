"""전후 비교표. before/는 PR #333에서 돌린 결과(수정 전 main 0df7477), after/는 이 PR의 코드로 같은 씨앗으로 다시 돌린 결과.
쓰는 법: python make_tables.py > tables.md"""

from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).parent
KEEP, WORSE, WATCH, UNK, HELD = "유지", "나빠짐", "지켜보는 중", "차이 모름", "비교 보류"
PNAME = {"0.5": "0.5", "0.7": "0.7", "0.9": "0.9", "1.0": "1.0", "mixed": "섞임"}


def load(side: str, name: str) -> dict:
    return json.loads((HERE / side / f"{name}.json").read_text(encoding="utf-8"))


def cells(side: str, name: str) -> dict[str, dict]:
    return {json.dumps(c["cfg"], sort_keys=True): c for c in load(side, name)["results"]}


def pct(cell: dict, key: str) -> float:
    return 100.0 * cell["counts"].get(key, 0) / cell["reps"]


def row(items: list[str]) -> str:
    return "| " + " | ".join(items) + " |"


def mark(value: float, sign: str) -> str:
    return f"{value:.2f}" + (f" {sign}" if value > 5 else "")


def t_aa() -> str:
    before, after = cells("before", "aa"), cells("after", "aa")
    out = [row(["기록", "성공 확률", "문제 수", "늘었다/유지 전→후", "나빠졌다 전→후", "지켜보는 중 전→후", "차이 모름 전→후", "비교 보류 후"]), row(["---"] * 8)]
    for key, b in before.items():
        a = after[key]
        cfg = b["cfg"]
        out.append(row(["있음(9번)" if cfg["hist"] else "없음", PNAME[cfg["p"]], str(cfg["n"]),
                        f"{mark(pct(b, KEEP), '⚠')} → {mark(pct(a, KEEP), '⚠')}",
                        f"{mark(pct(b, WORSE), '‡')} → {mark(pct(a, WORSE), '‡')}",
                        f"{pct(b, WATCH):.2f} → {pct(a, WATCH):.2f}", f"{pct(b, UNK):.2f} → {pct(a, UNK):.2f}",
                        f"{pct(a, HELD):.2f}"]))
    return "\n".join(out)


def t_aa_over5() -> str:
    after = cells("after", "aa")
    over = [c for c in after.values() if pct(c, WORSE) > 5]
    worst = max(after.values(), key=lambda c: pct(c, WORSE))
    keep = max(after.values(), key=lambda c: pct(c, KEEP))
    return (f"수정 후 같은 것끼리 비교 {len(after)}칸 중 '나빠졌다'가 5%를 넘는 칸: {len(over)}개"
            f"(최대 {pct(worst, WORSE):.2f}%, 조건 {worst['cfg']}). '늘었다/유지' 최대 {pct(keep, KEEP):.2f}%.")


def t_diff() -> str:
    """5문제, 기록 있음. 맞게 판정한 %(괄호는 정반대로 판정한 %), 전 → 후."""
    before, after = cells("before", "diff"), cells("after", "diff")
    out = [row(["성공 확률", "바뀐 폭", "맞게 전 → 후", "정반대 전 → 후", "지켜보는 중 후"]), row(["---"] * 5)]
    for key, b in sorted(before.items(), key=lambda kv: (kv[1]["cfg"]["p"], kv[1]["cfg"]["delta"])):
        cfg = b["cfg"]
        if cfg["n"] != 5 or not cfg["hist"]:
            continue
        a = after[key]
        good, bad = (KEEP, WORSE) if cfg["delta"] > 0 else (WORSE, KEEP)
        out.append(row([PNAME[cfg["p"]], f"{cfg['delta'] * 100:+.0f}%p", f"{pct(b, good):.1f} → {pct(a, good):.1f}",
                        f"{pct(b, bad):.2f} → {pct(a, bad):.2f}", f"{pct(a, WATCH):.1f}"]))
    return "\n".join(out)


def t_diff_n() -> str:
    """문제 수 5~30, 기록 있음, 내렸을 때 '나빠졌다'를 맞히는 % (전 → 후)와 올렸을 때 정반대 판정 %."""
    before, after = cells("before", "diff"), cells("after", "diff")
    out = [row(["성공 확률", "바뀐 폭", "5문제", "7문제", "16문제", "30문제"]), row(["---"] * 6)]
    seen = sorted({(b["cfg"]["p"], b["cfg"]["delta"]) for b in before.values()})
    for p, delta in seen:
        if delta not in (-0.3, 0.3):
            continue
        good, bad = (KEEP, WORSE) if delta > 0 else (WORSE, KEEP)
        items = []
        for n in (5, 7, 16, 30):
            cfg = {"p": p, "n": n, "delta": delta, "hist": 9}
            key = json.dumps(cfg, sort_keys=True)
            if key not in before:
                items.append("-")
                continue
            items.append(f"{pct(before[key], good):.1f} → {pct(after[key], good):.1f} ({pct(before[key], bad):.1f} → {pct(after[key], bad):.1f})")
        out.append(row([PNAME[p], f"{delta * 100:+.0f}%p", *items]))
    return "\n".join(out)


def runs_stats(cell: dict) -> tuple[float, int, int]:
    runs = {int(k): v for k, v in cell["runs"].items()}
    total = sum(runs.values())
    mean = sum(k * v for k, v in runs.items()) / total
    acc, p95 = 0, 0
    for k in sorted(runs):
        acc += runs[k]
        if acc >= 0.95 * total:
            p95 = k
            break
    return mean, p95, max(runs)


def t_runs() -> str:
    before, after = cells("before", "aa"), cells("after", "aa")
    out = [row(["문제 수", "성공 확률", "평균 실행 수 전 → 후", "95% 전 → 후", "최대 전 → 후"]), row(["---"] * 5)]
    for key, b in before.items():
        cfg = b["cfg"]
        if cfg["hist"] != 9 or cfg["p"] != "mixed":
            continue
        mb, pb, xb = runs_stats(b)
        ma, pa, xa = runs_stats(after[key])
        out.append(row([str(cfg["n"]), PNAME[cfg["p"]], f"{mb:.1f} → {ma:.1f}", f"{pb} → {pa}", f"{xb} → {xa}"]))
    return "\n".join(out)


def t_cap() -> str:
    before, after = cells("before", "cap"), cells("after", "cap")
    out = [row(["문제 수", "한 번 돌릴 때 비용(가정)", "비교 보류 % 전 → 후 (상한 $5)"]), row(["---"] * 3)]
    for key, b in sorted(before.items(), key=lambda kv: (kv[1]["cfg"]["n"], kv[1]["cfg"]["cost"])):
        cfg = b["cfg"]
        out.append(row([str(cfg["n"]), f"${cfg['cost']:.2f}", f"{pct(b, HELD):.2f} → {pct(after[key], HELD):.2f}"]))
    return "\n".join(out)


def t_variants() -> str:
    before, after = cells("before", "variants"), cells("after", "variants")
    out = [row(["성공 확률", "바뀐 폭", "변형", "늘었다/유지 전 → 후", "나빠졌다 전 → 후", "지켜보는 중 전 → 후", "평균 실행 수 전 → 후"]), row(["---"] * 7)]
    for key, b in before.items():
        cfg = b["cfg"]
        if cfg["variant"] not in ("기본", "재확인 뺌", "재사용 뺌", "다른 방법 7개 조건 뺌", "다른 방법 3종", "다른 방법 0종"):
            continue
        a = after[key]
        out.append(row([PNAME[cfg["p"]], f"{cfg['delta'] * 100:+.0f}%p", cfg["variant"],
                        f"{pct(b, KEEP):.2f} → {pct(a, KEEP):.2f}", f"{pct(b, WORSE):.2f} → {pct(a, WORSE):.2f}",
                        f"{pct(b, WATCH):.2f} → {pct(a, WATCH):.2f}", f"{runs_stats(b)[0]:.1f} → {runs_stats(a)[0]:.1f}"]))
    return "\n".join(out)


def t_bias() -> str:
    """같은 것끼리 비교(기록 9번, 5문제)에서 고르기 쏠림. 평균 통과 횟수(3번 중). 쏠림이 없으면 전 = 후."""
    before, after = cells("before", "bias"), cells("after", "bias")
    out = [row(["성공 확률", "고른 문제", "전의 평균", "후의 평균", "후 − 전"]), row(["---"] * 5)]
    for key, b in before.items():
        a = after[key]
        cfg = b["cfg"]
        rows = (("바꾼 방법 5문제 전부(수정 후 코드)", a["all"]), ("바꾼 방법에서 바꾸기 전에 통과한 것(수정 후 코드)", a["main_picked"]),
                ("바꾼 방법에서 바꾸기 전에 통과하지 못한 것(수정 후 코드)", a["main_failed"]),
                ("다른 방법(수정 전: 같은 결과로 고르고 판정)", b["others"]), ("다른 방법(수정 후: 새로 돈 결과로 판정)", a["others"]))
        for label, (n, bf, af) in rows:
            out.append(row([PNAME[cfg["p"]], label, f"{bf / n:.3f}", f"{af / n:.3f}", f"{(af - bf) / n:+.3f}"]))
    return "\n".join(out)


def main() -> None:
    parts = [("A/A", t_aa), ("A/A 요약", t_aa_over5), ("진짜 차이(5문제)", t_diff), ("진짜 차이(문제 수)", t_diff_n),
             ("실행 수", t_runs), ("비용 상한", t_cap), ("변형", t_variants), ("고르기 쏠림", t_bias)]
    for name, fn in parts:
        print(f"<!-- {name} -->\n{fn()}\n")


if __name__ == "__main__":
    main()
