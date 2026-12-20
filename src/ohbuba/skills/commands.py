"""`/스킬` 명령(2E-4s). 사용자가 직접 입력한 명령으로만 상태를 바꾼다.

- 읽기(R0): `/스킬`(목록), `/스킬 보기 <이름>`. 원격(Telegram, LAN 웹)에서는 이름 목록만 보여 준다.
- 바꾸기(사용자 입력만): 만들기, 검토, 끄기, 켜기, 되돌리기, 삭제, 가져오기. 원격에서는 모두 거부한다.
  말 명령은 목록·보기·끄기와 초안 만들기를 부를 수 있다(command_registry). 승인·켜기는 사용자가 로컬 검토 카드에서만 한다.
- `/스킬 <이름>`: 다음 메시지에 그 스킬 본문을 붙인다(사용자가 직접 고른 스킬은 모델이 고른 것보다 우선).
"""

from __future__ import annotations

from typing import Any

from ohbuba.errors import ToolError
from ohbuba.skills.meta import AUTO_SUMMARY, NAMES_ONLY_NOTICE, NO_NOT_FOR

REMOTE_REFUSED = "스킬 만들기·검토·점검·켜기·끄기·되돌리기·삭제·가져오기는 이 컴퓨터(CLI나 이 컴퓨터의 웹 화면)에서 해 주세요."
MODEL_REFUSED = "이 스킬 명령은 사용자가 직접 입력해야 합니다. 모델은 스킬을 켜거나 바꿀 수 없습니다."
USAGE = ("사용법: /스킬 · /스킬 보기 <이름> · /스킬 <이름>(다음 메시지에 불러오기) · /스킬 만들기 <설명> · /스킬 검토 [초안ID|이름] · "
         "/스킬 점검 <이름>(모델 1번 호출) · /스킬 끄기|켜기 <이름> · /스킬 되돌리기 <이름> [버전] · /스킬 삭제 <이름> 확인 · /스킬 가져오기 <이름|로컬 경로>")
SUBS = ("목록", "보기", "만들기", "검토", "점검", "끄기", "켜기", "되돌리기", "삭제", "가져오기")
STATE = {"ok": "켜짐", "off": "꺼짐", "mismatch": "승인 내용과 다름"}


def state_of(item: dict[str, Any]) -> str:
    if item.get("status") == "mismatch":
        return STATE["mismatch"]
    return STATE["ok"] if item.get("enabled") else STATE["off"]


def _list(kernel: Any, *, remote: bool) -> str:
    store = kernel.skills_store()
    items = sorted(store.entries(), key=lambda i: i["name"])
    if remote:  # 원격에서는 이름만(본문·설명은 이 컴퓨터에서)
        names = [i["name"] for i in items if i.get("enabled") and i.get("status") != "mismatch"]
        return ("승인된 스킬: " + ", ".join(names)) if names else "승인된 스킬이 없습니다."
    lines = []
    for item in items:
        meta = store.read_meta(item["name"])
        desc = meta.description if meta else "(읽을 수 없음)"
        line = (meta.summary or AUTO_SUMMARY) if meta else ""
        used = f", 불러온 횟수 {item.get('use_count') or 0}회(작업 성공 횟수 아님)" + (f"(마지막 {item['last_used']})" if item.get("last_used") else "")
        lines.append(f"- {item['name']} v{item.get('version')} [{state_of(item)}]: {desc} · 한 줄: {line}{used}")
    threshold = store.settings.find_threshold
    if sum(1 for i in items if i.get("enabled") and i.get("status") != "mismatch") > threshold:
        lines.append(NAMES_ONLY_NOTICE.format(n=threshold))
    drafts = store.drafts()
    if drafts:
        lines.append(f"검토 대기 초안 {len(drafts)}개: " + ", ".join(f"{d.id}({d.meta.get('name') or '?'})" for d in drafts)
                     + " → /스킬 검토 <초안ID>")
    if not lines:
        return "승인된 스킬이 없습니다. `/스킬 만들기 <설명>`으로 시작할 수 있습니다."
    return "\n".join(lines)


def _show(kernel: Any, name: str, *, remote: bool) -> str:
    if remote:
        return "스킬 내용은 이 컴퓨터에서 볼 수 있습니다. 원격에서는 `/스킬`로 이름 목록만 봅니다."
    store = kernel.skills_store()
    item = store.entry(name)
    if item is None:
        return f"`{name}`이라는 스킬이 없습니다. /스킬 로 목록을 보세요."
    meta = store.read_meta(name)
    files = store.active_files(name)
    head = [f"{name} v{item.get('version')} [{state_of(item)}] 승인 {item.get('approved_at', '')}"]
    if meta is not None:
        head += [f"설명: {meta.description}", f"목록 한 줄: {meta.summary or AUTO_SUMMARY}",
                 f"쓰지 말 것: {meta.not_for or NO_NOT_FOR}"]
    versions = ", ".join(f"v{h.get('version')}" for h in item.get("history") or [])
    if versions:
        head.append(f"보관한 이전 버전: {versions}")
    body = "\n\n".join(f"--- {rel} ---\n{text}" for rel, text in sorted(files.items()))
    return "\n".join(head) + "\n\n" + body


def handle(rest: str, kernel: Any, *, remote: bool, by_model: bool = False) -> str:
    sub, _, arg = rest.strip().partition(" ")
    arg = arg.strip()
    if not sub or sub == "목록":
        return _list(kernel, remote=remote)
    if sub == "보기":
        return _show(kernel, arg, remote=remote) if arg else "사용법: /스킬 보기 <이름>"
    if sub not in SUBS:  # `/스킬 <이름>`: 다음 메시지에 붙인다
        if remote and not kernel.skills_store().entry(sub):
            return f"`{sub}`이라는 스킬이 없습니다."
        return kernel.pick_skill(sub)
    if by_model and sub != "끄기":
        return MODEL_REFUSED
    if remote:
        return REMOTE_REFUSED
    if sub == "점검":  # F3: 사용자가 이 컴퓨터에서 직접 입력했을 때만 모델 1번(결과는 표시용, 저장하지 않음)
        from ohbuba.skills.check import run_check

        return run_check(kernel, arg)
    store = kernel.skills_store()
    try:
        if sub == "만들기":
            if not arg:
                return "사용법: /스킬 만들기 <어떤 일을 잘하는 방법인지 설명>"
            return kernel.start_skill_create(arg)
        if sub == "검토":
            return kernel.review_skill(arg)
        if sub == "끄기":
            store.set_enabled(arg, False, by="model" if by_model else "user")
            return f"스킬 `{arg}`을(를) 껐습니다. 지우지 않았고 `/스킬 켜기 {arg}`로 다시 켤 수 있습니다."
        if sub == "켜기":
            store.set_enabled(arg, True, by="user")
            return f"스킬 `{arg}`을(를) 켰습니다. 목록에는 다음 새 대화부터 보입니다."
        if sub == "되돌리기":
            name, _, ver = arg.partition(" ")
            version = int(ver.strip().lstrip("vV")) if ver.strip() else None
            item = store.rollback(name, version)
            return f"스킬 `{name}`을(를) 이미 승인했던 v{item['version']}(으)로 되돌렸습니다(보관한 해시를 다시 대조함)."
        if sub == "삭제":
            name, _, confirm = arg.partition(" ")
            if not name:
                return "사용법: /스킬 삭제 <이름> 확인"
            if store.entry(name) is None:
                return f"`{name}`이라는 스킬이 없습니다."
            busy = name in kernel.skills_loaded()
            if confirm.strip() != "확인":
                note = " 이 스킬은 지금 대화에서 쓰는 중입니다." if busy else ""
                return (f"스킬 `{name}`을(를) 지울까요?{note} 휴지통에 {store.settings.trash_days}일 보관한 뒤 영구 삭제합니다. "
                        f"지우려면 `/스킬 삭제 {name} 확인`을 입력하세요.")
            store.delete(name)
            return f"스킬 `{name}`을(를) 휴지통으로 보냈습니다({store.settings.trash_days}일 뒤 영구 삭제)."
        if sub == "가져오기":
            if not arg:
                return "사용법: /스킬 가져오기 <스킬 이름|로컬 경로>(URL은 받지 않습니다)"
            draft = store.import_path(arg, cwd=kernel.workspace_root())
            return kernel.review_skill(draft.id)
    except (ToolError, ValueError) as exc:
        if isinstance(exc, ToolError):
            return f"{exc.what}: {exc.why}" + (f" {exc.next_step}" if exc.next_step else "")
        return USAGE
    return USAGE
