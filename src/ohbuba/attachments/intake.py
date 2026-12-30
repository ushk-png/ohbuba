"""작업 큐에서 나온 첨부를 검사·저장해 모델 입력(글과 이미지 경로)으로 바꾼다. 웹과 Telegram이 같은 길을 쓴다."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ohbuba.attachments.errors import AttachmentError
from ohbuba.attachments.names import extension
from ohbuba.attachments.store import (
    Limits,
    Stored,
    discard_source,
    format_hint,
    process,
    render_for_model,
)
from ohbuba.models.provider import accepts_image

NOTICE_TEMPLATE = "알림: 첨부한 파일의 내용은 모델 제공자({vendor})로 전달됩니다. 민감한 파일은 올리지 마세요."
FIRST_NOTICE = NOTICE_TEMPLATE.format(vendor="xAI")
VENDORS = {"xai": "xAI", "claude-cli": "Anthropic"}


class Intake:
    def __init__(self, raw: dict[str, Any], session_id: str | Callable[[], str], notify: Callable[[str, str | None], None],
                 provider: Callable[[], str] | None = None) -> None:
        self.limits = Limits.from_raw(raw)
        self._session_id = session_id  # 글자 또는 함수: 함수면 첨부를 저장할 때마다 불러 그때 도는 대화의 번호를 쓴다(상한 2)
        configured = str((raw.get("model") or {}).get("provider", "xai"))
        self._provider = provider or (lambda: configured)  # 지금 대화의 공급자
        self._notify = notify
        self._told = False

    @property
    def images_ok(self) -> bool:
        return accepts_image(self._provider())  # 공급자 선언의 input_kinds(이미지 입력을 확인한 공급자)

    def prepare(self, task: Any) -> tuple[str, tuple[str, ...]]:
        """(모델에 줄 글, 함께 보낼 이미지 경로들). 받지 않은 파일은 이유를 채널에 알린다."""
        text = str(task.text)
        attachments = list(getattr(task, "attachments", ()) or ())
        if not attachments:
            return text, ()
        session_id = self._session_id() if callable(self._session_id) else self._session_id
        stored: list[Stored] = []
        for index, att in enumerate(attachments):
            try:
                if index >= self.limits.max_files:
                    raise AttachmentError(f"한 메시지에는 파일 {self.limits.max_files}개까지만 받습니다: {att.name}")
                item = process(att, session_id, self.limits)
                stored.append(item)
                if item.kind == "file":
                    self._notify(f"저장만 했어요, 내용은 읽지 못해요: {item.name}. {format_hint(extension(item.name))}", task.channel)
            except AttachmentError as exc:
                self._notify(f"첨부를 받지 않았습니다: {exc.reason}", task.channel)
            finally:
                discard_source(att)
        if stored and not self._told:
            self._told = True
            self._notify(NOTICE_TEMPLATE.format(vendor=VENDORS.get(self._provider(), "xAI")), task.channel)
        note = render_for_model(stored, self.images_ok)
        images = tuple(str(s.path) for s in stored if s.kind == "image" and s.model_image and self.images_ok)
        return (f"{text}\n\n{note}" if text else note) if note else text, images
