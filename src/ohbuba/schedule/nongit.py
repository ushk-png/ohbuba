"""비git 작업 폴더의 파일 수정 경고(2-B 후속, 결정 #5).

예약의 승인 범위에 reversible(되돌릴 수 있는 수정)이 있어도 작업 폴더가 git 저장소가 아니면 예약이 고친 파일을
git으로 되돌릴 방법이 없다. Rev 1.6 안전망이 files_edit 편집과 셸 mv/cp 덮어쓰기는 고치기 직전 원본을 백업하지만
(/백업 복원 <세션ID>), 그 밖의 셸 명령이 바꾼 내용은 백업되지 않는다. 비git 폴더의 files_edit는 실행 때마다 고위험
카드가 되므로 무인 실행에서는 '범위 밖의 일이 필요할 때' 설정대로 처리된다. 그래서
- 저장할 때(웹 미리보기, /예약 수정, 손으로 고친 파일 확인) 경고 카드로 한 번 명시적으로 확인받고, 확인 사실을
  예약 파일의 nongit_edit_confirmed: true로 남긴다(파일 해시에 포함되므로 손으로 넣으면 '파일 확인 필요'가 된다).
- 실행을 시작할 때 폴더가 git이 아니고 확인 기록이 없으면 reversible을 빼고(읽기만) 이유를 실행 기록에 남긴다.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from ohbuba.gitutil import SubprocessGit

# Rev 2.5 X4: 만들거나 고칠 때(웹, /예약, 대화) 확인 카드와 화면에 보이는 경고(선택 자체는 막지 않는다)
SCHEDULE_NONGIT_WARNING = ("이 폴더는 git이 아니라서, 예약 실행 중 파일 수정은 승인이 필요해 멈춥니다. "
                           "수정이 필요하면 폴더를 git 저장소로 만들거나 직접 지켜보며 실행하세요")
NONGIT_WARNING = (SCHEDULE_NONGIT_WARNING + ". 예약이 고친 파일은 git으로 되돌릴 수 없고, 셸 덮어쓰기(mv/cp, >, >>, sed -i, "
                  "tee, truncate, dd of=)는 고치기 직전 원본을 백업해 /백업 복원 <세션ID>로 되돌릴 수 있지만, "
                  "그 밖의 셸 명령이 바꾼 내용은 백업되지 않습니다")
ACK_NOTE = (NONGIT_WARNING + ". 그래도 이 예약이 파일을 고칠 수 있게 하려면 이 카드를 허용하세요(한 번만 묻습니다). "
            "허용해도 파일 편집 도구(files_edit)는 git이 아니라서 실행 중 승인이 필요해 멈추고, 셸 덮어쓰기는 백업한 뒤 진행합니다")
CONFIRMED_NOTE = NONGIT_WARNING + "(저장할 때 확인함)"
RUN_NOTE = (NONGIT_WARNING + ". 저장할 때 이 위험을 확인한 기록이 없어 이번 실행은 읽기만 미리 허용합니다"
            "(파일 수정이 필요하면 '범위 밖의 일이 필요할 때' 설정대로 처리)")
_GIT: dict[str, Any] = {"runner": None}


def set_git_runner(runner: Any) -> None:
    """시험용: git 명령 대역을 넣는다(None이면 실제 git)."""
    _GIT["runner"] = runner


def is_git_folder(path: str | Path) -> bool:
    """작업 복사본(worktree)을 만들 수 있는 git 저장소인가(첫 커밋까지 있어야 함). git이 없으면 False."""
    folder = Path(path).expanduser()
    if not folder.is_dir():
        return False
    runner = _GIT["runner"] or SubprocessGit()
    try:
        return runner.run(["rev-parse", "--show-toplevel"], folder).rc == 0 and \
            runner.run(["rev-parse", "HEAD"], folder).rc == 0
    except Exception:
        return False


def edits_unrecoverable(sched: Any) -> bool:
    """승인 범위에 파일 수정이 있는데 작업 폴더가 git이 아니다."""
    return "reversible" in (sched.approval_scope or []) and not is_git_folder(sched.workdir)


def settle(sched: Any, ack: bool = False) -> tuple[Any, bool, str | None]:
    """저장하려는 예약의 확인 기록을 정리한다. (정리한 예약, 아직 확인이 필요한가, 카드에 붙일 문구).

    - 범위에 reversible이 없으면 확인 기록을 지운다(나중에 범위를 넓히면 다시 묻는다).
    - git 폴더면 묻지 않는다(기록은 그대로).
    - 비git이고 기록이 없으면: ack가 참이면 기록을 남기고, 아니면 확인이 필요하다고 알린다."""
    if "reversible" not in (sched.approval_scope or []):
        return (replace(sched, nongit_edit_confirmed=False) if sched.nongit_edit_confirmed else sched), False, None
    if is_git_folder(sched.workdir):
        return sched, False, None
    if sched.nongit_edit_confirmed:
        return sched, False, CONFIRMED_NOTE
    if ack:
        return replace(sched, nongit_edit_confirmed=True), False, ACK_NOTE
    return sched, True, ACK_NOTE
