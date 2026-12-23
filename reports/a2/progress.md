# 카드 감소 A2 (2F-31) 진행 상황

- 0단계: 끝남. 표와 사용자 결정은 `reports/a2/stage1.md`.
- 단계 1: 끝남(보고서 `reports/a2/stage1.md`).
- 다음: 단계 2(출처 꼬리표와 유출 방지). 사용자가 "이어서"라고 하면 여기서 시작한다.

단계 2 시작 메모:
- 꼬리표 범위(사용자 결정): 프로젝트 파일(작업 공간·사용자 지목 폴더)의 꼬리표는 없애고, 문서 읽기(doc_read)·웹 가져오기·내려받은 폴더는 유지.
- 카나리 미끼는 `~/.ohbuba/` 안 별도 파일(`api_keys.env` 아님), 읽기는 카드.
- 푸시 자동 통과 상수 `safety/decision.py:PUSH_AUTO_PASS_ENABLED`는 꼬리표 시험 통과 뒤 켠다.
- 시험: `PYTHONPATH=src <시험 가상환경>/bin/python -m pytest -q -p no:cacheprovider ...` (httpx 0.29.0, ruff 0.17.8은 시험 가상환경에만 있음)
