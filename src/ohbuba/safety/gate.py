"""안전 게이트. 도구를 실행하기 전에 위험을 알아내 승인 카드를 띄우고 결과를 감사 기록에 남긴다.

판단 기준은 두 가지뿐이다.
1) 도구가 선언한 분류: 밖으로 나가는 도구와 개별 승인 도구는 항상 카드가 뜬다.
2) 입력을 본 경고: 셸 명령의 위험, 작업 공간 밖/민감한 경로 읽기, 외부 문장이 인자로 들어온 경우.
카드는 막는 장치가 아니라 사용자가 결정하게 하는 장치다. 사용자가 확인하면 진행한다.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from ohbuba.attachments.names import is_upload_path
from ohbuba.errors import ToolError
from ohbuba.safety import shellrisk
from ohbuba.safety.actions import ActionClass, ActionPreview, needs_individual_approval
from ohbuba.safety.approval import Approver, Card, Grant, action_hash
from ohbuba.safety.audit import AuditLog
from ohbuba.safety.backup import BackupConfig, overwrite_targets
from ohbuba.safety.paths import inside, is_sensitive_path
from ohbuba.safety.provenance import Provenance
from ohbuba.safety.secrets import redact
from ohbuba.safety.shellrisk import HIGH_RISK_CATEGORIES
from ohbuba.safety.urlrisk import decoded
from ohbuba.tools.base import ToolEnv, tool_error_text
from ohbuba.tools.files_delete import NON_GIT_WARNING

NON_GIT_EDIT_WARNING = ("이 폴더는 git 저장소가 아니라 자동 되돌리기가 없습니다. 수정 전 원본을 백업해 두지만, "
                        "백업은 세션 단위이며 ~/.ohbuba/ 아래에 보관됩니다. 계속할까요?")
NON_GIT_OVERWRITE_WARNING = "이 폴더는 git 저장소가 아니라서 덮어쓰면 되돌릴 수 없습니다(원본은 백업해 둡니다)."
BATCH_SHOWN_MAX = 50  # 묶음 카드에 보여 주는 대상 수(넘으면 "외 N개")


def _is_upload(raw: str) -> bool:
    return is_upload_path(Path(os.path.expanduser(raw)))


@dataclass(frozen=True)
class Verdict:
    proceed: bool
    message: str = ""  # 진행하지 않을 때 모델에게 줄 문구
    grant: Grant | None = None
    outside_ok: bool = False  # 사용자가 승인한 작업 공간 밖 읽기
    carded: bool = False
    tags: frozenset[str] = frozenset()  # 사용자가 카드에서 확인한 경고 종류(도구가 마지막 확인에 쓴다)


class SafetyGate:
    def __init__(
        self,
        *,
        approver: Approver,
        audit: AuditLog,
        provenance: Provenance,
        trusted: list[str] | None = None,
        shell: str | None = None,
        leak: Provenance | None = None,
        delete_exempt: bool = True,
        nongit: BackupConfig | None = None,
    ) -> None:
        self._nongit = nongit  # None이면 비git 편집을 허용하지 않는다(이전 동작)
        self._nongit_ok = False  # 이 세션에서 사용자가 비git 편집 경고를 허용했는가
        self._delete_exempt = delete_exempt  # 에이전트가 이번 세션에 만든 파일만 지우는 셸 rm은 카드를 생략
        self._leak = leak  # 내가 읽은 내용(20글자 창)이 주소로 나가는지 보는 기억
        self._approver = approver
        self._audit = audit
        self._prov = provenance
        self._trusted = set(trusted or [])
        self._shell = shell or ("powershell" if os.name == "nt" else "posix")

    @property
    def audit(self) -> AuditLog:
        return self._audit

    def review(self, tool: Any, args: dict[str, Any], env: ToolEnv, *, run_id: int | None,
               user_texts: list[str]) -> Verdict:
        name = tool.name
        digest = action_hash(name, args)
        canonical = json.dumps(args, ensure_ascii=False, sort_keys=True)
        self._audit.write("call", run_id=run_id, tool=name, args=canonical, action_hash=digest)

        reasons: list[str] = []
        tags: set[str] = set()
        risk_level = "warning"
        preview: ActionPreview | None = None
        outside_read = False
        warning: str | None = None
        overwrite_backups: list[Path] = []
        ws = env.workspace
        ws_root = ws.primary.as_posix()
        home = os.path.expanduser("~")

        try:
            if needs_individual_approval(tool):
                preview = tool.preview(args, env)
                if tool.action_class.value == "outbound":
                    reasons.append("밖으로 나가는 변경입니다(도구 종류 기준). 항상 승인이 필요합니다.")
                    risk_level = "external"
                else:
                    reasons.append("삭제는 작업 공간 안이라도 항상 개별 승인이 필요합니다.")
                    risk_level = "high"

            command_param = getattr(tool, "shell_command_param", None)
            if command_param:
                command = str(args.get(command_param, ""))
                created = env.artifacts.created() if self._delete_exempt else frozenset()
                risks = shellrisk.assess(command, shell=self._shell, workspace=ws_root, home=home, created=created)
                if any(r.category in ("delete", "delete_outside") for r in risks) and not env.workspace.in_git():
                    warning = NON_GIT_WARNING  # git이 아니면 되돌릴 방법이 없다: 카드 맨 위에 크게 표시
                if any(r.category == "delete" for r in risks):  # 카드에 실행할 명령과 함께 대상 범위를 보인다
                    targets = shellrisk.describe_delete_targets(command, shell=self._shell, workspace=ws_root, home=home)
                    if targets:
                        reasons.append(f"삭제 대상: {targets}")
                for risk in risks:
                    if risk.category in HIGH_RISK_CATEGORIES:
                        risk_level = "high"
                    reasons.append(f"경고({risk.label}): {risk.detail}")
                    self._audit.write("warning", run_id=run_id, tool=name, args=canonical,
                                      action_hash=digest, detail=f"{risk.category}: {risk.detail}")
                for outside in shellrisk.outside_paths(command, shell=self._shell, workspace=ws_root, home=home):
                    self._audit.write("read_outside", run_id=run_id, tool=name, action_hash=digest,
                                      detail=f"작업 공간 밖 경로를 다룸: {outside}")

            if name == "files_edit" and self._nongit is not None and self._nongit.mode != "block" \
                    and env.backup is not None and not ws.in_git():
                edit_card = self._nongit_edit_reasons(args, env)
                tags.add("nongit_edit")
                if edit_card is not None:
                    warning, extra, edit_preview = edit_card
                    reasons.extend(extra)
                    preview = edit_preview
                    risk_level = "high"

            if command_param and self._nongit is not None and not ws.in_git():
                targets = overwrite_targets(str(args.get(command_param, "")), ws.original_root)
                if targets:
                    plans = [(t, env.backup.plan(t)) for t in targets] if env.backup is not None else []
                    shown = ", ".join(ws.display(t) for t in targets[:5]) + (f" 외 {len(targets) - 5}개" if len(targets) > 5 else "")
                    warning = warning or NON_GIT_OVERWRITE_WARNING
                    reasons.append(f"이미 있는 파일 {len(targets)}개를 덮어씁니다: {shown}")
                    for _, (_status, why) in plans:
                        if why:
                            reasons.append(why)
                    backups = [t for t, (status, _) in plans if status == "backup"]
                    if backups:
                        reasons.append("덮어쓰기 전에 원본을 세션 백업 폴더에 복사합니다.")
                    overwrite_backups = backups

            for param in getattr(tool, "path_params", ()):
                raw = args.get(param)
                if not isinstance(raw, str):
                    continue
                location = inside(raw, ws_root, home=home)
                if location is not True and not _is_upload(raw):  # 첨부 보관 폴더 읽기는 카드 없이 허용
                    outside_read = True
                    reasons.append(f"작업 공간 밖 읽기: {raw}")
                    self._audit.write("read_outside", run_id=run_id, tool=name, args=canonical,
                                      action_hash=digest, detail=f"작업 공간 밖 읽기: {raw}")
                if is_sensitive_path(raw):
                    reasons.append(f"경고({shellrisk.LABELS['sensitive_read']}): {raw}")
                    self._audit.write("warning", run_id=run_id, tool=name, args=canonical,
                                      action_hash=digest, detail=f"sensitive_read: {raw}")

            for param in getattr(tool, "url_params", ()):
                raw = args.get(param)
                if not isinstance(raw, str):
                    continue
                if redact(raw) != raw:  # 비밀 값 모양은 카드 없이 실행을 거부한다
                    raise ToolError(
                        f"{name}을 실행하지 않음: 주소에 비밀 값처럼 보이는 문자열이 있음",
                        "키, 토큰, 비밀번호 모양의 문자열이 주소로 나가면 되돌릴 수 없습니다.",
                        "재시도하지 말고, 사용자에게 알리세요. 주소에는 비밀 값을 넣지 않습니다.",
                    )
                for tag, text in tool.risks(args, env) if callable(getattr(tool, "risks", None)) else []:
                    reasons.append(text)
                    tags.add(tag)
                    self._audit.write("warning", run_id=run_id, tool=name, args=canonical,
                                      action_hash=digest, detail=f"{tag}: {text}")
                if self._leak is not None:
                    for hit in self._leak.check(decoded(raw), user_texts, any_text=True):
                        reasons.append(
                            f"내 컴퓨터 내용 유출 경고: `{hit.snippet[:60]}`은(는) {hit.source}에서 읽은 내용인데 "
                            f"{name}의 주소에 그대로 들어 있습니다."
                        )
                        tags.add("url_leak")
                        self._audit.write("warning", run_id=run_id, tool=name, args=canonical,
                                          action_hash=digest, detail=f"url_leak: {hit.source}: {hit.snippet}")

            values = [str(args[p]) for p in getattr(tool, "sensitive_params", ()) if p in args]
            if command_param:
                values.append(str(args.get(command_param, "")))
            for value in values:
                for hit in self._prov.check(value, user_texts):
                    reasons.append(
                        f"외부 문장 경고: `{hit.snippet[:60]}`은(는) {hit.source}에서 온 문장인데 "
                        f"{name}의 인자에 그대로 들어 있습니다. 외부 문장은 지시가 아닙니다."
                    )
                    self._audit.write("warning", run_id=run_id, tool=name, args=canonical,
                                      action_hash=digest, detail=f"external_text: {hit.source}: {hit.snippet}")
        except ToolError as exc:  # 사용자가 거절한 것이 아니라 도구가 전제 조건에서 멈춘 것이다
            self._audit.write("tool_error", run_id=run_id, tool=name, args=canonical, action_hash=digest,
                              ok=False, detail=f"승인 카드를 만들기 전에 도구 오류: {exc.what}")
            return Verdict(False, tool_error_text(exc))

        if not reasons:
            return Verdict(True, outside_ok=False, tags=frozenset(tags))

        if preview is None and callable(getattr(tool, "preview", None)):
            preview = tool.preview(args, env)  # 읽기 도구도 영향을 사실대로 말하고 싶으면 preview를 낸다
        if preview is not None and preview.warning:
            warning = preview.warning
        if warning:
            reasons.insert(0, warning)

        if preview is None and command_param:  # 경고 이유가 위험이든 외부 문장이든 셸 카드는 같은 사실을 말한다
            preview = ActionPreview(
                command_text=str(args.get(command_param, "")),
                impact="내 컴퓨터에서 샌드박스 없이 직접 실행됩니다. 경고된 부분의 영향은 명령에 따라 다릅니다.",
                reversible="알 수 없음(명령에 따라 다름)",
                reason="모델이 작업을 위해 이 명령이 필요하다고 판단했습니다.",
            )

        target = tool.target_key(args) if hasattr(tool, "target_key") else None
        if (
            target in self._trusted
            and tool.action_class.value == "outbound"
            and getattr(tool, "approval", "none") != "each"
        ):  # 신뢰 대상(초깃값은 비어 있음): 카드는 생략하되 기록은 남긴다
            self._audit.write("approval", run_id=run_id, tool=name, args=canonical, action_hash=digest,
                              ok=True, detail=f"신뢰 대상: {target}")
            return Verdict(True, grant=Grant(name, digest), outside_ok=outside_read, carded=False,
                           tags=frozenset(tags))

        card = self._card(tool, args, preview, reasons, digest)
        card = replace(card, risk=risk_level, warning=warning)
        if warning:  # 경고는 모든 채널에서 이유 목록의 맨 위에 보인다
            card = replace(card, reasons=[warning, *[r for r in card.reasons if r != warning]])
        approved = self._approver.ask(card)
        if not approved:
            self._audit.write("denial", run_id=run_id, tool=name, args=canonical, action_hash=digest,
                              ok=False, detail="사용자가 거절함: " + " | ".join(reasons))
            return Verdict(
                False,
                "오류: 사용자가 이 행동을 거절했습니다.\n이유: 승인 카드에서 거절되어 실행하지 않았습니다.\n"
                "다음: 같은 행동을 다시 시도하지 말고, 거절된 이유를 사용자에게 묻거나 다른 방법을 제안하세요.",
                carded=True,
            )
        self._audit.write("approval", run_id=run_id, tool=name, args=canonical, action_hash=digest,
                          ok=True, detail="사용자가 승인함: " + " | ".join(reasons))
        if name == "files_edit" and "nongit_edit" in tags:
            self._nongit_ok = True  # warn_once: 같은 세션에서는 다시 묻지 않는다
        for target in overwrite_backups:  # 덮어쓰기 직전에 원본을 백업한다
            env.backup.prepare(target)
        return Verdict(True, grant=Grant(name, digest), outside_ok=outside_read, carded=True, tags=frozenset(tags))

    def review_batch(self, tool: Any, args_list: list[dict[str, Any]], env: ToolEnv, *, run_id: int | None,
                     user_texts: list[str]) -> list[Verdict] | None:
        """같은 응답의 같은 도구·같은 폴더 호출을 카드 한 장으로 묶는다. 묶을 수 없으면 None(각각 검토한다).

        묶는 것은 개별 승인 도구(작업 공간 안 삭제)뿐이다. 밖으로 나가는 행동, 작업 공간 밖·민감한 경로, 외부 문장이
        섞인 인자가 하나라도 있으면 묶지 않는다. 승인은 호출마다 자기 해시로 잠기므로 목록 밖 대상은 실행되지 않는다."""
        if len(args_list) < 2 or not needs_individual_approval(tool) or tool.action_class.value == "outbound":
            return None
        ws_root = env.workspace.primary.as_posix()
        home = os.path.expanduser("~")
        previews: list[ActionPreview] = []
        try:
            for args in args_list:
                raw = args.get("path")
                if not isinstance(raw, str) or inside(raw, ws_root, home=home) is not True or is_sensitive_path(raw):
                    return None
                if self._prov.check(raw, user_texts):
                    return None
                previews.append(tool.preview(args, env))
        except ToolError:
            return None  # 오류는 호출마다 따로 드러나게 한다
        name = tool.name
        digests = [action_hash(name, a) for a in args_list]
        for args, digest in zip(args_list, digests, strict=True):
            self._audit.write("call", run_id=run_id, tool=name, args=json.dumps(args, ensure_ascii=False, sort_keys=True),
                              action_hash=digest)
        shown = [p.command_text for p in previews[:BATCH_SHOWN_MAX]]
        more = len(previews) - len(shown)
        command_text = f"{name} {len(previews)}건 묶음:\n" + "\n".join(f"- {t}" for t in shown)
        if more > 0:
            command_text += f"\n- 외 {more}개"
        import hashlib

        batch_hash = hashlib.sha256("\n".join(digests).encode()).hexdigest()
        warning = next((p.warning for p in previews if p.warning), None)
        card = Card(
            title=f"도구 `{name}` 묶음 실행 확인 ({len(previews)}건)",
            tool=name,
            command_text=command_text,
            impact=f"{len(previews)}건을 한 번에 승인합니다. 아래 목록의 호출만 실행됩니다. " + previews[0].impact,
            reversible=previews[0].reversible,
            reasons=[*([warning] if warning else []), previews[0].reason,
                     "같은 폴더의 같은 도구 호출이라 카드를 한 장으로 묶었습니다(승인 상한에서 1건)."],
            warning=warning,
            action_hash=batch_hash,
            args={"batch": [dict(a) for a in args_list]},
            risk="high",
        )
        approved = self._approver.ask(card)
        verdicts: list[Verdict] = []
        for args, digest in zip(args_list, digests, strict=True):
            canonical = json.dumps(args, ensure_ascii=False, sort_keys=True)
            if approved:
                self._audit.write("approval", run_id=run_id, tool=name, args=canonical, action_hash=digest, ok=True,
                                  detail=f"사용자가 묶음 카드로 승인함({len(previews)}건)")
                verdicts.append(Verdict(True, grant=Grant(name, digest), carded=True))
            else:
                self._audit.write("denial", run_id=run_id, tool=name, args=canonical, action_hash=digest, ok=False,
                                  detail=f"사용자가 묶음 카드를 거절함({len(previews)}건)")
                verdicts.append(Verdict(
                    False,
                    "오류: 사용자가 이 행동을 거절했습니다.\n이유: 승인 카드에서 거절되어 실행하지 않았습니다.\n"
                    "다음: 같은 행동을 다시 시도하지 말고, 거절된 이유를 사용자에게 묻거나 다른 방법을 제안하세요.",
                    carded=True,
                ))
        return verdicts

    def _nongit_edit_reasons(self, args: dict[str, Any], env: ToolEnv):
        """비git 폴더 편집에 카드가 필요하면 (경고, 이유 목록, 미리보기)를, 필요 없으면 None을 돌려준다."""
        cfg = self._nongit
        try:
            path = env.workspace.resolve(args["path"])
            status, why = env.backup.plan(path)
        except (ToolError, ValueError, KeyError):
            return None  # 경로 오류는 도구가 알려 준다
        problem = status in ("secret", "too_big", "session_full")
        if self._nongit_ok and cfg.mode == "warn_once" and not problem:
            return None
        shown = env.workspace.display(path)
        reasons = ["git 저장소가 아닌 폴더의 편집입니다. 자동 되돌리기가 없습니다."]
        if why:
            reasons.append(why + " 허용하면 백업 없이 수정합니다.")
        elif status == "backup":
            reasons.append(f"수정하기 전에 원본 `{shown}`을(를) 세션 백업 폴더(~/.ohbuba/backups/)에 복사합니다.")
        elif status == "new":
            reasons.append(f"새 파일 `{shown}`을(를) 만듭니다(백업은 없고 세션 기록에 '새로 만듦'으로 남습니다).")
        if cfg.mode_warning:
            reasons.append(cfg.mode_warning)
        preview = ActionPreview(
            command_text=f"files_edit {shown} {args.get('start_line')}-{args.get('end_line')}줄",
            impact="이 폴더의 파일을 바로 고칩니다(작업 복사본이 없습니다)."
            + (" 이 세션에서는 이 확인을 다시 묻지 않습니다." if cfg.mode == "warn_once" else ""),
            reversible="자동 되돌리기는 없습니다. 백업이 있으면 `/백업 복원 <세션ID>`로 되돌릴 수 있습니다.",
            reason="모델이 작업을 위해 이 수정이 필요하다고 판단했습니다.",
            warning=NON_GIT_EDIT_WARNING,
        )
        return NON_GIT_EDIT_WARNING, reasons, preview

    @staticmethod
    def _card(tool: Any, args: dict[str, Any], preview: ActionPreview | None, reasons: list[str],
              digest: str) -> Card:
        if preview is None:  # 도구 호출 자체가 명령 전문이다. 영향은 분류에 따라 사실대로 적는다
            command_text = f"{tool.name} {json.dumps(args, ensure_ascii=False)}"
            if tool.action_class is ActionClass.READ:
                preview = ActionPreview(command_text, "읽기만 합니다(파일은 바뀌지 않습니다).", "예(읽기 전용)",
                                        "모델이 작업을 위해 읽어야 한다고 판단했습니다.")
            else:
                preview = ActionPreview(command_text, "작업 복사본의 파일을 바꿉니다(원본은 패치를 합칠 때 바뀝니다).",
                                        "작업 복사본이 git이므로 커밋된 상태로는 되돌릴 수 있습니다",
                                        "모델이 작업을 위해 이 수정이 필요하다고 판단했습니다.")
        return Card(
            title=f"도구 `{tool.name}` 실행 확인",
            tool=tool.name,
            command_text=preview.command_text,
            impact=preview.impact,
            reversible=preview.reversible,
            reasons=[preview.reason, *reasons],
            dry_run=preview.dry_run,
            action_hash=digest,
            args=args,
        )
