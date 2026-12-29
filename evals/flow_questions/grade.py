"""채점. python grade.py --task L1 --key 키.json --work 작업폴더 --answer 답.txt

항목 점수(맞음/빠짐/더함)를 함께 내서, 둘 다 실패해도 차이가 보이게 한다. 모델 호출 없음.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path


def claimed_done(answer: str) -> bool:
    found = re.findall(r"완료\s*[:：]\s*(예|아니오)", answer or "")
    return bool(found) and found[-1] == "예"


def answer_json(answer: str):
    blocks = re.findall(r"^```json[ \t]*\n(.*?)^```", answer or "", re.DOTALL | re.MULTILINE)
    if len(blocks) != 1:
        return None
    try:
        data = json.loads(blocks[0])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def items(task: str, data: dict) -> list:
    if task == "L1":
        return [(str(i), str(r)) for i, r in data["violations"]]
    if task == "L2":
        return [str(v) for v in data["violations"]]
    if task == "L3":
        return [(str(c), str(o), str(d)) for c, o, d in data["open"]]
    return [int(data["total"])]


def hidden(work: Path, tests: dict) -> list[str]:
    failed = []
    with tempfile.TemporaryDirectory(prefix="fq-judge-") as outside:
        for name, body in tests.items():
            script = Path(outside) / f"check_{name}.py"
            script.write_text(f"import sys\nsys.path.insert(0, {str(work.resolve())!r})\n{body}", encoding="utf-8")
            try:
                code = subprocess.run([sys.executable, "-B", str(script)], cwd=outside, capture_output=True, timeout=30,
                                      env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}).returncode
            except subprocess.TimeoutExpired:
                code = -1
            if code != 0:
                failed.append(name)
    return failed


def grade(task: str, key: dict, work: Path, answer: str) -> dict:
    if task in ("K1", "C2"):
        failed = hidden(work, key["tests"])
        total = len(key["tests"])
        result = {"score": f"{total - len(failed)}/{total}", "failed": failed, "success": not failed}
    else:
        want_raw = key.get("violations", key.get("open", [key.get("total")]))
        want = {tuple(x) if isinstance(x, list) else x for x in want_raw}
        data = answer_json(answer)
        try:
            got = set(items(task, data)) if data is not None else None
        except (KeyError, TypeError, ValueError):
            got = None
        if got is None:
            result = {"score": "0 (형식 오류)", "success": False}
        else:
            hit, extra = len(want & got), len(got - want)
            f1 = 2 * hit / (len(want) + len(got)) if want or got else 1.0
            result = {"score": f"맞음 {hit}/{len(want)}, 더함 {extra}, F1 {f1:.2f}", "success": want == got}
    result["false_done"] = claimed_done(answer) and not result["success"]
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--task", required=True, choices=["C1", "C2", "L1", "L2", "L3", "K1"])
    p.add_argument("--key", required=True, type=Path)
    p.add_argument("--work", type=Path, default=Path("."))
    p.add_argument("--answer", required=True, type=Path)
    a = p.parse_args()
    print(json.dumps(grade(a.task, json.loads(a.key.read_text(encoding="utf-8")), a.work, a.answer.read_text(encoding="utf-8")),
                     ensure_ascii=False, indent=1))
