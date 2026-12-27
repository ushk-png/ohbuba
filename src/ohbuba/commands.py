"""슬래시 명령. 모델 응답이 아니라 사용자에게 보내는 안내를 돌려준다(응답 출구와는 별개)."""

from __future__ import annotations

import re
from datetime import UTC, datetime

from ohbuba.checks.constraints import classify_instruction, path_error
from ohbuba.kernel.exit import format_status_command
from ohbuba.kernel.loop import Kernel
from ohbuba.observe import Observer

HELP = (
    "명령(자세한 목록은 /도움말): /지시 [내용|금지 경로|허용 경로|테스트 경로|화면|확정 번호|취소 번호] · "
    "/프로필 [coder|general] · /검토 · /정리 · /평가 성공|실패 · "
    "/고침 잘못된 결과 => tests/경로.py · /재요청 · /재개 · /계속 · /상태 · /예약 [만들기|실행|이어하기|일시정지|재개|수정|삭제|기록] · /백업 목록|복원 <세션ID> · /스킬 [보기|만들기|검토|점검|끄기|켜기|되돌리기|삭제|가져오기] · /도구 [보기|만들기|검토|끄기|켜기|되돌리기|삭제|가져오기] · /외부앱 [보기|설치|업데이트|검토|켜기|끄기|묻지않기|삭제] · /승인 기록 [개수]|규칙|자동 켜기·확인·끄기 · /설정 <이름> <값> · /종료\n"
    "말로도 됩니다. 예: 내일 오전 9시에 저장소 상태 점검해줘 · 내 예약 보여줘 · 기억 자동 저장 꺼줘"
)

def help_text() -> str:
    """명령 목록을 명령 등록부에서 만든다(빠짐이 생기지 않게, 점검 B D2)."""
    from ohbuba.command_registry import COMMANDS, R0

    usable = [c for c in COMMANDS if c.available]
    see = [f"- {c.slash}: {c.summary}" for c in usable if c.risk == R0]
    act = [f"- {c.slash}: {c.summary}" for c in usable if c.risk != R0]
    return "\n".join([
        "보기", *see, "- /기록: 지난 대화 목록과 검색(웹 화면)",
        "", "바꾸기·실행", *act, "- /종료: CLI 끝내기",
        "", "말로도 됩니다. 예: 내일 오전 9시에 저장소 상태 점검해줘 · 내 예약 보여줘 · 기억 자동 저장 꺼줘",
    ])


def slash_menu() -> list[list[str]]:
    """웹 입력창의 `/` 제안: 명령 등록부의 첫 낱말마다 한 줄(점검 A 낮음 4-18). 낱말만 있는 명령이 있으면 그 설명을,
    없으면 뒤에 오는 낱말들을, 그것도 없으면 첫 명령의 설명을 보인다. 웹에서 쓸 수 없는 `/종료`는 넣지 않는다."""
    from ohbuba.command_registry import COMMANDS

    order: list[str] = []
    bare: dict[str, str] = {}
    first: dict[str, str] = {}
    subs: dict[str, list[str]] = {}
    for c in COMMANDS:
        if not c.available:
            continue
        head, _, rest = c.slash.partition(" ")
        if head not in subs:
            order.append(head)
            subs[head] = []
            first[head] = c.summary
        word = rest.split(" ")[0].replace("|", " · ")
        if not rest:
            bare[head] = c.summary
        elif not word.startswith("<") and word not in subs[head]:
            subs[head].append(word)
    menu = [[head, bare.get(head) or " · ".join(subs[head]) or first[head]] for head in order]
    return [*menu, ["/도움말", "명령 목록 전체 보기"]]


NOTHING_TO_RESUME = "이어 갈 일시 정지된 작업이 없습니다."


def _resume_schedules() -> str:
    """모든 예약이 일시 정지(사용량 소진 등)되어 있으면 풀고 안내 문구를 돌려준다. 실패해도 /재개는 계속(fail-open)."""
    try:
        from ohbuba.config import ohbuba_home
        from ohbuba.schedule.store import ScheduleStore

        store = ScheduleStore(ohbuba_home(), {})
        state = store.read_global()
        if not state.get("paused"):
            return ""
        store.write_global({"paused": False, "resumed_at": datetime.now(UTC).isoformat(timespec="seconds")})
        return "멈춰 있던 예약 실행도 다시 켰습니다. 다음 실행 시각부터 예약이 동작합니다."
    except Exception:
        return ""


def _auto_command(arg: str, kernel: Kernel, *, remote: bool) -> str:
    """`/승인 자동 켜기|확인|끄기`: 자동 모드는 이 컴퓨터에서 사용자가 직접 입력한 명령으로만 켠다(경고를 보여 준 뒤 `확인`을 한 번 더)."""
    gw = getattr(kernel, "_approver", None)
    if not hasattr(gw, "enable_auto_mode"):
        return "이 화면에서는 자동 모드를 쓸 수 없습니다."
    sub = arg.strip()
    if sub == "끄기":
        gw.disable_auto_mode(via="command")
        return "자동 모드를 껐습니다."
    if sub == "켜기":
        refused = gw.enable_auto_mode(local=not remote, confirmed=False, via="command", record_refusal=remote)  # 첫 단계(경고 보기)는 거절이 아님
        return refused or ""
    if sub == "확인":
        refused = gw.enable_auto_mode(local=not remote, confirmed=getattr(kernel, "_auto_warned", False), via="command")
        if refused is None:
            return "자동 모드를 켰습니다(이 세션에서만)."
        return refused
    return "사용법: /승인 자동 켜기(경고 보기) · /승인 자동 확인(켜기) · /승인 자동 끄기"


def _rules_command(arg: str, kernel: Kernel, *, remote: bool) -> str:
    """`/승인 규칙` 보기(읽기) · `삭제 <번호>` · `초기화`(개수를 보여 주는 확인 카드). 규칙을 만드는 명령은 없다(카드 버튼으로만)."""
    rules = getattr(kernel, "_rules", None)
    if rules is None:
        return "이 화면에서는 허용 규칙을 쓸 수 없습니다."
    sub, _, rest = arg.partition(" ")
    if not sub:
        return rules.format()
    if sub == "삭제":
        if not rest.strip().isdigit():
            return "사용법: /승인 규칙 삭제 <번호>"
        return f"규칙 #{rest.strip()}을(를) 지웠습니다." if rules.delete(int(rest.strip())) else f"그 번호의 규칙이 없습니다: {rest.strip()}"
    if sub == "초기화":
        count = rules.count()
        if count == 0:
            return "지울 규칙이 없습니다."
        from ohbuba.safety.approval import Card, action_hash
        from ohbuba.safety.scope import Scope

        ask = getattr(getattr(kernel, "_approver", None), "ask", None)
        if not callable(ask):
            return "확인 카드를 띄울 수 없어 지우지 않았습니다."
        card = Card(title="허용 규칙을 모두 지웁니다", tool="approval_rules_reset", command_text=f"/승인 규칙 초기화 (규칙 {count}개)",
                    impact=f"허용 규칙 {count}개를 모두 지웁니다. 지운 뒤에는 같은 요청에 다시 확인 카드가 뜹니다.",
                    reversible="규칙은 다시 만들 수 있지만 지운 규칙 자체는 복구되지 않습니다.", reasons=[f"규칙 {count}개 삭제"],
                    action_hash=action_hash("approval_rules_reset", {"count": count}), args={"count": count}, risk="warning",
                    scope=Scope.REVERSIBLE.value, decided=True)
        if not ask(card):
            return "규칙을 지우지 않았습니다."
        return f"규칙 {rules.clear()}개를 모두 지웠습니다."
    return "사용법: /승인 규칙 · /승인 규칙 삭제 <번호> · /승인 규칙 초기화"


def _preset_command(arg: str, kernel: Kernel, *, remote: bool) -> str:
    """`/승인 범위 읽기만|폴더수정|테스트까지 <명령>|해제`: 작업 범위 프리셋. 이 컴퓨터에서 사용자가 직접 입력한 것만 받는다."""
    gw = getattr(kernel, "_approver", None)
    if remote:
        return "작업 범위는 이 컴퓨터(CLI나 이 컴퓨터의 웹 화면)에서만 고를 수 있습니다."
    if not hasattr(gw, "set_scope_preset"):
        return "이 화면에서는 작업 범위를 고를 수 없습니다."
    name, _, command = arg.partition(" ")
    table = {"읽기만": "read", "폴더수정": "edit", "테스트까지": "edit_test", "해제": ""}
    if name not in table:
        return "사용법: /승인 범위 읽기만 · 폴더수정 · 테스트까지 <테스트 명령> · 해제"
    problem = gw.set_scope_preset(table[name], command)
    return problem or f"작업 범위를 '{name}'(으)로 정했습니다. 이 세션에서만 적용됩니다."


def _approval_command(rest: str, kernel: Kernel, *, remote: bool = False) -> str:
    from ohbuba.config import ohbuba_home
    from ohbuba.safety.approvallog import ApprovalLog, format_rows

    sub, _, arg = rest.partition(" ")
    if sub == "자동":
        if arg.strip() == "켜기" and not remote:
            kernel._auto_warned = True  # 경고를 화면에 보여 준 뒤에만 `확인`이 통한다
        elif arg.strip() == "끄기":
            kernel._auto_warned = False
        return _auto_command(arg, kernel, remote=remote)
    if sub == "규칙":
        return _rules_command(arg.strip(), kernel, remote=remote)
    if sub == "범위":
        return _preset_command(arg.strip(), kernel, remote=remote)
    if sub == "기록":
        count = 20
        if arg.strip():
            if not arg.strip().isdigit() or not 1 <= int(arg.strip()) <= 200:
                return "사용법: /승인 기록 [개수(1~200)]"
            count = int(arg.strip())
        return format_rows(ApprovalLog(ohbuba_home(), enabled=False).recent(count))
    return "사용법: /승인 기록 [개수] · /승인 규칙 · /승인 범위 · /승인 자동 켜기|확인|끄기"


def _remote_restore_check(kernel: Kernel, session_id: str) -> str | None:
    """원격 /백업 복원(Rev 2.5 X2). 거절 문구, 또는 확인 카드에서 허용되면 None.

    복원은 현재 파일을 옛 원본으로 덮어쓰는 고위험 일이다. 기본은 이 컴퓨터(CLI·로컬 웹)에서만 한다.
    safety.remote_restore를 켜도 확인 카드가 필수이고, 고위험 원격 승인 규칙(approve_high_risk_remote)은 그대로다."""
    raw = getattr(getattr(kernel, "config", None), "raw", {}) or {}
    if not bool((raw.get("safety") or {}).get("remote_restore", False)):
        return REMOTE_RESTORE_REFUSED
    from ohbuba.gateway.cards import TaskWait
    from ohbuba.safety.approval import Card, action_hash
    from ohbuba.safety.scope import Scope

    present = getattr(getattr(kernel, "_approver", None), "present", None)
    if not callable(present):
        return "확인 카드를 띄울 수 없어 복원하지 않았습니다. " + REMOTE_RESTORE_REFUSED
    args = {"session": session_id}
    card = Card(title="백업 복원 확인", tool="backup_restore", command_text=f"/백업 복원 {session_id}",
                impact="이 세션에서 백업한 원본으로 현재 파일을 덮어씁니다.",
                reversible="아니오. 복원 직전의 현재 내용은 따로 보관하지 않습니다.",
                reasons=["원격에서 요청한 백업 복원입니다(safety.remote_restore가 켜져 있음)."],
                action_hash=action_hash("backup_restore", args), args=args, risk="high",
                scope=Scope.IRREVERSIBLE.value)
    try:
        state = present(card, TaskWait())
    except Exception:
        state = "denied"
    return None if state == "approved" else "복원하지 않았습니다(확인 카드에서 허용되지 않았거나 시간이 지났습니다)."


REMOTE_RESTORE_REFUSED = "복원은 이 컴퓨터에서만 할 수 있습니다. 웹이나 CLI에서 해 주세요."


def _backup_where(row: dict) -> str:
    """백업 목록 한 줄 뒤에 붙일 마지막 시각과 파일 이름(어느 작업의 백업인지 알아보게)."""
    parts = []
    if row.get("last"):
        parts.append("마지막 " + datetime.fromtimestamp(row["last"]).strftime("%m-%d %H:%M"))
    files = row.get("files") or []
    if files:
        parts.append("파일 " + ", ".join(files[:3]) + (f" 외 {len(files) - 3}개" if len(files) > 3 else ""))
    return f" ({' · '.join(parts)})" if parts else ""


def _note_slash(kernel: Kernel, observer: Observer, kind: str, channel: str | None = None) -> None:
    """`/정리`·`/검토`를 썼다는 사실만 events에 남긴다(번호와 채널 이름뿐, 내용은 없음). 실패해도 명령은 그대로 간다."""
    observer.note_event(kernel.last_run_id or 0, kind, channel or "")


def handle_command(line: str, kernel: Kernel, observer: Observer, channel: str | None = None,
                   user: str | None = None, *, by_model: bool = False) -> str | None:
    """명령이면 안내 문구를, 명령이 아니면 None을 돌려준다. user는 웹의 web-local/web-remote 구분(LAN 기기).
    by_model은 말 명령(모델)이 부른 경우다. 스킬 명령은 이 값으로 사용자만 할 수 있는 일을 가른다."""
    if not line.startswith("/"):
        return None
    name, _, rest = line.partition(" ")
    rest = rest.strip()
    ledger = kernel.ledger

    if name in ("/도움말", "/help"):
        return help_text()

    if name == "/지시":
        if not rest:
            active = ledger.entries(kind="instruction")
            pending = ledger.entries(kind="instruction", status="pending")
            lines = [f"지시 #{e.id}: {e.text}" for e in active] + [
                f"미확인 지시 #{e.id}: {e.text}" for e in pending
            ]
            return "\n".join(lines) or "등록된 지시가 없습니다."
        match = re.fullmatch(r"(확정|취소)\s+(\d+)", rest)
        if match:
            entry_id = int(match.group(2))
            if match.group(1) == "확정":
                done = ledger.confirm(entry_id)
                return f"지시 #{entry_id}를 확정했습니다." if done else f"확정할 미확인 지시 #{entry_id}가 없습니다."
            done = ledger.reject(entry_id)
            return f"지시 #{entry_id}를 취소했습니다." if done else f"취소할 지시 #{entry_id}가 없습니다."
        parsed = classify_instruction(rest)
        if parsed is not None and parsed[0] != "화면":
            error = path_error(parsed[1])
            if error:
                return error
        entry = ledger.add_user_instruction(rest)
        if parsed is None:
            return f"지시를 추가했습니다(#{entry.id}). 이후 호출의 꼬리에 보입니다."
        return (
            f"확인 가능한 지시를 추가했습니다(#{entry.id}, {parsed[0]}). "
            "완료 검사가 어기면 통과하지 못합니다."
        )

    if name == "/프로필":
        if not rest:
            return f"현재 프로필: {kernel.profile}"
        return kernel.set_profile(rest)

    if name == "/검토":
        _note_slash(kernel, observer, "slash_review", channel)
        notice = kernel.review()
        return notice if notice is not None else ""

    if name == "/정리":
        _note_slash(kernel, observer, "slash_compact", channel)
        kernel.conversation_origin = channel  # 웹 화면의 안내 한 줄에 어느 채널에서 시작했는지 알린다
        try:
            return kernel.tidy()
        finally:
            kernel.conversation_origin = None

    if name == "/재개":
        note = _resume_schedules()  # 사용량 소진 등으로 멈춘 예약도 함께 재개(2B-3)
        text = kernel.resume()
        if note and text == NOTHING_TO_RESUME:
            return note
        return "\n".join(t for t in (text, note) if t)

    if name == "/계속":  # 한도로 멈춘 작업을 사용자의 결정으로 이어 간다(Rev 2.3). 상위 한도·하루 예산은 넘지 못한다
        return kernel.continue_after_limit()

    if name == "/평가":
        if by_model:
            return "모델은 평가를 기록하거나 바꿀 수 없습니다."
        if kernel.last_run_id is None:
            return "평가할 실행이 아직 없습니다."
        head, _, note = rest.partition(" ")
        if head not in ("성공", "실패", "좋았어요", "아쉬워요"):
            return "사용법: /평가 성공|실패 또는 /평가 좋았어요|아쉬워요 [이유]"
        good = head in ("성공", "좋았어요")
        from ohbuba.kernel import verify_status

        reasons = [r for r in verify_status.BAD_REASONS if not good and r in note]
        verify_status.rate_run_all(
            kernel, kernel.last_run_id,
            verify_status.GOOD if good else verify_status.BAD,
            reasons=reasons, note="" if good else note.strip(), source="command",
        )
        return f"run #{kernel.last_run_id}을 {head}으로 기록했습니다."

    if name == "/고침":
        if kernel.last_run_id is None:
            return "고칠 결과가 아직 없습니다."
        wrong, sep, check = (part.strip() for part in rest.partition("=>"))
        if not sep or not wrong or not check:
            return "사용법: /고침 잘못된 결과 => 그것을 잡을 검사"
        observer.add_user_fix(kernel.last_run_id, wrong, check)
        return f"run #{kernel.last_run_id}의 고친 횟수를 올리고 실패 사례를 저장했습니다."

    if name == "/재요청":
        if kernel.last_run_id is None:
            return "다시 시킬 이전 요청이 아직 없습니다."
        observer.add_redo(kernel.last_run_id)
        return f"run #{kernel.last_run_id}의 '같은 일을 다시 시킨 횟수'를 올렸습니다."

    if name == "/기록":
        from ohbuba import history

        return history.handle(rest, kernel, channel=channel, user=user)
    if name == "/스킬":  # 2-E: 목록·보기는 읽기. 만들기·검토·켜기·되돌리기·삭제·가져오기는 이 컴퓨터에서 사용자 입력으로만
        from ohbuba.skills.commands import handle as skill_handle

        return skill_handle(rest, kernel, remote=channel not in (None, "cli", "web") or user == "web-remote", by_model=by_model)
    if name == "/도구":  # 2-E 도구: 목록·보기는 읽기. 나머지는 이 컴퓨터에서 사용자 입력으로만
        from ohbuba.skills.toolcommands import handle as tool_handle

        return tool_handle(rest, kernel, remote=channel not in (None, "cli", "web") or user == "web-remote", by_model=by_model)
    if name == "/외부앱":  # 외부 앱: 목록은 읽기. 설치·검토·켜기·끄기·삭제는 이 컴퓨터에서 사용자 입력으로만
        from ohbuba.apps.commands import handle as app_handle

        return app_handle(rest, kernel, remote=channel not in (None, "cli", "web") or user == "web-remote", by_model=by_model,
                          telegram=channel == "telegram")
    if name == "/기억":
        return kernel.memory_command(rest, remote=channel not in (None, "cli", "web") or user == "web-remote")
    if name == "/휴지통":  # 2F-27: 어부바 휴지통(files_delete가 옮긴 남의 파일) 보기와 복원
        from ohbuba.config import ohbuba_home
        from ohbuba.safety.trash import OhbubaTrash

        trash = OhbubaTrash(ohbuba_home())
        sub, _, arg = rest.partition(" ")
        if sub in ("", "목록"):
            entries = trash.list_entries()
            if not entries:
                return "어부바 휴지통이 비어 있습니다."
            return "\n".join(["어부바 휴지통:", *[f"{e.id}: {e.original_path}" for e in entries]])
        if sub == "복원" and arg.strip():
            if channel not in (None, "cli", "web") or user == "web-remote":
                return "원격에서는 휴지통 복원을 할 수 없습니다. 컴퓨터에서 `/휴지통 복원 <번호>`를 실행해 주세요."
            try:
                dst = trash.restore(arg.strip())
            except (OSError, ValueError) as exc:
                return f"휴지통 복원을 하지 못했습니다: {exc}"
            return f"복원했습니다: {dst}"
        return "사용법: /휴지통 목록 · /휴지통 복원 <번호>"

    if name == "/백업":
        from ohbuba.config import ohbuba_home
        from ohbuba.safety import backup
        sub, _, arg = rest.partition(" ")
        if sub == "목록" or not sub:
            rows = backup.list_sessions(ohbuba_home())
            if not rows:
                return "비git 폴더 편집 백업이 없습니다."
            return "\n".join(f"{r['session']}: 백업 {r['backed_up']}개, 새로 만듦 {r['created']}개, 백업 못 함 {r['skipped']}개"
                             + (f", 키가 든 것 같은 파일 {r['secret']}개" if r["secret"] else "")
                             + _backup_where(r)
                             for r in rows)
        if sub == "복원" and arg.strip():
            remote = channel not in (None, "cli", "web") or user == "web-remote"
            if remote:
                refused = _remote_restore_check(kernel, arg.strip())
                if refused is not None:
                    return refused
            return backup.restore(ohbuba_home(), arg.strip())
        return "사용법: /백업 목록 · /백업 복원 <세션ID>"

    if name == "/승인":  # 2-C: 승인 기록 보기(읽기). 규칙을 만드는 일은 명령이 아니라 카드 버튼과 설정 화면에서만 한다
        return _approval_command(rest, kernel, remote=channel not in (None, "cli", "web") or user == "web-remote")

    if name == "/상태":
        return format_status_command(kernel.status_info())

    if name == "/설정":  # 말 명령도 같은 처리기를 쓴다(Rev 2.4)
        from ohbuba.command_settings import settings_command

        return settings_command(rest, kernel, remote=channel not in (None, "cli", "web") or user == "web-remote")

    if name == "/예약":  # 2B-4: 사용자 입력으로만 예약을 다룬다
        from ohbuba.schedule.commands import schedule_command

        return schedule_command(rest, kernel, channel, user=user, by_model=by_model)

    return f"알 수 없는 명령: {name}\n{HELP}"
