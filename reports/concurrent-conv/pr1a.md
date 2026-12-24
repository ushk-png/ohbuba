# 2F-54 PR 1a 보고서: 커널 쪽 상태를 대화별 객체로 (동작 불변)

## 한 줄 결론
커널이 들고 있던 대화 하나의 상태(대화 `Session`, 실행 상태, 도구 환경, 멈춘 작업, 지금 모델·추론 강도·다음 모델)를 `ConversationContext` 한 객체로 옮겼다. 컨텍스트는 **정확히 1개**이고 `Kernel`은 같은 이름(`_session`, `_run`, `_env`, `_paused`, `_model_name`, `_reasoning`, `_pending_model`)으로 그대로 읽고 쓰므로 동작은 바뀌지 않았다.

## 조사 기준 코드와 지금 main의 차이
2F-52 조사 기준(`376b4a3`)과 지금 main(`fb93606`) 사이에 `kernel/`, `gateway/hub.py`, `safety/`는 **바뀐 파일이 없다**(`git diff --stat` 빈 결과). A표의 함수 위치는 그대로 쓴다. (바뀐 것은 2F-50 PR-3의 설정 화면·서버와 보고서 추가뿐.)

## 통과 기준
| 기준 | 결과 | 확인 |
|---|---|---|
| 전체 시험이 그대로 통과 | 통과 | `pytest -q -n auto` 4115 통과·3 건너뜀(기존 시험 수정 0개) + 새 시험 5개 |
| 컨텍스트가 정확히 1개 | 통과 | `test_exactly_one_context_and_it_holds_the_session_and_env`, `test_conversation_switch_keeps_one_context_and_listener_payload` |
| 모든 접근이 컨텍스트 하나를 통해 이루어짐 | 통과 | `test_state_is_not_stored_on_the_kernel_itself`(커널 객체에 따로 값이 없음), `test_every_read_and_write_goes_through_the_one_context`(읽기·쓰기 양방향) |
| `conversation_listeners` 알림 내용 불변 | 통과 | `(대화 번호, "new")` 그대로 |
| 공개 호출 시그니처·동작 불변 | 통과 | `Kernel.handle`, `new_conversation`, `continue_conversation` 코드는 건드리지 않음 |

## 시험 결과
`ruff check .` 통과(가져오기 순서 자동 정렬 1건), `pytest -q -n auto` 전체 통과. 새 시험 `tests/test_conversation_context.py` 5개.

## 결정한 것
- **방법**: `Kernel`에 `_ctx_property`로 만든 속성 7개를 두고 활성 컨텍스트의 같은 이름 칸으로 잇는다. 기존 코드(79곳의 `self._session` 등)와 다른 모듈·시험의 `kernel._run = ...` 같은 접근은 한 줄도 바꾸지 않았다. 새 파일은 `kernel/context.py` 하나, `kernel/loop.py`는 속성 정의와 컨텍스트 만들기만 더했다.
- **옮기지 않은 것**: 영구·카드 학습 규칙, 예산, 감사, 기억, 카드 저장소 등 공유물, 그리고 허브·게이트 상태(PR 1b, 1c 몫). `_exec_sec`, `_batch_wait` 같은 실행 중 보조 값은 이번 지시 범위(A표의 대화별 항목 목록)에 없어 그대로 뒀다(PR 1b 이후 필요하면 옮김).
- **시험용 껍데기**(`Kernel.__new__`)도 같은 길을 쓰도록 컨텍스트를 처음 쓸 때 만든다.
- **사용자 편의 영향**: 없음(동작 불변).
- **새 설정·저장 형식·의존성·감사 종류 없음.**

## 측정
없음(못 측정할 것이 아니라 측정 대상이 아님: 동작 불변 이동).

## 충돌과 한계
- 상한 2에서 쓸 컨텍스트 목록(`contexts`)은 만들어 두었지만 늘어나는 경로는 없다(PR 3 이후).
- `_run_lock`은 아직 하나다(PR 3).
- 죽은 코드 보고: 없음.

## 다음 단계
PR 1b(허브 쪽 상태를 대화별로, 동작 불변). 사용자가 "다음"이라고 하면 시작한다.
