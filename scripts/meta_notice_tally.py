"""알림 종류별 발동 수와 반응함·무반응·확인 불가 수를 보여 준다(읽기만). 사용: python scripts/meta_notice_tally.py"""

from __future__ import annotations

from ohbuba.config import ohbuba_home
from ohbuba.observe import Observer


def main() -> None:
    path = ohbuba_home() / "state.db"
    if not path.exists():
        print("기록이 없습니다.")
        return
    observer = Observer(path)
    tally = observer.notice_tally()
    observer.close()
    if not tally:
        print("보낸 알림이 없습니다.")
    for kind, counts in tally.items():
        print(kind, " ".join(f"{name}={count}" for name, count in counts.items()))


if __name__ == "__main__":
    main()
