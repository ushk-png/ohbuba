# Rev 1.6 보고서: 비git 폴더 편집 안전망

## 1. 변경 요약
| 파일 | 내용 |
|---|---|
| `safety/backup.py`(신규) | 백업 보관소(700/600 권한, 첫 원본만), 세션 `manifest.json`, 복원, 7일 정리, 셸 `mv`/`cp` 덮어쓰기 판별 |
| `safety/gate.py` | 비git `files_edit`의 세션당 1회 경고 카드(`warn_once`/`confirm_each`/`block`), 백업을 못 하는 파일(비밀값·10MB 초과·세션 200MB 초과)은 카드에 알림, `mv`/`cp` 덮어쓰기 카드와 승인 직후 백업 |
| `tools/files_edit.py`, `descriptions/files_edit.md` | 비git 폴더에서 승인 뒤 수정과 새 파일 생성, 쓰기 직전 백업. 승인 표시가 없거나 `block`이면 기존 오류 |
| `tools/git_push.py` | 비git이면 "이 폴더는 git 저장소가 아니라 push할 수 없음"(도구 오류로 분류) |
| `commands.py` | `/백업 목록`, `/백업 복원 <세션ID>`(기존에 사용자에게 보이는 되돌리기 명령이 없어 새로 추가) |
| `setup_commands.py` | `ohbuba doctor`가 7일 지난 백업을 정리하고 삭제 목록을 로그와 점검 결과에 남김 |
| `config_schema.py`, `kernel/loop.py`, `tools/base.py` | 설정 `safety.*` 5개(기본값 있음), 백업 보관소 연결 |
| `tests/test_rev16_nongit_edit.py` | 시험 |

PR: 아래 §8. CI 결과는 PR 확인 뒤 사용자에게 따로 알립니다.

## 2. T1~T9 (모델 없음, 로컬 전체 1239건 통과)
| # | 결과 | 시험 |
|---|---|---|
| T1 | 통과 | 첫 편집에 경고 카드, 허용 뒤 두 번째 편집은 카드 없음 |
| T2 | 통과 | 거부하면 파일 그대로, "사용자가 이 행동을 거절했습니다", 감사 `denial` |
| T3 | 통과 | 첫 수정 전 백업, 두 번째 수정은 백업을 덮어쓰지 않음(내용 비교) |
| T4 | 통과 | 새 파일은 백업 없음, 매니페스트 `created`에 기록 |
| T5 | 통과 | `.env`와 12MB 파일은 백업을 건너뛰고 카드에 알림(큰 파일은 거부하면 수정되지 않음), 매니페스트 `skipped` |
| T6 | 통과 | 복원이 원본으로 되돌리고, 새 파일은 목록만 보이고 지우지 않음 |
| T7 | 통과 | `git_push`가 명확한 오류, 감사 `tool_error`(`denial` 아님) |
| T8 | 통과 | `cp`/`mv`는 덮어쓸 때만 카드(경고 줄 포함, 원본 백업), 단순 이동·복사는 카드 없음, 거부하면 대상 유지 |
| T9 | 통과 | git 폴더는 카드·백업 없이 기존 작업 복사본 흐름. 기존 테스트 1226건 변경 없이 통과 |
추가: 설정 `block`/`confirm_each`/알 수 없는 값(`warn_once`로 처리, 카드에 안내), 7일 정리 시험 통과.

## 3. H4 (E2 재검증)
**미실시: 사용량 소진.** 사전 점검(가짜 PATH, 임시 HOME)은 통과했고 모델 호출이 HTTP 402로 즉시 거절됐습니다. 비용 $0. 충전 뒤: `python evals/phase1/run.py --only E2 --total-limit 0.5 --out reports/eval4`

## 4. 남은 위험
- **H3가 못 잡는 쓰기**(이번에 고치지 않음): 리다이렉션 `>`/`>>`, `tee`, `sed -i`·`perl -i`, `dd`, `rsync`, `install`, `truncate`, `git checkout/restore`, 글롭(`cp *.txt dir/`), 파이프·`$()` 결합 명령, `cp -t`/`mv -t`, `find -exec`, Python/Node 같은 스크립트가 파일을 쓰는 경우, PowerShell 명령(`Copy-Item`, `Move-Item`, `Set-Content`)과 Windows `copy`/`move`. 작업 공간 밖 경로는 백업 대상이 아닙니다.
- 셸의 삭제는 Rev 1.5 카드가 있지만 백업은 없습니다(`rm`은 되돌릴 수 없음 경고만).
- 백업 보관소는 `~/.ohbuba/` 아래 평문입니다. 비밀값처럼 보이는 파일은 백업하지 않지만 이름 규칙으로만 판단합니다.
- 백업 정리는 `ohbuba doctor` 실행 때만 합니다(시작 시 자동 정리는 넣지 않음).
- 세션 1회 경고는 허용 뒤 같은 세션의 모든 비git 폴더 편집에 적용됩니다(폴더별 구분 없음).

## 5. 사용자가 정할 것
- 시작 시에도 오래된 백업을 자동 정리할지(지금은 doctor만).
- 셸 `rm` 전에도 백업을 만들지.
- `mv`/`cp` 판별 범위를 넓힐지(§4 목록).

## 6. 세 OS
로컬은 macOS에서만 돌렸습니다. Linux·Windows는 PR의 CI(ubuntu·macos·windows × py3.11·3.13)로 확인합니다. 권한 700/600은 Windows에서는 적용하지 않습니다.

## 7. 설계서와 달라진 점
없음(요청대로 구현). 설정 `safety.non_git_edit`의 알 수 없는 값은 오류 대신 `warn_once`로 두고 카드에 알립니다.

## 8. 브랜치
`fix/non-git-edit-safety`. 기반은 PR #18의 브랜치(`fix/nongit-delete`, #18 미병합)입니다. #18을 먼저 병합하세요.
