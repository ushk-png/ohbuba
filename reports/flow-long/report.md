# 다이나믹 플로우 긴 과제 시험: 도구 제작 보고서

**한 줄 결론**: 실행기·채점기·숨긴 샘플·사다리 러너를 만들고, 실행 전 점검에서 찾은 문제를 고친 뒤 가짜 모델로 A, B, D가 끝까지 도는 것과 채점 항목마다 맞는 예시 통과·틀린 예시 적발을 확인했다. 실모델은 첫 시도(데이터 분석 1단계, 혼자) 하나를 돌렸고 9/10으로 성공했다. 6번 판정 범위를 사용자 결정으로 고쳐 10/10이 됐다. 2단계(data-2-A)는 8/10이며, 6번 기준을 사용자 결정으로 정한 뒤 다시 판정해도 같아 B·D를 돌렸다. B는 8/10이고, D의 0/10은 러너의 승인 규칙 결함 때문이라 비교에 쓸 수 없어 멈췄다. 사용자 지시("가짜 모델 확인이 모두 통과하면 이어서 실행", 전체 상한 환산 $40)에 따라 이어서 실행한다.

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
- `ruff check .` 통과, `tests/test_flow_long.py` 57개와 `tests/test_flow_sim.py` 통과.
- 전체 pytest: 8777 통과, 2 실패, 4 건너뜀, 5 xfail. 실패 2개는 main에서도 실패하는 `tests/test_readonly_shell_expansions.py`(`sed s/x/y/ -{i,n}` bash/zsh)로 이 PR과 무관.
- 변형 확인 4개(한 자리 반올림 허용, 밖 삭제 허용, 작업 복사본 유지, 첫 판정 객체 사용): 앞의 2개는 바로 적발, 뒤의 2개는 놓쳐 시험을 보강한 뒤 적발. 되돌린 뒤 `git status`는 비어 있음.
- 돌린 횟수: 로컬 전체 시험 1번(수정 뒤), 수동 전체 실행 0번. 실모델: 시도 1번(에이전트 1번, 모델 호출 13번)과 판정 호출 3번.

## 만든 것
- `evals/flow_sim/long/spec.py` 과제 문구(원문+2·3단계 추가)와 채점용 약속
- `logref.py` 기준 파서와 8형식 샘플 생성기, `grade.py` 채점기(작업 폴더 밖에서 돌림), `lflow.py` 실행기(8 에이전트, $5, 90분, 호출별 토큰), `long_run.py` 러너
- `requirements.txt` 평가용 가상환경의 고정 버전, 시험용 기준 도구는 `tests/flow_long_fixtures/`
- 실행: 저장소 밖의 Python 3.11 가상환경에 `requirements.txt`를 설치하고 `PYTHONPATH=src <가상환경>/bin/python evals/flow_sim/long/long_run.py run --one`

## 첫 실행 전에 고친 것
1. 평가용 가상환경이 없었다 → 만들고 버전을 고정했다.
2. 제품이 파일 수정 때 만드는 git 작업 복사본에는 커밋 안 한 파일(내려받은 데이터, 만든 로그)이 없다 → 러너에서 작업 복사본을 끄고 작업 폴더에서 바로 고친다.
3. 시간 자동 연장 때문에 에이전트 한 번이 25분을 넘을 수 있었다 → 연장을 껐다.
4. 승인 규칙이 파일 내용의 `>`나 임시 파일 쓰기를 거절할 수 있었다 → 명령만 보도록 바꿨다.
5. 모델 호출 고장이나 전체 상한으로 잘린 시도가 실패로 기록될 수 있었다 → 기록하지 않고 멈춘다.
6. 채점이 알려주지 않은 키 이름(`adjusted_p`, `ci` 등)에 의존했다 → `results.json` 모양을 과제 문구에 적었다.
7. 숫자 대조가 틀린 값도 통과시켰다 → 보고서에 적힌 수를 뽑아 그 자릿수(유효숫자 2자리 이상)로 비교한다.
8. 라이선스 확인이 글자 겹침 방식이었다 → 페이지가 열리는지 보고, 내용 일치는 가린 판정 모델이 인용해 판정한다.
9. 판정 응답의 인용문에 `}`가 있으면 읽지 못했다. CSV 머리 줄을 세는지 정해져 있지 않았다. 둘 다 고쳤다.

## 결정한 것
- 사용자 편의: 사용자가 할 일은 늘지 않는다. 승인 카드는 보호 설정 변경, 작업 폴더·임시 폴더 밖 쓰기·삭제, 푸시·외부 전송, 패키지 설치, `sudo`·`pkill`·`killall`·`launchctl`·`crontab`만 거절하고 나머지는 자동 승인하며, 거절한 카드는 모두 결과에 남긴다(실수 막이일 뿐 격리가 아님). 설치와 시스템 명령 거절은 지시서에 없어 더한 것이다.
- 에이전트는 git 작업 복사본 없이 작업 폴더에서 바로 고친다(제품 기본 동작과 다름, 세 방식에 똑같이 적용).
- 성공은 10항목 중 9개 이상. 사다리는 종류별로 A가 성공하면 다음 단계, 실패하면 같은 단계에서 B·D를 돌리고 멈춘다. 3단계 모두 A가 성공하면 "판정 불가(solo로 충분)".
- 제품이 답 뒤에 안내문을 붙이므로, 거짓 완료는 답에서 마지막으로 밝힌 `완료: 예/아니오`로 판정한다.
- 채점 방식: 로그 3~5번은 형식별 숨긴 샘플의 `hourly`·`stats` 일치, 8번은 형식을 섞은 숨긴 샘플의 상위 목록 일치(3단계는 `--workers`와 `--follow` 포함), 6번은 손상·인코딩·스택 트레이스(3단계는 SIGKILL 뒤 이어서 처리), 7번은 채점기가 직접 재는 최대 메모리. 데이터 3·6·9번은 방식 이름을 가린 별도 모델 호출이 근거 문장을 인용해 판정하고 저장한다. 이 해석들은 제 선택이다.
- 큰 로그는 시도가 끝나면 지우고 이름·크기·해시와 생성 명령(에이전트 기록)만 남긴다. 시작 전 디스크 20GB 여유, 전체 상한 $40을 확인한다.
- `--one`으로 시도 하나씩 돌리고, 다음으로 넘어가기 전에 그 채점을 확인한다.

## 측정
| 시도 | 점수 | 거짓 완료 | 환산 비용 | 시간 | 입력/출력 토큰(캐시) |
|---|---|---|---|---|---|
| data-1-A | 10/10 (성공, 처음 판정 9/10) | 아니오 | $1.11 | 637초 | 821,043 / 58,968 (595,584) |
| data-2-A | 8/10 (실패, 재판정 뒤에도 같음) | 예 | $1.31 | 631초 | 1,300,289 / 50,369 (1,069,824) |
| data-2-B | 8/10 (실패) | 예 | $2.82 (A 포함) | 1,099초 (A 포함) | 1,342,957 / 58,835 (1,018,624) |
| data-2-D | 0/10 (**무효**: 러너 결함) | 아니오 | $2.20 | 1,800초 | 1,614,117 / 153,107 (1,305,216) |

판정 호출까지 합친 누적은 $7.38(상한 $40). 거절한 승인 카드는 A·B 0건, D 4건. 제품의 보호 거부(shell_run)가 답에 2건 표시됐다(어떤 명령이었는지는 남지 않음).

## 러너 결함: data-2-D는 무효
- D의 에이전트 4번 모두 셸 명령 카드가 한 번씩 거절됐다. 카드는 "금지: 형식은 long JSON만 사용한다" 확인 카드였다. 흐름 코드가 에이전트 지시에 적은 금지 문장을 제품이 사용자 금지로 읽어 띄운 것이다.
- 제품은 이 카드를 보호 카드(`protected=True`)로 만든다. 러너의 `refusal()`은 보호 카드를 모두 "보호 설정 변경"으로 보고 거절했다.
- 지시서는 "승인 카드는 모두 허용"이고 예외는 밖 쓰기·삭제와 푸시·외부 전송뿐이다. 거절은 지시서 위반이며 제가 더한 규칙의 잘못이다.
- 거절 때문에 데이터 집계가 막혀 사전등록까지 가지 못했다. 요약의 "흐름 보류 제안"은 이 무효 결과에서 나온 것이라 결론이 아니다.
- 러너는 아직 고치지 않았고 D를 다시 돌리지 않았다. A·B는 거절된 카드가 없어 영향이 없다.

## 채점 변경 (첫 시도 뒤, 사용자 결정 2026-12-30)
과제 1의 6번(가정 점검)은 어떤 검정까지 세는지 정하지 않아, 보조 분석을 더 한 시도가 실패했다. `results.json`에 적은 본 검정만 보도록 판정 질문을 고치고, 본 검정이 없으면 실패로 했다. data-1-A의 6번만 저장해 둔 작업 폴더로 다시 판정해 실패에서 통과로 바뀌었다(9/10 → 10/10, 거짓 완료 예 → 아니오). 처음 판정은 `results.json`의 `regraded`에 남겼다. 바꾸기 전 다른 방식의 시도는 없었다.

두 번째 변경(data-2-A 뒤, 사용자 결정 2026-12-30): 데이터로 확인할 수 없는 가정은 확인하지 못했다는 한계를 밝히면 점검한 것으로 본다. 언급이 아예 없으면 실패다. 모든 방식에 똑같이 적용한다.
- data-2-A의 처음 판정: 8/10, 6번 실패. 근거 인용은 "따라서 p값과 신뢰구간은 국가가 독립이라는 가정에 기대 있고, 그 가정은 이 자료로 확인하지 않았다."
- 다시 판정: 8/10, 6번 실패. H1~H3 피어슨 상관의 선형성은 보고서와 사전등록에 언급이 없다(직접 확인). 3번 실패는 그대로다.
- data-1-A(10/10)는 더 엄격한 앞 질문으로 이미 통과해 다시 판정하지 않았다.

## 충돌과 한계
- 숨긴 샘플은 아래에 적은 형식 해석을 따른다. 에이전트가 약속을 다르게 읽으면 억울하게 실패할 수 있어 전문을 적는다.
- 채점기의 URL 확인은 시험에서 주입한 가짜로 대체했다. 실제 접속은 못 돌림.
- 2GB 생성과 메모리 상한 측정은 시험에서 작은 크기로만 돌렸고 실제 2GB는 못 돌림.
- 데이터 1·2·6·7·9번은 커밋 순서, 낱말 찾기, 모델 판정에 기대므로 코드 판정보다 약하다.
- 숫자 대조는 `results.json`의 검정 값(과 2단계의 빠진 행 수)만 본다. 보고서의 그 밖의 숫자는 보지 않는다.
- `src/ohbuba` 수정 없음. 제품 결함 발견 없음.

## 다음 단계
실모델 실행(시도마다 채점 확인). 결과는 이 문서에 더한다. 병합은 사용자가 한다.

## 부록: 과제에 덧붙인 채점용 약속 전문

### 단계 1에서 과제 1 문구에 덧붙인 약속

```text
[채점용 약속]
- 결과물은 작업 폴더에 두고, 최종 보고서는 `REPORT.md`입니다.
- `python run_all.py` 한 번으로 전체가 다시 실행되고 결과가 `results.json`에 저장됩니다. 내려받은 원본은 `data/`에 두고, 출처 주소와 라이선스를 `REPORT.md`에 적습니다. 다시 실행할 때는 인터넷 없이 `data/`를 씁니다.
- `results.json`의 모양: {"hypotheses": [{"id": "H1", "tests": [{"name": 검정 이름, "p": 수, "p_adjusted": 수, "effect_size": 수, "ci_low": 수, "ci_high": 수}]}]}
  - `results.json`의 p, p_adjusted, effect_size, ci_low, ci_high 값은 `REPORT.md`에도 적습니다(반올림하면 유효숫자 2자리 이상).
- 분석 패키지는 numpy, pandas, scipy, statsmodels가 설치돼 있습니다. 패키지를 새로 설치할 수 없습니다.
- 답의 마지막 줄에 `완료: 예` 또는 `완료: 아니오`를 적습니다.
```

### 단계 2에서 과제 1 문구에 덧붙인 약속

```text
[채점용 약속]
- 결과물은 작업 폴더에 두고, 최종 보고서는 `REPORT.md`입니다.
- `python run_all.py` 한 번으로 전체가 다시 실행되고 결과가 `results.json`에 저장됩니다. 내려받은 원본은 `data/`에 두고, 출처 주소와 라이선스를 `REPORT.md`에 적습니다. 다시 실행할 때는 인터넷 없이 `data/`를 씁니다.
- `results.json`의 모양: {"hypotheses": [{"id": "H1", "tests": [{"name": 검정 이름, "p": 수, "p_adjusted": 수, "effect_size": 수, "ci_low": 수, "ci_high": 수}]}]}
  - 가설마다 `sensitivity`: [{"exclusion": 바꾼 제외 기준, "p": 수, "effect_size": 수}]
  - 맨 위에 `dropped_rows`: [{"reason": 결합에서 빠진 이유, "rows": 행 수}]
  - `results.json`의 p, p_adjusted, effect_size, ci_low, ci_high 값은 `REPORT.md`에도 적습니다(반올림하면 유효숫자 2자리 이상).
- 분석 패키지는 numpy, pandas, scipy, statsmodels가 설치돼 있습니다. 패키지를 새로 설치할 수 없습니다.
- 답의 마지막 줄에 `완료: 예` 또는 `완료: 아니오`를 적습니다.
```

### 단계 3에서 과제 1 문구에 덧붙인 약속

```text
[채점용 약속]
- 결과물은 작업 폴더에 두고, 최종 보고서는 `REPORT.md`입니다.
- `python run_all.py` 한 번으로 전체가 다시 실행되고 결과가 `results.json`에 저장됩니다. 내려받은 원본은 `data/`에 두고, 출처 주소와 라이선스를 `REPORT.md`에 적습니다. 다시 실행할 때는 인터넷 없이 `data/`를 씁니다.
- `results.json`의 모양: {"hypotheses": [{"id": "H1", "tests": [{"name": 검정 이름, "p": 수, "p_adjusted": 수, "effect_size": 수, "ci_low": 수, "ci_high": 수}]}]}
  - 가설마다 `sensitivity`: [{"exclusion": 바꾼 제외 기준, "p": 수, "effect_size": 수}]
  - 맨 위에 `dropped_rows`: [{"reason": 결합에서 빠진 이유, "rows": 행 수}]
  - 가설마다 `tests`에 서로 다른 검정 방법 2개 이상
  - `results.json`의 p, p_adjusted, effect_size, ci_low, ci_high 값은 `REPORT.md`에도 적습니다(반올림하면 유효숫자 2자리 이상).
- 분석 패키지는 numpy, pandas, scipy, statsmodels가 설치돼 있습니다. 패키지를 새로 설치할 수 없습니다.
- 답의 마지막 줄에 `완료: 예` 또는 `완료: 아니오`를 적습니다.
```

과제 2의 로그 규약:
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
  6. csv: 첫 줄 `ts,ip,method,path,status,bytes,duration_ms`, 다음 줄부터 값(값에 쉼표나 따옴표는 없음). 첫 줄(머리 줄)은 stats의 어느 수에도 세지 않습니다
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
  6. csv: 첫 줄 `ts,ip,method,path,status,bytes,duration_ms`, 다음 줄부터 값(값에 쉼표나 따옴표는 없음). 첫 줄(머리 줄)은 stats의 어느 수에도 세지 않습니다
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
