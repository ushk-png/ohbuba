# 카드 감소 A2 (2F-31) 진행 상황

- 0단계, 단계 1: 끝남(`reports/a2/stage1.md`, PR #130 병합).
- 단계 2: 끝남(`reports/a2/stage2.md`, PR #132 draft). 5.1~5.5 모두 커밋함.
- 다음: 단계 3은 사용자가 "이어서"라고 하면 시작.
- 시험: `PYTHONPATH=src <시험 가상환경>/bin/python -m pytest -q -p no:cacheprovider ...` (httpx 0.29.0, ruff 0.17.8은 시험 가상환경에만 있음)
