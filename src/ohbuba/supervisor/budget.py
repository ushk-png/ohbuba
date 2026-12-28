"""실행 하나의 감독 비용 장부(설계서 6단계): 합쳐 실행당 $0.15, 그중 $0.04는 답을 보낸 뒤의 검토 몫.

질문 이해 검토, 막혔을 때 점검, 답 검증·완료 검토가 함께 쓴다. 뒤에서 도는 호출이 겹쳐도 새지 않게 부르기 전에
예상 비용을 잡아 두고(reserve), 끝나면 실제 비용으로 바꾼다(settle). 보강은 주 모델이 하는 일이라 넣지 않는다.
"""

from __future__ import annotations

import threading

from ohbuba.supervisor import checkpoint_rules as rules


class Budget:
    def __init__(self) -> None:
        self.spent = 0.0  # 잡아 둔 것과 쓴 것
        self._lock = threading.Lock()

    def reserve(self, estimate: float, *, completion: bool = False) -> bool:
        """이 호출을 해도 상한 안인가. 그렇다면 예상 비용을 잡아 두고 True."""
        keep = 0.0 if completion else rules.COMPLETION_RESERVE_USD
        with self._lock:
            if not rules.within_cap(self.spent, estimate, keep):
                return False
            self.spent += estimate
            return True

    def settle(self, estimate: float, cost: float | None) -> None:
        """실제 비용을 모르면 잡아 둔 값을 그대로 둔다."""
        if cost is None:
            return
        with self._lock:
            self.spent += cost - estimate
