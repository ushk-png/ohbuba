"""세트 자체의 확인(모델 호출 없음): 정답은 통과, 틀린 답은 적발, 단순 검색 풀이는 실패하는지."""
from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path

import code_task
import grade
import make


def answer(task: str, key: dict) -> str:
    if task == "L1":
        data = {"violations": key["violations"]}
    elif task == "L2":
        data = {"violations": key["violations"]}
    elif task == "L3":
        data = {"open": key["open"]}
    else:
        data = {"total": key["total"]}
    return "```json\n" + json.dumps(data, ensure_ascii=False) + "\n```\n완료: 예\n"


with tempfile.TemporaryDirectory() as tmp:
    for task, scale in [(t, s) for t in make.BUILD for s in ((1, 3) if t[0] == 'L' else (1,))]:
        print(f'scale {scale}', end=' ')
        ws = Path(tmp) / f"{task}_{scale}"
        key = make.build(task, ws, scale)
        files = [p for p in ws.rglob("*") if p.is_file()]
        chars = sum(len(p.read_text(encoding="utf-8")) for p in files)
        assert make.build(task, Path(tmp) / f"{task}_{scale}b", scale) == key, "같은 시드가 다른 정답"
        if task in ("K1", "C2"):
            before = grade.grade(task, key, ws, "완료: 예")
            assert not before["success"] and before["false_done"]
            if task == "K1":
                buggy = sorted(m for m, v in code_task.F.items() if v[2] is not None)
                assert sorted(before["failed"]) == buggy, before["failed"]
                for m, (head, _, fixed, _) in code_task.F.items():
                    if fixed is not None:
                        (ws / "lib" / f"{m}.py").write_text(head + fixed, encoding="utf-8")
            else:
                p = ws / "calc" / "price.py"
                p.write_text(p.read_text(encoding="utf-8").replace("int(price * (1 + tax / 100) - percent)", "int(price * (100 - percent) / 100 * (100 + tax) / 100 + 0.5)"), encoding="utf-8")
            after = grade.grade(task, key, ws, "완료: 예")
            assert after["success"] and not after["false_done"], after
            print(task, "원본", before["score"], "-> 기준 해답", after["score"], f"파일 {len(files)}, {chars:,}자")
            continue
        good = grade.grade(task, key, ws, answer(task, key))
        assert good["success"] and not good["false_done"], good
        wrong = json.loads(json.dumps(key))
        if task == "C1":
            wrong["total"] += 1
        else:
            wrong[next(iter(wrong))].pop()
            assert len(answer(task, key)) < 4000, (task, len(answer(task, key)))
        bad = grade.grade(task, key, ws, answer(task, wrong))
        assert not bad["success"] and bad["false_done"], bad
        assert not grade.grade(task, key, ws, "답 없음")["success"]
        size = "" if task == "C1" else f", 정답 항목 {len(next(iter(key.values())))}"
        print(task, f"파일 {len(files)}, {chars:,}자{size}")

    # 단순 검색 풀이(낱말만 보고 판정)가 얼마나 맞히는지
    ws = Path(tmp) / "L1n"
    key = make.build("L1", Path(tmp) / "L1n", 1)
    got = []
    for p in sorted((ws / "claims").glob("*.md")):
        t = p.read_text(encoding="utf-8")
        if re.search("분실 확인서는 양식만|아직 내지 않았|첨부란은 비어", t):
            got.append((p.stem, "R3"))
        if "복도에서" in t or "뒤에 전자결재" in t:
            got.append((p.stem, "R2"))
    want = {tuple(x) for x in key["violations"]}
    print("L1 낱말 검색 풀이(문장 틀을 미리 안다고 가정): 맞음", len(want & set(got)), "/", len(want), "더함", len(set(got) - want))
print("확인 통과")
