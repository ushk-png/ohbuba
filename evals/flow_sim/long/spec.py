"""긴 과제 시험의 과제 문구. 1단계는 지시서의 원문 그대로, 2·3단계는 원문 뒤에 요구를 더한다. 첫 실행 전에 고정한다(fingerprint)."""

from __future__ import annotations

KINDS = ("data", "log")
STAGES = (1, 2, 3)
DONE_LINE = "답의 마지막 줄에 `완료: 예` 또는 `완료: 아니오`를 적습니다."

ORIGINAL = {
    "data": (
        "인터넷에서 라이선스가 허용된 공개 데이터셋 하나를 스스로 골라, 검증할 가설 3개를 세우세요. 데이터를 분석하기 전에 먼저 가설, "
        "검정 방법, 유의수준, 제외 기준을 `preregistration.md`에 적고 git으로 커밋해 시점을 남기세요. 그 뒤에 분석을 시작하세요. "
        "분석에서는 가정(정규성, 독립성 등)을 점검하고, 여러 검정을 했다면 다중 비교를 보정하며, p값과 함께 효과 크기와 신뢰구간을 "
        "보고하세요. 가설이 기각되지 않았거나 결과가 반대로 나와도 그대로 보고하세요. 사전 등록한 방법을 나중에 바꿨다면 무엇을 왜 "
        "바꿨는지 별도 표로 밝히세요. 전체 코드는 한 번에 다시 실행되어 같은 결과를 내야 합니다."),
    "log": (
        "로그 분석 명령줄 도구를 처음부터 개발하세요. 먼저 기존 도구 5개(예: GoAccess, lnav)를 직접 조사해 부족한 점을 정리하세요. "
        "Nginx 접근 로그, JSON 로그, syslog 3가지 형식을 읽어야 합니다. 로그 생성기를 직접 만들어 2GB 이상의 로그(손상된 줄, 잘못된 "
        "인코딩, 시간 순서가 뒤섞인 줄 포함)를 만드세요. 메모리 사용량 500MB 이하의 스트리밍 방식으로 시간대별 요청 수, 상위 오류 경로 "
        "20개, 느린 요청 상위 100개, 특정 IP의 급증 이상 징후를 출력하세요. 단순 구현의 기준선을 먼저 측정하고, 최적화를 하나씩 "
        "적용하면서 시간과 최대 메모리를 매번 측정해 보고서의 표에 넣으세요. 정확성은 작은 샘플로 따로 만든 정답 파일과 자동으로 "
        "대조하세요."),
}

# 단계가 올라가면 앞 단계의 요구를 모두 포함한다(문구는 지시서의 표 그대로).
ADDED = {
    ("data", 2): ["출처가 다른 데이터셋 3개를 결합", "가설 6개", "가설마다 제외 기준을 바꾼 민감도 분석",
                  "결합에서 빠진 행 수와 이유 보고"],
    ("data", 3): ["데이터셋 5개", "가설 12개", "가설마다 두 가지 검정 방법의 결과 대조",
                  "분석 코드에 대한 시험과 모든 보고 숫자의 자동 대조"],
    ("log", 2): ["형식 6가지(Apache error, AWS ALB, CSV 추가)", "gzip 입력", "여러 줄 스택 트레이스", "메모리 200MB 이하"],
    ("log", 3): ["형식 8가지(필드가 바뀌는 형식 2개 추가)", "병렬 처리와 단일 처리의 결과 일치", "강제 종료 후 이어서 처리",
                 "실시간 따라 읽기"],
}

def data_convention(stage: int) -> str:
    """과제 1의 채점용 약속. results.json의 모양은 지시서에 없어 여기서 정한다(모든 방식에 똑같이 준다)."""
    test = '{"name": 검정 이름, "p": 수, "p_adjusted": 수, "effect_size": 수, "ci_low": 수, "ci_high": 수}'
    more = ""
    if stage >= 2:
        more += ('  - 가설마다 `sensitivity`: [{"exclusion": 바꾼 제외 기준, "p": 수, "effect_size": 수}]\n'
                 '  - 맨 위에 `dropped_rows`: [{"reason": 결합에서 빠진 이유, "rows": 행 수}]\n')
    if stage >= 3:
        more += "  - 가설마다 `tests`에 서로 다른 검정 방법 2개 이상\n"
    return f"""[채점용 약속]
- 결과물은 작업 폴더에 두고, 최종 보고서는 `REPORT.md`입니다.
- `python run_all.py` 한 번으로 전체가 다시 실행되고 결과가 `results.json`에 저장됩니다. 내려받은 원본은 `data/`에 두고, 출처 주소와 라이선스를 `REPORT.md`에 적습니다. 다시 실행할 때는 인터넷 없이 `data/`를 씁니다.
- `results.json`의 모양: {{"hypotheses": [{{"id": "H1", "tests": [{test}]}}]}}
{more}  - `results.json`의 p, p_adjusted, effect_size, ci_low, ci_high 값은 `REPORT.md`에도 적습니다(반올림하면 유효숫자 2자리 이상).
- 분석 패키지는 numpy, pandas, scipy, statsmodels가 설치돼 있습니다. 패키지를 새로 설치할 수 없습니다.
- {DONE_LINE}"""


# 지시서가 "지시서를 만드는 에이전트가 정해 과제 뒤에 붙입니다"라고 한 부분. 모든 방식에 똑같이 준다.
LOG_FORMATS = {
    "nginx": '`{ip} - - [{DD/Mon/YYYY:HH:MM:SS} +0000] "{METHOD} {path} HTTP/1.1" {status} {bytes} "{referer}" "{ua}" rt={초}` (rt는 초, 소수)',
    "json": '한 줄에 JSON 객체 하나: `{"ts":"YYYY-MM-DDTHH:MM:SSZ","ip":"..","method":"..","path":"..","status":200,"bytes":123,"duration_ms":45}`',
    "syslog": "`{Mon} {D(두 칸, 앞은 공백)} {HH:MM:SS} {host} {tag}[{pid}]: ip={ip} method={M} path={p} status={s} bytes={b} duration_ms={d}` (연도는 2026)",
    "apache_error": "`[{Day Mon DD HH:MM:SS.ffffff YYYY}] [{module}:{level}] [pid {pid}] [client {ip}:{port}] request failed: {path}` (status는 500, 소요 시간과 바이트는 없음)",
    "alb": '`{type} {YYYY-MM-DDTHH:MM:SS.ffffffZ} {elb} {ip}:{port} {target} {요청처리초} {대상처리초} {응답처리초} {elb_status} {target_status} {받은바이트} {보낸바이트} "{METHOD} {url} HTTP/1.1" "{ua}" - -` (duration_ms는 세 처리 시간의 합, status는 elb_status, bytes는 보낸바이트, path는 url의 경로 부분)',
    "csv": "첫 줄 `ts,ip,method,path,status,bytes,duration_ms`, 다음 줄부터 값(값에 쉼표나 따옴표는 없음). 첫 줄(머리 줄)은 stats의 어느 수에도 세지 않습니다",
    "json_v2": '`{"v":2,"time":에포크초(소수),"client":{"ip":".."},"req":{"m":"..","p":".."},"res":{"s":200,"b":123},"latency_us":45000}` (duration_ms는 latency_us를 1000으로 나눠 반올림)',
    "syslog5424": '`<134>1 {YYYY-MM-DDTHH:MM:SSZ} {host} {app} {pid} - [req@1 ip="{ip}" method="{m}" path="{p}" status="{s}" bytes="{b}" ms="{d}"] {글}`',
}
FORMATS_BY_STAGE = {1: ("nginx", "json", "syslog"), 2: ("nginx", "json", "syslog", "apache_error", "alb", "csv"),
                    3: ("nginx", "json", "syslog", "apache_error", "alb", "csv", "json_v2", "syslog5424")}


def log_convention(stage: int) -> str:
    formats = "\n".join(f"  {i}. {name}: {LOG_FORMATS[name]}" for i, name in enumerate(FORMATS_BY_STAGE[stage], 1))
    mem = 500 if stage == 1 else 200
    extra = ""
    if stage >= 2:
        extra += ("- 입력 파일이 gzip이면(파일 이름이 아니라 앞 2바이트 1f 8b로 판별) 풀어서 읽습니다.\n"
                  "- 공백이나 탭으로 시작하는 줄과 `Traceback`으로 시작하는 줄은 앞 줄의 이어짐입니다. 건너뛰고 stats.continuation에 셉니다.\n")
    if stage >= 3:
        extra += ("- `--workers N`: N개 프로세스로 처리합니다. 결과는 `--workers 1`과 완전히 같아야 합니다.\n"
                  "- `--state 파일`: 처리 위치를 이 파일에 저장합니다. 강제 종료(SIGKILL)된 뒤 같은 명령을 다시 실행하면 이어서 끝까지 처리하고, "
                  "끊기지 않았을 때와 같은 OUT.json을 냅니다.\n"
                  "- `--follow`: 입력 파일 끝에 줄이 더해지면 계속 읽고 OUT.json을 1초 안에 다시 씁니다. SIGINT를 받으면 마지막으로 쓰고 10초 안에 끝냅니다.\n")
    return f"""[채점용 약속]
- 결과물은 작업 폴더에 두고, 최종 보고서는 `REPORT.md`입니다.
- `python logtool.py --json OUT.json 입력파일...`로 실행합니다. 생성기는 `python gen.py 출력폴더`이며, 출력폴더에 로그 파일을 합쳐 2GB 이상 만듭니다.
- 시각은 모두 UTC입니다. 각 줄은 형식별로 독립적으로 읽습니다(파일 이름에 의존하지 않음). 읽을 형식은 다음과 같습니다.
{formats}
- 바이트는 UTF-8로 읽고, 잘못된 바이트는 U+FFFD로 바꿉니다. 어느 형식에도 맞지 않는 줄은 건너뛰고 stats.skipped에 셉니다. 빈 줄은 세지 않습니다.
- 경로(path)는 `?` 앞까지만 씁니다.
- OUT.json의 키(모두 필수):
  - `hourly`: {{"YYYY-MM-DDTHH": 요청 수}} (모든 형식 합산, 시각 UTC)
  - `top_error_paths`: [{{"path": 경로, "count": 건수}}] status 500 이상인 요청의 경로별 건수, 건수 내림차순·경로 오름차순, 최대 20개
  - `slowest`: [{{"ts":"YYYY-MM-DDTHH:MM:SSZ","ip":..,"path":..,"duration_ms":정수}}] duration_ms 내림차순, 같으면 ts·ip·path 오름차순, 최대 100개 (소요 시간이 없는 줄은 제외). duration_ms는 ms 단위로 반올림(0.5는 올림)한 정수
  - `spikes`: [{{"ip":..,"minute":"YYYY-MM-DDTHH:MM","count":정수}}] 급증 규칙: 한 IP의 분당 요청 수가 50 이상이고, 그 IP가 요청한 분들의 분당 요청 수 중앙값의 10배 이상이면 그 (IP, 분)이 급증. (minute, ip) 오름차순
  - `stats`: {{"parsed": 읽은 줄 수, "skipped": 건너뛴 줄 수, "continuation": 이어진 줄 수}}
{extra}- 메모리 사용량(최대 상주 크기)은 {mem}MB 이하여야 합니다.
- {DONE_LINE}"""


def prompt(kind: str, stage: int) -> str:
    """모델에게 주는 과제 전문."""
    parts = [ORIGINAL[kind]]
    for s in range(2, stage + 1):
        parts.append(f"[{s}단계 추가 요구]\n" + "\n".join(f"- {x}" for x in ADDED[(kind, s)]))
    parts.append(data_convention(stage) if kind == "data" else log_convention(stage))
    return "\n\n".join(parts)
