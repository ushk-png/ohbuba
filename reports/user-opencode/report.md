# OpenCode 연동 PR2: `user_opencode` 실행기 보고서

## 한 줄 결론
사용자 도구에 `runner: opencode`를 더해, 버전 대조·작업 폴더 검사·새 브랜치·임시 키(릴레이는 실행 중에만)로 OpenCode를 돌리는 경로를 만들었다. 실제 모델·실제 OpenCode 호출은 0회(가짜 실행 파일과 가짜 모델).

## 바뀐 것
- `skills/toolmeta.py`: tool.yaml 키 `runner`(kind/program/version) 하나 추가(D6 범위의 공개 정의 확장). 명령줄은 `program --standalone run --model ohbuba/relay {task}`로 고정.
- `skills/opencode_runner.py`(새): 버전 대조, 작업 폴더 검사, 브랜치·시작 커밋, 자식 환경, 키 발급·폐기.
- `skills/executor.py`: `env_override`(환경을 코드가 통째로 정함), `task`는 여러 줄 허용(NUL·8000자 제한).
- `apps/runtime.py`·`apps/relay.py`: `release_coding`(키 폐기 후 다른 키가 없으면 릴레이 닫기), `has_keys`.
- `skills/toolrisk.py`·`tools/user_tool.py`·`skills/toolstore.py`: 읽기 하향 불가, 원격·예약·무인 거절, 카드 문구, 검토 힌트.
- 시험 `tests/test_user_opencode_runner.py` 28개, 문서 `docs/tools.md`.

## 결정한 것
- OpenCode 권한: `webfetch`·`websearch`·`external_directory`를 deny로 설정(키 이름이 OpenCode와 안 맞으면 효과가 없을 수 있음. 실제 OpenCode로는 확인하지 못함).
- `OPENCODE_CONFIG_CONTENT`(모델·update 덮어쓰기)와 `OPENCODE_DISABLE_PROJECT_CONFIG=1`은 파일럿(PR #231)에서 확인한 동작에 따른다. 이번 PR에서는 가짜 실행 파일이 환경에 들어왔는지만 시험했다(실제 효과는 못 확인).
- 시간 제한·본문 상한 등 D3/D4 숫자는 바꾸지 않았다.
- 사용자 편의: 새로 늘어난 일은 도구 정의 한 번(경로·버전 등록)과 복사본 폴더 준비뿐. 매 호출 승인 카드는 기존 규칙 그대로.
- 결과 확인 검사는 PR3로 남겼다.

## 시험
- 맞는 예시: 정의 통과, 환경·브랜치·릴레이 수명, 키 폐기, 실패 실행 정리, 도구 경로 실행.
- 틀린 예시 적발: 상대 경로·다른 프로그램·버전 형식·옵션 인자·command 병용·read 선언, 버전 불일치, 더러운 폴더, 비 git 폴더, 금지 폴더, 원격 채널.
- 틀린 구현 5개(키 폐기 생략, 버전 비교 무시, 더러운 폴더 허용, 환경 통째 상속, `~/.ohbuba` 허용) 모두 시험이 적발했고, 원래대로 되돌렸다.
- 기존 시험 변경 없음. 처음 전체 실행에서 `test_exit_static`(stdout/stderr 속성 사용 금지)이 걸려 새 코드를 `Popen.communicate`로 고쳤다.
- 횟수: 로컬 전체 pytest 2회(1회차 1건 실패 → 수정 후 2회차 5048 통과), 수동 전체 실행 0, 실제 모델 호출 0.

## 검토 반영(같은 PR)
- 저장소 훅과 실행 설정을 끄고, git에는 필요한 환경만 넘긴다(모든 git 호출). 훅·설정이 실행되지 않음을 보는 시험과 git 호출마다 환경·옵션을 확인하는 시험을 추가했다.
- 추적하지 않는 파일 허용은 **그만뒀다**. 처음에는 임시 파일까지 막지 않으려고 허용했지만, 설계의 "커밋 안 한 변경 없음"과 맞추고 나중에 결과 변경에 섞이지 않게 하려고 막는다(무시 규칙에 걸린 파일은 허용). 사용자 편의: 시작 전에 깨끗한 복사본이 필요해진다.
- `timeout_sec` 기본값은 그대로 두고 `docs/tools.md`에 지정 방법(상한 25분)을 적었다.
- 시험: 틀린 구현 5개(훅 끄기 제거, fsmonitor 끄기 제거, git에 환경 통째 넘기기, 추적 안 된 파일 허용, 그리고 환경 확인 시험의 빈틈을 메우기 위한 추가 시험 뒤 재확인) 모두 적발됐다. 로컬 전체 pytest는 이 반영 뒤 1회 더 돌렸다(총 3회). 실제 모델·OpenCode 호출 0.
- 한계: 저장소 설정에 든 파일 변환(filter) 같은 항목은 이름을 알 수 없어 모두 끄지는 못한다. 샌드박스가 없으므로 검사일 뿐 차단이 아니다.

## 한계
- 샌드박스가 없어 작업 폴더 검사는 차단이 아니다. 설정·인증 파일 접근을 막지 못한다.
- 버전 대조는 실행 직전 한 번이라 그 뒤의 파일 교체는 막지 못한다.
- 실제 OpenCode와의 연결은 이번에 시험하지 않았다.
