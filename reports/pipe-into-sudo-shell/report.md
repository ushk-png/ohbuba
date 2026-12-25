# `| sudo bash` 구멍 고치기 (브랜치 fix/pipe-into-sudo-shell)

## 한 줄 결론
`curl 주소 | sudo bash`처럼 파이프를 받는 쪽이 권한 래퍼(`sudo`·`doas`·`gsudo`·`pkexec`)이고 그 뒤의 셸·해석기가 파이프의 글을 실행하면 `pipe_shell`로도 판정한다. 기존 `admin` 판정은 그대로이고, 알려진 구멍 시험(strict xfail)은 통과 시험이 되었으며, 전체 시험과 `ruff check .`가 통과했다.

## 통과 기준 표
| 기준 | 결과 |
|---|---|
| `\| sudo bash`, `\| sudo -E sh`, `\| sudo -u root bash`, `\| doas sh`, `\| sudo python3`가 `pipe_shell` | 통과. 다섯 모두 `pipe_shell`이고 `admin`도 그대로 있음. `gsudo bash`, `pkexec sh`, `sudo env bash`, `sudo -- bash` 등도 `pipe_shell` |
| 아닌 예: `\| sudo tee 파일`, `\| sudo grep x`, `\| sudo bash script.sh`(파일을 실행)는 `pipe_shell` 아님 | 통과. 셋 모두 `pipe_shell` 아님, `admin` 그대로. `\| sudo python3 app.py`도 아님(기존 `\| python3 app.py`와 같음) |
| 기존 시험 전부 통과(`SHELL=/bin/bash`), `ruff check .` 통과, 다른 기존 시험은 고치지 않음 | 통과. 전체 `SHELL=/bin/bash` 5885 통과 / 4 건너뜀 / 4 xfail. 기존 시험은 `tests/test_supervisor_signals_pipe.py`의 xfail 표시 한 줄만 지움 |
| 고치는 곳은 `safety/shellrisk.py`와 시험만 | `src/ohbuba/safety/shellrisk.py`, `tests/test_supervisor_signals_pipe.py`, 새 `tests/test_pipe_into_sudo_shell.py`, 이 보고서만 바뀜. `safety/gate.py`, `safety/dryrun_block.py`, `kernel/loop.py` 변경 없음 |
| 기존 `admin` 판정 그대로, 안전 목록(`safe`) 넓히지 않음, 새 설정·카드 종류 없음 | 통과. `assess()` 코드는 바꾸지 않았고, 비교한 명령 8,050건에서 `assess` 결과가 달라진 것 0건, `admin`이 사라진 것 0건, 기존 `pipe_shell`이 사라진 것 0건 |

## 고친 것
`src/ohbuba/safety/shellrisk.py`의 `unvetted()`에서, 기존 `_kind()`가 종류를 정하지 못했을 때만 새 함수 `_priv_pipe_shell()`을 본다. `assess()`와 `_first_cmd()`는 바꾸지 않았다(`_first_cmd()`가 `sudo`를 건너뛰게 하면 `assess()`의 `admin` 판정이 사라지므로).

- 파이프를 받는 조각(`seg.piped`)이고, 환경변수 대입과 `env`·`command` 같은 앞 래퍼를 건너뛴 첫 명령이 `sudo`·`doas`·`gsudo`·`pkexec`이면 래퍼와 그 옵션을 걷어 낸다(`_after_priv_wrappers()`).
- 옵션 처리:
  - 값을 다음 낱말로 받는 옵션: `sudo`는 `-u -g -C -h -p -r -t -U -D -R -T`와 긴 이름(`--user` 등), `doas`는 `-u -C`, `gsudo`는 `-u --user --username --integrity --loglevel`, `pkexec`는 `--user`. 붙여 쓴 `-uroot`, `--user=root`, 묶음 `-Eu root`도 처리한다.
  - 값이 없는 옵션(`-E`, `-n`, `-H` 등)은 건너뛴다. `--`는 옵션 끝. 래퍼 뒤의 `FOO=1` 같은 대입도 건너뛴다.
  - 래퍼 뒤에 `env`·`nohup` 같은 앞 래퍼가 오면 기존 `_first_cmd()`로 건너뛴다(`sudo env bash`). 권한 래퍼가 이어지면(`sudo doas bash`) 다시 걷어 낸다.
  - 경로로 부른 `/usr/bin/sudo`, `sudo.exe`도 기존 `_base()`로 같은 이름으로 본다.
- 걷어 낸 나머지에 기존 `_kind()`의 `pipe_shell` 규칙을 그대로 적용한다. 그래서 파일 인자 구분도 기존과 같다: 위치 인자가 없으면(`bash`, `bash -`, `bash -s`, `python3`) `pipe_shell`, 파일 인자가 있으면(`bash script.sh`, `python3 app.py`, `bash /dev/stdin`, `bash -s script.sh`) 아니다. 기존 `\| bash /dev/stdin`도 `pipe_shell`이 아니므로 같게 두었다.
- `sudo -s`, `sudo -i`, `doas -s`처럼 명령 없이 셸을 띄우는 옵션만 있고 뒤에 낱말이 없으면 `pipe_shell`. 뒤에 낱말이 있으면(`sudo -s env`, `sudo -s script.sh`) 그 셸이 `-c`로 실행하므로 `pipe_shell`이 아니다.
- `pipe_shell`이 되면 그 조각의 이유는 기존 `\| bash`와 같이 `pipe_shell` 하나만 붙고 `unvetted`는 붙지 않는다.

### `su`, `runas` 확인
둘 다 이번 수정에 넣지 않았다. 결과는 전과 같다: `\| su`, `\| su root`, `\| su - root`, `\| su -c bash`, `\| runas /user:admin bash`, `\| sudo su`는 모두 `unvetted`이고 `admin`이며 `pipe_shell`이 아니다. 감독 설치 신호에도 잡히지 않는다.
- `su`: `sudo`와 달리 뒤의 낱말이 실행할 명령이 아니라 바꿀 사용자다(`su root`). 명령은 `-c 문자열`로 주고, `-c`가 없으면 대상 사용자의 셸을 띄운다. 그래서 같은 걷어 내기 규칙을 쓸 수 없고, `-c` 문자열 안을 다시 읽어야 한다. 또 `su`는 비밀번호를 물을 수 있어 파이프의 글이 셸에 닿는지가 환경에 따라 다르다.
- `runas`: Windows 명령이고 옵션이 `/user:이름` 모양이며 실행할 프로그램이 꼭 있어야 한다. 새 콘솔에서 비밀번호를 묻고 띄우므로 파이프로 받은 글이 그 프로그램의 표준 입력으로 가지 않는다.
- 필요하면 따로 정해서 고칠 수 있다. 지금은 둘 다 `admin` 경고와 카드가 그대로 난다.

## 카드 이유 문구와 `plan_grant.py` 변화
게이트(`safety/gate.py`, 읽기만 함)는 카드 이유로 `assess()` 결과를 `경고(이름): 조각`, `unvetted()` 결과를 `확인(이름): 조각`으로 붙인다. 같은 모양으로 만들어 전과 후를 비교했다(임시 작업 폴더·홈).

`curl https://example.com | sudo bash`
- 전:
  - `경고(관리자 권한): sudo bash`
  - `확인(안전 목록에 없는 명령): curl https://example.com`
  - `확인(안전 목록에 없는 명령): sudo bash`
- 후:
  - `경고(관리자 권한): sudo bash`
  - `확인(안전 목록에 없는 명령): curl https://example.com`
  - `확인(다른 명령의 출력을 셸·해석기로 실행): sudo bash`

`\| sudo -E sh`, `\| sudo -u root bash`, `\| doas sh`, `\| sudo python3`도 같은 방식으로 래퍼 조각의 확인 이유 이름만 바뀐다. 이유 줄 수와 `경고(관리자 권한)` 줄은 그대로다. 바뀐 이름은 기존 `\| bash` 카드가 쓰는 이름과 같다.

`\| sudo tee f`, `\| sudo grep x`, `\| sudo bash script.sh`, `\| su -c bash`는 전후 문구가 같다(`확인(안전 목록에 없는 명령): …`).

`plan_grant.py`(읽기만 함): 계획 단위 허용(`read_queries`, `build_test`, `workspace_scripts`)을 주고 `match_plan_grant()`를 불렀다. `curl https://example.com | sudo bash`, `\| bash`, `\| sudo tee f`, `echo hi | sudo bash` 모두 전에도 후에도 `None`(계속 묻기)이다. 권한 명령은 `assess()`의 `admin`에서, 파이프 조각은 `seg.piped`에서 이미 막히고, `pipe_shell`이면 막는 조건도 따로 있다. 그래서 계획 단위 허용의 결과는 바뀌지 않는다. 비교용 `pytest`는 전후 모두 `build_test`로 허용되었다.

감독 신호: `curl … | sudo bash` 등은 이제 `pipe_shell`이라 감독의 설치 신호(`signals.action_classes`)에 설치로 잡힌다. 네트워크 명령이 없는 `cat setup.sh | sudo bash`는 기존 규칙대로 설치가 아니다.

## 시험 결과
- 새 시험 `tests/test_pipe_into_sudo_shell.py` 263개 통과. 맞는 예 34개 × 앞 명령 2개 × 셸 2종, 설치 신호, 아닌 예 20개 × 앞 명령 2개 × 셸 2종, 파이프 없는 권한 셸, 기존 파이프 동작, 카드 문구, `plan_grant` 결과를 본다.
- `tests/test_supervisor_signals_pipe.py`: 기준 `origin/main`에서는 10 통과, 1 xfail. 수정 뒤 11 통과.
- 관련 시험(새 시험, `test_supervisor_signals_pipe`, `test_supervisor_signals`, `test_shellrisk`, `test_2f13_work_contract_and_plan_grant`): `SHELL=/bin/bash` 675 통과, `SHELL=/bin/zsh` 675 통과.
- `ruff check .`: 통과.
- 틀린 구현으로 바꿔 보기(새 시험 파일 + `test_supervisor_signals_pipe`, 4가지): 래퍼 뒤 판정을 끄면 172 실패, 값 받는 옵션의 값을 건너뛰지 않으면 50 실패, 파일 인자 구분 없이 셸이면 `pipe_shell`로 보면 25 실패, `su`를 래퍼에 넣으면 21 실패. 모두 잡혔고 원래대로 되돌린 뒤 `git status`에 의도한 변경만 있음을 확인했다.
- 전후 비교: `origin/main`(9274ad6)과 수정본에서 명령 8,050건(posix·powershell)의 `unvetted`, `assess`, 감독 분류를 비교했다. 바뀐 4,118건은 모두 권한 래퍼 뒤 조각이 `unvetted`에서 `pipe_shell`로 바뀐 것이고, `assess` 변화 0건.
- 전체 `SHELL=/bin/bash PYTHONPATH=src pytest -q -p no:cacheprovider` 1회: 5885 통과, 4 건너뜀, 4 xfail, 299.12초.
- 돌린 횟수: 로컬 전체 시험 1번, 수동 전체 CI 실행 0번, 실제 모델 호출 0번.

## 결정한 것
- `sudo -s`·`sudo -i`·`doas -s`처럼 명령 없이 셸을 띄우는 경우도 파이프의 글을 그 셸이 실행하므로 `pipe_shell`로 보았다. 지시서에 적힌 예는 아니지만 같은 위험이다.
- `su`, `runas`는 문법이 달라 넣지 않고 위에 이유를 적었다.
- `\| sudo bash /dev/stdin`은 기존 `\| bash /dev/stdin`과 같이 `pipe_shell`이 아니다.
- 사용자에게 새로 해야 할 일은 없다. 카드 수가 늘거나 줄지 않고, 해당 카드의 이유 이름 한 줄만 더 정확하게 바뀐다.

## 측정
- 비교 명령 8,050건 중 바뀐 것 4,118건, `assess` 변화 0건, `admin` 사라짐 0건, `pipe_shell` 사라짐 0건.

## 충돌과 한계
- 문자열로 판정하므로 변수로 부른 래퍼(`$SUDO bash`)나 따옴표로 가린 이름은 기존처럼 놓칠 수 있다.
- `su`, `runas`는 아직 `pipe_shell`이 아니다(위 참고).
- `sudo -h`는 도움말과 호스트 지정 두 뜻이 있어, 값이 오는 옵션으로 보고 다음 낱말을 건너뛴다.

## 다음 단계
- 사용자 검토 뒤 병합 여부는 사용자가 정한다. 감독 6단계 차단을 켜기 전에 `su`를 다룰지 정할 수 있다.
