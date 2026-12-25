# 감독 도입 1단계 — 접점 정리 (브랜치 feat/supervisor-hooks)

## 한 줄 결론
감독이 나중에 쓸 입구 네 개(`get_run_state`, `inject_notice`, `request_stop`, `compact_now`)를 만들었고, 기존 재촉·시드 알림·열린 항목 알림은 `inject_notice`를 지나게 했으며, 정지 보고와 본문을 잇는 곳을 `compose_stop_message` 하나로 모았다. 바꾸기 전(`origin/main` 1bfc57e)과 샘플 시나리오 출력이 바이트 단위로 같고, 전체 시험과 `ruff check .`가 통과했다.

## 통과 기준 표
| 기준 | 결과 |
|---|---|
| 기존 시험 전부 통과, `ruff check .` 통과 (시험을 약하게 고치지 않음) | 통과. 전체 5523 통과 / 4 건너뜀 / 2 xfail. 기존 시험 파일은 고치지 않음 |
| 정지 메시지와 알림 문구가 변경 전과 같음을 보이는 시험 | 통과. 바꾸기 전 출력에서 뽑은 문구를 시험에 그대로 넣고 글자 단위로 비교(재촉, 시드 알림, 열린 항목 알림, 사용자 중지, 하루 상한, 맥락 상한, 승인 대기 상한). 별도로 시나리오 7건의 응답·대화·호출 수를 JSON으로 저장해 변경 전후 `cmp` 결과 동일 |
| 입구마다 맞는 예와 틀린 예 시험(읽기 전용 확인, 중복 알림 없음 포함) | 통과. 새 시험 42개 |
| 모델 호출 0회 추가, 새 설정 키 0개, 카드·질문 증가 0 | 지킴. 시나리오별 모델 호출 수가 변경 전과 같고, 설정 기본값 키 전체가 `origin/main`과 같음을 시험으로 확인. 새 카드·질문 없음 |
| 고치지 않는 파일 | `src/ohbuba/safety/*`, `tests/test_supervisor_*.py`, `tests/supervisor_sim_cases.py` 변경 없음 |
| 설계서 그대로 추가 | `docs/OhBuba-supervisor-design-Rev1.17.md`가 전달받은 파일과 `cmp` 결과 동일 |

## 만든 것
새 파일 `src/ohbuba/kernel/supervisor_hooks.py`.

| 입구 | 모양 | 동작 |
|---|---|---|
| `get_run_state(run)` | → `RunStateSnapshot(requirements, plan_status, limits)` | 요구사항은 새 `Requirement`(frozen) 튜플로 복사, `limits`는 `time`·`cost`·`steps`별 `LimitUsage(used, limit)`를 담은 `MappingProxyType`. 스냅샷과 항목이 frozen이고 사전이 읽기 전용이라 바꿔도 세션은 그대로 |
| `inject_notice(run, kind, text)` | → None | 기존과 같은 모양 `{"role": "user", "content": 글}`로 한 번 덧붙인다. 종류는 `nudge`, `seed`, `open_notice`만 받는다. 알림 상한·쿨다운은 넣지 않음 |
| `request_stop(run, reason)` | → bool | 바로 끊지 않고 요청만 적어 둔다. 다음 안전한 지점(모델 호출 전 `_guards`의 한도 검사 뒤, 또는 최종 답을 내보내기 전)에서 멈춘다. 이미 요청이 있으면 처음 이유를 두고 False. 기존 한도·사용자 중지 검사가 먼저라 기존 멈춤이 우선한다 |
| `compact_now(run, reason)` | → bool | 크기 기준과 무관하게 자동 압축과 같은 `Compactor._compact`를 부른다. 대화가 비어 있으면 False |
| `compose_stop_message(stop_report, body, outcome)` | → str | `exit.finish`가 하던 "정지 보고 + 빈 줄 + 본문" 잇기를 그대로 옮김 |

`run`은 커널(`Kernel`)이다. 세션·한도·압축기가 커널에 있고, 실행 상태(`_RunState`)는 커널의 현재 실행으로 찾는다. 설계서 3절은 `inject_notice(종류, 글)`, 12절 단계 1은 `inject_notice(run, 종류, 글)`로 적어 12절과 지시서의 모양을 따랐다. `request_stop(이유)`도 커널을 알아야 해서 첫 인자로 `run`을 받는다.

기존 코드 연결:
- `kernel/loop.py`: 재촉(`NUDGE_TEXT`) 덧붙이기를 `inject_notice(self, "nudge", NUDGE_TEXT)`로 바꿈. `_guards`와 최종 답 직전에 요청된 멈춤 확인을 넣음(요청이 없으면 None이라 흐름 그대로). 턴이 끝나면 쓰지 않은 멈춤 요청을 지움.
- `kernel/contract_hooks.py`: 시드 알림과 열린 항목 알림 덧붙이기를 `inject_notice`로 바꿈.
- `kernel/exit.py`: 정지 보고 잇기를 `compose_stop_message` 호출로 바꿈.
- `gateway/hub.py`의 `request_stop`(사용자 중지)은 그대로 둠.

## 시험 결과
- 새 시험 `tests/test_kernel_supervisor_hooks.py` 42개 통과.
- 관련 시험(새 시험 + 2F-13, 2F-14, 2F-20, 정지 이유 기록, 출구 정적 검사) 99 통과.
- `ruff check .` 통과.
- 전체 `PYTHONPATH=src pytest -q -p no:cacheprovider` 1회: 5523 통과, 4 건너뜀, 2 xfail, 287.63초.
- 틀린 구현 변형 4개를 새 시험 파일에만 적용해 모두 적발: ① `inject_notice`가 두 번 덧붙임(4 실패) ② 스냅샷이 세션 요구사항을 그대로 돌려주고 frozen이 아님(1 실패) ③ `compact_now`가 크기 기준 아래면 압축하지 않음(1 실패) ④ `_guards`에서 요청된 멈춤을 보지 않음(1 실패). 끝난 뒤 원래대로 되돌리고 백업과 같음을 확인했다.
- 격리: 임시 `OHBUBA_HOME`(conftest), 가짜 모델, 실제 모델 호출 0회, 네트워크 없음.

## 결정한 것
1. **`request_stop`으로 멈출 때의 문구**: 설계서와 지시서에 이 경우의 문구가 없다. 새로 짓지 않고 기존 틀만 썼다. 정지 보고의 "멈춘 이유"와 오류 세 줄의 "오류:"·"이유:"에 부른 쪽이 준 이유를 그대로 넣고, "다음:"에는 정지 보고에 이미 있는 이어 가기 문구("이어서 하려면 `/재개` 또는 `이어서 해줘`라고 입력하세요.")를 썼다. 이 입구는 이 PR에서 제품 코드가 부르지 않으므로 사용자가 보는 문구는 바뀌지 않는다. 감독이 실제로 멈출 때의 문구는 그 단계에서 정하면 된다.
2. 요청된 멈춤의 실행 상태 이름은 `supervisor_stop`으로 두었다(기록용 이름, 화면 문구 아님). 멈춤 이유 기록(2F-50)의 이유 코드 목록은 바꾸지 않았다.
3. `inject_notice`의 종류를 기존 세 가지로 제한했다. 범위 넛지(`SCOPE_NUDGE_TEXT`)는 지시서가 적은 세 알림(재촉·열린 항목·시드)에 없어 기존 덧붙이기를 그대로 두었다.
4. `compact_now`와 `request_stop`의 "이유"는 비어 있지 않은 문자열인지 확인하는 데만 쓰고 기록하지 않는다(새 이벤트 종류를 만들지 않음). 요청된 멈춤은 이벤트 `supervisor_stop` 한 줄(내용 없음)만 남긴다.
5. 설계서 5절은 `compact_now` 요청이 임계값 아래이면 무시한다고 적지만, 지시서가 "크기 기준과 무관하게 압축을 부름"이라고 해서 지시서를 따랐다. 받아들일지 정하는 규칙은 감독 기능 단계의 일로 보았다.
6. 사용자 편의 영향: 사용자가 할 일, 카드, 질문, 알림이 늘지 않는다.

## 측정
- 변경 전후 동일성: 시나리오 7건(시드+열린 항목 알림, 재촉, 사용자 중지, 하루 상한, 맥락 상한, 승인 대기 상한, 평범한 답)의 응답 글·상태 줄·대화·모델 호출 수를 JSON으로 저장해 비교했고 같았다. 하루 상한 시나리오를 따로 떼어 돌린 결과도 변경 전 작업 트리와 같았다.
- 실행 횟수: 로컬 전체 시험 1회, 수동 전체 실행(workflow_dispatch) 0회, 실제 모델 호출 0회. 관련 시험은 여러 번, 틀린 구현 변형 4개.

## 충돌과 한계
- 지시서는 확인한 커밋을 d7a4da9로 적었지만, 작업 시작 때 `origin/main`은 1bfc57e(PR #245 병합)였다. d7a4da9는 그 조상이고, 이 브랜치는 1bfc57e에서 만들었다.
- **12절 옛 단계표와 "가~라" 순서**: 어긋나 보인다. 옛 단계표는 단계 1(접점 정리) → 2(L0 신호 추가) → 2.5 → 3(L1) 순서인데, "감독 도입 순서와 통과 기준"의 가(신호 기록만, PR #245)는 옛 단계표의 L0 신호 기록에 해당하고 이미 병합되었다. 즉 단계 1보다 가 단계가 먼저 끝났다. 두 표는 서로 다른 축(기능 구현 순서와 보안 감시 켜는 순서)이라 읽을 수도 있지만, 번호와 선후가 바로 이어지지는 않는다. 설계서는 고치지 않았고 여기에 적기만 한다.
- `compact_now`는 자동 압축과 같은 경로라서, 1단계 축소로 충분하지 않으면 요약 모델 호출 1회가 생길 수 있다. 제품 코드에서는 부르지 않는다.
- 설계서 3절은 정지 최종 메시지를 "`exit.finish`와 두 곳이 나눠 만든다"고 적었다. 코드에서는 `loop.py`가 정지 보고를 만들어 넘기고 `exit.finish`가 본문 앞에 붙였다. 붙이는 부분을 `compose_stop_message` 한 곳으로 옮겼다.
- 요청된 멈춤은 모델 호출 전 검사와 최종 답 직전에 확인한다. 도구 실행 도중에는 끊지 않는다.

## 다음 단계
- 사용자 검토와 병합 결정(병합은 사용자만 한다).
- 감독이 실제로 멈출 때의 문구와, 범위 넛지를 같은 통로로 옮길지는 다음 지시서에서 정한다.

## 후속 수정: 맥락 상한 정지 문구 시험의 환경 의존
- 문제: `test_context_stop_message_is_unchanged`가 `SHELL=/bin/bash`에서 실패했다(기대 `4,589토큰`, 실제 `4,590토큰`).
- 원인: 시스템 프롬프트(`kernel/session.py`의 `build_system_prompt`)에 OS 이름(`platform.system()`, Darwin은 macOS)과 셸 이름(`describe_shell`: Windows는 PowerShell, 그 밖에는 `SHELL`의 파일 이름)이 들어간다. 맥락 상한 검사는 첫 호출 전이라 보고값이 없어 보낸 메시지 전체의 추정 토큰(`estimate_tokens`: ASCII 4글자당 1토큰)을 쓴다. 그래서 `zsh`(3글자)와 `bash`(4글자), OS 이름 길이에 따라 숫자가 달라진다. 기대 문구는 `SHELL=/bin/zsh`인 Linux에서 받은 것이었다.
- 수정: 그 시험 안에서 `platform.system()`을 `Linux`로, `SHELL`을 `/bin/zsh`로 고정했다. 문구 비교는 전체 글자 단위 비교 그대로다. 제품 코드는 바꾸지 않았다.
- 확인: `SHELL=/bin/bash` 42 통과, `SHELL=/bin/zsh` 42 통과. OS를 Darwin·Windows·Linux로 흉내 낸 경우에도 두 SHELL 모두 42 통과(Linux에서 흉내 낸 것이며 macOS·Windows 실제 실행은 아님). `ruff check .` 통과, 관련 시험 99 통과. 이번 수정 뒤 전체 시험은 다시 돌리지 않았다.
