"""제공자 탐침: 실제 모델에 작은 요청을 보내 1단계가 기대는 동작을 확인한다.

확인 항목: (1) 모델 이름이 유효한가 (2) 사용량에 캐시 토큰이 보고되는가(필드 이름)
(3) 직전 호출 입력 토큰이 보고되는가 (4) 스트리밍이 되는가 (5) 병렬 도구 호출이 되는가.

실행: `ohbuba login`으로 로그인한 뒤 `python scripts/provider_probe.py`
결과: 표를 화면에 내고 reports/step1/probe.json에 저장한다. 로그인이 없으면 "측정 못 함"이다.
토큰과 계정 정보는 출력과 저장 파일에 넣지 않는다.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import httpx

from ohbuba import auth
from ohbuba.config import load_config
from ohbuba.models.xai import MODELS_URL, RESPONSES_URL, build_headers, iter_sse, to_responses_tools

NOT_MEASURED = "측정 못 함"
FILLER = (
    "다음은 캐시 적중을 확인하기 위한 고정 문단입니다. 이 문장은 의미가 없고 같은 앞부분을 "
    "반복해서 보내 제공자의 프롬프트 캐시가 동작하는지 보려는 것입니다. "
)
READ_TOOL = [
    {
        "type": "function",
        "function": {
            "name": "files_read",
            "description": "작업 공간의 파일을 읽는다. 서로 다른 파일은 한 번에 함께 호출한다.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    }
]


# ---------------------------------------------------------------- 순수 함수 (단위 시험 대상)


def completed_response(events: list[dict[str, Any]]) -> dict[str, Any] | None:
    for event in events:
        if event.get("type") in ("response.completed", "response.incomplete"):
            return event.get("response") or {}
    return None


def cache_fields(usage: dict[str, Any] | None) -> dict[str, Any]:
    """사용량 객체 안에서 이름에 'cache'가 들어간 필드를 경로와 함께 찾는다."""
    found: dict[str, Any] = {}

    def walk(node: Any, path: str) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                walk(value, f"{path}.{key}" if path else key)
        elif "cache" in path.lower():
            found[path] = node

    walk(usage or {}, "")
    return found


def count_function_calls(response: dict[str, Any] | None) -> int:
    output = (response or {}).get("output") or []
    return sum(1 for item in output if item.get("type") == "function_call")


def count_text_deltas(events: list[dict[str, Any]]) -> int:
    return sum(1 for e in events if e.get("type") == "response.output_text.delta")


def judge(results: dict[str, Any]) -> list[tuple[str, str, str]]:
    """(항목, 결과, 근거) 행을 만든다. 값이 없으면 '측정 못 함'."""
    rows: list[tuple[str, str, str]] = []

    model = results.get("model_valid")
    rows.append(("모델 이름이 유효한가", *(_yesno(model, results.get("model_note", "")))))

    fields = results.get("cache_fields_second") or {}
    cached = [v for v in fields.values() if isinstance(v, int)]
    if results.get("cache_checked") is None:
        rows.append(("캐시 토큰 보고", NOT_MEASURED, results.get("cache_note", "")))
    elif fields:
        names = ", ".join(sorted(fields))
        hit = "적중 확인" if any(v > 0 for v in cached) else "필드는 있으나 두 번째 호출에서도 0"
        rows.append(("캐시 토큰 보고", f"예 ({hit})", f"필드: {names}"))
    else:
        rows.append(("캐시 토큰 보고", "아니오", "사용량에 cache 필드가 없음"))

    first, second = results.get("input_tokens_first"), results.get("input_tokens_second")
    if first is None and second is None:
        rows.append(("직전 호출 입력 토큰 보고", NOT_MEASURED, results.get("cache_note", "")))
    else:
        rows.append(("직전 호출 입력 토큰 보고", "예", f"usage.input_tokens = {first}, {second}"))

    deltas = results.get("text_deltas")
    if deltas is None:
        rows.append(("스트리밍", NOT_MEASURED, results.get("stream_note", "")))
    else:
        rows.append(("스트리밍", "예" if deltas > 1 else "아니오", f"텍스트 조각 이벤트 {deltas}개"))

    calls = results.get("parallel_calls")
    if calls is None:
        rows.append(("병렬 도구 호출", NOT_MEASURED, results.get("parallel_note", "")))
    else:
        rows.append(("병렬 도구 호출", "예" if calls >= 2 else "아니오", f"한 응답에 도구 호출 {calls}개"))
    return rows


def _yesno(value: bool | None, note: str) -> tuple[str, str]:
    if value is None:
        return NOT_MEASURED, note
    return ("예" if value else "아니오"), note


def render_table(rows: list[tuple[str, str, str]]) -> str:
    lines = ["| 항목 | 결과 | 근거 |", "| --- | --- | --- |"]
    lines += [f"| {a} | {b} | {c} |" for a, b, c in rows]
    return "\n".join(lines)


# ---------------------------------------------------------------- 네트워크


def _post(
    client: httpx.Client, token: str, model: str, conv_id: str, body: dict[str, Any]
) -> tuple[list[dict[str, Any]], float, float | None]:
    """이벤트 목록, 전체 시간, 첫 텍스트 조각까지 걸린 시간."""
    headers = build_headers(token, conv_id=conv_id, model=model, agent_id=str(uuid.uuid4()))
    events: list[dict[str, Any]] = []
    first_delta: float | None = None
    start = time.monotonic()
    with client.stream("POST", RESPONSES_URL, json=body, headers=headers, timeout=120) as resp:
        if resp.status_code != 200:
            resp.read()
            raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")
        for event in iter_sse(resp.iter_lines()):
            events.append(event)
            if first_delta is None and event.get("type") == "response.output_text.delta":
                first_delta = time.monotonic() - start
    return events, time.monotonic() - start, first_delta


def _body(model: str, prompt: str, *, prefix: str = "", tools: bool = False) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": model,
        "store": False,
        "stream": True,
        "instructions": "짧게 답하세요.",
        "input": [{"role": "user", "content": [{"type": "input_text", "text": prefix + prompt}]}],
    }
    if tools:
        body.update(tools=to_responses_tools(READ_TOOL), tool_choice="auto", parallel_tool_calls=True)
    return body


def run_probe(model: str) -> dict[str, Any]:
    results: dict[str, Any] = {"model_requested": model}
    token = auth.get_access_token()
    with httpx.Client() as client:
        # (1) 모델 이름
        try:
            listing = client.get(MODELS_URL, headers={
                "Authorization": f"Bearer {token}", "X-XAI-Token-Auth": "xai-grok-cli",
                "x-grok-client-version": auth.CLIENT_VERSION, "x-grok-client-identifier": "ohbuba",
                "x-grok-client-mode": "headless", "accept": "application/json"}, timeout=30)
            ids = [m.get("id") for m in (listing.json().get("data") or listing.json().get("models") or [])]
            results["model_listed"] = model in ids if ids else None
        except (httpx.HTTPError, ValueError, AttributeError):
            results["model_listed"] = None

        conv = str(uuid.uuid4())
        prefix = FILLER * 150  # 캐시 최소 길이를 넘기는 고정 앞부분
        # (2)(3)(4) 같은 앞부분으로 두 번 호출
        try:
            ev1, t1, d1 = _post(client, token, model, conv, _body(model, "한 단어로 답: 안녕?", prefix=prefix))
            results["model_valid"] = True
            results["model_note"] = "호출 성공" + (
                "" if results.get("model_listed") in (None, True) else " (모델 목록에는 없음)")
            time.sleep(2)
            ev2, t2, d2 = _post(client, token, model, conv, _body(model, "한 단어로 답: 잘 가?", prefix=prefix))
        except (RuntimeError, httpx.HTTPError) as exc:
            results["model_valid"] = False if "HTTP 4" in str(exc) else None
            results["model_note"] = str(exc)[:160]
            results["cache_note"] = results["stream_note"] = "호출 실패로 측정하지 못함"
        else:
            r1, r2 = completed_response(ev1) or {}, completed_response(ev2) or {}
            u1, u2 = r1.get("usage") or {}, r2.get("usage") or {}
            results.update(
                cache_checked=True,
                cache_fields_first=cache_fields(u1),
                cache_fields_second=cache_fields(u2),
                input_tokens_first=u1.get("input_tokens"),
                input_tokens_second=u2.get("input_tokens"),
                text_deltas=count_text_deltas(ev1),
                first_delta_sec=d1,
                total_sec=[round(t1, 2), round(t2, 2)],
                usage_keys=sorted(u2),
            )
        # (5) 병렬 도구 호출
        try:
            ev3, _, _ = _post(client, token, model, str(uuid.uuid4()), _body(
                model, "files_read로 a.txt와 b.txt를 읽으세요. 두 파일은 독립적이니 한 번에 함께 호출하세요.",
                tools=True))
            results["parallel_calls"] = count_function_calls(completed_response(ev3))
        except (RuntimeError, httpx.HTTPError) as exc:
            results["parallel_note"] = str(exc)[:160]
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=Path("reports/step1/probe.json"))
    parser.add_argument("--model", default=None, help="기본: 설정의 model.name")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]

    model = args.model or load_config().model_name
    if auth.load_token() is None:
        reason = "xAI 로그인이 없어 측정하지 못함 (`ohbuba login` 실행 후 다시)"
        results: dict[str, Any] = {k: None for k in ("model_valid",)}
        results.update(model_note=reason, cache_note=reason, stream_note=reason, parallel_note=reason)
        print(render_table(judge(results)))
        print(f"\n{reason}")
        return 2
    try:
        results = run_probe(model)
    except auth.AuthError as exc:
        print(exc.format())
        return 2
    print(render_table(judge(results)))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n저장: {args.out.as_posix()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
