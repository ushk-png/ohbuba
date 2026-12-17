# 2F-7 보고서: 링크로 보호 항목에 닿는 구멍 막기 (B4)

## 1. 한 줄 결론

`main`(2c3f16e)에는 B4가 들어 있지 않았습니다. 작업 폴더 안 링크로 `~/.ohbuba/auth.json`·`config.yaml`·승인 규칙·비밀 파일·스킬 파일을 읽고 쓰고 지울 수 있었고, 이번에 새로 고쳤습니다.

## 2. 시험 결과

### 먼저 실패한 시험 (고치기 전, `main` 코드 + 새 시험)

새 시험 35개 중 **32개 실패, 3개 통과**. 실제로 본 것:

| 경로 | 고치기 전 동작 |
| --- | --- |
| `files_read notes.txt` (→ auth.json) | 사용자가 요청하면 알림 후 그대로 읽음. 결과 머리에 절대 경로가 보임(토큰 값은 기존 가리기로 `[비밀]`) |
| `files_read notes.txt` (→ config.yaml, approvals/rules.yaml, secrets, skills/…/SKILL.md) | 내용을 그대로 돌려줌 |
| `files_edit`, `files_delete` (→ auth.json) | 알림 후 진행(카드는 없지만 거부도 아님) |
| `cat` / `echo x >` / `rm notes.txt` | 셸이 그대로 실행(`cat`은 파일 내용 출력) |
| `grep … notes.txt` (→ config.yaml) | 보호 설정 내용이 그대로 출력됨 |
| 링크 → registry.json, skill_trash/ | **이미 거부됨**(2-E 스킬 보호가 링크를 푼 경로도 봄). 문구만 달라 시험이 실패했고, 시험을 그 문구로 맞춤 |

통과했던 3개: 파일 검색(`auth.json` 이름은 기존 민감 경로 목록으로 이미 건너뜀)과 오탐 없음 시험 2개.

### 고친 뒤

| 항목 | 결과 |
| --- | --- |
| 새 시험 `tests/test_2f7_protected_links.py` | 35개 통과 (Linux, Python 3.13) |
| 전체 시험 `pytest -q` | 2350 통과, 1 건너뜀(기존 미실시 1건), 3분 34초 |
| `ruff check .` | 통과 |
| CI(ubuntu·macOS·Windows × 3.11·3.13) | PR에서 확인. 결과는 PR 댓글이 아니라 최종 답에 적음 |

## 3. 적용 범위 표

링크(1단계·여러 단계·상대 경로)가 보호 항목을 가리킬 때, 세 승인 모드(고위험만 확인·중위험까지 확인·자동) 모두.

| | 파일 도구 | 셸 | 검색 |
| --- | --- | --- | --- |
| 읽기 | 거부(`files_read`) | 거부(`cat`, `grep … 링크`) | `files_search`: 보호 파일은 내용을 검색하지 않고 건너뜀 / 셸 `grep`: 거부 |
| 쓰기 | 거부(`files_edit`) | 거부(`echo x > 링크`, 리다이렉트 대상 포함) | 해당 없음 |
| 삭제 | 거부(`files_delete`) | 거부(`rm 링크`) | 해당 없음 |

- 거부는 카드·알림 없이, 허용 선택지 없이 합니다. 문구: `오류: 보호된 항목이라 열 수 없습니다: notes.txt → ~/.ohbuba/auth.json`. 설정 폴더가 홈 밖(사용자가 OHBUBA_HOME을 바꾼 경우)이면 `(OhBuba 설정 폴더)/auth.json`으로 보여 절대 경로를 숨깁니다.
- 감사 기록에는 `denial` 한 줄(`protected_link: …`)을 같은 짧은 표기로 남깁니다.
- 셸 명령의 단어, `--opt=값`의 값, 리다이렉트 대상을 모두 봅니다.
- 링크 삭제는 실제로는 링크만 지우지만, 지시서의 "거부 뒤에도 링크가 그대로" 기준에 맞춰 거부합니다.

### 결정한 것

- **보호 항목의 범위**: 링크를 푼 실제 경로가 설정 폴더 아래이고, 기존 `is_auth_file` 판정(auth·secret·token·session 등 이름, `config.yaml`, `approvals/rules.yaml`, `state.db`)에 걸리거나 첫 폴더가 `skills`·`tools`·`registry.json`·`skill_trash`·`approvals`인 경우. `approvals.`·`safety.*`·예산·`history.`·`skills.` 키는 모두 `config.yaml` 안에 있으므로 파일 단위로 막습니다.
- **직접 적은 경로는 기존 동작 그대로**: 경로 글자가 이미 설정 폴더 안을 가리키면(예: `~/.ohbuba/auth.json`) 이번 거부를 적용하지 않고 기존 판정(에이전트가 만들면 거부, 사용자가 적으면 알림 후 진행)에 맡깁니다. 링크는 사용자가 적은 글자와 실제 대상이 달라 요청 출처 판정이 맞지 않으므로 무조건 거부합니다. 직접 경로도 무조건 거부로 바꿀지는 사용자 결정 사항입니다.
- 링크를 풀지 못하면(깊이 40 초과, 순환, 이름이 너무 김) 기존처럼 글자 기준 판정만 합니다(`safety/paths.py:follow_links` 재사용).
- `ohbuba` 셸 명령 보호, 일반 민감 경로 카드, 사용자가 터미널에서 직접 쓰는 `ohbuba` 명령은 바꾸지 않았습니다.

### 바꾼 파일

- `src/ohbuba/safety/scope.py`: `protected_link_target`, `shell_protected_links`, `shown_target`, 거부 문구 추가
- `src/ohbuba/safety/gate.py`: 스킬 보호 검사 바로 뒤에 링크 보호 검사(카드 전에 거부)
- `src/ohbuba/tools/files_search.py`: 검색이 링크로 닿는 보호 파일을 건너뜀(게이트는 검색 인자만 보므로, 검색 중에 만나는 링크는 도구 안에서 걸러야 함)
- `tests/test_2f7_protected_links.py`: 새 시험

## 4. 못 돌린 것과 이유

- Windows·macOS: 이 작업 환경은 Linux라 직접 돌리지 못했고 CI로만 확인합니다. Windows에서 링크를 만들 권한이 없으면 링크 시험은 "미실시"로 건너뜁니다(`sensitive_rig.link`가 건너뜀).
- 셸 시험(`cat`·`echo >`·`rm`·`grep`)은 posix 명령으로 썼기 때문에 Windows에서는 건너뜁니다. PowerShell 명령 모양의 시험은 넣지 않았습니다.
- 실제 웹 서버나 실제 `~/.ohbuba`로는 돌리지 않았습니다(지시서대로 임시 HOME·가짜 모델만).

## 5. 범위 밖이라 고치지 않은 문제

- `src/ohbuba/safety/gate.py:326`: 직접 경로의 보호 읽기 판정이 상대 경로를 작업 폴더가 아니라 프로세스의 현재 폴더 기준으로 풀고, `is_auth_file`을 글자(링크 이름)로 봅니다. 링크 경우는 이번 검사가 앞에서 막으므로 구멍은 아니지만, 판정이 두 곳으로 나뉘어 있습니다.
- `src/ohbuba/skills/guard.py:47`: 셸 명령의 스킬 보호는 글자 검사만 하므로, 링크로 `skills/`에 쓰는 셸 명령은 이번 B4 검사가 막습니다(이제 막힘). 두 검사를 하나로 합칠지는 정리 과제입니다.
- `src/ohbuba/safety/scope.py:252`: `shell_protected`도 글자 기준이라 링크를 보지 않습니다(이번 B4 검사가 앞에서 막음).
