# Rev 1.6(#19)을 main으로 들이기와 병합 PR 누락 점검

브랜치: fix/bring-rev1.6-to-main (origin/main 3f60c15에서 시작)

## 1. 병합된 PR 점검 결과

gh pr list --state merged --limit 100 의 33개 PR을 모두 확인했다. 머지 커밋이 main의 조상인지 보고, 아니면 git cherry(패치 ID)로 내용이 main에 있는지 확인했다(스쿼시/다시 쌓은 경우 포함).

| PR | 기준 브랜치 | main에 있나 | 확인 방법 |
|---|---|---|---|
| #1, #4~#17, #20, #22~#27, #31, #32, #33 | main 또는 상위 단계 브랜치 | 있음 | 머지 커밋이 main의 조상 |
| #2 | step/1-min-path | 있음 | 같은 패치가 main에 있음(누락 커밋 0) |
| #3 | step/2-tools | 있음 | 같은 패치(누락 0) |
| #21 | feat/2a-1-provider-recovery | 있음 | 같은 패치(누락 0) |
| #28 | feat/2b-1-schedules | 있음 | 같은 패치(누락 0) |
| #29 | feat/2b-2-unattended | 있음 | 같은 패치(누락 0) |
| #30 | feat/2b-3-limits | 있음 | 같은 패치(누락 0) |
| **#18** | fix/phase1-eval | **없었음** | d800ba3이 main에 없음 |
| **#19** | fix/nongit-delete | **없었음** | d800ba3(#18), f9b15f7이 main에 없음 |

원격 브랜치 기준으로도 main에 없는 내용은 fix/phase1-eval, fix/nongit-delete, fix/non-git-edit-safety 세 곳뿐이고, 모두 위 두 커밋이다. 그 밖에 빠진 내용은 없다.

- #18 Rev 1.5: 비git 폴더 삭제 허용과 경고(G1), 거절과 도구 오류 구분(G2), 도구 점검 보고(G3). PR 본문에 E2 재실행은 못 했다고 적혀 있다(402).
- #19 Rev 1.6: 비git 폴더 편집 안전망(경고 카드, 백업, 복원), git_push 안내, mv/cp 덮어쓰기 카드. #18 위에 쌓여 있어 함께 들였다.

## 2. 들인 것

| 커밋 | 내용 |
|---|---|
| db20075 | Rev 1.5(#18, 원 커밋 d800ba3) |
| efb39d2 | Rev 1.6(#19, 원 커밋 f9b15f7) |
| d433154 | Rev 2.2·2-B와의 맞춤(아래 4절) |

원 커밋은 저장소 작성자 설정 그대로 새 커밋으로 다시 만들었다(원 커밋 번호는 메시지에 남김).

Rev 1.6이 하는 일:
- git이 아닌 폴더에서 files_edit: 고위험 경고 카드(safety.non_git_edit: warn_once 기본 | confirm_each | block). warn_once면 같은 세션에서 한 번만 묻는다.
- 처음 고치기 직전 원본을 ~/.ohbuba/backups/<세션>/<폴더 해시>/ 에 복사하고 manifest를 남긴다(파일 10MB, 세션 200MB, 7일 보관 기본값. 비밀 파일과 큰 파일은 백업하지 않고 카드에 그렇게 적는다).
- 셸 mv/cp가 이미 있는 파일을 덮어쓰면 경고 카드와 백업.
- /백업 목록, /백업 복원 <세션ID>.
- git이 아닌 폴더에서 git_push는 분명한 도구 오류로 안내.

## 3. 충돌과 해결

| 파일 | 충돌 | 해결 |
|---|---|---|
| kernel/loop.py (Rev 1.5) | 무인 실행의 refused/max_steps 처리 vs 도구 오류 구분 | 둘 다 유지. ToolError는 tool_error=True 결과와 감사 기록 tool_error |
| safety/approval.py | 범위 표시 줄 vs 경고 맨 위 표시 | 둘 다 유지(이유 목록에서 경고 중복 제거) |
| safety/gate.py | 2-B 권한 스냅샷(allowed_scopes, scope_exempt, web_port)과 Rev 2.2 보호 항목 vs nongit 인자, 경고 상수, 태그 | 생성자 인자와 본문을 모두 유지. Verdict는 scope, protected(2-B/2.2)와 tags(Rev 1.6)를 함께 담는다 |
| commands.py | 도움말과 /기억, /예약 vs /백업 | 기존 항목 유지하고 /백업 추가 |
| config_schema.py | provider.retry/memory 키 vs safety.* | 둘 다 유지 |
| tools/base.py | ToolEnv의 session_log, memory 등 vs backup | 둘 다 유지 |

## 4. 2-B·Rev 2.2와의 관계(맞춤 커밋)

- **safety.* 를 보호 항목에 추가**(Rev 2.2). 모델이 config 변경으로 비git 경고·백업을 끄거나 약하게 할 수 없다. 원격 변경도 기존 규칙대로 막힌다. 웹 설정의 '승인과 안전' 묶음에 표시.
- **예약 실행에도 백업이 붙는다.** UnattendedRunner가 만드는 커널도 세션 백업을 갖는다.
  - 비git 폴더 files_edit는 고위험 카드라, #33의 저장 때 확인(nongit_edit_confirmed)이 있어도 무인 승인이 미리 허용하지 않는다. '범위 밖의 일이 필요할 때' 설정대로 멈춤/건너뜀/사람에게 묻기로 간다. 사람이 승인하면 백업 후 고친다. (Rev 1.6 이전 main에서는 비git 폴더 files_edit 자체가 안 됐으므로 약해진 것은 없다.)
  - 승인 범위에 reversible이 있는 확인된 예약에서 mv/cp 덮어쓰기는 무인 승인으로 진행되며 원본이 백업된다(시험으로 확인).
- **#33의 한 번 확인은 그대로** 두고, 경고 문구(NONGIT_WARNING, ACK_NOTE, SCOPE_RISK, 웹 라디오 설명과 목록 안내)에 'files_edit 편집과 mv/cp 덮어쓰기만 백업되어 /백업 복원으로 되돌릴 수 있고, 그 밖의 셸 명령이 바꾼 내용은 백업되지 않는다'를 넣었다.
- config_version은 올리지 않았다. 새 키는 모두 기본값이 있고 기존 키의 뜻이 바뀌지 않아 이전(migration)이 필요 없다.

### 셸 명령에 대한 Rev 1.6의 범위
Rev 1.6은 셸에서 mv/cp 덮어쓰기만 알아본다(경고 카드 + 백업). 셸 rm은 Rev 1.5의 비git 경고 카드가 붙는다. sed -i, 리다이렉션(>), 파이프, 글롭, 스크립트 실행 같은 다른 쓰기는 경고도 백업도 없다. 예약에서 reversible 범위이면 이런 셸 쓰기는 기존처럼 무인 허용된다. 새 정책은 만들지 않았고 문구로만 알린다.

## 5. 시험

- 들인 시험: tests/test_rev15_nongit_delete.py 8개, tests/test_rev16_nongit_edit.py 13개
- 새 시험: tests/test_rev16_main_reconcile.py 4개(예약 실행 files_edit 미허용, 예약 실행 cp 덮어쓰기 백업, safety.* 보호, 문구)
- 전체: 1530개 통과(작업 전 main 1505개, 새로 25개). ruff 통과.
- 모두 가짜 모델, 임시 HOME, 가짜 PATH로 돌렸다. 실제 모델 호출 없음.
- reports/eval3, reports/eval4는 원 PR의 평가 보고서를 그대로 들인 것이다(이번에 다시 돌리지 않음).

## 6. CI

PR에서 확인(아래 PR 본문 참고).

## 7. 결정과 질문

1. 확인된 예약(nongit_edit_confirmed)에서 비git files_edit를 미리 허용할지: 지금은 허용하지 않는다(고위험 카드). 새 정책이라 넣지 않았다. 원하면 후속으로.
2. 셸 쓰기(sed -i, >)의 비git 경고·백업: 지금은 없다. 후속 여부 결정 필요.
3. /백업 복원은 원격 채널(Telegram)에서도 제한 없이 된다(Rev 1.6 그대로). 원래 파일로 되돌리는 동작이라 그대로 두었다. 이 컴퓨터에서만 허용할지 결정 필요.
4. safety.* 를 보호 항목에 넣었다. 되돌리길 원하면 한 줄 변경.
