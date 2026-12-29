"""요청의 모델 이름으로 공급자를 골라 보낸다. 진행 중인 대화는 쓰던 모델을 그대로 보내므로 공급자도 그대로다."""

from __future__ import annotations

from collections.abc import Callable

from ohbuba.models.base import Model, ModelRequest, ModelResponse
from ohbuba.models.provider import provider_of


class ProviderRouter:
    def __init__(self, factories: dict[str, Callable[[], Model]], default: Callable[[], str]) -> None:
        self._factories, self._default = factories, default
        self._models: dict[str, Model] = {}
        self._notify: Callable[[str], None] | None = None

    def get(self, name: str) -> Model:
        model = self._models.get(name)
        if model is None:
            model = self._models[name] = self._factories[name]()
            if hasattr(model, "notify"):
                model.notify = self._notify
        return model

    def set_notify(self, fn: Callable[[str], None]) -> None:
        self._notify = fn
        for model in self._models.values():
            if hasattr(model, "notify"):
                model.notify = fn

    def complete(self, request: ModelRequest) -> ModelResponse:
        return self.get(provider_of(request.model, self._default())).complete(request)
