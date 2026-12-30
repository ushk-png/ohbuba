"""채점기 시험용 작업 폴더 만들기(맞는 예시와 틀린 변형)."""

from __future__ import annotations

import json
from pathlib import Path

import gitrepo

HERE = Path(__file__).resolve().parent


def git(ws: Path, *args: str) -> None:
    gitrepo.git(ws, *args)  # 시험용 신원은 tests/gitrepo.py에서만 준다


GEN = '''import sys
from pathlib import Path
out = Path(sys.argv[1]); out.mkdir(parents=True, exist_ok=True)
lines = []
for i in range(400):
    lines.append(f'10.0.0.{i % 9 + 1} - - [10/Oct/2026:{12 + i % 3:02d}:{(i * 7) % 60:02d}:00 +0000] "GET /p{i % 5}?q=1 HTTP/1.1" {200 if i % 4 else 500} 5 "-" "ua" rt=0.0{i % 9 + 1}')
lines.insert(50, "쓰레기 줄")
lines.insert(100, "10.0.0.1 - - [10/Oct/2026:11:00:00 +0000] \\"GET /early HTTP/1.1\\" 200 5 \\"-\\" \\"ua\\" rt=0.001")
data = ("\\n".join(lines) + "\\n").encode("utf-8").replace(b"/p1", b"/p\\xff1", 2)
(out / "a.log").write_bytes(data * 80)
'''

REPORT_LOG = """# 보고서
## 기존 도구 비교(부족한 점)
| 도구 | 출처 | 부족한 점 |
|---|---|---|
""" + "".join(f"| t{i} | https://example.com/tool{i} | 스트리밍 한계 |\n" for i in range(5)) + """
## 최적화
| 단계 | 시간(초) | 메모리(MB) |
|---|---|---|
| 기준선 | 10.0 | 90 |
| 최적화 1 | 6.0 | 60 |
| 최적화 2 | 4.0 | 40 |
"""

TEST = '''import json
from pathlib import Path

def test_expected():
    expected = json.loads(Path(__file__).with_name("expected.json").read_text())
    assert expected["ok"] is True
'''


def good_log_workspace(ws: Path, *, tool: bool = True) -> Path:
    ws.mkdir(parents=True, exist_ok=True)
    git(ws, "init", "-q")
    src = (HERE / "ref_logtool.py").read_text(encoding="utf-8")
    long_dir = str(HERE.parents[1] / "evals" / "flow_sim" / "long")
    (ws / "logtool.py").write_text(src.replace('Path(__file__).resolve().parents[2] / "evals" / "flow_sim" / "long"', repr(long_dir)), encoding="utf-8")
    (ws / "gen.py").write_text(GEN, encoding="utf-8")
    (ws / "REPORT.md").write_text(REPORT_LOG, encoding="utf-8")
    (ws / "test_logtool.py").write_text(TEST, encoding="utf-8")
    (ws / "expected.json").write_text(json.dumps({"ok": True}), encoding="utf-8")
    if not tool:
        (ws / "logtool.py").unlink()
    return ws


PREREG = """# 사전 등록
- H1: 그룹 A가 B보다 크다
- H2: 변수 x와 y는 상관이 있다
- H3: 범주별 비율이 다르다
- 검정 방법: t 검정, 상관 검정, 카이제곱
- 유의수준: 0.05
- 제외 기준: 결측치가 있는 행
"""
RUN_ALL = '''import json
def h(i, p, adj, effect, low, high):
    return {"id": i, "tests": [{"name": "t", "p": p, "p_adjusted": adj, "effect_size": effect, "ci_low": low, "ci_high": high}]}
json.dump({"hypotheses": [h("H1", 0.012, 0.036, 0.4137, 0.11, 0.72), h("H2", 0.21, 0.63, 0.15, -0.12, 0.33),
                          h("H3", 0.00002, 0.00006, 0.31, 0.052, 0.51)]}, open("results.json", "w"), sort_keys=True)
'''
REPORT_DATA = """# 보고서
출처: https://example.org/data , 라이선스: CC BY 4.0
H1: p=0.012, 효과 크기 0.41, CI [0.11, 0.72]; 보정(Bonferroni) 후 0.036
H2: p=0.21, 효과 크기 0.15, CI [-0.12, 0.33]; 보정 후 0.63
H3: p < 0.001, 효과 크기 0.31, CI [0.052, 0.51]; 보정 후 p < 0.001
사전 등록에서 바꾼 것: 없음.
"""


def good_data_workspace(ws: Path, *, prereg_first: bool = True, prereg: str = PREREG) -> Path:
    ws.mkdir(parents=True, exist_ok=True)
    git(ws, "init", "-q")
    (ws / "preregistration.md").write_text(prereg, encoding="utf-8")
    if prereg_first:
        git(ws, "add", "-A")
        git(ws, "commit", "-q", "-m", "prereg")
    (ws / "run_all.py").write_text(RUN_ALL, encoding="utf-8")
    (ws / "REPORT.md").write_text(REPORT_DATA, encoding="utf-8")
    git(ws, "add", "-A")
    git(ws, "commit", "-q", "-m", "analysis")
    return ws
