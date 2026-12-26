"""메시지에 적은 스킬 이름 찾기. 이름의 `-`는 띄어쓰기·밑줄로 적거나 붙여 써도 같은 이름이다.

경로·파일 이름 안의 낱말(src/review/x, review.md)은 이름으로 보지 않고, 바로 뒤나 앞에서 "쓰지 말라"고 한 것은 뺀다."""

from __future__ import annotations

import re

# 이름 바로 뒤: "review 스킬은 쓰지 말고", "review 말고", "review 빼고", "review 없이"
_NOT_AFTER = re.compile(r"\s*(?:스킬)?\s*(?:을|를|은|는|이|가|로)?\s*(?:절대\s*)?"
                        r"(?:(?:쓰|사용하|부르|불러오|붙이)지\s*(?:는\s*)?(?:말|마|않)|(?:안|못)\s*(?:써|쓰)|말고|빼|제외|없이|끄)")
# 이름 바로 앞: "don't use review", "without the review skill"
_NOT_BEFORE = re.compile(r"(?:(?:do\s*not|don['’]?t|never)\s+(?:use|load|apply)|without|not\s+using)\s+(?:(?:the|a)\s+)?(?:skill\s+)?$")


def mentioned(name: str, message: str) -> bool:
    """message에서 name을 (거절이 아닌 뜻으로) 한 번이라도 말했는가."""
    text = message.lower()
    words = r"[-_ ]?".join(re.escape(w) for w in name.lower().split("-"))
    for found in re.finditer(rf"(?<![a-z0-9_./\\-]){words}(?![a-z0-9_-]|[./\\][a-z0-9])", text):
        if not _NOT_AFTER.match(text, found.end()) and not _NOT_BEFORE.search(text[:found.start()]):
            return True
    return False
