# C1 공통 기반 보고서

## 1. 한 줄 결과
**통과.** 기존 시험 920개가 그대로 통과(CLI 동작 변화 없음)했고, C1 시험 45개를 더해 965개가 통과했다. 모델 호출은 하지 않았다($0).

## 2. 만든 것
| 파일 | 한 줄 설명 |
| --- | --- |
| `gateway/base.py` | 채널 어댑터 인터페이스(`send`, `present_approval`, `close_approval`, `start`, `stop`), `Inbox`, 승인 카드 보기(`ApprovalView`), 승인 응답(`ApprovalReply`) |
| `gateway/events.py` | 이벤트 모델과 버전(`v=1`), 세션 ID 규칙, 첨부 객체(`Attachment`, C5가 채움) |
| `gateway/registry.py` | 이름으로 등록하는 등록부, 능력 선언(`Capabilities`), 보안 등급 선언(`SecurityDecl`), 선언 없으면 `STRICTEST` |
| `gateway/cards.py` | 승인 정책(`ApprovalPolicy`), 위험도(`Risk`), 서버 쪽 카드 기록과 응답 검사(`CardBroker`) |
| `gateway/queue.py` | 작업 큐(한 번에 한 작업, 대기 최대 3) |
| `gateway/output.py` | 출력 필터: 전체 텍스트에 비밀 가리기 → 채널 길이 한도로 나누기 |
| `gateway/hub.py` | `Gateway`: Sink(`deliver`)와 Approver(`ask`)를 겸하고 입력(`submit`), 채널 연결, 오류 격리, 시작 전 메시지 버리기 |
| `gateway/cli.py` | CLI 어댑터(기존 `ConsoleSink`와 `CliApprover`를 대체) |
| `config_schema.py` | 설정 스키마 뼈대(이름, 형식, 기본값, 범위, 설명, 원격 변경 가능 여부, 점검 이름), 검증과 경고 |
| `models/provider.py` | 모델 공급자 인터페이스와 능력 선언, Grok 하나 등록 |
| `tests/test_gateway.py` | 가짜 채널 2개로 하는 통과 기준 시험 45개 |

기존 파일 변경(작게): `safety/approval.py`(`Card.risk` 필드), `safety/gate.py`(카드에 위험도 붙임), `safety/shellrisk.py`(`HIGH_RISK_CATEGORIES`), `kernel/loop.py`(승인 대기 시간을 25분 상한에서 빼기, 승인 대기 상한에 닿으면 작업 멈춤), `kernel/session.py`(공급자·모델 고정, 세션 ID), `config.py`(스키마 연결, `warnings`), `cli.py`(게이트웨이 경유), `safety/secrets.py`(아래 5번).

### 이벤트 목록(모두 `v` 번호가 있다)
`user_message`, `agent_response`, `progress`, `approval_request`, `approval_response`, `error`, `attachment`. 모르는 종류와 더 새로운 버전은 오류 없이 무시한다(`Event.from_dict` → `None`, `Gateway.submit` → `ignored`).

### 인터페이스 요약
- 채널: `ChannelAdapter.send(event)`(필수), `present_approval(view) -> ApprovalReply | None`, `close_approval(card_id, outcome)`, `start(inbox)`, `stop()`. 어댑터는 승인 여부를 판단하지 않는다.
- 연결: `Gateway.connect(name, adapter, security=…, capabilities=…, remote=…)`.
- 입력: `Gateway.submit(event | dict)` → `run`/`queued`/`busy`/`stale`/`ignored`/승인 결과.
- 승인 응답: `Gateway.respond(channel, ApprovalReply)`. 결과는 `approved`, `denied`, `expired`, `used`, `unknown`, `not_allowed`, `high_risk_remote`, `confirm_required`, `confirm_wrong`.
- 카드 ID는 `token_urlsafe(8)`(11자)라 Telegram 버튼 데이터 한도 안에 든다. 해시는 서버가 저장한다.

## 3. 통과 기준 점검표
| 항목 | 결과 |
| --- | --- |
| 기존 시험이 모두 통과(CLI 동작 변화 없음) | 통과(920개 → 이후 965개) |
| 응답은 요청 채널로만 | 통과 |
| 승인 카드는 둘 다에게, 먼저 응답한 쪽만 유효, 다른 쪽은 "처리됨" | 통과 |
| 만료된 카드는 거부, 요청한 채널에만 "다시 요청하세요" | 통과 |
| 카드 재사용·거절된 카드 재사용·허용 밖 사용자·알 수 없는 카드·해시 불일치 거부 | 통과 |
| 고위험 카드는 원격(중간·낮음)에서 승인 불가, 설정으로 켜면 가능 | 통과 |
| 큐가 대기 4번째를 거절("작업 중" 안내) | 통과(실행 1 + 대기 3, 5번째 메시지가 거절) |
| 비밀값이 분할 경계에 걸려도 가려짐 | 통과 |
| 모르는 이벤트와 설정 키 무시(경고만) | 통과 |
| 보안 등급 선언이 없는 채널은 가장 엄격한 등급 | 통과(`low`, 위험 `high`, 원격 변경 불가) |
| 가짜 채널을 한 줄로 등록해 코드 수정 없이 동작, 능력으로만 분기 | 통과(게이트웨이 코드에 채널 이름 분기가 없음을 정적 시험으로 확인) |
| 설정 스키마에서 점검 항목과 원격 변경 가능 여부가 읽힘 | 통과 |
| 승인 대기 시간을 25분 한도에서 제외, 합계 30분·5건 상한으로 작업을 멈춤 | 통과 |
| 시작할 때 쌓인 옛 메시지 버림, "지금 시작됨" 알림 | 통과 |
| 어댑터 오류가 커널을 멈추지 않음 | 통과 |
| 세션 도중 공급자·모델 전환 거부 | 통과 |

## 4. 돈과 시간
모델 호출 없음($0). 전체 시험 약 12초.

## 5. 구현 중 확인한 사실
- **비밀 가리기의 빈틈을 하나 고쳤다.** 기존 패턴은 `\bxai-…`처럼 단어 경계로 시작해서, 한글 바로 뒤에 붙은 키(`가나다xai-…`)를 가리지 못했다(한글도 단어 문자라서 경계가 없다). 앞이 영숫자가 아닐 때로 바꿨다(`(?<![A-Za-z0-9])`). 시험을 더했다. 한글 응답이 Telegram으로 나갈 때 중요한 부분이다.
- 승인 카드를 어느 위험도로 분류할지는 기존 안전 게이트의 경고 분류를 썼다. 고위험: 작업 공간 밖 삭제·덮어쓰기, 관리자 권한, 서비스 재시작, 전역 설치, 커밋 작성자 변경, 프로세스 종료, 작업 안의 파일 삭제 도구. 외부 행동: 푸시 같은 밖으로 나가는 도구. 나머지는 경고.
- 승인 정책은 신뢰 등급이 `high`(CLI, 로컬 웹)면 모두 승인할 수 있고, `medium`·`low`(원격 웹, Telegram)면 고위험은 막고 외부 행동은 해시 앞자리 입력(`confirm_hash_chars`)을 요구한다.

## 6. 기본값을 쓴 항목, 설계와 달라진 점
- **충돌 1(결정 필요)**: `approvals.confirm_hash_chars` 기본값. 채널 세부 설계서 설정 예시는 `4`, 지시서 Rev 1.2 §4 표는 `0`(꺼짐, 버튼만)이다. 지시서를 따라 **0**으로 구현했다. 설정 한 줄(`approvals.confirm_hash_chars: 4`)로 바꿀 수 있다.
- **충돌 2(참고)**: 지시서가 기준 문서로 "채널 세부 설계 Rev 1.4"를 적었지만 받은 문서는 Rev 1.3이다. Rev 1.3으로 구현했다. 1.4에서 바뀐 내용이 있으면 알려 주세요.
- 보안 등급 선언의 위험도(`risk`)는 등록 때 선언하지만 C1에서는 정책 판단에 쓰지 않는다(경고·기본값을 정하는 용도로 둠).
- 지시서 Rev 1.2 §3 C1 4번 "출구 함수 하나"는 기존 `kernel/exit.py`의 `finish()`를 그대로 유지했다. 게이트웨이의 `deliver`는 그 출구가 부르는 Sink이고, 비밀 가리기와 나누기를 한 번 더 적용한다(전체 텍스트에 먼저). 채널로 나가는 다른 길은 없다(`tests/test_exit_static.py`가 계속 지킨다).
- 승인 대기는 게이트웨이가 "대기 시간 합계와 건수"를 세고, 닿으면 `limit_reached`를 켜서 커널이 다음 호출 전에 작업을 멈춘다(`approval_limit`).
- 하지 않은 것: 웹 화면, Telegram, 파일 처리, 음성, 두 번째 공급자(지시서 "하지 말 것").
- 공급자 이미지 입력 선언은 `("text",)`로 두었다(C5가 확인하고 갱신).

## 7. 사용자가 결정할 것
1. 위 충돌 1: `confirm_hash_chars` 기본 0으로 둘지, 설계서 예시대로 4로 올릴지.
2. 위 충돌 2: Rev 1.4가 따로 있는지.
3. 인터페이스(이벤트 목록, `ChannelAdapter`, 승인 응답 결과 코드)를 확인한 뒤 C1 병합. C2, C3, C5가 이것을 기준으로 삼는다.

## 8. 브랜치와 PR
- 브랜치 `feat/c1-gateway-base`
- 문서 교체는 별도 PR(`docs/design-rev3.0`)이다. 병합은 사용자가 한다.
