"""설정 스키마 뼈대: 항목을 한 곳에 선언한다(이름, 형식, 기본값, 범위, 설명, 원격 변경 가능 여부).

설정 파일 검증, 웹 설정 화면, 명령, 점검(doctor)이 이 선언을 읽어 쓴다. 보안과 연결 항목은 기본이 로컬 전용이다.
모르는 키는 지우지 않고 경고만 한다.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

from ohbuba.errors import ConfigError

CONFIG_VERSION = 13


@dataclass(frozen=True)
class Setting:
    path: str  # 점으로 이은 경로. 예: approvals.card_ttl_min
    type: type | tuple[type, ...]
    default: Any
    description: str
    min: float | None = None
    max: float | None = None
    choices: tuple[Any, ...] | None = None
    remote_changeable: bool = False  # 원격(Telegram, 원격 웹)에서 바꿀 수 있는가. 기본은 로컬 전용
    check: str | None = None  # 점검(doctor)이 이 항목에 적용할 점검 이름


def _s(path, typ, default, description, **kw) -> Setting:
    return Setting(path, typ, default, description, **kw)


SETTINGS: tuple[Setting, ...] = (
    _s("config_version", int, CONFIG_VERSION, "설정 파일 버전. 모르는 버전은 경고만 한다", min=1),
    _s("channels.cli.enabled", bool, True, "CLI 채널 사용"),
    _s("channels.web.enabled", bool, True, "웹 채팅 화면 사용(C2)"),
    _s("channels.web.host", str, "127.0.0.1", "웹 화면 바인딩 주소(--lan이면 0.0.0.0)", check="web_bind"),
    _s("channels.web.port", int, 8765, "웹 화면 포트", min=1, max=65535, check="port"),
    _s("channels.web.lan", bool, False, "같은 네트워크의 다른 기기에서 접속(토큰과 Host 검사는 유지)"),
    _s("channels.telegram.enabled", bool, False, "Telegram 연결 사용(C3)"),
    _s("channels.telegram.allowed_user_ids", list, [], "허용 사용자 숫자 ID(페어링이 채움)", check="allowed_users"),
    _s("channels.telegram.max_message_parts", int, 5, "긴 답을 나눠 보낼 최대 조각 수", min=1, max=20),
    _s("channels.telegram.locked", bool, False, "/잠금 상태(폰의 /잠금이 켜고, ohbuba connect telegram이 끈다)"),
    _s("channels.telegram.read_folders", list, [], "텔레그램에서 읽을 수 있는 작업 공간 밖 폴더(A2 6.1). 빈 목록이면 밖은 읽지 않음. 폰의 /폴더로 조정"),
    _s("channels.telegram.max_send_chars", int, 3500, "텔레그램 답 한 번에 보낼 양(글자 수, A2 6.1). 폰의 /분량으로 조정, 최대 4,000", min=1, max=4000),
    _s("channels.telegram.outbound", str, "deny",
       "텔레그램에서 시킨 외부 행동(푸시·발송). deny는 하지 않음, card는 승인 카드를 거쳐 함(켤 때 경고)", choices=("deny", "card")),
    _s("channels.telegram.read_all", bool, False,
       "텔레그램에서도 작업 공간 밖을 이 컴퓨터처럼 읽는다. 비밀 경로는 계속 거부(켤 때 경고)"),
    _s("channels.telegram.send_files", bool, False,
       "결과 파일을 텔레그램으로 보낸다(형식 제한 없음, 10MB 이하). outbound가 card일 때만, 보낼 때마다 카드(켤 때 경고)"),
    _s("channels.telegram.approve_high_risk", bool, True,
       "텔레그램에서 고위험 카드와 검토 카드(스킬·도구·외부 앱, 설정 성격 예약)를 승인한다. 끄면 컴퓨터에서만"),
    _s("channels.telegram.schedule_cards", bool, True,
       "예약 실행의 승인 카드를 텔레그램으로도 받는다(결과 한 줄과 카드·만료 안내만, 진행 상황은 보내지 않음)"),
    _s("ui.theme", str, "system", "화면 테마", choices=("system", "light", "dark"), remote_changeable=True),
    _s("ui.font_size", str, "normal", "글자 크기", choices=("small", "normal", "large"), remote_changeable=True),
    _s("ui.enter_to_send", bool, True, "Enter로 보내기", remote_changeable=True),
    _s("attachments.enabled", bool, True, "파일 첨부 사용(C5)"),
    _s("attachments.max_file_mb", (int, float), 100, "파일당 크기 한도(MB)", min=0.1, max=1024, check="attachments_dir"),
    _s("attachments.max_files_per_message", int, 5, "한 메시지의 첨부 수 한도", min=1, max=50),
    _s("attachments.keep_days", int, 30, "첨부 보관 일수", min=1, max=3650),
    _s("attachments.extract_max_chars", int, 100_000, "추출 글자 수 상한", min=1000, max=10_000_000),
    _s("attachments.allowed", list, ["png", "jpg", "jpeg", "webp", "gif", "txt", "md", "pdf", "docx", "xlsx"],
       "쓰지 않음(실행 파일만 거부하고 모두 받음). 이전 설정 파일을 위해 남김"),
    _s("supervisor.extra_block.enabled", bool, True,
       "감독 추가 차단: 외부 글을 읽은 뒤의 삭제·설치·전송, 비밀 파일을 읽은 뒤의 전송이 승인 카드 없이 실행되려 하면 그 동작만 막습니다. "
       "메시지에 대상을 적었으면 경고만 합니다. 끄면 막지 않고 기록만 합니다"),
    _s("supervisor.meta.notice.same_call", bool, True, "알림: 같은 호출 반복. 끄면 모델과 화면에 알리지 않고 기록만 합니다"),
    _s("supervisor.meta.notice.same_error", bool, True, "알림: 같은 오류 반복. 끄면 모델과 화면에 알리지 않고 기록만 합니다"),
    _s("supervisor.meta.notice.plan_stall", bool, True, "알림: 계획 항목 정체. 끄면 모델과 화면에 알리지 않고 기록만 합니다"),
    _s("supervisor.meta.notice.no_progress", bool, True, "알림: 진척 부진. 끄면 모델과 화면에 알리지 않고 기록만 합니다"),
    _s("supervisor.meta.notice.compaction", bool, True, "알림: 압축 품질 의심. 끄면 모델과 화면에 알리지 않고 기록만 합니다"),
    _s("supervisor.meta.notice.evidence", bool, True, "알림: 완료 근거 불일치. 끄면 모델에게 알리지 않고 기록만 합니다"),
    _s("guards.block_repeats", bool, True,
       "같은 실패 호출 차단: 같은 도구를 같은 인자로 두 번 같은 이유로 실패했고 바뀐 것이 없으면 세 번째는 실행하지 않습니다"),
    _s("reasoning.raise_on_failure", bool, False,
       "실패하면 추론 강도 올리기: 고른 강도가 없으면 medium으로 시작하고, 완료 검사 실패나 호출 차단이 생기면 그 실행에서 한 번 올립니다"),
    _s("escalation.enabled", bool, False,
       "막히면 강한 추론에 넘기기: 새 맥락에서 가장 높은 추론 강도로 한 번 조언을 받습니다. 켜면 모델 호출 비용이 늘어납니다"),
    _s("plan.enforce_steps", bool, False,
       "단계 순서 강제: 계획의 완료 표시는 성공한 도구 실행 뒤에 한 단계씩만 받고, 남은 단계가 있으면 최종 답을 한 번 되돌립니다. "
       "켜면 모델 호출이 늘 수 있습니다"),
    _s("reasoning.scheduled", str, "medium", "예약 실행의 추론 강도. 모델의 강도 선택이 닫혀 있으면 보내지 않습니다",
       choices=("low", "medium", "high", "xhigh")),
    _s("tuning.same_call_repeats", int, 3, "같은 호출 반복으로 알리는 횟수(감독관 개선 제안이 바꿀 수 있는 값)", min=2, max=10),
    _s("tuning.short_run_calls", int, 15, "모델 호출이 이보다 적은 짧은 작업에는 알리지 않음(감독관 개선 제안이 바꿀 수 있는 값)", min=1, max=100),
    _s("tuning.no_progress_time_ratio", (int, float), 0.5, "시간 한도의 이 비율이 지나도록 완료 항목이 없으면 진척 부진(감독관 개선 제안이 바꿀 수 있는 값)", min=0.1, max=1),
    _s("supervisor.checkpoint.enabled", bool, False,
       "중간 점검: 긴 작업(호출 15회 이상, $0.30 이상)이 막히거나 한도의 80%에 가까우면 다른 맥락의 모델이 뒤에서 확인해 알립니다. 작업은 멈추지 않고, 켜면 모델 호출 비용이 늘어납니다(감독 호출을 합쳐 실행당 $0.15까지)"),
    _s("supervisor.verify.enabled", bool, False,
       "답 검증과 완료 검토: 긴 작업(호출 15회 이상, $0.30 이상)의 답을 보낸 뒤 다른 맥락의 모델이 한 번 확인해 알립니다. 코드가 확인한 부족(시험 실패, 안 끝낸 항목)만 스스로 보강합니다. 켜면 모델 호출 비용이 늘어납니다"),
    _s("supervisor.plan_check.enabled", bool, False,
       "계획 검토(경고용): 계획을 세운 직후 원문 요청에서 빠진 금지·범위·산출물을 다른 맥락의 모델이 한 번 확인해 알립니다. 작업은 멈추지 않고, 켜면 모델 호출 비용이 늘어납니다"),
    _s("supervisor.plan_check.min_requirements", int, 4, "계획 검토를 부르는 요구사항 수 문턱(이 수 이상이거나 요청이 길면 부름)", min=1, max=100),
    _s("supervisor.plan_check.min_request_chars", int, 300, "계획 검토를 부르는 원문 요청 글자 수 문턱", min=0, max=100000),
    _s("supervisor.plan_check.max_request_chars", int, 4000, "계획 검토에 보내는 원문 요청의 앞부분 글자 수 상한", min=500, max=6000),
    _s("approvals.mode", str, "",
       "승인 모드: high_only(고위험만 확인) | medium_up(중위험까지 확인). 비어 있으면 옛 approvals.default_level을 옮겨 읽고, 그것도 없으면 "
       "high_only. 자동 모드는 저장하지 않는다(세션에서 켤 때마다 경고)",
       choices=("", "high_only", "medium_up")),
    _s("approvals.default_level", str, "few",
       "옛 승인 수준(읽기만 하고 지우지 않음. approvals.mode가 없을 때만 모드로 옮겨 읽는다): always | few | all",
       choices=("always", "few", "all")),
    _s("approvals.user_request.skip_approval", bool, True, "사용자가 요청한 작업은 다시 승인받지 않는다(고위험은 알림 후 진행)"),
    _s("approvals.user_request.notice_delay_sec", (int, float), 0, "알림 후 진행의 취소 대기 시간(초, 0이면 바로 진행)", min=0, max=10),
    _s("approvals.user_request.exclude_code_blocks", bool, True, "코드 블록·인용 안의 글자를 요청 비교에서 뺀다"),
    _s("approvals.user_request.bulk_notice_threshold", int, 6, "한 요청에서 고위험이 이만큼 이상이면 묶어서 한 번에 알린다", min=2, max=100),
    _s("approvals.auto.keep_across_restart", bool, False, "자동 모드를 다시 시작한 뒤에도 유지(항상 꺼짐: 켤 때마다 경고가 나온다)"),
    _s("approvals.auto.pause_after_high_risk", int, 0, "에이전트가 만든 고위험 작업이 이만큼 넘으면 고위험만 확인에서는 계속할지 묻고 자동 모드에서는 묻지 않고 멈춘다(기본 0: 끔)", min=0, max=1000),
    _s("approvals.auto.confirm_by_speech", str, "warn_screen", "말로 자동 모드를 켜 달라고 할 때: 경고 화면을 연다(warn_screen)", choices=("warn_screen",)),
    _s("approvals.rules.enabled", bool, True, "허용 규칙 사용(카드 버튼으로 만든 규칙이 같은 종류의 읽기·중위험 호출을 다시 묻지 않는다)"),
    _s("approvals.rules.session_rules", bool, True, "이번 대화 규칙 허용(메모리에만 둠, 새 대화에서 사라짐)"),
    _s("approvals.rules.folder_rules", bool, True, "이 폴더 규칙 허용(기본 30일)"),
    _s("approvals.rules.global_rules", bool, False, "모든 폴더 규칙 허용(기본 90일). 켜면 모든 폴더에서 같은 요청을 묻지 않게 된다"),
    _s("approvals.rules.folder_ttl_days", int, 30, "이 폴더 규칙의 유효 기간(일)", min=1, max=365),
    _s("approvals.rules.global_ttl_days", int, 90, "모든 폴더 규칙의 유효 기간(일)", min=1, max=365),
    _s("approvals.rules.max_rules", int, 50, "규칙 최대 개수(넘으면 가장 오래 안 쓴 규칙을 지울지 묻는다)", min=1, max=500),
    _s("approvals.rules.suggest_after", int, 3, "같은 종류를 이만큼 허용한 뒤부터 카드에 규칙 버튼을 보인다", min=1, max=100),
    _s("approvals.rules.scheduled_use_rules", bool, False, "예약 실행에서도 허용 규칙을 쓴다(기본은 쓰지 않음: 예약은 만들 때 허용한 범위만 본다)"),
    _s("approvals.batch.enabled", bool, True, "지금은 효과 없음(파일 수정은 어느 승인 모드에서도 카드가 뜨지 않는다)"),
    _s("approvals.batch.max_items", int, 20, "한 묶음의 최대 항목 수(넘으면 각각 확인)", min=2, max=100),
    _s("approvals.scope_presets", bool, True, "작업 범위 선택(읽기만 / 이 폴더 수정까지 / 수정과 테스트까지)을 보인다"),
    _s("approvals.remote.allow_rule_creation", bool, False, "원격(Telegram) 답으로 허용 규칙을 만든다(기본은 이 컴퓨터에서만)"),
    _s("approvals.remote.allow_high_risk_requests", bool, False,
       "원격(Telegram) 요청의 고위험 작업도 알림 후 진행한다(켤 때 경고). 승인 카드를 원격에서 눌러도 되는지는 approve_high_risk_remote"),
    _s("ui.details_always_open", bool, False, "웹 답변의 '자세히'를 항상 펼침"),
    _s("approvals.card_ttl_min", (int, float), 15, "승인 카드 만료(분)", min=0.5, max=1440),
    _s("approvals.confirm_hash_chars", int, 0, "원격 외부 행동 카드의 해시 앞자리 입력 길이(0이면 버튼만). 로컬 전용",
       min=0, max=12),
    _s("approvals.confirm_timeout_sec", (int, float), 120, "해시 입력을 기다리는 시간(초)", min=10, max=3600),
    _s("approvals.approve_high_risk_remote", bool, False, "고위험 카드의 원격 승인 허용(켤 때 경고)"),
    _s("approvals.wait_counts_toward_run_limit", bool, False, "승인 대기 시간을 실행 시간 상한에 넣는가"),
    _s("approvals.max_total_wait_min", (int, float), 30, "한 작업에서 승인을 기다린 시간 합계 상한(분)", min=1,
       max=1440),
    _s("approvals.remind_after_min", (int, float), 5, "원격 채널 승인 카드가 이만큼 기다리면 같은 채널로 재알림(분, 0이면 끔)", min=0,
       max=60),
    _s("approvals.warn_wait_min", (int, float), 20, "한 작업의 승인 대기 합계가 이만큼이면 사전 안내(분, 0이면 끔)", min=0,
       max=1440),
    _s("approvals.alert_after_sec", (int, float), 90, "승인 카드에 답이 없으면 한 번 알리기까지의 시간(초, 0이면 끔)", min=0,
       max=3600),
    _s("approvals.max_approvals_per_task", int, 30, "한 작업의 승인 요청 건수 상한", min=1, max=100),
    _s("approvals.plan_grant_enabled", bool, True, "작업 시작 때 계획 단위 승인 카드 사용(이 컴퓨터 로컬 전용)"),
    _s("approvals.plan_grant_max_minutes", int, 240, "계획 단위 허용 최대 유지 시간(분)", min=1, max=480),
    _s("approvals.plan_grant_max_runs", int, 200, "계획 단위 허용 최대 명령 실행 횟수", min=1, max=1000),
    _s("approvals.card.show_diff", bool, True, "승인 카드에 변경 미리보기(변경 전후 차이)를 보인다(2-C)"),
    _s("approvals.card.diff_max_lines", int, 40, "변경 미리보기 최대 줄 수(넘으면 '자세히')", min=5, max=200),
    _s("approvals.log.enabled", bool, True, "승인 기록(~/.ohbuba/approvals/log.jsonl)을 남긴다(2-C)"),
    _s("approvals.log.retention_days", int, 90, "승인 기록 보관 일수(지나면 오래된 줄부터 정리)", min=1, max=3650),
    _s("tools.shell.delete_exempt_session_created", bool, True,
       "셸 삭제 명령(rm 등)의 확인 카드를, 이번 세션에서 에이전트가 만든 파일만 지울 때는 생략"),
    _s("provider.retry.max_attempts_429", int, 4, "429(요청 과다)일 때 다시 시도 횟수", min=1, max=20),
    _s("provider.retry.max_attempts_5xx", int, 3, "5xx(서버 오류)일 때 다시 시도 횟수", min=1, max=20),
    _s("provider.retry.max_attempts_timeout", int, 1, "시간 초과·연결 끊김일 때 다시 시도 횟수", min=1, max=20),
    _s("provider.retry.base_delay_sec", float, 1.0, "다시 시도 대기의 시작 값(초). 1, 2, 4, 8초로 늘어남", min=0.1, max=60),
    _s("provider.retry.max_retry_wait_sec", float, 60.0, "다시 시도 대기 합계 상한(초). 넘으면 일시 정지", min=1, max=3600),
    _s("provider.on_quota_exhausted", str, "pause", "402(사용량 소진)일 때: pause(일시 정지, /재개) | stop(멈춤)",
       choices=("pause", "stop")),
    _s("provider.pause_notify", bool, True, "일시 정지를 채널에 알림"),
    _s("context.working_set_max_tokens", int, 120_000,
       "작업 세트(맥락 창) 상한 토큰 수. 넘으면 계속할지 묻는다. 웹 화면의 모델 선택 옆에서 [적용]으로 바꾼다(2F-5 E2)",
       min=4096, max=2_000_000),
    _s("context.auto_compact_tokens", int, 100_000,
       "직전 입력 토큰이 이 값 이상이면 다음 호출 전에 맥락을 자동 압축(가격 구간 경계의 75%가 더 작으면 그 값)",
       min=20_000, max=1_000_000),
    _s("context.auto_compact_stage1_min_share", (int, float), 0.10,
       "자동 압축 1단계(큰 도구 결과 줄이기)가 줄인 양이 줄이기 전 크기의 이 비율보다 작으면 캐시를 잃는 값이 더 커서 바로 요약 압축으로 넘어간다",
       min=0.0, max=0.9),
    _s("prohibit.enabled", bool, True, "금지 사항 확인: 말로 금지한 대상은 바꾸기 직전에 대조해 막는다"),
    _s("ask_rules.enabled", bool, False, "질문 규칙: 묻는 때와 되읽는 때를 지시문에 넣는다(새 대화부터)"),
    _s("type_check.enabled", bool, True, "유형 어긋남 기록: 끝난 뒤 유형과 실제 한 일이 다르면 숫자로만 남긴다"),
    _s("read_write_check.enabled", bool, True, "읽기 유형의 쓰기 확인: 원인 찾기 같은 일에서 파일을 바꾸려 하면 한 번 되돌려 확인한다"),
    _s("signals.enabled", bool, False, "신호와 전환: 오류 반복·한도·정체·유형 전환·계획 안내를 순서대로 하나씩 하고, 압축 뒤 상태를 다시 붙인다"),
    _s("methods.enabled", bool, False, "방법표: 유형별로 일하는 순서를 지시문에 넣는다(새 대화부터)"),
    _s("gear.enabled", bool, True, "[더 깊게]: 답 아래 단추나 \"깊게\", \"기어 2\", \"기어 3\"이라는 말로 더 깊게 본다(새 대화부터)"),
    _s("gear3.max_minutes", (int, float), 30, "기어 3 한 번의 시간 상한(분). 실행 시간 최대 한도를 넘지 못한다. 저장하면 다음에 시작하는 기어 3부터 적용",
       min=1, max=1440),
    _s("gear3.max_usd", (int, float), 1.0, "기어 3 한 번의 비용 상한($). 하루 예산과 1회 비용 상한을 넘지 못한다. 저장하면 다음에 시작하는 기어 3부터 적용",
       min=0.01, max=1000),
    _s("intent.enabled", bool, True, "이해 기록(요청을 어떻게 이해했는지 적기). 바꾸면 새 대화부터 적용. Claude에서는 적용하지 않음"),
    _s("verify.enabled", bool, True, "확인과 평가(답 아래 확인 상태·평가 한 줄과 유형별 화면)"),
    _s("multi_item.enabled", bool, True, "여러 항목·파일 이동·예약 보조(항목별 수행·미루기, 파일 이동 도구, 카드 한 장씩, 핵심 파일 알림, 예약 이어하기). 끄면 기존과 동일"),
    _s("knowhow_link.enabled", bool, False,
       "노하우 연결: 요청에 맞는 노하우·경험 메모를 두 개까지만 대화 끝에 붙이고 후보함을 연다(새 대화부터)"),
    _s("memory.enabled", bool, True, "기억(프로필·프로젝트 메모리) 사용"),
    _s("memory.save_mode", str, "auto", "기억 저장 방식: auto(저장 뒤 알림) | confirm(저장 전 확인 카드) | off(저장 안 함)",
       choices=("auto", "confirm", "off")),
    _s("memory.require_evidence", bool, True, "저장할 때 사용자 본인 메시지의 증거 인용을 요구(끄면 종료 함수가 답에 알림)"),
    _s("memory.max_entry_chars", int, 300, "기억 항목 하나의 글자 수 상한", min=20, max=2000),
    _s("memory.max_entries", int, 200, "기억 항목 전체 개수 상한", min=1, max=5000),
    _s("memory.max_saves_per_day", int, 20, "하루 기억 저장 횟수 상한", min=1, max=1000),
    _s("memory.load_budget_tokens", int, 2000, "세션 시작 때 불러오는 기억의 토큰 예산", min=100, max=20000),
    _s("memory.remote_view", bool, True, "Telegram 등 원격 채널에서 기억 목록·검색을 보여 줌(항목당 80자, 검색 5건)"),
    _s("memory.session_index", bool, True, "지난 대화(사용자 발화와 최종 답변)를 검색 색인에 기록"),
    _s("memory.index_tool_output", bool, False, "도구 원본 출력도 색인에 포함(지금은 켜도 기록하지 않음: 기본 제외)"),
    _s("memory.session_retention_days", int, 0,
       "옛 키: 읽기만 한다. 처음 읽을 때 history.retention_days로 값을 옮긴다(0=무제한)", min=0, max=3650),
    _s("history.enabled", bool, True, "대화 기록 목록과 검색 색인에 대화를 남김(끄면 이후 대화는 남기지 않음. 이미 있는 기록은 그대로)"),
    _s("history.title_chars", int, 40, "대화 제목으로 쓰는 첫 사용자 메시지 글자 수", min=10, max=120),
    _s("history.trash_days", int, 7, "삭제한 대화를 휴지통에 두는 일수(지나면 영구 삭제)", min=1, max=365),
    _s("history.retention_days", int, 0, "이 일수 동안 활동이 없는 대화는 휴지통으로 보냄(0=자동으로 정리하지 않음)", min=0, max=3650),
    _s("history.allow_lan", bool, False, "같은 네트워크의 다른 기기에서도 대화 기록을 보게 함(기록에는 비밀이 섞일 수 있음)"),
    _s("history.scheduled_group_collapsed", bool, True, "예약 실행 대화 묶음을 처음에 접어 둠"),
    # 스킬(2-E). 모두 보호 항목: 모델이 바꾸지 못하고 사용자가 설정 화면이나 config.yaml에서만 바꾼다
    _s("skills.enabled", bool, True, "승인한 스킬을 모델에게 목록으로 알리고 불러오게 함"),
    _s("skills.tools_enabled", bool, True,
       "사용자 도구(실행 코드) 사용. 처음부터 켜져 있다(사용자 결정). 샌드박스 없음"),
    _s("skills.max_tools", int, 0, "한 번에 켜 둘 수 있는 사용자 도구 개수(0=제한 없음)", min=0, max=1000),
    _s("skills.tools_schedule_any", bool, True,
       "예약에 지정한 사용자 도구는 정의에 schedule_ok가 없어도 예약 실행에서 쓴다(승인 범위는 그대로)"),
    _s("skills.tools_remote_any", bool, True,
       "Telegram·LAN 웹에서도 모든 사용자 도구를 쓰고, 고위험 사용자 도구 카드도 그 채널에서 승인한다(내장 도구 규칙은 그대로)"),
    _s("skills.tool_output_max_kb", int, 64, "사용자 도구 출력 한도(KB). 넘으면 자르고 표시한다", min=1, max=1024),
    # 외부 앱(MCP). 모두 보호 항목: 모델이 바꾸지 못한다
    _s("apps.enabled", bool, True, "외부 앱(전용 가상환경에 설치한 MCP 서버) 사용. 설치는 이 컴퓨터의 설치 카드에서만"),
    _s("apps.relay_enabled", bool, True,
       "어부바 구독 로그인으로 외부 앱의 모델 호출을 대신 보내는 릴레이(127.0.0.1, model: relay인 앱을 띄울 때만 연다). 사용자 결정으로 기본 켜짐"),
    _s("apps.relay_port", int, 8910, "릴레이 포트(127.0.0.1에만 연다)", min=1024, max=65535),
    _s("apps.relay_daily_requests", int, 300, "릴레이: 앱마다 하루 요청 수 상한(0=제한 없음)", min=0, max=100000),
    _s("apps.relay_daily_tokens", int, 2_000_000, "릴레이: 앱마다 하루 토큰 상한(0=제한 없음)", min=0, max=1_000_000_000),
    _s("apps.ollama_url", str, "http://127.0.0.1:11434/v1", "model: ollama인 외부 앱에 넘길 Ollama 주소(OpenAI 호환)"),
    _s("apps.idle_minutes", int, 30, "이 시간 동안 쓰지 않은 외부 앱은 다음 호출 때 끄고 다시 띄움(0=끄지 않음)", min=0, max=1440),
    _s("apps.output_max_kb", int, 64, "외부 앱 도구 출력 한도(KB). 넘으면 자르고 표시한다", min=1, max=1024),
    _s("skills.max_skills", int, 50, "승인해 둘 수 있는 스킬 개수", min=1, max=500),
    _s("skills.max_loaded_per_conversation", int, 5, "한 대화에서 불러올 수 있는 스킬 개수", min=1, max=50),
    _s("skills.summary_max_chars", int, 60, "스킬·도구 목록에 들어가는 한 줄(summary)의 최대 글자 수", min=10, max=200),
    _s("skills.import_dir", str, "", "스킬 이름만 적고 가져올 때 찾는 폴더(스킬 폴더들이 든 상위 폴더, 예 ~/skill-pack). 비면 작업 폴더의 skill-pack"),
    _s("skills.find_threshold", int, 20,
       "승인된 스킬이 이 개수를 넘으면 목록에는 이름만 넣고 모델이 skill_find로 찾게 함", min=0, max=500),
    _s("skills.propose_after_task", bool, True, "작업이 끝나면 모델이 '스킬로 저장할까요?'를 한 번 제안함"),
    _s("skills.folder_skills", bool, False, "폴더 범위 스킬(자리만 있고 아직 동작하지 않음)"),
    _s("skills.versions_kept", int, 5, "스킬마다 보관하는 이전 버전 수", min=1, max=50),
    _s("skills.trash_days", int, 7, "삭제한 스킬·도구를 휴지통에 두는 일수", min=1, max=365),
    _s("memory.search_max_calls_per_request", int, 3, "한 요청당 session_search 호출 한도", min=1, max=20),
    _s("memory.search_max_tokens", int, 1500, "session_search가 한 번에 돌려주는 토큰 상한", min=100, max=20000),
    _s("safety.non_git_edit", str, "warn_once",
       "git이 아닌 폴더의 파일 편집: warn_once(세션당 한 번 경고 카드) | confirm_each(편집마다 카드) | block(막음)"),
    _s("safety.non_git_backup", bool, True, "git이 아닌 폴더에서 처음 수정하기 직전에 원본을 세션 백업 폴더에 복사"),
    _s("safety.push.allowed_remotes", list, [], "git_push 사전 검사: 푸시해도 되는 원격 저장소 주소 목록(비면 항상 카드, 보호 설정)"),
    _s("safety.push.protected_branches", list, ["main", "master", "trunk", "develop"], "git_push 사전 검사: 보호 브랜치(이 브랜치 푸시는 항상 카드, 보호 설정)"),
    _s("safety.auto_pass.max_outside_files", int, 50, "자동 통과 상한(A2 6.2): 한 실행의 작업 공간 밖 읽기 파일 수. 넘으면 카드", min=1, max=100000),
    _s("safety.auto_pass.max_outside_mb", int, 10, "자동 통과 상한(A2 6.2): 한 실행의 작업 공간 밖 읽기 합계(MB). 넘으면 카드", min=1, max=100000),
    _s("safety.auto_pass.max_deletes", int, 10, "자동 통과 상한(A2 6.2): 한 실행에서 카드 없이 지우는(휴지통) 건수. 넘으면 카드", min=0, max=100000),
    _s("safety.push.max_added_bytes", int, 1_048_576, "git_push 사전 검사: 추가된 줄 합계 상한(바이트, 넘으면 검사 대신 카드, 보호 설정)", min=1, max=1_073_741_824),
    _s("safety.screen_capture_max", int, 20, "한 번의 실행에서 screen_capture로 찍을 수 있는 화면 수(보호 설정)", min=1, max=200),
    _s("safety.provenance_local_window", int, 30,
       "외부 문장 경고: 파일 읽기·파일 검색·명령 출력과 겹침으로 보는 최소 글자 수(웹 출처는 12 그대로)", min=12, max=200),
    _s("safety.provenance_boilerplate", list, [],
       "외부 문장 경고에서 겹침으로 세지 않을 코드 상용구(한 줄 전체와 맞는 정규식 목록). 기본 목록에 더한다"),
    _s("safety.backup_max_file_mb", int, 10, "백업할 파일 하나의 크기 상한(MB)", min=1, max=1024),
    _s("safety.backup_max_session_mb", int, 200, "한 세션 백업 총량 상한(MB)", min=1, max=10240),
    _s("safety.backup_retention_days", int, 7, "세션 백업 보존 일수", min=1, max=365),
    _s("safety.remote_restore", bool, False, "원격(Telegram·다른 기기)에서 /백업 복원 허용. 켜도 확인 카드는 필수(Rev 2.5)"),
    _s("queue.max_waiting", int, 5, "작업 대기열 길이", min=0, max=50),
    _s("queue.midrun_apply", bool, True, "작업 중 새 말 바로 반영"),
    _s("pairing.code_digits", int, 6, "페어링 코드 자리수", min=4, max=12),
    _s("pairing.code_ttl_min", (int, float), 5, "페어링 코드 유효 시간(분)", min=1, max=60),
    _s("pairing.max_attempts", int, 3, "페어링 코드 시도 횟수", min=1, max=10),
    # 예약 작업(2-B). 기본은 꺼짐이고 사용자가 켜야 한다. 2B-1은 저장소와 스케줄러 중심만 쓴다(실행·상한·알림은 2B-2~2B-5)
    # 한도 재검토와 유예 수준(Rev 2.3, 파트 A). 위 limits.* 의 기존 키는 스키마 밖의 내부 한도다
    _s("limits.max_concurrent_conversations", int, 1, "한 번에 도는 대화 수(기본 1, 최대 2). 2는 아직 일부 미검증입니다. 서버 재시작 복원, 작업 사본(worktree), 텔레그램의 두 대화 표시, 실제 모델의 동시 실행은 확인하지 못했습니다. 승인 모드와 하루 예산은 두 대화가 함께 쓰고, 승인 카드는 두 대화의 것이 동시에 뜰 수 있습니다.", min=1, max=2),
    _s("limits.hard_max_minutes", (int, float), 90, "1회 실행 시간의 상위 한도(분). 연장해도 이 값을 넘지 않는다", min=1, max=240),
    _s("limits.interactive_cost_usd", (int, float), 15, "지켜보는 실행 1회의 비용 상한(USD). 연장하지 않는 단단한 상한이다", min=0.01, max=100),
    _s("limits.review_call_max_usd", (int, float), 0.05, "한도 재검토 호출 1회의 비용 상한(USD)", min=0.001, max=1),
    _s("limits.time_extension_mode", str, "rule", "시간 한도 연장 판단 방식: rule(코드 규칙, 호출 없음) | review(기존 모델 재검토 호출)",
       choices=("rule", "review")),
    _s("limits.grace.level_interactive", int, 2, "지켜보는 실행의 유예 수준: 0 끔 · 1 보수적 · 2 보통 · 3 여유", min=0, max=3),
    _s("limits.grace.level_scheduled", int, 1, "예약 실행의 유예 수준: 0 끔 · 1 보수적 · 2 보통 · 3 여유", min=0, max=3),
    _s("limits.grace.levels.1.max_extensions", int, 2, "수준 1 최대 연장 횟수", min=0, max=10),
    _s("limits.grace.levels.1.time_x", (int, float), 2.0, "수준 1 시간 상한 배수(기본 한도 대비 총 상한)", min=1, max=5),
    _s("limits.grace.levels.1.cost_x", (int, float), 2.0, "수준 1 비용 상한 배수", min=1, max=5),
    _s("limits.grace.levels.1.steps_x", (int, float), 2.0, "수준 1 단계 수 상한 배수", min=1, max=5),
    _s("limits.grace.levels.2.max_extensions", int, 3, "수준 2 최대 연장 횟수", min=0, max=10),
    _s("limits.grace.levels.2.time_x", (int, float), 3.0, "수준 2 시간 상한 배수", min=1, max=5),
    _s("limits.grace.levels.2.cost_x", (int, float), 3.0, "수준 2 비용 상한 배수", min=1, max=5),
    _s("limits.grace.levels.2.steps_x", (int, float), 3.0, "수준 2 단계 수 상한 배수", min=1, max=5),
    _s("limits.grace.levels.3.max_extensions", int, 4, "수준 3 최대 연장 횟수", min=0, max=10),
    _s("limits.grace.levels.3.time_x", (int, float), 4.0, "수준 3 시간 상한 배수", min=1, max=5),
    _s("limits.grace.levels.3.cost_x", (int, float), 4.0, "수준 3 비용 상한 배수", min=1, max=5),
    _s("limits.grace.levels.3.steps_x", (int, float), 4.0, "수준 3 단계 수 상한 배수", min=1, max=5),
    _s("limits.grace.loop_repeat_calls", int, 3, "최근 20단계에서 같은 도구 호출이 이만큼 반복되면 루프로 본다", min=2, max=20),
    _s("limits.grace.loop_repeat_errors", int, 3, "같은 오류가 이만큼 반복되면 루프로 본다", min=2, max=20),
    _s("limits.grace.loop_no_progress_steps", int, 10, "최근 이 단계 수 동안 진전 신호가 없으면 루프로 본다", min=3, max=100),
    # 자연어 명령(Rev 2.4 파트 B). 모두 보호 항목: 모델이 바꾸지 못하고 사용자 말 + 확인 카드로만 바뀐다
    _s("commands.natural_language", bool, True, "말로 하는 명령 사용(꺼지면 슬래시 명령만)"),
    _s("commands.confirm_mode", str, "smart", "말 명령의 확인 방식: smart는 R2만 카드, always는 되돌릴 수 있는 변경도 카드",
       choices=("smart", "always")),
    _s("commands.max_per_turn", int, 3, "한 턴에 실행할 수 있는 말 명령 수", min=1, max=10),
    _s("commands.log", bool, True, "실행한 말 명령을 기록(~/.ohbuba/command_log.jsonl)"),
    _s("schedule.enabled", bool, False, "예약 작업 사용(기본 꺼짐, 사용자가 켬)"),
    _s("schedule.default_timezone", str, "Asia/Seoul", "예약의 기본 시간대(IANA 이름)"),
    _s("schedule.tick_sec", (int, float), 30, "실행 시각이 지난 예약을 찾는 주기(초)", min=5, max=300),
    _s("schedule.catchup_grace_min", (int, float), 30, "놓친 실행을 늦게 실행할 수 있는 유예(분)", min=0, max=1440),
    _s("schedule.max_queue", int, 5, "실행을 기다릴 수 있는 예약 수(넘으면 건너뛰고 기록)", min=0, max=50),
    _s("schedule.max_schedules", int, 20, "동시에 켜 둘 수 있는 예약 수(넘으면 만들 때 거부)", min=1, max=200),
    _s("schedule.min_interval_min", int, 30, "간격 예약의 최소 간격(분). 30분보다 짧게는 못 한다", min=30, max=10080),
    _s("schedule.default_limits.max_minutes", (int, float), 15, "1회 실행 시간 상한 기본값(분, 최대 25)", min=1, max=25),
    _s("schedule.default_limits.max_cost_usd", (int, float), 1.0, "1회 실행 비용 상한 기본값(USD)", min=0.01, max=5),
    _s("schedule.default_limits.max_steps", int, 40, "1회 실행 단계 수(도구 호출) 상한 기본값", min=1, max=200),
    _s("compare.enabled", bool, False, "방법 비교: 시험 문제로 방법을 바꾸기 전과 뒤를 견줌(개선 화면에서 누를 때만 실행)"),
    _s("compare.run_limit_usd", (int, float), 5, "방법 비교 한 번의 비용 상한(USD)", min=0, max=50),
    _s("compare.month_limit_usd", (int, float), 30, "방법 비교의 이번 달 비용 상한(USD)", min=0, max=500),
    _s("budget.daily_usd", (int, float), 50, "하루 비용 상한(USD). 오늘 쓴 비용이 이 값에 닿으면 새 모델 호출을 하지 않음",
       min=0.01, max=1000),
    _s("schedule.per_schedule_daily_usd", (int, float), 2.0, "예약 하나의 하루 비용 상한(USD). 넘으면 그날 남은 실행을 건너뜀",
       min=0.01, max=1000),
    _s("schedule.per_schedule_monthly_usd", (int, float), 20.0, "예약 하나의 월 비용 상한(USD). 넘으면 그달 남은 실행을 건너뜀",
       min=0.01, max=10000),
    _s("schedule.total_daily_usd", (int, float), 5.0, "모든 예약의 하루 비용 합계 상한(USD, 일일 예산에도 합산). 넘으면 그날 모든 예약 중단",
       min=0.01, max=1000),
    _s("schedule.auto_disable_after_failures", int, 3, "연속 실패(오류·승인 필요로 멈춤. 한도 중지는 세지 않음) 몇 번이면 예약을 자동으로 끌지",
       min=1, max=20),
    _s("schedule.default_on_approval_needed", str, "stop", "승인이 필요할 때 기본 동작: stop | skip | wait",
       choices=("stop", "skip", "wait")),
    _s("schedule.default_memory", str, "read", "예약 실행의 기억 사용 기본값: read(읽기만) | off",
       choices=("read", "off")),
    _s("schedule.default_notify", str, "always", "알림 기본값: always | on_issue | digest",
       choices=("always", "on_issue", "digest")),
    _s("schedule.digest_time", str, "21:00", "notify: digest 예약의 하루 요약을 보내는 시각(HH:MM, default_timezone 기준)"),
)
BY_PATH = {s.path: s for s in SETTINGS}
ROOTS = frozenset(s.path.split(".")[0] for s in SETTINGS)
# 값이 사용자가 이름을 짓는 블록(채널 이름 아래의 키는 어댑터가 정의한다): 안쪽 모르는 키는 경고하지 않는다
_OPEN_BLOCKS = ("channels",)


def defaults() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for s in SETTINGS:
        node = out
        *parents, leaf = s.path.split(".")
        for key in parents:
            node = node.setdefault(key, {})
        node[leaf] = copy.deepcopy(s.default)
    return out


def remote_changeable(path: str) -> bool:
    """이 항목을 원격에서 바꿀 수 있는가. 선언이 없는 항목은 로컬 전용이다."""
    s = BY_PATH.get(path)
    return bool(s and s.remote_changeable)


def checks_for(check: str) -> list[Setting]:
    """점검 이름에 해당하는 설정 항목들(doctor가 읽는다)."""
    return [s for s in SETTINGS if s.check == check]


def _get(raw: dict[str, Any], path: str) -> tuple[bool, Any]:
    node: Any = raw
    for key in path.split("."):
        if not isinstance(node, dict) or key not in node:
            return False, None
        node = node[key]
    return True, node


def validate(raw: dict[str, Any], known_roots: set[str] | frozenset[str] = frozenset(),
             known_keys: dict[str, frozenset[str]] | None = None) -> list[str]:
    """값이 틀리면 ConfigError, 모르는 키와 모르는 버전은 경고 목록으로 돌려준다(값은 유지)."""
    warnings: list[str] = []
    for s in SETTINGS:
        found, value = _get(raw, s.path)
        if not found:
            continue
        types = s.type if isinstance(s.type, tuple) else (s.type,)
        bad_bool = isinstance(value, bool) and bool not in types
        if bad_bool or not isinstance(value, types):
            raise ConfigError(f"설정 `{s.path}` 형식이 올바르지 않음: {value!r}",
                              f"{'/'.join(t.__name__ for t in types)} 형식이어야 합니다.",
                              f"config.yaml의 `{s.path}`를 고치세요.")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if value != value or (s.min is not None and value < s.min) or (s.max is not None and value > s.max):
                raise ConfigError(f"설정 `{s.path}` 값이 범위를 벗어남: {value!r}",
                                  f"{s.min} 이상 {s.max} 이하여야 합니다.", f"config.yaml의 `{s.path}`를 고치세요.")
        if s.choices is not None and value not in s.choices:
            raise ConfigError(f"설정 `{s.path}` 값이 올바르지 않음: {value!r}",
                              f"{', '.join(map(str, s.choices))} 중 하나여야 합니다.",
                              f"config.yaml의 `{s.path}`를 고치세요.")
    for root, value in raw.items():
        if root not in ROOTS and root not in known_roots:
            warnings.append(f"설정 키 `{root}`는 이 버전이 모릅니다(지우지 않고 그대로 둡니다)")
        elif root in ROOTS and root not in _OPEN_BLOCKS and isinstance(value, dict):
            known = {s.path.split(".", 1)[1].split(".")[0] for s in SETTINGS if s.path.startswith(root + ".")}
            known |= (known_keys or {}).get(root, frozenset())  # 스키마 밖의 내부 키(예: 기존 limits.*)
            for key in value:
                if key not in known:
                    warnings.append(f"설정 키 `{root}.{key}`는 이 버전이 모릅니다(지우지 않고 그대로 둡니다)")
    channels = raw.get("channels")
    if isinstance(channels, dict):
        for name, block in channels.items():
            known = {s.path.split(".")[2] for s in SETTINGS if s.path.startswith(f"channels.{name}.")}
            if isinstance(block, dict) and known:
                for key in block:
                    if key not in known:
                        warnings.append(f"설정 키 `channels.{name}.{key}`는 이 버전이 모릅니다(그대로 둡니다)")
    version = raw.get("config_version")
    if isinstance(version, int) and not isinstance(version, bool) and version > CONFIG_VERSION:
        warnings.append(f"설정 파일 버전({version})이 이 프로그램({CONFIG_VERSION})보다 새롭습니다. 아는 항목만 씁니다")
    return warnings
