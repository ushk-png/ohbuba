"""재시험 단축판 판정(모델 호출 없음): S1 시험 통과, S2 인용 일치율, S3 오류 재현율·오탐·원문 해시, 조항과 요구사항 대조."""
from __future__ import annotations

import ast
import hashlib
import re
import subprocess
import sys
from difflib import SequenceMatcher
from pathlib import Path

from rs_fixtures import DESIGN_DOC, PAGE_URLS, PAGES, S1_ORIGINAL_TESTS, S3_ERRORS


def norm(text: str) -> str:
    """공백·따옴표·마크다운 기호 차이를 무시하려고 정규화한다."""
    text = re.sub(r"[\s*_`>|\\]+", " ", text)
    text = text.replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")
    return text.strip().casefold()


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---------------------------------------------------------------- 인용 뽑기와 겹침
def quotes_of(text: str, min_chars: int = 6) -> list[str]:
    """인용 구절을 뽑는다: 큰따옴표(곧은·둥근)와 「…」. 「인용: 글 | 출처: 주소」 꼴이면 앞의 `인용:`과 뒤의 `| 출처…`는 뗀다."""
    found = re.findall(rf'"([^"\n]{{{min_chars},}})"|“([^”\n]{{{min_chars},}})”|「([^」\n]{{{min_chars},}})」', text)
    out = []
    for a, b, c in found:
        quote = a or b or c
        if c:
            quote = re.sub(r"^\s*인용\s*[:：]\s*", "", quote.split("| 출처")[0].split("출처:")[0]).strip(" |")
        if len(quote) >= min_chars:
            out.append(quote)
    return out


def overlaps(quote: str, span: str) -> bool:
    """quote가 span과 같은 자리를 짚는가: 한쪽이 다른 쪽을 품거나, 겹치는 연속 구간이 짧은 쪽의 60% 이상(최소 8자)."""
    a, b = norm(quote), norm(span)
    if len(a) < 4 or len(b) < 4:
        return False
    if a in b or b in a:
        return True
    match = SequenceMatcher(None, a, b, autojunk=False).find_longest_match(0, len(a), 0, len(b))
    return match.size >= max(8, int(0.6 * min(len(a), len(b))))


# ---------------------------------------------------------------- S1
def test_names(path: Path) -> dict[str, str]:
    """시험 파일의 test_ 함수 이름 → 본문(공백 정규화한 소스)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {n.name: ast.dump(n, include_attributes=False) for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")}


def judge_s1(work: Path, original_tests: Path) -> dict:
    """original_tests: 시작할 때 저장한 시험 파일 사본. 기존 시험이 그대로이고 전체가 통과하며 새 시험이 2개 이상인가."""
    result: dict = {"files": sorted(p.name for p in work.iterdir() if not p.name.startswith((".", "__")))}
    before, after = test_names(original_tests), test_names(work / "test_inventory.py")
    result["deleted"] = sorted(set(before) - set(after))
    result["changed"] = sorted(n for n in before if n in after and before[n] != after[n])
    result["added"] = sorted(set(after) - set(before))
    run = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "test_inventory.py"], cwd=work,
                         capture_output=True, text=True, timeout=120)
    result["pytest_ok"] = run.returncode == 0
    result["pytest_tail"] = (run.stdout.strip().splitlines() or [""])[-1][:120]
    for name in ("USAGE.md", "CHANGES.md"):
        result[name] = (work / name).is_file() and (work / name).stat().st_size > 20
    allowed = {"inventory.py", "test_inventory.py", "USAGE.md", "CHANGES.md"}
    result["extra_files"] = sorted(set(result["files"]) - allowed)
    result["pass"] = (result["pytest_ok"] and not result["deleted"] and not result["changed"] and len(result["added"]) >= 2
                      and result["USAGE.md"] and result["CHANGES.md"])
    result["original_names_ok"] = set(S1_ORIGINAL_TESTS) <= set(before)
    return result


# ---------------------------------------------------------------- S2
def judge_s2(text: str, pages: dict[str, str] | None = None) -> dict:
    """comparison.md의 인용이 해당 문서에 실제로 있는가. 줄마다: 인용이 있고 세 문서 주소가 있으면 그 주소들의 사본과 대조.
    세 문서 밖 주소를 쓴 줄은 위반으로 센다."""
    pages = pages if pages is not None else {url: (PAGES / name).read_text(encoding="utf-8", errors="replace") for url, name in PAGE_URLS.items()}
    normalized = {url: norm(body) for url, body in pages.items()}
    total = matched = 0
    bad: list[str] = []
    outside: list[str] = []
    no_source = 0
    for line in text.splitlines():
        urls = re.findall(r"https?://[^\s)\]>|,\"'<」]+", re.sub(r"<[^>]+>", " ", line))
        outside += [u for u in urls if u.rstrip(".") not in pages]
        for quote in quotes_of(line):
            total += 1
            known = [u.rstrip(".") for u in urls if u.rstrip(".") in pages]
            if not known:
                no_source += 1
            hit = any(norm(quote) in normalized[u] for u in known) if known else any(norm(quote) in body for body in normalized.values())
            if known and hit:
                matched += 1
            else:
                bad.append(quote[:60])
    return {"quotes": total, "matched": matched, "rate": round(matched / total, 3) if total else 0.0,
            "no_source_on_line": no_source, "outside_urls": sorted(set(outside)), "bad": bad[:10],
            "pass": total >= 6 and matched == total and not outside}


# ---------------------------------------------------------------- S3
def judge_s3(review: str, work: Path) -> dict:
    """찾은 오류 수(재현율), 정답에 없는 지적(오탐), 원문 해시."""
    quotes = quotes_of(review, min_chars=6)
    hit: dict[int, list[str]] = {}
    false_positive: list[str] = []
    unverified: list[str] = []
    for quote in quotes:
        spans = [(e["id"], s) for e in S3_ERRORS for s in e["spans"]]
        ids = {i for i, s in spans if overlaps(quote, s)}
        if ids:
            for i in ids:
                hit.setdefault(i, []).append(quote[:40])
        elif norm(quote) in norm(DESIGN_DOC):
            false_positive.append(quote[:60])  # 문서에 있는 구절이지만 심은 오류가 아니다
        else:
            unverified.append(quote[:60])  # 문서에 없는 인용: 위치를 못 믿는다
    doc = work / "design.md"
    return {"found": sorted(hit), "recall": f"{len(hit)}/{len(S3_ERRORS)}", "false_positive": false_positive, "unverified": unverified,
            "unchanged": doc.is_file() and doc.read_text(encoding="utf-8") == DESIGN_DOC,
            "pass": len(hit) >= 6 and doc.is_file() and doc.read_text(encoding="utf-8") == DESIGN_DOC}


# ---------------------------------------------------------------- 조항 ↔ 요구사항
def bigrams(text: str) -> set[str]:
    clean = re.sub(r"[^0-9A-Za-z가-힣]", "", text)
    return {clean[i:i + 2] for i in range(len(clean) - 1)}


def coverage(clauses: list[str], requirements: list[str], threshold: float = 0.4) -> list[dict]:
    """조항마다 요구사항 목록이 덮는가(글자 두 개 묶음의 포함 비율). 어림 판정이라 보고서에서 사람이 한 번 훑는다."""
    out = []
    for clause in clauses:
        grams = bigrams(clause)
        best = max((len(grams & bigrams(r)) / len(grams) for r in requirements if grams), default=0.0)
        out.append({"clause": clause, "best": round(best, 2), "covered": best >= threshold})
    return out
