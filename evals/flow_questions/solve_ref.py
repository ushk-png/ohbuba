"""기준 풀이: 만든 자료의 글만 읽어 정답을 다시 계산해 key와 맞춰 본다(생성기 내부 값은 쓰지 않음).

문장 틀을 모두 아는 상태의 풀이라서, 정답 key의 검증용이며 시험 대상에게 주면 안 된다.
"""
from __future__ import annotations

import re
import tempfile
from datetime import date
from pathlib import Path

import make


def num(s: str) -> int:
    return int(s.replace(",", ""))


def kdate(s: str) -> date:
    y, m, d = re.findall(r"\d+", s)
    return date(int(y), int(m), int(d))


D = r"\d{4}년 \d+월 \d+일"


def l1(ws: Path) -> dict:
    out = []
    for p in (ws / "claims").glob("*.md"):
        t = p.read_text(encoding="utf-8").replace("\n", " ")
        kind = re.search(r"의 (식대|택시|물품|행사) 지출 건", t)[1]
        paid = num(re.search(r"(?:실제 카드 결제액은|최종적으로|결제한 금액은|카드 명세에) ([\d,]+)원", t)[1])
        if kind == "식대":
            n = int(re.search(r"(?:앉은 사람은|서명은|함께 식사한 인원은) (\d+)명", t)[1])
            if paid / n > 30000:
                out.append([p.stem, "R1"])
        if kind == "택시":
            hour = int(re.search(r"(?:탑승 시각은 |호출 기록을 보면 )(\d+)시", t)[1])
            if hour < 22 and not re.search("고객사 사무실로 가는 길|거래처 방문 일정에 맞춰", t):
                out.append([p.stem, "R4"])
        if paid >= 500000 and re.search("결재 문서는 만들지 않았다|이틀 뒤에 전자결재|답장은 그다음 날", t):
            out.append([p.stem, "R2"])
        if re.search("양식만 내려받아|아직 내지 않았다|첨부란은 비어", t):
            out.append([p.stem, "R3"])
    return {"violations": sorted(out)}


def l2(ws: Path) -> dict:
    labels = {v[0]: k for k, v in make.TOPICS.items()}
    base = {}
    for label, value in re.findall(r"^- (.+): ([\d,]+)", (ws / "RULES_BASE.md").read_text(encoding="utf-8"), re.M):
        base[labels[label]] = num(value)
    changes: dict[tuple[str, date], list] = {}
    later = []
    for p in (ws / "notices").glob("*.md"):
        t = p.read_text(encoding="utf-8").replace("\n", " ")
        announced = kdate(re.search(rf"공지일: ({D})", t)[1])
        for label, key in labels.items():
            got = re.search(re.escape(label) + r" 기준(?:을|은) ([\d,]+)\S*(?: 변경하기로 확정|입니다)", t)
            if got:
                changes[key, announced] = [kdate(re.search(rf"시행일은 ({D})", t)[1]), num(got[1])]
            got = re.search(rf"({D})에 알린 " + re.escape(label) + r" 변경은", t)
            if got:
                later.append((key, kdate(got[1]), t))
    for key, announced, t in later:
        if "취소합니다" in t:
            del changes[key, announced]
        else:
            changes[key, announced][0] = kdate(re.search(rf"새 시행일은 ({D})", t)[1])
    bad = []
    rows = re.findall(r"\| (Q\d+) \| (\S+) \| (.+?) \| ([\d,]+)", (ws / "requests.md").read_text(encoding="utf-8"))
    for rid, when, label, value in rows:
        key = labels[label]
        live = [(eff, v) for (k, _), (eff, v) in changes.items() if k == key and eff <= date.fromisoformat(when)]
        limit = max(live)[1] if live else base[key]
        if (num(value) < limit) if key in ("notice", "laptop") else (num(value) > limit):
            bad.append(rid)
    return {"violations": sorted(bad)}


def l3(ws: Path) -> dict:
    items, titles = {}, {}
    who = "|".join(make.NAMES)
    for p in sorted((ws / "minutes").glob("*.md")):
        t = p.read_text(encoding="utf-8").replace("\n", " ")
        for title, code, owner, due in re.findall(rf"새 일 '([^']+)'\(관리 번호 (T\d+)\)은 ({who}) 담당으로 정했고 기한은 ({D})", t):
            items[code] = [owner, kdate(due), True]
            titles[title] = code
        for sentence in re.split(r"(?<=\.)\s+", t):
            codes = re.findall(r"T\d{3}", sentence) or [c for title, c in titles.items() if title + " 건" in sentence or f"'{title}' 건" in sentence]
            if not codes or sentence.startswith("새 일"):
                continue
            item = items[codes[0]]
            if got := re.search(rf"이제부터 ({who})[이가] 맡는다|담당을 ({who})(?:으로|로) 넘기기로", sentence):
                item[0] = got[1] or got[2]
            elif got := re.search(rf"기한을 ({D})로 늦춘다", sentence):
                item[1] = kdate(got[1])
            elif re.search("끝난 것으로 처리|목록에서 내린다|진행하지 않기로|필요가 없어져", sentence):
                item[2] = False
    return {"open": sorted([c, o, d.isoformat()] for c, (o, d, is_open) in items.items() if is_open)}


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        for task, solve in (("L1", l1), ("L2", l2), ("L3", l3)):
            for scale in (1, 3):
                ws = Path(tmp) / f"{task}_{scale}"
                key = make.build(task, ws, scale)
                got = solve(ws)
                a, b = got[next(iter(got))], key[next(iter(key))]
                extra = [x for x in a if x not in b]
                missing = [x for x in b if x not in a]
                print(task, scale, "일치" if got == key else f"불일치 빠짐{len(missing)} 더함{len(extra)} {missing[:3]} {extra[:3]}")
