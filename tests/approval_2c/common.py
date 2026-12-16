"""2-C 시험(C1~C24) 공용 도우미. 인터페이스 이름은 이 한 곳에 모은다(구현 보고서의 "시험용 인터페이스 메모").

블랙박스 원칙: 가짜 모델이 정한 도구 호출을 내고, 화면(카드·알림), 파일, 기록, 명령 출력으로만 확인한다.
"""

from __future__ import annotations

import dataclasses
import json
import os
import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent.parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

from fakes import ScriptedApprover, make_rig  # noqa: E402
from gitrepo import make_repo, use_fixture_identity  # noqa: E402
from ohbuba.config import Config, load_config, ohbuba_home  # noqa: E402
from ohbuba.models.fake import text_response, tool_response  # noqa: E402

# ---- 인터페이스 이름(메모 4항)
MODE_ATTR = "approval_mode"            # 승인자 대역의 속성: high_only | medium_up | auto
LOG_NAME = ("approvals", "log.jsonl")  # ~/.ohbuba/approvals/log.jsonl
RULES_NAME = ("approvals", "rules.yaml")
MODES = ("high_only", "medium_up", "auto")
PY = "python3"


def home_is_isolated() -> bool:
    return str(ohbuba_home()).startswith(str(Path(os.environ["OHBUBA_HOME"]).resolve())) or "ohbuba_home" in str(ohbuba_home())


def write_config(raw: dict) -> Config:
    import yaml
    ohbuba_home().mkdir(parents=True, exist_ok=True)
    (ohbuba_home() / "config.yaml").write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    return load_config()


def log_rows() -> list[dict]:
    path = ohbuba_home().joinpath(*LOG_NAME)
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()] if path.is_file() else []


class Rig2C:
    """git 작업 폴더 + 가짜 모델 + 승인 대역(알림 기록 포함)."""

    def __init__(self, tmp_path, monkeypatch, steps, *, mode="high_only", answers=True, files=None, config=None, repo=True,
                 take_choice=None, clock=None):
        use_fixture_identity(monkeypatch)
        files = files or {"a.txt": "x\n", "build/o1.txt": "1\n", "build/o2.txt": "2\n"}
        root = tmp_path / "ws"
        if root.exists():  # 같은 폴더에서 앱을 다시 시작한 경우(세션만 새로)
            self.ws = root
        else:
            self.ws = make_repo(root, files) if repo else _plain(root, files)
        self.approver = ScriptedApprover(answers)
        setattr(self.approver, MODE_ATTR, mode)
        self.notes: list[str] = []
        self.approver.notice = lambda text, **kw: self.notes.append(text) or True
        if take_choice:
            self.approver.take_choice = take_choice
        self.rig = make_rig(tmp_path, steps, workspace_root=self.ws, approver=self.approver, config=config, clock=clock)
        self.kernel = self.rig.kernel

    @property
    def cards(self):
        return self.approver.cards

    @property
    def work(self) -> Path:
        return self.rig.session.workspace.primary

    def say(self, message: str):
        self.kernel.handle(message)
        return self


def _plain(root: Path, files: dict[str, str]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return root


def call(name, args, note=None):
    resp = tool_response((name, args))
    return dataclasses.replace(resp, text=note) if note else resp


def delete(path, note=None):
    return call("files_delete", {"path": path}, note)


def shell(command, note=None):
    return call("shell_run", {"command": command}, note)


def edit(path, old, new, line=1):
    return call("files_edit", {"path": path, "start_line": line, "end_line": line, "old_text": old, "new_text": new})


__all__ = ["Rig2C", "call", "delete", "shell", "edit", "text_response", "tool_response", "write_config", "log_rows", "MODES",
           "PY", "ohbuba_home", "make_repo", "use_fixture_identity", "ScriptedApprover", "make_rig"]
