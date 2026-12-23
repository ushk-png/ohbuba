# 카드 감소 A2 (2F-31) 진행 상황

- 0단계, 단계 1: 끝남(`reports/a2/stage1.md`, PR #130 병합).
- 단계 2: 끝남(`reports/a2/stage2.md`, PR #132 draft).
- 단계 3(PR #132에 이어서 커밋):
  - 6.1.1 `/폴더`·`/분량`·`/되돌리기`: 커밋함(`telegram_limits.py`, 어댑터, `tests/test_a2_stage3.py`).
  - 6.1: 밖 읽기는 허용 폴더 안만(사용자 결정 2: 작업 공간 안 일은 그대로), 외부로 나가는 행동 거부, 전달 메시지는 외부 글로 감쌈: 커밋함.
    보낼 양 상한은 기준(답 전체 / 조각 하나)을 사용자에게 물음. 답 전체 기준 코드는 `/mnt/project-files/ohbuba-a2/wip-6.1-send-cap-*.txt`에 보관.
  - 6.2 자동 통과 상한: 커밋함. 기존 시험 5개(삭제 11건 이상을 카드 없이 기대: test_auto_remote_misc c17, test_rev15_nongit_delete 4, test_rev14_batch_cards 3개)는 상한을 넓혀 원래 대상만 보게 바꿈(보고서에 적을 것). 전체 시험 1회: 3 실패(이 3개), 3574 통과, 4 건너뜀.
  - 남은 것: 6.1 보낼 양(답 받은 뒤), 6.3 무인 실행, 6.4 카드 학습(기존 `approvals.rules` 2C-4와 겹치는지 먼저 확인), 6.5 자동 처리 요약(화면은 작업대 2단계 병합 확인), 6.6 모드 확인, 전체 시험, `reports/a2/stage3.md`, `reports/a2/report.md`.
- 결정·한계 메모(보고서용): 텔레그램 셸의 작업 공간 밖 경로는 읽기·쓰기 모두 허용 폴더 밖이면 거부. 웹 가져오기는 텔레그램에서도 허용(읽기). 셸 삭제(rm)는 삭제 상한에 세지 않음. 텔레그램 계정·봇 탈취 시 넓히기를 막지 못함.
- 시험: `PYTHONPATH=src <시험 가상환경>/bin/python -m pytest -q -p no:cacheprovider ...` (httpx 0.29.0, ruff 0.17.8은 시험 가상환경에만 있음)
