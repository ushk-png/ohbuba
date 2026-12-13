# C4 설정 마법사와 명령 보고서

## 1. 한 줄 결과
**통과(실제 실행 확인은 사용자 몫).** 새 시험 24개를 더해 전체 1057개가 통과했고 ruff도 통과했다. 모델 호출과 실제 Telegram 호출은 없었다($0). 실제 봇으로 `ohbuba connect telegram`을 돌리는 것은 사용자가 토큰을 직접 입력해야 해서 **미실시**다.

## 2. 만든 것
| 파일 | 한 줄 설명 |
| --- | --- |
| `secret_store.py` | 비밀 저장. OS 보안 저장소(keyring: macOS 키체인, Windows 자격 증명 관리자, Linux Secret Service)를 먼저 쓰고, 없으면 `~/.ohbuba/secrets`(600, 폴더 700). 화면에는 앞 4자만(`mask`) |
| `config_store.py` | 설정 고쳐 쓰기. 스키마에 있는 항목만, 원격 요청이면 원격 변경 가능 항목만 바꾼다(아니면 "이 컴퓨터에서 변경하세요"). 저장 전에 검증하고 모르는 키는 그대로 두며, 이전 내용은 `config.yaml.bak` |
| `setup_commands.py` | `ohbuba connect <채널>`, `channels`, `disconnect <채널>`, `doctor`. 명령 등록부(`LOCAL_COMMANDS`)와 채널별 절차 등록부(`CHANNEL_SETUPS`: web, telegram), 스키마의 점검 이름 → 점검 함수 표(`CHECKS`) |
| `channel_commands.py` | 채널 명령 등록부(`/정리 /검토 /프로필 /상태 /중지`)와 실행 중 Telegram 연결(`attach_telegram`) |
| `tests/test_setup.py` | 시험 24개 |

기존 파일의 작은 변경:
- `cli.py`: 설정 명령의 하위 명령을 명령 등록부에서 만든다.
- `gateway/web/run.py`: `ohbuba web`이 켜질 때 채널 명령을 등록하고, 설정에서 Telegram이 켜져 있으면 함께 켠다.
- `gateway/telegram/adapter.py`: 명령 처리기에 채널 이름과 사용자 ID를 넘긴다. `tests/test_telegram.py`의 해당 시험도 맞췄다.
- `config_schema.py`: `channels.telegram.locked` 한 줄을 추가했다.
- `safety/secrets.py`: Telegram 봇 토큰 모양(`숫자:영숫자 30자 이상`) 가리기를 추가했다.
- `pyproject.toml`: 선택 설치 `ohbuba[channels]`(keyring, qrcode)를 추가했다.

### 명령별 동작
- **`ohbuba connect telegram`**
  1. BotFather 안내 세 줄을 보여 준다.
  2. 토큰을 **숨김 입력**으로 받는다.
  3. `getMe`로 확인하고 봇 이름을 보여 준다. 실패하면 아무것도 저장하지 않는다.
  4. 토큰을 저장하고 저장한 곳과 앞 4자를 보여 준다.
  5. 연결 전에 안내한다: 파일이 Telegram 서버를 거친다, 2단계 인증을 권한다, `/잠금`을 쓸 수 있다.
  6. 6자리 코드와 딥링크, QR(qrcode가 있으면)을 **이 터미널에만** 보여 준다.
  7. 폰에서 `/start 코드`가 오면 허용 목록에 저장하고 켠다. 폰에는 "연결됨" 메시지가 간다.
  8. 승인 정책 기본값을 한 번 보여 준다.
  - 다시 실행하면 저장된 토큰을 쓰고 **잠금을 푼다**. 이것이 설계서가 정한 "다시 열기" 방법이다. `--new-token`, `--pair` 선택지가 있다.
- **`ohbuba connect web`**: 이 컴퓨터만, 같은 와이파이, 개인 VPN 가운데 고른다. 같은 와이파이는 http라 암호화되지 않는다고 설명만 하고, 경고 카드는 띄우지 않는다(사용자 결정). 포트가 이미 쓰이면 다음 빈 포트를 쓴다고 알린다.
- **`ohbuba channels`**: 채널마다 켜짐·꺼짐, 연결됨, 아직 연결되지 않음, 잠금 중, 토큰 없음 오류를 보여 준다. 허용 사용자 수와 토큰 저장 위치(앞 4자)도 보인다. 실행 중의 끊김·오류는 웹 화면 [상태]에서 본다.
- **`ohbuba disconnect telegram`**: 확인 질문을 하거나(`--yes`면 생략) 토큰을 키체인과 파일 양쪽에서 지우고, 허용 목록을 비우고, 끈다. BotFather에서 재발급하라고 안내한다. `disconnect web`은 웹 화면을 끈다.
- **`ohbuba doctor`**: 다음을 점검한다.
  - 설정 검증(형식과 범위)과 모르는 키 경고
  - 스키마에 점검 이름이 붙은 항목: 포트 충돌, 웹 바인딩 주소, 허용 사용자, 첨부 폴더(C5 없음)
  - config.yaml에 비밀 모양 값이 있는지
  - 토큰 저장 위치와 비밀 파일 권한(600)
  - OS 보안 저장소를 쓸 수 있는지
  - 토큰 유효(`getMe`)
  - 폴링 충돌(`getUpdates` 409)

  실패가 있으면 종료 코드 1이다. `--offline`이면 Telegram 서버에 묻지 않는다.

### C3에서 넘겨받은 것
- **허용 목록과 잠금 저장**: 페어링은 `channels.telegram.allowed_user_ids`에 저장한다. 폰의 `/잠금`은 `channels.telegram.locked: true`로 저장해 재시작 뒤에도 잠금이 유지된다. 푸는 것은 이 컴퓨터의 `ohbuba connect telegram`뿐이다.
- **QR**: qrcode가 설치되어 있으면 터미널에 그린다. 없으면 링크와 코드만 보이고 설치 방법을 안내한다.
- **채널 명령**:
  - `/상태`는 바로 상태 요약을 보낸다.
  - `/중지`는 C2의 `gateway.request_stop()`을 쓴다. 대기 중인 카드는 거절되고, 진행 중인 모델 호출이 끝나면 멈춘다.
  - `/정리 /검토 /프로필`은 커널 상태를 바꾸므로 작업 큐에 넣어 작업 스레드가 순서대로 처리한다. 결과는 요청한 채널로 간다.
- **실행 중 연결**: `ohbuba web`을 켜면 설정과 토큰, 허용 사용자가 있을 때 Telegram도 함께 폴링한다.
- **토큰 저장**: 위 secret_store.

## 3. 통과 기준 점검표
| 항목 | 결과 |
| --- | --- |
| 토큰이 어떤 파일, 로그, 출력에도 평문으로 남지 않음(검색으로 확인) | 통과. 연결 과정 전체를 돌린 뒤 상태 폴더의 모든 파일과 화면 출력을 검색했다. 키체인일 때 0건, 파일 대체일 때 `secrets`(600) 한 곳뿐 |
| `disconnect`가 저장된 비밀값을 지움 | 통과(키체인과 파일 양쪽, 허용 목록도 비움). 묻고 거절하면 그대로 |
| `doctor`가 잘못된 포트를 찾음 | 통과(`port: 70000` → [실패] 설정 검증) |
| `doctor`가 권한 느슨한 비밀 파일을 찾음 | 통과(644 → [실패] 토큰 저장 위치, POSIX에서) |
| `doctor`가 config.yaml의 토큰, 틀린 토큰, 폴링 충돌을 찾음 | 통과 |
| 정상 설정에서 `doctor` 실패 0 | 통과 |
| 스키마에 따라 검증, 원격 변경 가능·로컬 전용 구분, 원격 변경 거부 | 통과(원격으로 허용 사용자나 승인 정책을 바꾸면 거부, `ui.theme`은 허용) |
| 스키마의 모든 점검 이름에 doctor 점검이 있음 | 통과 |
| 명령 레지스트리에 등록(채널 명령과 같은 방식) | 통과(설정 명령은 `LOCAL_COMMANDS`, 채널 명령은 `gateway.commands`. 보안 등급 선언 있음) |
| 페어링: 성공, 코드 만료, 틀린 토큰이면 아무것도 저장 안 함 | 통과(가짜 Bot API 서버) |
| 잠금이 재시작 뒤에도 유지되고 `connect`로 풀림 | 통과 |
| 세 OS의 경로·권한 차이 | 실제 실행은 Linux 한 곳에서 한 번(시험 전체와 `ohbuba doctor --offline`). macOS와 Windows는 **코드 검토만 함**. 아래 6번 참고. CI가 세 OS에서 돈다 |
| 실제 봇으로 연결 1회 | **미실시**: 사용자가 터미널에서 토큰을 입력해야 함(7번) |

## 4. 돈과 시간
모델 호출 없음($0). 실제 Telegram 호출 없음. 전체 시험 약 15초(한 번 실행).

## 5. 구현 때 확인한 사실
- keyring(PyPI 25.7.0 문서): `set_password/get_password/delete_password(service, name, …)`. 백엔드는 `priority`를 선언하고, macOS 키체인, Freedesktop Secret Service, KWallet, Windows Credential Locker를 지원한다. 삭제할 값이 없으면 `PasswordDeleteError`가 난다. 출처: https://pypi.org/project/keyring/
- qrcode(PyPI 8.2 문서): `QRCode().add_data(...)`, `print_ascii(out=...)`로 터미널에 출력한다. 의존성은 Windows의 colorama뿐이다. 출처: https://pypi.org/project/qrcode/
- 두 라이브러리는 이 박스에 설치하지 않았다(외부 설치 없이). 시험은 같은 함수를 가진 대역으로 했다. **실제 키체인과 실제 QR 출력은 아직 돌려 보지 않았다.**
- Telegram `getUpdates`는 offset 없이 부르면 업데이트를 확인 처리하지 않는다. 그래서 doctor의 폴링 점검이 밀린 메시지를 지우지 않는다. 다만 `ohbuba web`이 폴링 중이면 그쪽 요청이 한 번 끊겨 다시 시도한다(409 경고로 안내).

## 6. 기본값을 쓴 항목, 설계와 달라진 점, OS별 차이
- **keyring과 qrcode는 선택 설치**(`pip install 'ohbuba[channels]'`)로 두었다. 기본 설치만 하면 토큰은 600 파일에 저장되고 QR은 보이지 않는다(링크와 코드는 보임). doctor가 이를 경고로 알린다. → 7번 결정 1
- **웹 설정 화면의 연결 마법사는 만들지 않았다.** 지시서 C4는 터미널 명령만 적었고, 웹 화면 파일은 C2 소유다. 웹의 연결 설정은 지금처럼 읽기 전용과 "터미널에서 바꾸세요" 안내다. → 7번 결정 2
- 허용 사용자의 표시용 이름은 저장하지 않는다(개인 정보 최소화). 숫자 ID만 config.yaml에 저장하고 화면에는 수만 보인다.
- config.yaml을 다시 쓰면 **주석이 사라진다**(PyYAML). 바꾸기 전 내용은 `config.yaml.bak`에 남고 파일 첫 줄에 알림을 붙인다.
- Telegram은 **`ohbuba web`이 켜져 있을 때만** 함께 동작한다. 대화형 `ohbuba`(터미널)는 입력을 기다리는 동안 큐를 처리할 작업 스레드가 없어서 붙이지 않았다. → 7번 결정 3
- 잠금(`channels.telegram.locked`)은 원격 변경 불가 항목이다. 폰의 `/잠금`은 프로그램이 "잠그는 방향"으로만 쓰고, 푸는 것은 이 컴퓨터의 `connect`만 한다.
- 연결 중(`connect telegram`)에 `ohbuba web`이 같은 봇을 폴링하고 있으면 충돌하므로 끄고 하라고 안내한다.
- C1·C2·C3 파일을 조금씩 고쳤다(2번 목록). 모두 기능을 더한 것이고 기존 시험은 그대로 통과한다.
- **OS별 코드 경로(코드 검토만)**:
  - macOS와 Linux: 비밀 파일 600, 폴더 700, 권한 점검을 한다.
  - Windows: `chmod`를 하지 않고 권한 점검은 "확인하지 않음" 경고로 보인다. 사용자 프로필 폴더의 기본 권한을 따른다. 파일 교체는 `os.replace`로 하고 포트 점검은 `socket.bind`로 한다. 세 OS가 같은 코드다.
  - 키체인은 keyring이 OS별 백엔드를 고른다.

## 7. 사용자가 결정할 것
1. keyring과 qrcode를 **기본 의존성으로 올릴지**(지금은 선택 설치). 올리면 키체인 저장이 기본이 되고 의존성이 늘어난다(Linux는 SecretStorage, jeepney, jaraco 등).
2. 설계서의 "웹 설정 화면 연결 마법사"를 따로 만들지, 터미널 명령만으로 충분한지.
3. 대화형 터미널 `ohbuba`에서도 Telegram을 받을지. 받으려면 작업 스레드 구조를 바꿔야 한다. 지금은 `ohbuba web`에서만 받는다.
4. 실제 확인 1회(아래). 모델은 부르지 않는다.

### 사용자가 할 일(실제 확인)
1. 선택: `pip install -e '.[channels]'`(키체인 저장과 QR)
2. `ohbuba connect telegram` → 토큰을 숨김 입력 → 폰으로 QR이나 링크를 열고 [시작] → 터미널에 "연결됨" 표시 확인
3. `ohbuba channels`, `ohbuba doctor`로 상태 확인
4. `ohbuba web`을 켠 뒤 폰에서 인사 1회, `/상태` 1회. 승인 카드 1건은 통합 점검에서 한다.
5. 폰에서 `/잠금` → `ohbuba channels`에 "잠금 중" 확인 → `ohbuba connect telegram`으로 풀기

## 8. 브랜치와 PR
- 브랜치 `feat/c4-setup`
- PR: https://github.com/ushk-png/ohbuba/pull/12
- 병합은 사용자가 한다.
