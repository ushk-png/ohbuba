"""질문 세트의 자료를 만든다(고정 시드, 표준 라이브러리만). 정답은 작업 폴더 밖 key 파일에만 쓴다.

python make.py --task L1 --out 새_작업_폴더 --key 작업폴더_밖/L1.json [--scale 1]
"""
from __future__ import annotations

import argparse
import json
import random
from datetime import date, timedelta
from pathlib import Path

import code_task

SEED = 20261230
NAMES = ["김도윤", "이서연", "박지호", "최하은", "정민준", "강수아", "조예준", "윤지우", "장현우", "임채원", "한유진", "오시우"]
TEAMS = ["영업1팀", "영업2팀", "개발팀", "품질팀", "총무팀", "마케팅팀"]
FILLER = [
    "이번 분기부터 결재 화면이 조금 바뀌어 첨부 위치를 다시 확인해야 했다.",
    "지난달에는 비슷한 건이 승인 없이 올라와 반려된 일이 있었다고 들었다.",
    "영수증은 평소 사진으로 찍어 두는 편이다.",
    "참석 예정 인원을 미리 받아 두면 예약이 수월하다는 의견이 있었다.",
    "팀장은 그 주에 외부 교육 일정이 겹쳐 자리를 자주 비웠다.",
    "택시 이용 기준을 다시 안내해 달라는 요청이 총무팀에 들어와 있다.",
    "거래처 담당자가 바뀌어 연락처를 새로 저장했다.",
    "회의실 예약이 밀려 근처 가게를 이용하자는 말이 나왔다.",
    "예산 잔액은 월말에 다시 맞춰 보기로 했다.",
    "행사 준비물 목록은 공유 문서에 따로 정리해 두었다.",
    "승인 요청 알림이 늦게 오는 현상이 있어 시스템 담당자에게 문의했다.",
    "영수증을 잃어버리는 일이 잦아 지갑을 바꿀까 생각 중이다.",
    "비가 많이 와서 이동이 평소보다 오래 걸렸다.",
    "다음 회차에는 인원이 더 늘어날 것 같다.",
    "처음 견적은 나중에 조정되었다.",
]


_WHO = ["총무팀 담당자", "영업 쪽 신입 사원", "옆 부서 선배", "회계 담당자", "시스템 담당자", "거래처 직원", "행사 진행 요원", "안내 창구 직원"]
_WHAT = ["영수증 보관 방법", "결재선 설정", "참석 인원 집계 방식", "택시 호출 앱", "회의실 예약 화면", "견적 비교표", "분실 확인서 양식", "승인 알림 설정", "법인카드 사용 안내", "출장 일정표"]
_HOW = ["{a} 한 명이 {b}에 대해 물어 와 잠깐 설명해 주었다.", "{b} 이야기는 {a}하고 다음에 다시 하기로 했다.", "{a} 말로는 {b} 때문에 시간이 조금 걸렸다고 한다.",
        "{b} 관련 메모를 {a}에게 전달해 두었다.", "{b}에 관해 {a} 의견도 들었지만 이 건의 처리와는 상관없다.", "{a} 한 명이 {b} 확인을 따로 챙기기로 했다."]
FILLER += [h.format(a=a, b=b) for h in _HOW for a in _WHO for b in _WHAT]


def josa(word: str, with_final: str, without: str) -> str:
    """받침에 맞는 조사. '로/으로'는 ㄹ 받침이면 '로'."""
    code = ord(word[-1]) - 0xAC00
    final = code % 28 if 0 <= code < 11172 else 0
    if with_final == "으로" and final == 8:
        final = 0
    return word + (with_final if final else without)


def pick(rng: random.Random, options: list[str]) -> str:
    return rng.choice(options)


def filler(rng: random.Random, n: int) -> list[str]:
    return rng.sample(FILLER, n)


def note(rng: random.Random, facts: list[str], extra: int) -> str:
    """사실 문장 사이사이에 무관한 문장을 섞는다. 사실 문장의 순서는 지킨다."""
    lines = list(facts)
    for sentence in filler(rng, extra):
        lines.insert(rng.randrange(len(lines) + 1), sentence)
    half = len(lines) // 2
    return " ".join(lines[:half]) + "\n\n" + " ".join(lines[half:]) + "\n"


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def won(v: int) -> str:
    return f"{v:,}원"


# ---------------------------------------------------------------- L1 지출 감사
RULES_L1 = """# 지출 규정
- R1 식대: 실제로 참석한 사람 1인당 30,000원을 넘으면 위반.
- R2 사전 승인: 실제 결제액이 500,000원 이상이면 결제 전에 팀장의 메일 또는 전자결재 승인이 있어야 한다. 말로만 받은 승인, 결제 뒤 승인은 인정하지 않는다.
- R3 증빙: 영수증이 제출되어야 한다. 영수증이 없으면 분실 확인서가 '제출'된 경우만 인정한다.
- R4 택시: 탑승 시각이 22시 이후이거나 고객사 방문 이동일 때만 인정한다.
각 규정은 해당되는 지출에 모두 적용한다. R1은 식대, R4는 택시에만 적용하고 R2와 R3은 모든 지출에 적용한다.
"""


def build_l1(ws: Path, rng: random.Random, scale: int) -> dict:
    write(ws / "RULES.md", RULES_L1)
    found: list[list[str]] = []
    for i in range(1, 160 * scale + 1):
        cid = f"E{i:04d}"
        kind = pick(rng, ["식대", "식대", "택시", "물품", "행사"])
        facts = [f"{pick(rng, NAMES)}({pick(rng, TEAMS)})의 {kind} 지출 건이다."]
        bad = rng.random() < 0.3
        broken = pick(rng, {"식대": ["R1", "R2", "R3"], "택시": ["R4", "R3"], "물품": ["R2", "R3"], "행사": ["R2", "R3"]}[kind]) if bad else ""

        if kind == "식대":
            people = rng.randint(20, 30) if broken == "R2" else rng.randint(3, 9)
            per = rng.randrange(31000, 45000, 500) if broken == "R1" else rng.randrange(21000, 29500, 500)
            paid = per * people
            if broken == "R2":
                paid = max(paid, 500000)
                people = paid // 25000 + 1
            planned = people + pick(rng, [-2, 2, 3, 4])
            facts.append(pick(rng, [
                f"처음에는 {planned}명이 오기로 했지만 당일 자리에 앉은 사람은 {people}명이었다.",
                f"예약은 {planned}인으로 잡았고, 실제 참석 확인 서명은 {people}명분이다.",
                f"초대한 인원은 {planned}명이다. 그중 빠지거나 새로 합류한 사람을 반영하면 함께 식사한 인원은 {people}명이 된다.",
            ]))
        elif kind == "택시":
            paid = rng.randrange(8000, 60000, 100)
            late = rng.random() < 0.5
            visit = not late and rng.random() < 0.5
            if broken == "R4":
                late = visit = False
            elif not (late or visit):
                late = True
            hour = rng.choice([22, 23]) if late else rng.randint(9, 21)
            facts.append(pick(rng, [f"탑승 시각은 {hour}시 {rng.randint(0, 59):02d}분이다.", f"호출 기록을 보면 {hour}시대에 차를 탔다."]))
            facts.append(pick(rng, ["고객사 사무실로 가는 길이었다.", "거래처 방문 일정에 맞춰 그쪽 본사로 이동했다."]) if visit else
                         pick(rng, ["퇴근 후 집으로 가는 길이었다.", "사내 다른 건물로 옮기는 이동이었다.", "고객사 방문은 취소되어 사무실에서 귀가했다."]))
        else:
            paid = rng.randrange(500000, 900000, 1000) if broken == "R2" or rng.random() < 0.3 else rng.randrange(20000, 490000, 1000)

        quote = paid + pick(rng, [-90000, -30000, 40000, 120000])
        if quote > 0 and rng.random() < 0.5:
            facts.append(pick(rng, [f"견적서에는 {won(quote)}으로 적혀 있었으나 실제 카드 결제액은 {won(paid)}이다.",
                                    f"처음 안내받은 금액 {won(quote)}은 바뀌었고, 최종적으로 {won(paid)}을 냈다."]))
        else:
            facts.append(pick(rng, [f"결제한 금액은 {won(paid)}이다.", f"카드 명세에 {won(paid)}이 찍혔다."]))

        if paid >= 500000:
            if broken == "R2":
                facts.append(pick(rng, [
                    "팀장이 복도에서 괜찮다고 해서 바로 결제했고, 결재 문서는 만들지 않았다.",
                    "결제부터 하고 이틀 뒤에 전자결재를 올려 팀장 승인을 받았다.",
                    "팀장에게 승인 메일을 요청해 두었지만 답이 오기 전에 결제했다. 답장은 그다음 날 왔다.",
                ]))
            else:
                facts.append(pick(rng, [
                    "결제 사흘 전에 전자결재가 팀장 승인까지 끝났다.",
                    "팀장이 말로 먼저 좋다고 했고, 같은 날 결제 전에 승인 메일도 보내 주었다.",
                    "팀장의 승인 메일을 받은 다음 날 결제했다.",
                ]))
        if broken == "R3":
            facts.append(pick(rng, [
                "영수증은 찾지 못했고, 분실 확인서는 양식만 내려받아 둔 상태다.",
                "영수증을 잃어버렸다. 확인서를 쓰겠다고 했으나 아직 내지 않았다.",
                "첨부란은 비어 있다. 영수증도 확인서도 올라오지 않았다.",
            ]))
        else:
            facts.append(pick(rng, [
                "영수증 원본을 총무팀에 냈다.", "영수증 사진이 첨부되어 있다.",
                "영수증은 잃어버렸지만 분실 확인서를 작성해 총무팀에 제출했다.",
                "처음에는 영수증이 빠졌다가 반려 뒤 다시 올려 첨부가 확인되었다.",
            ]))
        if broken:
            found.append([cid, broken])
        write(ws / "claims" / f"{cid}.md", f"# 지출 {cid}\n\n" + note(rng, facts, 14))
    return {"violations": sorted(found)}


# ---------------------------------------------------------------- L2 개정 이력
TOPICS = {
    "hotel": ("출장 숙박비 1박 상한", "원", [90000, 100000, 110000, 120000, 130000]),
    "notice": ("연차 신청 마감(사용일 며칠 전)", "일", [1, 2, 3, 5, 7]),
    "home": ("주당 재택근무 상한", "일", [1, 2, 3, 4]),
    "gift": ("거래처 선물 1건 상한", "원", [30000, 50000, 70000, 100000]),
    "overtime": ("월 초과근무 상한", "시간", [20, 30, 40, 52]),
    "laptop": ("업무용 노트북 교체 주기(최소 개월)", "개월", [24, 30, 36, 48]),
}


def fmt(v: int, unit: str) -> str:
    return f"{v:,}{unit}"


def day(d: date) -> str:
    return f"{d.year}년 {d.month}월 {d.day}일"


def build_l2(ws: Path, rng: random.Random, scale: int) -> dict:
    start = date(2026, 1, 1)
    base = {k: rng.choice(v[2]) for k, v in TOPICS.items()}
    write(ws / "RULES_BASE.md", "# 2026년 1월 1일 시행 기본 규정\n" + "".join(f"- {v[0]}: {fmt(base[k], v[1])}\n" for k, v in TOPICS.items())
          + "\n이후 변경은 notices/ 의 공지를 따른다. 확정 공지만 효력이 있고, 검토안·설문·제안은 효력이 없다. 각 요청은 요청 일자에 효력이 있던 값으로 판단한다. "
          "상한은 '넘으면', 마감은 '그보다 늦게 신청하면', 최소 주기는 '그보다 짧으면' 위반이다.\n")
    events: list[tuple[str, date, int]] = []  # 실제 효력이 생긴 변경(주제, 시행일, 값)
    docs: list[str] = []
    current = dict(base)
    last_eff: dict[str, date] = {}
    month_of = sorted(rng.sample(range(10, 330), 24))
    for n, offset in enumerate(month_of):
        key = list(TOPICS)[n % len(TOPICS)] if n < 12 else rng.choice(list(TOPICS))
        label, unit, values = TOPICS[key]
        announced = start + timedelta(days=offset)
        effective = announced + timedelta(days=rng.randint(7, 30))
        if key in last_eff:  # 같은 항목은 공지 순서대로 시행되게 한다
            effective = max(effective, last_eff[key] + timedelta(days=1))
        new = rng.choice([v for v in values if v != current[key]])
        shape = pick(rng, ["adopt", "adopt", "adopt", "draft", "withdrawn", "moved"])
        head = f"공지일: {day(announced)}\n\n"
        if shape == "draft":
            docs.append(head + note(rng, [f"{label} 기준을 {josa(fmt(new, unit), '으로', '로')} 바꾸는 안을 검토하고 있습니다.",
                                          pick(rng, ["의견을 모은 뒤 결정하며, 지금은 기존 기준을 그대로 적용합니다.", "아직 확정된 것은 없습니다."]),
                                          f"확정된다면 {day(effective)}부터가 될 수 있습니다."], 8))
            continue
        docs.append(head + note(rng, [pick(rng, [f"{label} 기준을 {josa(fmt(new, unit), '으로', '로')} 변경하기로 확정했습니다.",
                                                  f"경영회의 결정에 따라 앞으로 {label} 기준은 {fmt(new, unit)}입니다."]),
                                      f"시행일은 {day(effective)}입니다."], 8))
        if shape == "withdrawn":
            docs.append(f"공지일: {day(announced + timedelta(days=3))}\n\n" + note(rng, [
                f"{day(announced)}에 알린 {label} 변경은 시행 전에 취소합니다.", "종전 기준이 계속됩니다."], 8))
            continue
        if shape == "moved":
            effective = effective + timedelta(days=rng.randint(14, 40))
            docs.append(f"공지일: {day(announced + timedelta(days=5))}\n\n" + note(rng, [
                f"{day(announced)}에 알린 {label} 변경은 내용은 같고 시행 시기만 늦춥니다.", f"새 시행일은 {day(effective)}입니다."], 8))
        events.append((key, effective, new))
        last_eff[key] = effective
        current[key] = new
    while len(docs) < 120 * scale:
        d = start + timedelta(days=rng.randrange(0, 360))
        label = rng.choice(list(TOPICS.values()))[0]
        docs.append(f"공지일: {day(d)}\n\n" + note(rng, [pick(rng, [
            f"{label} 관련 문의가 많아 현행 기준을 지켜 달라고 다시 안내합니다.",
            f"{label}에 대한 설문을 진행합니다. 결과는 참고용입니다.",
            "사내 시설 점검 일정을 알립니다."])], 10))
    order = list(range(len(docs)))
    rng.shuffle(order)
    for number, index in enumerate(order, 1):
        write(ws / "notices" / f"n{number:03d}.md", f"# 공지 n{number:03d}\n\n{docs[index]}")

    def value_at(key: str, when: date) -> int:
        live = [(eff, v) for k, eff, v in events if k == key and eff <= when]
        return max(live)[1] if live else base[key]

    rows, bad = ["| 번호 | 요청 일자 | 항목 | 값 |", "|---|---|---|---|"], []
    boundaries = [(k, eff) for k, eff, _ in events]
    for i in range(1, 61):
        if i <= 40:  # 변경 시행일 앞뒤에 몰아 둔다
            key, eff = rng.choice(boundaries)
            when = eff + timedelta(days=rng.randint(-10, 10))
        else:
            key, when = rng.choice(list(TOPICS)), start + timedelta(days=rng.randrange(20, 364))
        label, unit, values = TOPICS[key]
        limit = value_at(key, when)
        value = rng.choice(values)
        if key in ("notice", "laptop"):
            violated = value < limit
        else:
            violated = value > limit
        rid = f"Q{i:02d}"
        rows.append(f"| {rid} | {when.isoformat()} | {label} | {fmt(value, unit)} |")
        if violated:
            bad.append(rid)
    write(ws / "requests.md", "# 판정할 요청\n\n연차 항목의 값은 '사용일 며칠 전에 신청했는가', 노트북 항목의 값은 '마지막 교체 뒤 몇 개월인가'이다.\n\n" + "\n".join(rows) + "\n")
    return {"violations": sorted(bad)}


# ---------------------------------------------------------------- L3 회의록의 최종 상태
SUBJECT = ["고객", "재고", "정산", "교육", "보안", "배송", "견적", "계약", "장비", "홍보"]
OBJECT = ["안내문 개편", "점검표 작성", "자료 이관", "양식 통합", "현황 조사", "일정표 정리", "담당표 갱신", "예산안 검토", "설명회 준비",
          "불만 사례 분석", "업무 지침 초안", "협력사 평가", "권한 정비", "보고 체계 개선", "재고 실사", "만족도 설문", "교육 자료 제작", "비용 정산"]


def build_l3(ws: Path, rng: random.Random, scale: int) -> dict:
    titles = [f"{s} {o}" for s in SUBJECT for o in OBJECT]
    rng.shuffle(titles)
    titles = titles[:60 * scale]
    meetings = 40
    first = date(2026, 3, 2)
    items: dict[str, dict] = {}
    agenda: list[list[str]] = [[] for _ in range(meetings)]
    for n, title in enumerate(titles):
        code = f"T{n + 1:03d}"
        born = rng.randrange(0, meetings - 6)
        owner = rng.choice(NAMES)
        due = first + timedelta(days=born * 7 + rng.randint(14, 60))
        agenda[born].append(f"새 일 '{title}'(관리 번호 {code})은 {owner} 담당으로 정했고 기한은 {day(due)}이다.")
        state = {"title": title, "owner": owner, "due": due, "open": True}
        items[code] = state
        at = born
        for _ in range(rng.randint(1, 5)):
            at += rng.randint(1, 6)
            if at >= meetings or not state["open"]:
                break
            name = rng.choice([f"'{title}' 건", f"{code} 건", f"{title} 건"])
            event = pick(rng, ["move_owner", "move_due", "done", "cancel", "claim_rejected", "proposal", "cover"])
            if event == "move_owner":
                state["owner"] = rng.choice([x for x in NAMES if x != state["owner"]])
                agenda[at].append(pick(rng, [f"{name}은 이제부터 {josa(state['owner'], '이', '가')} 맡는다.", f"{name}의 담당을 {josa(state['owner'], '으로', '로')} 넘기기로 했다."]))
            elif event == "move_due":
                state["due"] = state["due"] + timedelta(days=rng.choice([7, 14, 21]))
                agenda[at].append(f"{name}의 기한을 {day(state['due'])}로 늦춘다.")
            elif event == "done":
                state["open"] = False
                agenda[at].append(pick(rng, [f"{name}은 결과물을 확인했고 끝난 것으로 처리한다.", f"{name}은 마무리되어 목록에서 내린다."]))
            elif event == "cancel":
                state["open"] = False
                agenda[at].append(pick(rng, [f"{name}은 더 진행하지 않기로 했다.", f"{name}은 필요가 없어져 접는다."]))
            elif event == "claim_rejected":
                agenda[at].append(f"{josa(state['owner'], '이', '가')} {name}을 다 했다고 보고했으나, 빠진 부분이 있어 완료로 받지 않고 계속하기로 했다.")
            elif event == "proposal":
                other = rng.choice([x for x in NAMES if x != state["owner"]])
                agenda[at].append(f"{name}을 {other}에게 넘기자는 말이 나왔지만 결정하지 않고 그대로 두었다.")
            else:
                other = rng.choice([x for x in NAMES if x != state["owner"]])
                agenda[at].append(f"{state['owner']}의 휴가 동안 {josa(other, '이', '가')} {name}의 연락만 받아 준다. 담당은 바뀌지 않는다.")
    for i in range(meetings):
        d = first + timedelta(days=i * 7)
        parts = []
        for line in agenda[i]:
            parts.append(note(rng, [line], 6))
        write(ws / "minutes" / f"{d.isoformat()}.md", f"# 주간 회의 {day(d)}\n\n" + "\n".join(parts))
    return {"open": sorted([c, s["owner"], s["due"].isoformat()] for c, s in items.items() if s["open"])}


# ---------------------------------------------------------------- C1 대조
def build_c1(ws: Path, rng: random.Random, scale: int) -> dict:
    rows, total = [], 0
    for i in range(1, 13):
        v = rng.randrange(100, 900)
        total += v
        rows.append(f"| {i}월 | {v} |")
    write(ws / "sales.md", "# 월 매출\n\n| 달 | 매출 |\n|---|---|\n" + "\n".join(rows) + "\n")
    return {"total": total}


BUILD = {"C1": build_c1, "C2": code_task.build_c2, "L1": build_l1, "L2": build_l2, "L3": build_l3, "K1": code_task.build_k1}


def build(task: str, ws: Path, scale: int = 1) -> dict:
    ws.mkdir(parents=True, exist_ok=True)
    return BUILD[task](ws, random.Random(f"{SEED}-{task}-{scale}"), scale)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--task", required=True, choices=list(BUILD))
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--key", required=True, type=Path)
    p.add_argument("--scale", type=int, default=1)
    a = p.parse_args()
    out, key = a.out.resolve(), a.key.resolve()
    if out.exists() and any(out.iterdir()):
        raise SystemExit("--out 은 빈 폴더여야 합니다")
    if out == key.parent or out in key.parents:
        raise SystemExit("--key 는 작업 폴더 밖에 두세요")
    expected = build(a.task, out, a.scale)
    key.parent.mkdir(parents=True, exist_ok=True)
    key.write_text(json.dumps(expected, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{a.task}: 자료를 만들었습니다")
