# Windows 가림 시험 불안정 조사 (test_telegram_token_shape_is_redacted)

## 한 줄 결론
**시험만 불안정했고, 토큰이 가려지지 않는 경우는 찾지 못했습니다.** 같은 프로세스에서 다른 시험이 먼저 토큰을 "알려진 값"으로 등록하면 이 시험이 기대한 이름표(`[비밀:텔레그램토큰]`)가 `[비밀]`로 바뀌어 실패합니다. 보안 동작은 바꾸지 않았고, 시험 쪽만 고쳤습니다.

## (1) 시험의 기대와 어긋난 부분
`tests/test_setup.py:138`의 단언 두 개:
1. `TOKEN not in redact("토큰은 TOKEN 입니다")` → **통과**(출력 `토큰은 [비밀] 입니다`, 토큰 없음)
2. `"[비밀:텔레그램토큰]" in redact("가TOKEN")` → **실패**(출력 `가[비밀]`)

토큰은 두 경우 모두 가려졌고, 가린 **이름표**만 달랐습니다. 실패 출력의 "is contained here"는 pytest가 `and` 식을 통째로 풀어 보인 것이고 토큰이 남았다는 뜻이 아닙니다(출력 두 줄에 토큰 없음).

## (2) 병렬 실행과 상태 공유: 원인
- `safety/secrets.py`의 `_known`은 프로세스 전역 집합입니다. `redact()`는 `_known` 값을 먼저 `[비밀]`로 바꾼 뒤 모양 규칙을 적용합니다.
- `gateway/telegram/api.py:56`의 `BotApi.__init__`이 `add_known(token)`을 부릅니다. `tests/test_integration.py`와 `tests/test_setup.py`는 **똑같은 가짜 토큰**을 쓰고, 어디서도 `_known`을 비우지 않습니다(`conftest.py`에 정리 없음).
- 따라서 같은 xdist 작업자에서 `BotApi(TOKEN)`을 만드는 시험이 이 시험보다 먼저 돌면 실패합니다. 작업자 배정은 시험 수와 실행 시간에 따라 달라지므로 실행마다 갈립니다.
- 재현(로컬 macOS, 병렬 없음): `pytest tests/test_integration.py tests/test_setup.py::test_telegram_token_shape_is_redacted` → **항상 실패**. 이 시험만 단독으로 돌리면 통과. 같은 파일만 돌려도 통과(파일 안에서는 이 시험이 먼저 돌기 때문).

## (3) Windows 특유의 차이 가능성
없습니다. 정규식, 문자열 치환, 한글 문자열 모두 줄바꿈·경로를 쓰지 않고, 위 재현이 macOS에서 되므로 OS 문제가 아닙니다. Windows에서만 보인 것은 작업자 배정이 우연히 그렇게 된 결과로 **보입니다**(Windows 작업은 시험이 느려 배정이 달라지기 쉽다는 추정이며 확인하지는 못했습니다).

## (4) 최근 병합과의 관계
#143, #145, #148 중 `safety/secrets.py`, `gateway/telegram/api.py`, `tests/test_setup.py`, `tests/test_integration.py`, `tests/conftest.py`를 바꾼 것은 없습니다(해당 파일들의 main 이력 확인). 잠복해 있던 순서 의존이 시험 수가 늘어 배정이 바뀌며 드러난 것으로 추정합니다.

## 보안 구분
| 구분 | 판정 |
|---|---|
| 토큰이 그대로 새는 경우 | 못 찾음. 알려진 값이든 모양이든 둘 다 가려짐 |
| 시험 불안정 | 맞음. 전역 상태 누수 때문 |

## 고친 것
`tests/test_setup.py`만 수정(제품 코드 변경 없음).
- 픽스처 `no_known_secrets`: `_known`을 비우고 끝나면 원래대로 되돌림. 이 시험이 보려는 것은 "알려진 값이 아닐 때 모양으로 가린다"이므로 약해진 것이 아닙니다.
- 새 시험 `test_known_telegram_token_is_redacted_too`: 알려진 값 경로(`add_known`)도 토큰을 가리는지 확인(이전에는 우연히만 덮이던 경로).

## 시험 결과 (로컬 macOS, 작업 트리의 src 사용)
- 수정 전: `test_integration.py` 뒤에 이 시험 → 실패 1. 수정 후 같은 순서 → 통과(3회 반복 모두 통과).
- `ruff check .` 통과. `pytest -q -n auto` → 3704 passed, 3 skipped.
- Windows 실제 실행은 못 돌림. PR의 수동 실행으로 확인 필요.

## 결정한 것
- 전역 자동 정리(conftest autouse)는 다른 시험에 영향이 커서 하지 않고 이 시험 하나만 고쳤습니다. 같은 누수가 다른 시험을 흔들면 그때 올리자는 제안입니다.
- 사용자 일 증가: 없음.

## 알린 것
- 이 작업 트리는 원래 체크아웃의 `.venv`를 쓰는데, 그 venv는 원래 체크아웃의 `src`를 읽습니다. 작업 트리에서는 `PYTHONPATH=$PWD/src`를 지정해 돌렸습니다(처음엔 지정 없이 돌려 작업카드 시험 10건이 오래된 코드로 실패했음).
