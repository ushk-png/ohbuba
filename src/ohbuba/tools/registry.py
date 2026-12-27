"""기본 도구 목록. 세션 중에 바꾸지 않는다."""

from __future__ import annotations

from ohbuba.tools.app_draft import AppDraftWrite
from ohbuba.tools.base import ToolRegistry
from ohbuba.tools.doc_read import DocRead
from ohbuba.tools.files_delete import FilesDelete
from ohbuba.tools.files_edit import FilesEdit
from ohbuba.tools.files_move import FilesMove
from ohbuba.tools.files_read import FilesRead
from ohbuba.tools.files_search import FilesSearch
from ohbuba.tools.git_push import GitPush
from ohbuba.tools.git_read import GitDiff, GitLog, GitShow, GitStatus
from ohbuba.tools.intent_set import IntentSet
from ohbuba.tools.knowhow_tool import KnowhowDraftWrite
from ohbuba.tools.ledger_record import LedgerRecord
from ohbuba.tools.memory_tools import MemoryForget, MemorySave, MemorySearch, MemoryUpdate
from ohbuba.tools.ohbuba_command import OhbubaCommand
from ohbuba.tools.plan_set import PlanSet
from ohbuba.tools.schedule_create import ScheduleCreate
from ohbuba.tools.screen_capture import ScreenCapture
from ohbuba.tools.session_search import SessionSearch
from ohbuba.tools.shell_run import ShellRun
from ohbuba.tools.skill_tools import SkillDraftWrite, SkillFind, SkillLoad, ToolDraftWrite
from ohbuba.tools.web_fetch import WebFetch
from ohbuba.tools.workbench_tools import WorkbenchCreate, WorkbenchFind, WorkbenchUpdate


def default_registry() -> ToolRegistry:
    return ToolRegistry([FilesRead(), FilesSearch(), FilesEdit(), FilesDelete(), FilesMove(), ShellRun(), GitStatus(), GitLog(), GitDiff(), GitShow(), GitPush(), PlanSet(), LedgerRecord(), WebFetch(),
                          SessionSearch(), MemorySave(), MemoryUpdate(), MemoryForget(), MemorySearch(),
                          ScheduleCreate(), OhbubaCommand(), SkillLoad(), SkillFind(), SkillDraftWrite(), ToolDraftWrite(),
                          AppDraftWrite(), KnowhowDraftWrite(), ScreenCapture(), WorkbenchFind(), WorkbenchCreate(), WorkbenchUpdate(), DocRead(),
                          IntentSet()])
