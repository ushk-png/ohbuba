"""공급자 오류 분류와 복구(2A-1). 재시도는 모델 호출에만 하고, 도구 실행은 절대 다시 하지 않는다.

모델 호출 하나가 실패하면 그 턴의 입력(대화와 이미 실행된 도구 결과)은 그대로 둔 채 같은 요청을 다시 보낸다.
스트리밍 도중 끊기면 받은 부분 응답은 버린다(응답은 완료 이벤트에서만 만들어지므로 부분 응답이 남지 않는다).
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from dataclasses import dataclass, replace

from ohbuba.auth import login_command
from ohbuba.errors import ModelError, OhbubaError
from ohbuba.models.base import Model, ModelRequest, ModelResponse

# 오류 종류
AUTH, QUOTA, RATE, SERVER, TIMEOUT, CONTEXT, CONTENT, OTHER = (
    "auth", "quota", "rate_limit", "server", "timeout", "context", "content", "other")
MIN_RETRY_SEC = 5.0  # 남은 시간이 이보다 짧으면 다시 시도하지 않는다
MAX_TOTAL_ATTEMPTS = 5  # 오류 종류가 섞여도 호출 하나는 이만큼까지만 보낸다(점검 B C12). 한 종류의 설정값이 더 크면 그 값을 따른다
REFUSAL_RETRY_NEXT = ("자동으로 한 번 다시 보냈지만 또 거절됐습니다. 로그인이나 모델 이름 문제는 아닙니다. "
                      "표현을 바꾸거나 나눠서 시켜 보세요.")
BILLED_KINDS = (SERVER, TIMEOUT)  # 서버가 요청을 처리했을 수 있어 입력 비용을 예산에 미리 잡는다


class ProviderError(ModelError):
    """분류된 공급자 오류. kind, HTTP 상태, Retry-After(초)를 들고 있다."""

    def __init__(self, what: str, why: str, next_step: str, *, kind: str, status: int | None = None,
                 retry_after: float | None = None, retry_once: bool = False) -> None:
        super().__init__(what, why, next_step)
        self.kind = kind
        self.status = status
        self.retry_after = retry_after
        self.retry_once = retry_once  # 같은 요청을 한 번만 다시 보낸다(간헐적인 공급자 거절)


class ProviderPause(OhbubaError):
    """재시도를 더 하지 않고 작업을 일시 정지해야 한다. kind는 정지 원인."""

    def __init__(self, what: str, why: str, next_step: str, *, kind: str) -> None:
        super().__init__(what, why, next_step)
        self.kind = kind


_REFUSAL_PHRASES = ("can't help with that", "cannot help with that", "can't assist with that", "cannot assist with that",
                    "unable to help with that", "unable to assist with that")


def classify_http(status: int, body: str, retry_after: float | None = None) -> ProviderError:
    text = body[:300]
    low = body.lower()
    if status == 401:
        return ProviderError("모델 호출이 인증에 실패함(HTTP 401)", "토큰을 갱신해도 거절됐습니다.",
                             f"다시 로그인이 필요합니다. 터미널에서 `{login_command()}`을 실행한 뒤 `/재개`를 입력하세요.",
                             kind=AUTH, status=status)
    if status == 402:
        return ProviderError("xAI 사용량이 소진됨(HTTP 402)", text,
                             "xAI 계정의 사용량을 확인한 뒤 `/재개`를 입력하세요.", kind=QUOTA, status=status)
    if status == 429:
        return ProviderError("요청이 너무 많음(HTTP 429)", text, "잠시 기다렸다가 다시 시도합니다.",
                             kind=RATE, status=status, retry_after=retry_after)
    if status >= 500:
        return ProviderError(f"모델 서버 오류(HTTP {status})", text, "잠시 뒤 다시 시도합니다.",
                             kind=SERVER, status=status, retry_after=retry_after)
    if status in (400, 413) and any(k in low for k in ("context length", "context_length", "maximum context",
                                                          "too long", "too many tokens", "context window")):
        return ProviderError(f"맥락이 모델 한도를 넘음(HTTP {status})", text, "대화를 줄여 다시 시도합니다.",
                             kind=CONTEXT, status=status)
    if status in (400, 403) and any(k in low for k in ("content policy", "content_policy", "safety", "moderation",
                                                          "refus", "violat")):
        return ProviderError(f"모델이 요청을 거부함(HTTP {status})", text,
                             "요청 표현을 바꾸거나 다른 방식으로 나눠서 시켜 보세요. 같은 요청을 다시 보내도 소용없습니다.",
                             kind=CONTENT, status=status)
    if status == 403 and any(k in low for k in _REFUSAL_PHRASES):
        # 공급자가 요청 내용을 보고 거절한 것이다(인증 문제가 아님). 같은 요청이 다시 보내면 통과하기도 한다(시험에서 확인)
        return ProviderError("모델이 이 요청에 답하기를 거절함(HTTP 403)", text,
                             "로그인이나 모델 이름 문제가 아닙니다. 같은 요청을 한 번 더 보내 보세요(공급자의 거절이 "
                             "간헐적으로 풀리기도 합니다). 계속 거절되면 표현을 바꾸거나 나눠서 시켜 보세요.",
                             kind=CONTENT, status=status, retry_once=True)
    return ProviderError(f"모델 호출이 거절됨(HTTP {status})", text,
                         "모델 이름과 로그인 상태를 확인하세요. 같은 요청을 다시 보내도 소용없습니다.",
                         kind=OTHER, status=status)


def parse_retry_after(value: str | None) -> float | None:
    """Retry-After 헤더(초 숫자). 날짜 형식은 쓰지 않는다."""
    if not value:
        return None
    try:
        seconds = float(value.strip())
    except ValueError:
        return None
    return seconds if seconds >= 0 else None


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts_429: int = 4
    max_attempts_5xx: int = 3
    max_attempts_timeout: int = 1
    base_delay_sec: float = 1.0
    max_retry_wait_sec: float = 60.0
    on_quota_exhausted: str = "pause"  # pause | stop
    pause_notify: bool = True

    @classmethod
    def from_raw(cls, raw: dict) -> RetryPolicy:
        provider = raw.get("provider", {}) or {}
        retry = provider.get("retry", {}) or {}
        d = cls()

        def pos(key: str, default: float) -> float:
            try:
                v = float(retry.get(key, default))
            except (TypeError, ValueError):
                return default
            return v if v > 0 else default

        mode = str(provider.get("on_quota_exhausted", "pause"))
        return cls(
            max_attempts_429=int(pos("max_attempts_429", d.max_attempts_429)),
            max_attempts_5xx=int(pos("max_attempts_5xx", d.max_attempts_5xx)),
            max_attempts_timeout=int(pos("max_attempts_timeout", d.max_attempts_timeout)),
            base_delay_sec=pos("base_delay_sec", d.base_delay_sec),
            max_retry_wait_sec=pos("max_retry_wait_sec", d.max_retry_wait_sec),
            on_quota_exhausted=mode if mode in ("pause", "stop") else "pause",
            pause_notify=bool(provider.get("pause_notify", True)),
        )


class RecoveringModel:
    """Model을 감싸 오류를 분류대로 처리한다. 대기와 알림은 주입된 함수로 한다(시험에서 바꾼다)."""

    def __init__(
        self,
        inner: Model,
        policy: RetryPolicy,
        *,
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[], float] = lambda: random.uniform(0.0, 0.25),
        notice: Callable[[str], None] = lambda text: None,
        on_failed_attempt: Callable[[ModelRequest, ModelError, int], None] = lambda req, err, attempt: None,
        compact: Callable[[ModelRequest], ModelRequest | None] = lambda req: None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._inner, self._policy = inner, policy
        self._sleep, self._jitter, self._notice = sleep, jitter, notice
        self._on_failed, self._compact = on_failed_attempt, compact
        self._monotonic = monotonic

    def complete(self, request: ModelRequest) -> ModelResponse:
        counts: dict[str, int] = {}
        waited = 0.0
        compacted = False
        refusal_retried = False
        attempt = 0
        budget = request.timeout_sec  # 실행 시간 상한에서 받은 남은 시간. 재시도마다 다시 잰다(점검 B C3)
        spent = 0.0
        while True:
            attempt += 1
            started = self._monotonic()
            try:
                return self._inner.complete(request)
            except ProviderError as exc:
                self._on_failed(request, exc, attempt)
                kind = exc.kind
                spent += round(self._monotonic() - started, 3)  # 실패한 호출에 실제로 든 시간(연결은 곧 끊길 수 있다)
                if kind == QUOTA:
                    if self._policy.on_quota_exhausted == "stop":
                        raise
                    raise ProviderPause(exc.what, exc.why, exc.next_step, kind=kind) from exc
                if kind == AUTH:
                    raise ProviderPause(exc.what, exc.why, exc.next_step, kind=kind) from exc
                if kind == CONTENT and exc.retry_once:
                    # 거절 문구가 있는 403은 같은 요청이 다시 보내면 통과하기도 한다(고난도 세트 T2·T6). 한 번만 다시 보낸다
                    if refusal_retried:
                        raise ProviderError(exc.what, exc.why, REFUSAL_RETRY_NEXT, kind=kind,
                                            status=exc.status) from exc
                    left = None if budget is None else budget - spent - waited
                    if attempt >= MAX_TOTAL_ATTEMPTS or (left is not None and left < MIN_RETRY_SEC):
                        raise
                    refusal_retried = True
                    if left is not None:
                        request = replace(request, timeout_sec=left)
                    self._notice("모델이 이 요청을 거절해 같은 요청을 한 번 다시 보냅니다.")
                    continue
                if kind == CONTENT or kind == OTHER:
                    raise
                if kind == CONTEXT:
                    smaller = None if compacted else self._compact(request)
                    if smaller is None:
                        raise
                    compacted = True
                    request = smaller
                    self._notice("맥락이 한도를 넘어 이전 대화를 압축하고 다시 시도합니다.")
                    continue
                limit = {RATE: self._policy.max_attempts_429, SERVER: self._policy.max_attempts_5xx,
                         TIMEOUT: self._policy.max_attempts_timeout}.get(kind, 0)
                counts[kind] = counts.get(kind, 0) + 1
                total_cap = max(MAX_TOTAL_ATTEMPTS, limit + 1)
                if counts[kind] > limit or attempt >= total_cap:
                    raise ProviderPause(exc.what, exc.why,
                                        f"{attempt - 1}번 다시 시도했지만 계속 실패했습니다. 잠시 뒤 `/재개`를 입력하세요.",
                                        kind=kind) from exc
                delay = exc.retry_after if exc.retry_after is not None else (
                    self._policy.base_delay_sec * (2 ** (counts[kind] - 1)) + self._jitter())
                if waited + delay > self._policy.max_retry_wait_sec:
                    raise ProviderPause(exc.what, exc.why,
                                        f"다시 시도 대기가 {self._policy.max_retry_wait_sec:g}초를 넘어 멈춥니다. "
                                        "잠시 뒤 `/재개`를 입력하세요.", kind=kind) from exc
                if budget is not None:
                    left = budget - spent - waited - delay
                    if left < MIN_RETRY_SEC:  # 남은 시간이 없으면 다시 보내지 않고 그대로 올린다(커널이 시간 한도로 끝낸다)
                        raise
                    request = replace(request, timeout_sec=left)
                if counts[kind] >= 2:
                    self._notice(f"잠시 기다리는 중({exc.what}, {counts[kind]}번째 재시도, {delay:.0f}초)")
                self._sleep(delay)
                waited += delay
            except ModelError as exc:  # 분류되지 않은 모델 오류(스트림이 실패로 끝남 등): 기록만 하고 그대로 올린다
                self._on_failed(request, exc, attempt)
                raise


def pause_text(exc: ProviderPause) -> str:
    tail = "" if "/재개" in exc.next_step else " 준비되면 `/재개`를 입력하세요."
    return f"작업을 일시 정지했습니다. {exc.what}\n이유: {exc.why}\n다음: {exc.next_step}{tail}"
