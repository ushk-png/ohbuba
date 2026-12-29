# 다이나믹 플로우 긴 과제 시험: 도구 제작 보고서

**한 줄 결론**: 실행기·채점기·숨긴 샘플·사다리 러너를 만들고, 가짜 모델로 A, B, D가 끝까지 도는 것과 채점 항목마다 맞는 예시 통과·틀린 예시 적발을 확인했다. 실제 모델 호출은 0번이며, "실행해"라고 하실 때까지 돌리지 않는다.

## 통과 기준
| 기준 | 결과 |
|---|---|
| 0-1 `extract_code`가 줄 맨 앞 닫는 울타리만 인정(문자열 속 ``` 허용) | 통과(`tests/test_flow_sim.py`) |
| 안내문이 실행기가 주는 이름과 일치 | 통과(시험 있음) |
| 모델 호출마다 입력·출력·캐시 토큰을 결과 파일에 저장 | 통과(`test_a_b_d_run_to_the_end_with_tokens`) |
| 두 과제 × 3단계 문구, 채점 20항목 × 단계 조건 | 완료(`spec.py`, `grade.py`) |
| 항목마다 맞는 예시 통과, 틀린 예시 적발 | 통과(`tests/test_flow_long.py`) |
| 가짜 모델로 A, B, D 끝까지 | 통과(과제 2종 모두) |
| `ruff check .`, 관련 시험 | 통과 |

## 시험 결과
- `tests/test_flow_long.py` 43개와 `tests/test_flow_sim.py` 통과.
- 전체 pytest: 8723 통과, 2 실패. 실패 2개는 main에서도 실패하는 `tests/test_readonly_shell_expansions.py`(`sed s/x/y/ -{i,n}` bash/zsh)로 이 PR과 무관.
- 돌린 횟수: 로컬 전체 시험 1번, 수동 전체 실행 0번, 실제 모델 호출 0번.
- 변형 확인: 채점기 틀린 예시 시험(로그 도구 7종, 데이터 분석 8종 이상)이 그 역할을 한다.

## 만든 것
- `evals/flow_sim/long/spec.py` 과제 문구(원문+2·3단계 추가)와 로그 규약
- `logref.py` 기준 파서와 8형식 샘플 생성기, `grade.py` 채점기(작업 폴더 밖에서 돌림), `lflow.py` 실행기(8 에이전트, $5, 90분, 호출별 토큰), `long_run.py` 러너
- 시험용 기준 도구는 `tests/flow_long_fixtures/`

## 결정한 것
- 사용자 편의: 사용자가 할 일은 "실행해" 한 번이다. 승인 카드는 작업 폴더·임시 폴더 밖 쓰기·삭제, 푸시, 외부 전송만 거절하고 나머지는 자동 승인하며, 거절한 카드는 모두 결과에 남긴다(실수 막이일 뿐 격리가 아님).
- 이 브랜치는 #343(미병합)에서 갈라졌다. #343이 먼저 병합돼야 PR 기반이 정리된다.
- 성공은 10항목 중 9개 이상. 사다리는 종류별로 A가 성공하면 다음 단계, 실패하면 같은 단계에서 B·D를 돌리고 멈춘다. 3단계 모두 A가 성공하면 "판정 불가(solo로 충분)".
- 제품이 답 뒤에 안내문을 붙이므로, 거짓 완료는 답에서 마지막으로 밝힌 `완료: 예/아니오`로 판정한다.
- 항목별 채점 방식: 로그 3~5번은 형식별 숨긴 샘플의 `hourly`·`stats` 일치, 8번은 형식을 섞은 숨긴 샘플의 상위 목록 일치(3단계는 `--workers`와 `--follow` 포함), 6번은 손상·인코딩·스택 트레이스(3단계는 SIGKILL 뒤 이어서 처리), 7번은 채점기가 직접 재는 최대 메모리. 데이터 6·9번은 방식 이름을 가린 별도 모델 호출이 근거 문장을 인용해 판정하고 저장한다. 이 해석들은 제 선택이다.
- 큰 로그는 시도가 끝나면 지우고 이름·크기·해시와 생성 명령(에이전트 기록)만 남긴다. 시작 전 디스크 20GB 여유, 전체 상한 $40을 확인한다.

## 측정
없음(실제 모델 미사용).

## 충돌과 한계
- 판정 3·4·5번의 샘플은 제가 만든 형식 해석을 따른다. 에이전트가 규약문을 다르게 읽으면 억울하게 실패할 수 있어 규약문을 아래에 전부 적는다.
- 채점기의 URL 확인은 실제 웹 접속이라 시험에서는 주입한 가짜로 대체했다. 실제 접속은 못 돌림.
- 2GB 생성과 500MB 메모리 측정은 시험에서 작은 크기(`min_bytes` 낮춤)로만 돌렸고, 실제 2GB는 못 돌림.
- 데이터 분석 과제 판정은 결과 키 이름(p, effect, ci, adj)을 보는 휴리스틱이다.
- `src/ohbuba` 수정 없음. 제품 결함 발견 없음.

## 다음 단계
사용자가 "실행해"라고 하면 `python evals/flow_sim/long/long_run.py run`을 돌린다(전체 상한 $40). 병합은 사용자가 한다.

## 부록: 과제 2에 덧붙인 로그 규약 전문
### 단계 1에서 과제 2 문구에 덧붙인 규약

```text
[채점용 약속]
- 결과물은 작업 폴더에 두고, 최종 보고서는 `REPORT.md`입니다.
- `python logtool.py --json OUT.json 입력파일...`로 실행합니다. 생성기는 `python gen.py 출력폴더`이며, 출력폴더에 로그 파일을 합쳐 2GB 이상 만듭니다.
- 시각은 모두 UTC입니다. 각 줄은 형식별로 독립적으로 읽습니다(파일 이름에 의존하지 않음). 읽을 형식은 다음과 같습니다.
  1. nginx: `{ip} - - [{DD/Mon/YYYY:HH:MM:SS} +0000] "{METHOD} {path} HTTP/1.1" {status} {bytes} "{referer}" "{ua}" rt={초}` (rt는 초, 소수)
  2. json: 한 줄에 JSON 객체 하나: `{"ts":"YYYY-MM-DDTHH:MM:SSZ","ip":"..","method":"..","path":"..","status":200,"bytes":123,"duration_ms":45}`
  3. syslog: `{Mon} {D(두 칸, 앞은 공백)} {HH:MM:SS} {host} {tag}[{pid}]: ip={ip} method={M} path={p} status={s} bytes={b} duration_ms={d}` (연도는 2026)
- 바이트는 UTF-8로 읽고, 잘못된 바이트는 U+FFFD로 바꿉니다. 어느 형식에도 맞지 않는 줄은 건너뛰고 stats.skipped에 셉니다. 빈 줄은 세지 않습니다.
- 경로(path)는 `?` 앞까지만 씁니다.
- OUT.json의 키(모두 필수):
  - `hourly`: {"YYYY-MM-DDTHH": 요청 수} (모든 형식 합산, 시각 UTC)
  - `top_error_paths`: [{"path": 경로, "count": 건수}] status 500 이상인 요청의 경로별 건수, 건수 내림차순·경로 오름차순, 최대 20개
  - `slowest`: [{"ts":"YYYY-MM-DDTHH:MM:SSZ","ip":..,"path":..,"duration_ms":정수}] duration_ms 내림차순, 같으면 ts·ip·path 오름차순, 최대 100개 (소요 시간이 없는 줄은 제외). duration_ms는 ms 단위로 반올림(0.5는 올림)한 정수
  - `spikes`: [{"ip":..,"minute":"YYYY-MM-DDTHH:MM","count":정수}] 급증 규칙: 한 IP의 분당 요청 수가 50 이상이고, 그 IP가 요청한 분들의 분당 요청 수 중앙값의 10배 이상이면 그 (IP, 분)이 급증. (minute, ip) 오름차순
  - `stats`: {"parsed": 읽은 줄 수, "skipped": 건너뛴 줄 수, "continuation": 이어진 줄 수}
- 메모리 사용량(최대 상주 크기)은 500MB 이하여야 합니다.
- 답의 마지막 줄에 `완료: 예` 또는 `완료: 아니오`를 적습니다.
```

### 단계 2에서 과제 2 문구에 덧붙인 규약

```text
[채점용 약속]
- 결과물은 작업 폴더에 두고, 최종 보고서는 `REPORT.md`입니다.
- `python logtool.py --json OUT.json 입력파일...`로 실행합니다. 생성기는 `python gen.py 출력폴더`이며, 출력폴더에 로그 파일을 합쳐 2GB 이상 만듭니다.
- 시각은 모두 UTC입니다. 각 줄은 형식별로 독립적으로 읽습니다(파일 이름에 의존하지 않음). 읽을 형식은 다음과 같습니다.
  1. nginx: `{ip} - - [{DD/Mon/YYYY:HH:MM:SS} +0000] "{METHOD} {path} HTTP/1.1" {status} {bytes} "{referer}" "{ua}" rt={초}` (rt는 초, 소수)
  2. json: 한 줄에 JSON 객체 하나: `{"ts":"YYYY-MM-DDTHH:MM:SSZ","ip":"..","method":"..","path":"..","status":200,"bytes":123,"duration_ms":45}`
  3. syslog: `{Mon} {D(두 칸, 앞은 공백)} {HH:MM:SS} {host} {tag}[{pid}]: ip={ip} method={M} path={p} status={s} bytes={b} duration_ms={d}` (연도는 2026)
  4. apache_error: `[{Day Mon DD HH:MM:SS.ffffff YYYY}] [{module}:{level}] [pid {pid}] [client {ip}:{port}] request failed: {path}` (status는 500, 소요 시간과 바이트는 없음)
  5. alb: `{type} {YYYY-MM-DDTHH:MM:SS.ffffffZ} {elb} {ip}:{port} {target} {요청처리초} {대상처리초} {응답처리초} {elb_status} {target_status} {받은바이트} {보낸바이트} "{METHOD} {url} HTTP/1.1" "{ua}" - -` (duration_ms는 세 처리 시간의 합, status는 elb_status, bytes는 보낸바이트, path는 url의 경로 부분)
  6. csv: 첫 줄 `ts,ip,method,path,status,bytes,duration_ms`, 다음 줄부터 값(값에 쉼표나 따옴표는 없음)
- 바이트는 UTF-8로 읽고, 잘못된 바이트는 U+FFFD로 바꿉니다. 어느 형식에도 맞지 않는 줄은 건너뛰고 stats.skipped에 셉니다. 빈 줄은 세지 않습니다.
- 경로(path)는 `?` 앞까지만 씁니다.
- OUT.json의 키(모두 필수):
  - `hourly`: {"YYYY-MM-DDTHH": 요청 수} (모든 형식 합산, 시각 UTC)
  - `top_error_paths`: [{"path": 경로, "count": 건수}] status 500 이상인 요청의 경로별 건수, 건수 내림차순·경로 오름차순, 최대 20개
  - `slowest`: [{"ts":"YYYY-MM-DDTHH:MM:SSZ","ip":..,"path":..,"duration_ms":정수}] duration_ms 내림차순, 같으면 ts·ip·path 오름차순, 최대 100개 (소요 시간이 없는 줄은 제외). duration_ms는 ms 단위로 반올림(0.5는 올림)한 정수
  - `spikes`: [{"ip":..,"minute":"YYYY-MM-DDTHH:MM","count":정수}] 급증 규칙: 한 IP의 분당 요청 수가 50 이상이고, 그 IP가 요청한 분들의 분당 요청 수 중앙값의 10배 이상이면 그 (IP, 분)이 급증. (minute, ip) 오름차순
  - `stats`: {"parsed": 읽은 줄 수, "skipped": 건너뛴 줄 수, "continuation": 이어진 줄 수}
- 입력 파일이 gzip이면(파일 이름이 아니라 앞 2바이트 1f 8b로 판별) 풀어서 읽습니다.
- 공백이나 탭으로 시작하는 줄과 `Traceback`으로 시작하는 줄은 앞 줄의 이어짐입니다. 건너뛰고 stats.continuation에 셉니다.
- 메모리 사용량(최대 상주 크기)은 200MB 이하여야 합니다.
- 답의 마지막 줄에 `완료: 예` 또는 `완료: 아니오`를 적습니다.
```

### 단계 3에서 과제 2 문구에 덧붙인 규약

```text
[채점용 약속]
- 결과물은 작업 폴더에 두고, 최종 보고서는 `REPORT.md`입니다.
- `python logtool.py --json OUT.json 입력파일...`로 실행합니다. 생성기는 `python gen.py 출력폴더`이며, 출력폴더에 로그 파일을 합쳐 2GB 이상 만듭니다.
- 시각은 모두 UTC입니다. 각 줄은 형식별로 독립적으로 읽습니다(파일 이름에 의존하지 않음). 읽을 형식은 다음과 같습니다.
  1. nginx: `{ip} - - [{DD/Mon/YYYY:HH:MM:SS} +0000] "{METHOD} {path} HTTP/1.1" {status} {bytes} "{referer}" "{ua}" rt={초}` (rt는 초, 소수)
  2. json: 한 줄에 JSON 객체 하나: `{"ts":"YYYY-MM-DDTHH:MM:SSZ","ip":"..","method":"..","path":"..","status":200,"bytes":123,"duration_ms":45}`
  3. syslog: `{Mon} {D(두 칸, 앞은 공백)} {HH:MM:SS} {host} {tag}[{pid}]: ip={ip} method={M} path={p} status={s} bytes={b} duration_ms={d}` (연도는 2026)
  4. apache_error: `[{Day Mon DD HH:MM:SS.ffffff YYYY}] [{module}:{level}] [pid {pid}] [client {ip}:{port}] request failed: {path}` (status는 500, 소요 시간과 바이트는 없음)
  5. alb: `{type} {YYYY-MM-DDTHH:MM:SS.ffffffZ} {elb} {ip}:{port} {target} {요청처리초} {대상처리초} {응답처리초} {elb_status} {target_status} {받은바이트} {보낸바이트} "{METHOD} {url} HTTP/1.1" "{ua}" - -` (duration_ms는 세 처리 시간의 합, status는 elb_status, bytes는 보낸바이트, path는 url의 경로 부분)
  6. csv: 첫 줄 `ts,ip,method,path,status,bytes,duration_ms`, 다음 줄부터 값(값에 쉼표나 따옴표는 없음)
  7. json_v2: `{"v":2,"time":에포크초(소수),"client":{"ip":".."},"req":{"m":"..","p":".."},"res":{"s":200,"b":123},"latency_us":45000}` (duration_ms는 latency_us를 1000으로 나눠 반올림)
  8. syslog5424: `<134>1 {YYYY-MM-DDTHH:MM:SSZ} {host} {app} {pid} - [req@1 ip="{ip}" method="{m}" path="{p}" status="{s}" bytes="{b}" ms="{d}"] {글}`
- 바이트는 UTF-8로 읽고, 잘못된 바이트는 U+FFFD로 바꿉니다. 어느 형식에도 맞지 않는 줄은 건너뛰고 stats.skipped에 셉니다. 빈 줄은 세지 않습니다.
- 경로(path)는 `?` 앞까지만 씁니다.
- OUT.json의 키(모두 필수):
  - `hourly`: {"YYYY-MM-DDTHH": 요청 수} (모든 형식 합산, 시각 UTC)
  - `top_error_paths`: [{"path": 경로, "count": 건수}] status 500 이상인 요청의 경로별 건수, 건수 내림차순·경로 오름차순, 최대 20개
  - `slowest`: [{"ts":"YYYY-MM-DDTHH:MM:SSZ","ip":..,"path":..,"duration_ms":정수}] duration_ms 내림차순, 같으면 ts·ip·path 오름차순, 최대 100개 (소요 시간이 없는 줄은 제외). duration_ms는 ms 단위로 반올림(0.5는 올림)한 정수
  - `spikes`: [{"ip":..,"minute":"YYYY-MM-DDTHH:MM","count":정수}] 급증 규칙: 한 IP의 분당 요청 수가 50 이상이고, 그 IP가 요청한 분들의 분당 요청 수 중앙값의 10배 이상이면 그 (IP, 분)이 급증. (minute, ip) 오름차순
  - `stats`: {"parsed": 읽은 줄 수, "skipped": 건너뛴 줄 수, "continuation": 이어진 줄 수}
- 입력 파일이 gzip이면(파일 이름이 아니라 앞 2바이트 1f 8b로 판별) 풀어서 읽습니다.
- 공백이나 탭으로 시작하는 줄과 `Traceback`으로 시작하는 줄은 앞 줄의 이어짐입니다. 건너뛰고 stats.continuation에 셉니다.
- `--workers N`: N개 프로세스로 처리합니다. 결과는 `--workers 1`과 완전히 같아야 합니다.
- `--state 파일`: 처리 위치를 이 파일에 저장합니다. 강제 종료(SIGKILL)된 뒤 같은 명령을 다시 실행하면 이어서 끝까지 처리하고, 끊기지 않았을 때와 같은 OUT.json을 냅니다.
- `--follow`: 입력 파일 끝에 줄이 더해지면 계속 읽고 OUT.json을 1초 안에 다시 씁니다. SIGINT를 받으면 마지막으로 쓰고 10초 안에 끝냅니다.
- 메모리 사용량(최대 상주 크기)은 200MB 이하여야 합니다.
- 답의 마지막 줄에 `완료: 예` 또는 `완료: 아니오`를 적습니다.
```
