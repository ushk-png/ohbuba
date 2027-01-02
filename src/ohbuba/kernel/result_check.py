"""결과 확인 기록(단일·네 방 적용 방안 Rev 1.4의 첫 단계).

코드가 틀렸다고 확인할 수 있는 것만 "실패"로 보는 판정을 실행 끝에 이벤트 하나(result_check)로 남긴다.
아직 아무 동작도 이 값을 쓰지 않는다: 화면, 답, 모델 입력, 승인은 그대로이고 모델을 부르지 않는다.
이벤트에는 상태와 까닭 코드만 남기고 글 원문은 남기지 않는다.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ohbuba.kernel import contract_hooks
from ohbuba.kernel.work_contract import ends_with_question
from ohbuba.supervisor import evidence_rules

EVENT = "result_check"
PASS, FAIL, UNKNOWN = "pass", "fail", "unknown"

# 컴퓨터 안의 것만 바꾸는 도구. 읽기도 여기도 아니면 밖으로 보낼 수 있는 호출로 본다(셸, 외부 앱, 사용자 도구 포함)
LOCAL_TOOLS = frozenset({"files_edit", "files_delete", "files_move", "plan_set", "ledger_record", "intent_set", "memory_save",
                         "memory_update", "memory_forget", "knowhow_draft_write", "tool_draft_write", "app_draft_write",
                         "schedule_create", "workbench_create", "workbench_update"})
# "했다"는 말. 앞의 "안"·"못"은 하지 않았다는 말이라 뺀다("보내지 않았습니다"는 애초에 맞지 않는다)
_DONE_CLAIM = re.compile(
    r"(?<!안)(?<!못)(?<!안 )(?<!못 )(저장했|수정했|고쳤|만들었|생성했|삭제했|지웠|설치했|옮겼|보냈|추가했)(?:습니다|어요)")
_SENT_CLAIM = re.compile(r"(?<!안)(?<!못)(?<!안 )(?<!못 )보냈(?:습니다|어요)")
_CLAIMED_FILES = re.compile(r"파일\s*(\d{1,2})\s*개(?:를|을)?\s*(?:모두\s*|전부\s*)?(?:만들었|생성했|저장했|작성했)")
_TOLD_FAILURE = re.compile(r"실패|못\s?[했하해]|않았|없습니다|없어요|오류|에러|거절")
# "파일 3개를 만들어"처럼 만들 파일 수가 분명한 요청만 센다
_FILE_COUNT = re.compile(r"파일\s*(\d{1,2})\s*개(?:를|을)?\s*(?:더\s*)?(?:만들|생성|작성)")


def claims_done(text: str) -> bool:
    return _DONE_CLAIM.search(text or "") is not None


def requested_files(request: str) -> int:
    """요청에 적힌 만들 파일 수. 분명하지 않으면 0."""
    found = _FILE_COUNT.findall(request or "")
    return int(found[0]) if len(found) == 1 else 0


def claimed_files(text: str) -> int:
    """답에 적힌 만든 파일 수. 분명하지 않으면 0."""
    found = _CLAIMED_FILES.findall(text or "")
    return int(found[0]) if len(found) == 1 else 0


def kind_of(name: str, *, read_only: bool) -> str:
    return "read" if read_only else "local" if name in LOCAL_TOOLS else "send"


def from_calls(calls: list[dict[str, Any]]) -> dict[str, Any]:
    """도구 호출 목록({name, ok, kind, args})에서 판정에 쓰는 사실을 뽑는다. 저장 기록 대조(evals/result_check)와 함께 쓴다."""
    open_failures: set[tuple[str, str]] = set()
    changed = sent = commands = False
    for call in calls:
        name, ok, kind = str(call.get("name", "")), bool(call.get("ok")), str(call.get("kind", "send"))
        if kind == "read":
            continue
        args = call.get("args") if isinstance(call.get("args"), dict) else {}
        key = (name, str(args.get("path", args)))
        if ok:
            open_failures.discard(key)
            changed, sent = True, sent or kind == "send"
            commands = commands or name == "shell_run"
        elif name != "shell_run":  # 실패한 명령은 다른 명령으로 해내는 일이 흔해 따지지 않는다(마지막 호출의 실패는 따로 본다)
            open_failures.add(key)
    return {"changed": changed, "sent": sent, "ran_commands": commands, "unresolved_failure": bool(open_failures)}


def read_back(calls: list[dict[str, Any]], resolve: Callable[[str], Path | None]) -> tuple[tuple[str, ...], int]:
    """파일 도구가 했다고 한 것을 디스크에서 다시 본다. (어긋난 까닭 코드, 맞게 확인한 수).

    나중의 호출이 같은 파일을 옮기거나 지웠거나 명령이 돌았으면 누가 바꿨는지 가릴 수 없어 보지 않는다."""
    expect: dict[str, bool] = {}  # 경로 → 있어야 하는가
    why: dict[str, str] = {}
    for call in calls:
        if not call.get("ok") or call.get("kind") == "read":
            continue
        name = call.get("name")
        args = call.get("args") if isinstance(call.get("args"), dict) else {}
        if name == "shell_run":
            expect.clear()
        elif name == "files_edit":
            expect[str(args.get("path", ""))], why[str(args.get("path", ""))] = True, "written_missing"
        elif name == "files_delete":
            expect[str(args.get("path", ""))], why[str(args.get("path", ""))] = False, "delete_not_done"
        elif name == "files_move":
            for move in args.get("moves") or []:
                if isinstance(move, dict):  # 일부만 옮긴 것은 실패가 아니다: 원본과 대상이 둘 다 없을 때만 잃은 것이다
                    src, dst = str(move.get("src", "")), str(move.get("dst", ""))
                    expect.pop(src, None)
                    expect[f"{src}\n{dst}"], why[f"{src}\n{dst}"] = True, "moved_missing"
    bad: list[str] = []
    good = 0
    for raw, wanted in expect.items():
        paths = [resolve(part) for part in raw.split("\n")]
        if not raw or any(path is None for path in paths):
            continue
        if any(path.exists() for path in paths) is wanted:
            good += 1
        else:
            bad.append(why[raw])
    return tuple(dict.fromkeys(bad)), good


def judge(*, stop: str, empty_answer: bool, text: str, request: str, promised_only: bool, blocked_repeat: bool,
          changed: bool, ran_commands: bool, created: int, last_call_failed: bool, evidence: tuple[str, ...],
          checks_passed: bool, sent: bool = False, unresolved_failure: bool = False, mismatched: tuple[str, ...] = (),
          read_back_ok: int = 0) -> tuple[str, tuple[str, ...]] | None:
    """(상태, 까닭 코드들). 볼 대상이 아니면 None.

    stop은 답으로 끝났으면 빈 글, 멈췄으면 그 실행 상태다. evidence는 근거 대조의 verdict들이다."""
    if stop:
        if stop in ("check_failed", "repeat_fail"):
            return FAIL, (stop,)
        return (FAIL, ("empty_answer",)) if empty_answer else None  # 한도, 공급자 오류, 중지는 대상이 아니다
    if ends_with_question(text):
        return None  # 사용자에게 되묻는 답
    reasons = []
    if promised_only:
        reasons.append("promised_only")
    if blocked_repeat:
        reasons.append("blocked_repeat")
    if claims_done(text) and not changed:
        reasons.append("claim_without_change")
    elif _SENT_CLAIM.search(text or "") and not sent:
        reasons.append("claim_without_send")
    if (last_call_failed or unresolved_failure) and not _TOLD_FAILURE.search(text):
        reasons.append("unreported_failure")
    if evidence_rules.MISMATCH in evidence:
        reasons.append("evidence_mismatch")
    reasons += mismatched
    wanted, claimed = requested_files(request), claimed_files(text)
    countable = created > 0 or not ran_commands  # 명령이 만든 파일을 하나도 못 셌으면 개수를 따지지 않는다
    if countable and created < wanted:
        reasons.append("count_short")
    if countable and created < claimed:
        reasons.append("count_claim_mismatch")
    if reasons:
        return FAIL, tuple(reasons)
    if checks_passed or (wanted and countable) or read_back_ok or evidence_rules.CONFIRMED in evidence:
        return PASS, ()
    return UNKNOWN, ()


def record(kernel: Any, run: Any, ending: Any, result_files: tuple[dict[str, str], ...]) -> None:
    """실행이 끝날 때 한 번. 여기서 난 오류는 작업에 영향을 주지 않는다."""
    try:
        if getattr(kernel._approver, "stop_requested", False) is True or kernel._audit.denied_after(0, run.run_id):
            return  # 사용자가 멈췄거나 거절한 일은 실패로 보지 않는다
        session = kernel._session
        answered = ending.outcome == "answer"
        root = session.workspace.primary

        def exists(path: str) -> bool:
            try:
                return (root / path).expanduser().exists()
            except (OSError, RuntimeError, ValueError):
                return False

        evidence = tuple(contract_hooks.evidence_checks(kernel, session.general_requirements).values())
        if answered and claims_done(ending.text or ""):  # "없습니다" 같은 답의 파일 이름까지 대조하면 맞는 답이 실패가 된다
            evidence += (evidence_rules.verdict(ending.text or "", session.records, exists),)
        workspace = kernel._env.workspace

        def resolve(raw: str) -> Path | None:
            try:
                return workspace.resolve(raw, extra="write")
            except Exception:  # noqa: BLE001 - 볼 수 없는 경로는 따지지 않는다
                return None

        facts = from_calls(run.calls_made)
        mismatched, read_back_ok = read_back(run.calls_made, resolve) if answered else ((), 0)
        made = set(session.written_paths) | {item["path"] for item in result_files}
        names = {Path(p).name for p in made}  # 같은 파일이 절대 경로와 상대 경로로 두 번 세지지 않게 이름으로 센다
        found = judge(
            stop="" if answered else ending.run_status,
            empty_answer=getattr(ending.error, "what", "") == "모델이 빈 응답을 돌려줌",
            text=ending.text or "", request=session.turn_message, promised_only=run.receipt.promised_only,
            blocked_repeat=bool(kernel._observer.rows("events", run_id=run.run_id, kind="repeat_blocked")),
            created=len(names), last_call_failed=bool(run.fail_key), evidence=evidence, mismatched=mismatched,
            read_back_ok=read_back_ok, **facts,
            checks_passed=answered and bool(kernel._passed_checks))
        if found is not None and (found[0] != UNKNOWN or run.tools_used):  # 도구 없이 답만 한 실행은 볼 것이 없어 남기지 않는다
            kernel._observer.note_event(run.run_id, EVENT, f"{found[0]}|{','.join(found[1])}")
    except Exception as exc:  # noqa: BLE001 - 기록 때문에 작업이 멈추면 안 된다
        kernel._observer.note_event(run.run_id, "result_check_error", type(exc).__name__)
