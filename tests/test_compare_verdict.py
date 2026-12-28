"""8단계 판정 함수: 맞는 예시와 틀린 예시(경계값 포함). 모델 호출 없음."""

import pytest

from ohbuba.compare import verdict as v

T, F, N = True, False, None
OK = [T] * 9


@pytest.mark.parametrize(("trials", "want"), [
    ([T, T, F], T), ([T, T, T], T), ([T, F, F], F), ([F, F, N], F), ([T, F, N], N), ([N, N, N], N), ([T, T, N], T)])
def test_passed_is_two_of_three(trials, want):
    assert v.passed(trials) is want


def test_discard_boundary():
    assert v.discard([F, F, T]) and v.discard([F, F, F])
    assert not v.discard([F, T, T]) and not v.discard([F, N, N])


@pytest.mark.parametrize(("after", "want"), [
    ([F, F, T] + [F, F, T], T),   # 6번 중 2번
    ([F, F, T] + [F, T, T], F),   # 6번 중 3번
    ([F, F, T], F),               # 재확인을 안 돌렸다
    ([F, F, F] + [F, N, N], F),   # 재확인이 상한에 걸렸다
    ([T, T, F], F)])
def test_new_failure_boundary(after, want):
    assert v.new_failure([T, T, T], after) is want
    assert not v.new_failure([F, F, T], after)  # 원래 실패하던 것은 새 실패가 아니다


def test_stable_needs_eight_of_nine():
    assert v.stable([T] * 8 + [F]) and v.stable([F] + [T] * 9)
    assert not v.stable([T] * 8) and not v.stable([T] * 7 + [F, F]) and not v.stable([N] * 9 + [T] * 8)


def _p(before, after, history=OK):
    return v.Problem(before, after, history)


FIXED = _p([F, T, T], [T, T, T])
GAIN = _p([F, F, T], [T, T, T])  # 실패 → 통과
SAME = _p([T, T, T], [T, T, T])
BROKE = _p([T, T, T], [F, F, F, F, F, F])


def test_keep_needs_more_passes_no_new_failure_and_stable_records():
    assert v.judge([GAIN, SAME, SAME, SAME, SAME]).result == v.KEEP
    assert v.judge([SAME] * 5).result == v.UNKNOWN
    assert v.judge([FIXED, SAME]).result == v.UNKNOWN  # 통과한 문제 수가 늘지 않았다
    assert v.judge([GAIN, _p([T, T, T], [T, T, T], [T] * 3)]).result == v.WATCH  # 기록이 모자람
    one = v.judge([GAIN, GAIN, BROKE])
    assert one.result == v.UNKNOWN and one.new_failed == (2,) and one.fixed == (0, 1)


def test_worse_needs_two_stable_new_failures():
    assert v.judge([BROKE, BROKE, GAIN]).result == v.WORSE
    shaky = _p(BROKE.before, BROKE.after, [T, F, T])
    assert v.judge([shaky, shaky, SAME]).result == v.UNKNOWN


def test_cost_stops_that_grow_are_worse():
    stopped = _p([T, T, T], [T, T, N])
    assert v.judge([stopped, SAME]).result == v.WORSE
    assert v.judge([_p([T, T, N], [T, T, N]), GAIN]).result == v.KEEP
    assert v.judge([stopped, SAME]).cost_stopped == 1


@pytest.mark.parametrize(("lost", "want"), [(2, v.KEEP), (3, v.WATCH), (4, v.WATCH), (5, v.WORSE)])
def test_other_methods_drop_boundaries(lost, want):
    after = [T] * (21 - lost) + [F] * lost
    # 문제마다 두 번 이상은 통과하게 한 번씩만 실패를 나눠 넣는다
    others = [_p([T, T, T], [T, T, F] if n < lost else [T, T, T]) for n in range(7)]
    assert len(after) == 21
    got = v.judge([GAIN, SAME], others)
    assert (got.result, got.others_drop) == (want, lost)


def test_unfinished_is_held():
    assert v.judge([GAIN, SAME], finished=False).result == v.HELD
    assert v.judge([GAIN, _p([T, T, T], [N, N, N])]).result == v.HELD
    assert v.judge([]).result == v.HELD


def test_improved_gates_the_other_methods():
    assert v.improved([GAIN, SAME])
    assert not v.improved([SAME, SAME]) and not v.improved([GAIN, GAIN, BROKE])
    assert not v.improved([GAIN, _p([T, T, T], [N, N, N])])
