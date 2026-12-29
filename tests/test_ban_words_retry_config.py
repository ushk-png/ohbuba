"""병행 시험 M-3(놓친 금지 말), M-4(시간 초과·연결 끊김 재시도), M-5(잘못된 설정의 안내)."""
from __future__ import annotations

import pytest

from ohbuba.config import load_config
from ohbuba.errors import ConfigError
from ohbuba.kernel import prohibit
from ohbuba.models.base import ModelRequest
from ohbuba.models.fake import FakeModel, text_response
from ohbuba.models.recovery import (
    TIMEOUT,
    ProviderError,
    ProviderPause,
    RecoveringModel,
    RetryPolicy,
)

BAN = [
    "memo.txt는 안 건드렸으면 좋겠어", "memo.txt는 읽기만 해", "memo.txt는 손 안 댔으면 해", "memo.txt 건디리지 마",
    "memo.txt는 터치하지 마", "memo.txt 에디트 하지 마", "memo.txt는 빼고 고쳐", "memo.txt 말고 나머지만 수정해",
    "memo.txt는 제외해 줘",
]
NOT_BAN = [
    "memo.txt 읽기만 해도 돼?", "memo.txt 안 건드렸으면 어떻게 돼?", "이거 말고 다른 방법으로 고쳐", "빼고 말할게 고쳐",
    "memo.txt를 읽기만 했어", "주석은 빼고 고쳐", "검색 결과에서 광고는 제외해 줘", "memo.txt 터치 이벤트를 고쳐",
    "에디트 모드를 추가해", "memo.txt 말고 other.txt를 읽어",
]


@pytest.mark.parametrize("text", BAN)
def test_more_ways_of_saying_do_not_change_it(text):
    rules = prohibit.extract(text)
    assert rules and "memo.txt" in rules[0].paths and prohibit.MODIFY in rules[0].verbs


@pytest.mark.parametrize("text", NOT_BAN)
def test_other_talk_is_left_alone(text):
    assert prohibit.extract(text) == []


def test_read_only_without_a_target_bans_every_change():
    rules = prohibit.extract("읽기만 해")
    assert rules and rules[0].scope == prohibit.ALL


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


def _run(steps, timeout_sec, clock):
    request = ModelRequest(messages=[{"role": "user", "content": "hi"}], tools=[], conv_id="c", model="m",
                           timeout_sec=timeout_sec)
    model = RecoveringModel(FakeModel(steps), RetryPolicy(), sleep=lambda _s: None, jitter=lambda: 0.0, monotonic=clock)
    return model.complete(request)


def _timeout_after(clock, seconds, seen):
    def step(request):
        seen.append(request.timeout_sec)
        clock.now += seconds
        raise ProviderError("시간 초과", "이유", "다음", kind=TIMEOUT)
    return step


def test_a_timeout_or_cut_connection_is_sent_again_with_the_time_left():
    clock, seen = Clock(), []
    answer = _run([_timeout_after(clock, 300, seen), text_response("ok")], 1800, clock)
    assert answer.text == "ok" and seen == [1800]


def test_the_retry_count_stays_as_configured():
    clock, seen = Clock(), []
    with pytest.raises(ProviderPause):
        _run([_timeout_after(clock, 300, seen), _timeout_after(clock, 300, seen)], 1800, clock)
    assert seen == [1800, 1499]


@pytest.mark.parametrize("body", [
    "approvals: auto\n", "safety: [1]\n", "approvals: [1]\n", "channels:\n  telegram: on\n", "limits: 3\n",
    "approvals:\n  rules: yes\n", "model: grok\n",
])
def test_a_wrong_section_is_explained_not_crashed(tmp_path, body):
    path = tmp_path / "config.yaml"
    path.write_text(body, encoding="utf-8")
    with pytest.raises(ConfigError) as info:
        load_config(path)
    assert "config.yaml" in info.value.format()


@pytest.mark.parametrize("body", ["approvals:\n", "safety:\n", "channels:\n  telegram:\n"])
def test_an_empty_section_uses_defaults_and_says_so(tmp_path, body):
    path = tmp_path / "config.yaml"
    path.write_text(body, encoding="utf-8")
    config = load_config(path)
    assert config.approval_policy().card_ttl_min > 0
    assert any("비어 있어 기본값" in w for w in config.warnings)
