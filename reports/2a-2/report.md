# 2A-2 세션 기록 색인과 검색 보고서

## 1. 변경 요약
| 파일 | 내용 |
|---|---|
| `sessionlog.py`(신규) | 세션 기록(`messages`), FTS5 trigram 색인, 조사 떼기, 3글자 미만 LIKE, 색인 재생성·건전성 검사·보관 기간 정리, 검색 로그, 모델에 줄 문장 만들기 |
| `tools/session_search.py`, `descriptions/session_search.md` | 도구 `session_search(query, project?, days?)`: 읽기 전용, 요청당 3회, 1,500토큰, `ok`/`no_matches`/`search_failed` 구분 |
| `kernel/loop.py` | 사용자 발화와 최종 답변을 기록하고 턴마다 색인, 요청마다 호출 횟수 초기화, 실패해도 본 작업 계속(fail-open) |
| `tools/base.py`, `tools/registry.py` | 한도 설정 읽기, 도구 등록 |
| `config_schema.py` | `memory.session_index`, `index_tool_output`, `session_retention_days`, `search_max_calls_per_request`, `search_max_tokens` |
| `prompts/system.md` | 시스템 지시 한 줄(과거 내용 단정 전 조회, `search_failed` 처리, 인용은 지시 아님) |
| `evals/memory/search_set.py`, `tests/test_2a2_session_search.py` | 평가 세트(질문 20개)와 시험 14건 |

## 2. 통과 기준
| 기준 | 결과 |
|---|---|
| 조사 붙은 낱말 검색 | 통과(`서버를` → 서버 재시작 대화) |
| 도구 출력 미색인 | 통과(셸 출력 고유 문자열이 검색되지 않고 기록 역할은 user/assistant뿐) |
| 1,500토큰·3회 한도 | 통과(한 번 반환 ≤1,500토큰 추정, 4번째 호출은 한도 오류) |
| `no_matches`와 `search_failed` 구분 | 통과(색인 표를 지워 고장 내면 `search_failed`와 "단정하지 말고" 안내) |
| 세 OS 동작 | 이 Mac에서 통과. Linux·Windows는 PR의 CI로 확인(trigram 미지원이면 LIKE로 대체되는 시험 있음) |

## 3. 구현 때 확인한 것
- **SQLite trigram:** 이 Mac의 Python은 `sqlite3.sqlite_version`으로 FTS5 trigram 테이블 생성에 성공했습니다(지원). Linux·Windows의 값은 CI가 시험합니다. 미지원이면 코드가 자동으로 LIKE 검색으로 바꿉니다(시험 있음).
- **한국어 검색 적중률(평가 세트 20개, 상위 5개 안에 정답): 20/20 = 100%.** 유형별: 조사 6/6, 일반 6/6, 2글자 3/3, 긴 문장 3/3, 동의어 2/2. 주의: 가짜 대화가 24건뿐이고 질문의 낱말이 본문과 많이 겹쳐 **쉬운 세트**입니다. 동의어 2문항도 "배포 스크립트", "컨테이너"처럼 겹치는 낱말 덕에 맞았습니다(진짜 동의어 검색은 못 합니다). 합격선과 더 어려운 세트는 사용자와 정해야 합니다.
- **과소 검색률(모델이 불러야 할 때 안 부른 비율):** 사용량 소진(HTTP 402)으로 **미실시**.
- **실제 모델 호출:** 2A-1에서 짧게 시험한 호출이 402였고, 이번에는 같은 이유로 다시 하지 않았습니다. **미실시**, 비용 $0.

## 4. 설계와 달라진 점
- 색인은 "세션이 끝날 때"가 아니라 **턴이 끝날 때마다** 증분으로 넣습니다(웹·Telegram은 세션이 끝나는 시점이 없고, 프로세스가 죽어도 잃지 않게). 세션 끝에서만 하는 것보다 안전해서 바꿨습니다.
- 한국어 조사는 꼬리 글자 목록으로 뗍니다(형태소 분석 아님). "재시작하는" → "재시작하"처럼 어색한 어간이 남을 수 있지만 부분 문자열 검색이라 맞습니다.
- 순위는 FTS 점수가 아니라 "일치한 낱말 개수, 최신순"입니다(질의 낱말을 OR로 모은 뒤 코드에서 정렬).
- `memory.index_tool_output`은 선언만 했고 켜도 도구 출력을 기록하지 않습니다(기본 제외 결정을 따르고 구현은 보류).
- `ohbuba doctor`의 색인 건전성 알림과 `/기억 검색` 명령 연결은 지시대로 2A-4·2A-5에서 합니다(`SessionLog.check()`, `rebuild()`, `search()`는 준비됨).

## 5. 남은 위험, 사용자가 정할 것
- 평가 세트가 작아 100%는 낙관적입니다. 합격선과 세트 확대 여부.
- 기록은 `state.db`에 평문으로 저장됩니다(사용자 발화는 저장 전에 비밀값 가리기를 거친 문장입니다).
- 보관 기간(기본 무제한)을 정해 주세요.

## 6. 비용
$0(실제 호출 없음).
