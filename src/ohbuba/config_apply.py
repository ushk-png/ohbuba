"""설정 저장 뒤 "반영 결과"를 코드가 확인해서 화면 문구를 정한다(Rev 2.2 V2).

U1의 원인은 실제로는 적용되지 않았는데 화면이 "재시작 없이 적용됐습니다"라고 한 것이었다. 같은 일이 생기지
않도록, 실행 중인 서버에 값을 넣고 다시 읽어 확인한 항목만 "재시작 없이 적용"이라고 말한다. 확인할 방법이
없는 항목은 "저장됨, 재시작 후 적용"이라고 말하고 화면이 옆에 [지금 재시작] 버튼을 둔다.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

APPLIED = "저장했습니다. 재시작 없이 적용됐습니다."
SAVED_RESTART = "저장됨, 재시작 후 적용"
NEEDS_RESTART = SAVED_RESTART + ". 재시작이 필요합니다."

# 키(또는 점으로 끝나는 접두어) → 실행 중인 서버에 값을 넣고, 다시 읽어 맞으면 True를 돌려주는 함수
Applier = Callable[[str, Any], bool]


def _find(appliers: Mapping[str, Applier], key: str) -> Applier | None:
    if key in appliers:
        return appliers[key]
    for prefix, fn in appliers.items():
        if prefix.endswith(".") and key.startswith(prefix):
            return fn
    return None


def apply_live(changes: Mapping[str, Any], appliers: Mapping[str, Applier]) -> dict[str, Any]:
    """저장한 항목을 실행 중인 서버에 넣어 보고, 확인된 결과로 응답(문구 포함)을 만든다."""
    applied: list[str] = []
    pending: list[str] = []
    for key, value in changes.items():
        fn = _find(appliers, key)
        ok = False
        if fn is not None:
            try:
                ok = fn(key, value) is True
            except Exception:
                ok = False
        (applied if ok else pending).append(key)
    if not pending:
        message = APPLIED
    elif not applied:
        message = NEEDS_RESTART
    else:
        message = (f"저장했습니다. 재시작 없이 적용: {', '.join(applied)}. "
                   f"{SAVED_RESTART}: {', '.join(pending)}. 재시작이 필요합니다.")
    return {"ok": True, "message": message, "applied": not pending, "restart": bool(pending),
            "applied_keys": applied, "pending_keys": pending}
