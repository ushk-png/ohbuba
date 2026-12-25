# 2F-58 PR 4: 묻지 않을 셸 명령

## 한 줄 결론
`pip list·show·freeze`와 작업 폴더 안의 `git add·commit`은 기본 모드에서 카드 없이 통과합니다.

## 통과 기준 표
| 기준 | 결과 |
|---|---|
| `pip`·`pip3`·`python -m pip`의 `list`·`show`·`freeze` 통과, 설치·삭제·다운로드는 카드 | 통과 |
| 작업 폴더가 git 저장소일 때 `git add <안의 경로>`, `git commit -m`·`-am` 통과 | 통과 |
| `--amend`, `--no-verify`, `--author`, `-c user.*`, `git config`, `push`, 밖에서의 실행은 카드 | 통과 |
| 임의 코드 실행(`pytest`, `python3 main.py`, `make`)의 처리 | 바꾸지 않음 |

## 시험 결과
- 새 시험 `tests/test_shell_pass_pip_git.py`(허용 12, 카드 24, 그 밖). 기존 시험은 바꾸지 않았습니다. 게이트를 거쳐 실제 셸을 쓰는 1건은 Windows에서 건너뜁니다.
- 틀린 구현 4개 확인. 처음에 "pip install을 조회로 분류"는 적발되지 않았습니다(설치 판정이 앞에서 따로 걸리기 때문). 판정 함수를 직접 보는 시험을 더한 뒤 4개 모두 적발. 되돌린 뒤 `git status` 비어 있음.
- 로컬 전체 pytest 1번: 4757 passed, 3 skipped, 1 xfailed. 그 뒤 더한 시험 4건은 해당 파일만 다시 돌렸습니다. 수동 전체 실행 0, 실제 모델 호출 0.

## 결정한 것
- 자리는 `safety/shellrisk.py`의 안전 목록(`_Vetter.safe`)입니다.
- 지시보다 좁게 잡은 것(모두 카드): 적히지 않은 pip 옵션(`--outdated`, `--log`, `--python`, `--index-url` 등), 경로로 부른 `./pip`·`.venv/bin/python -m pip`, 앞에 환경변수 대입이 붙은 명령, `git add -A`, `cd`가 섞인 `git add`·`commit`, `git -C`.
- 사용자 수고는 줄어듭니다. 다만 `cd <폴더> && git commit …` 꼴은 여전히 묻습니다.

## 측정
실제 모델이 어떤 꼴로 명령을 쓰는지는 재지 않았습니다(호출 없음).

## 충돌과 한계
- **`git commit`은 저장소의 훅을 실행합니다.** 훅이 작업 폴더 안 파일이면(`core.hooksPath`, husky 등) 그 파일을 고친 뒤 커밋할 때 카드 없이 코드가 돕니다. 지금의 `pytest` 통과와 같은 성격입니다.
- `python -m pip`는 작업 폴더의 `pip.py`나 `pip/`를 먼저 불러옵니다. 이것도 `python -m pytest`와 같은 성격입니다. 막으려면 말씀해 주세요.
- `docs/approvals.md`는 PR 1~3도 고칩니다. 병합 때 충돌하면 뒤 PR을 다시 맞춥니다.

## 다음
2F-58의 PR 4개가 끝났습니다. M1은 사용자 결정 대기입니다.
