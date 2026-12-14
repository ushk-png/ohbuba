# M1 맥 설치와 개발 실행 보고서

## 1. 한 줄 결과
**통과.** 이 맥(Apple Silicon, macOS 26.4, Python 3.12)에서 설치 스크립트, `ohbuba dev` 자동 재시작, LaunchAgent 서비스 전체 흐름을 실제로 한 번 돌려 확인했다. 새 시험 23개를 더해 전체 1138개가 로컬에서 통과했다. 모델 호출 없음($0).

## 2. 만든 것
| 항목 | 설명 |
| --- | --- |
| `scripts/dev-setup.sh` | Python 3.11+ 찾기(3.13→3.11 순), `.venv` 만들기(`uv`가 있으면 사용), 편집 모드 설치(`.[channels,attachments]`), `ohbuba doctor --offline`, 편집 모드 확인. root 실행과 비macOS 실행은 거부, sudo 없음, 여러 번 실행해도 안전 |
| `ohbuba dev` | 웹+Telegram을 자식 프로세스로 켜고 소스 폴더(웹 정적 파일 포함)와 설정 파일을 감시. 변경은 마지막 변경 뒤 1초가 지나야 한 번만 재시작(`devrun.py`) |
| `ohbuba run` | 메시지 없이 실행하면 웹 화면을 켠다(자동 재시작 없음). `ohbuba run "메시지"`는 기존대로 한 번 처리하고 끝 |
| `ohbuba service install\|start\|stop\|restart\|status\|logs\|uninstall` | 사용자 계정 LaunchAgent(관리자 권한 불필요). 로그인 때 자동 시작은 기본 꺼짐(`install --autostart`로 켬). 설치 때와 README에 키체인 허용 창 안내(`service.py`) |
| 로그 | `~/.ohbuba/logs/ohbuba.log`, 파일당 5MB, 3개 돌려 쓰기, 권한 600, 비밀 값·일회용 접속 토큰·홈 경로를 가려서 기록(`logs.py`) |
| 끊긴 작업 알림 | 재시작·종료(SIGTERM)로 진행 중 작업, 대기 작업, 승인 대기 카드가 끊기면 표시(채널과 개수만, 내용은 안 남김)를 남기고 다음 시작 때 웹과 해당 채널에 알림(`interrupt.py`) |
| 재시작 약속 | `ohbuba.restart`: `restart_mode()`("dev"/"service"/"none")와 `request_restart() -> RestartResult(mode, ok, message)` (아래 3번) |
| 포트 충돌 안내 | 요청한 포트가 쓰이면 다음 빈 포트로 켜면서 누가 쓰는지(`이름(pid)`만, `lsof` 조회) 설명한다. 다른 프로그램을 종료하지 않는다(`portinfo.py`) |
| 웹 서버(additive) | `WebServer(session_file=, login_file=)`: 개발 실행·서비스에서 재시작해도 로그인한 브라우저가 이어지도록 쿠키의 **해시만** 파일(600)에 둔다. 일회용 접속 주소 파일은 한 번 쓰면 지워진다 |

## 3. M2가 쓰는 재시작 약속(확정)
```python
from ohbuba.restart import restart_mode, request_restart, RestartResult
restart_mode()       # "dev" | "service" | "none"
request_restart()    # 요청만 하고 바로 돌아온다. RestartResult(mode, ok, message)
```
- dev: `~/.ohbuba/restart.request`를 남기면 감시자가 즉시(묶음 대기 없이) 재시작한다.
- service: `launchctl kickstart -k gui/<uid>/<label>`을 떨어진 프로세스로 실행한다(응답을 보낸 뒤 이 프로세스가 내려간다).
- none: `ok=False`와 "터미널에서 다시 실행" 안내 문구.
- 재시작 중 화면은 다시 연결될 때까지 기다려야 한다. 로그인한 브라우저는 쿠키가 이어져서 다시 로그인하지 않는다(위 웹 서버 항목, `OHBUBA_PERSIST_SESSIONS`가 켜진 dev·service에서만).

## 4. 통과 기준 점검표
| 항목 | 결과 |
| --- | --- |
| 깨끗한 폴더에서 `dev-setup.sh` 한 번으로 설치되고 `doctor`가 통과 | **실제 확인**(저장소를 새로 clone한 임시 폴더, 점검 6개 통과 0 실패). 두 번째 실행도 문제 없음 |
| `ohbuba dev` 중 소스 한 줄을 바꾸면 자동 재시작되고 변경이 보임 | **실제 확인**(`run.py`의 안내 문구를 바꾸자 5초 안에 "변경됨 → 다시 시작" 후 새 문구 출력, 같은 쿠키가 재시작 뒤에도 유효) |
| 화면의 [재시작] 약속(dev) | **실제 확인**(요청 파일 → 즉시 재시작) |
| `service install → start → restart → status → stop → uninstall` 전부 동작, 뒤에 흔적 없음 | **실제 확인**(시험용 이름 `com.ohbuba.m1test`, 임시 상태 폴더). 끝난 뒤 LaunchAgents에 파일 0개, launchd에 로드 안 됨, 서비스 로그·접속 주소 파일·세션 파일 삭제. 사용자의 설정·기록·로그인 정보는 남긴다 |
| 서비스 로그에 비밀 값이 가려져 있음 | 통과(실제 로그에서 토큰은 `[비밀]`, 파일 권한 600). 가짜 키·홈 경로 시험 포함 |
| 재시작 때 진행 중이던 작업이 "중단됨"으로 알려짐 | 통과(자동 시험: 작업 중 SIGTERM과 같은 경로를 일으켜 표시가 남고, 다음 시작에 웹 화면에 알림이 뜸). **실제 모델 작업 도중 재시작은 시험하지 않음**(가짜 로그인 토큰으로 실제 모델을 부르지 않기 위해) |
| 연속 변경이 1초 안에 묶임 | 통과(시계를 가짜로 바꾼 시험) |
| 포트 충돌 안내 | 통과(자동 시험: 이름과 pid만 말하고 조회 명령 외에는 실행하지 않음) |
| Apple Silicon / Intel | Apple Silicon(arm64)만 확인. **Intel은 미실시**. 필요한 패키지(httpx, pyyaml, keyring, qrcode, pypdf)는 모두 순수 파이썬이거나 배포된 wheel이라 이 맥에서 빌드가 필요한 것은 없었다 |
| 기존 동작 유지(Windows/Linux) | 통과(세 OS CI는 PR에서 확인) |

## 5. 구현 중 확인한 사실과 결정
- **launchd 기본 재시작 지연**: 프로세스를 방금 시작했으면 launchd가 다음 시작을 10초 미룬다(`ThrottleInterval` 기본값). `restart`가 10초 걸리던 것을 `ThrottleInterval=2`로 3초로 줄였다.
- **`bootout`은 바로 돌아오지만** 프로세스가 내려가는 동안 launchd에 "SIGTERMed"로 남는다. `stop`이 내려갈 때까지 최대 10초 기다린다.
- **SIGINT는 백그라운드 프로세스에서 무시된다**(셸 규칙). 그래서 `ohbuba dev`는 SIGTERM도 Ctrl+C와 같은 정리 경로로 처리한다(`kill`로 끝내도 자식 웹 프로세스가 남지 않음, 실제 확인).
- 서비스에서 접속 주소를 얻는 방법: 서비스는 터미널이 없어서 토큰이 담긴 주소를 로그에 남기지 않는다(로그에서는 가림). 대신 소유자 전용 파일(600)에 쓰고 `ohbuba service status`가 보여 준다. 한 번 로그인하면 지워진다. 로그인한 브라우저는 재시작 뒤에도 이어진다.
- 지시서가 "`ohbuba run`: 자동 재시작 없이 실행"이라 했는데 `ohbuba run "메시지"`가 이미 있어서, **메시지가 있으면 기존 동작, 없으면 웹 화면 실행**으로 합쳤다(기존 사용법을 깨지 않음).
- `ohbuba dev`는 `--port`, `--lan`과 상위 옵션(`--workspace`, `--config`, `--profile`)을 받아 `ohbuba web`에 그대로 넘긴다.
- 서비스의 작업 공간은 install 때의 현재 폴더(또는 `--workspace`)로 고정한다. 홈 폴더와 루트는 거부한다.
- 키체인: 실제 키체인 저장은 이번 확인에서 호출하지 않았다(Telegram 토큰을 저장하는 흐름이 아님). 처음 접근 때 권한 창이 뜰 수 있다는 안내만 넣었다.

## 6. 설계와 달라진 점·한계
- 서비스 로그인 때 자동 시작은 `install --autostart`로만 바꿀 수 있다(바꾸려면 uninstall 뒤 다시 install). 별도 on/off 명령은 지시서에 없어서 만들지 않았다.
- Windows는 `ohbuba dev`의 자식 정리가 `terminate()`(강제 종료)라서 끊긴 작업 알림이 남지 않을 수 있다. `service`는 macOS 전용이며 다른 OS에서는 안내 후 종료한다.
- 로그에는 터미널 출력(`ohbuba web`의 출력)만 담긴다. 파이썬이 죽을 때의 오류는 `launchd.log`(5MB 제한 없음, 시작 오류용이라 작다)에 남고 uninstall 때 지운다.
- M2(웹 연결 설정 화면)가 `gateway/web/server.py`, `run.py`, `cli.py`를 함께 고치므로 병합할 때 충돌이 날 수 있다. M1의 변경은 모두 더하는 방식이라 충돌은 단순해야 한다.

## 7. 사용자가 맥에서 직접 해 볼 명령
```bash
scripts/dev-setup.sh
source .venv/bin/activate
ohbuba login
ohbuba dev                                # 다른 터미널에서 소스를 한 줄 고쳐 보세요 → 자동 재시작
ohbuba service install                    # (작업할 프로젝트 폴더에서)
ohbuba service start && ohbuba service status   # 접속 주소(한 번만) 확인
ohbuba service restart                    # 코드를 고친 뒤 반영
ohbuba service stop && ohbuba service uninstall
```
실제 모델 작업 도중에 `ohbuba service restart`를 해서 "중단되었습니다" 안내가 뜨는지도 한 번 봐 주세요(제가 못 한 부분).

## 8. 브랜치와 PR
- 브랜치 `feat/m1-mac-dev`
