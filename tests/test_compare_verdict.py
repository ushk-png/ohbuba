"""8단계 판정 함수: 맞는 예시와 틀린 예시(경계값 포함). 모델 호출 없음."""

import pytest

from ohbuba.compare import verdict as v

T, F, N = True, False, None
OK = [T] * 9


@pytest.mark.parametrize(("trials", "want"), [
    ([T, T, F], T), ([T, T, T], T), ([T, F, F], F), ([F, F, N], F), ([T, F, N], N), ([N, N, N], N), ([T, T, N], T)])
def test_passed_is_two_of_three(trials, want):
    assert v.passed(trials) is want


def test_only_problems_that_passed_before_are_usable():
    assert v.usable_before([T, T, F]) and not v.usable_before([F, F, T]) and not v.usable_before([T, N, F])


@pytest.mark.parametrize(("after", "want"), [
    ([F, F, T] + [F, F, T], T),   # 6번 중 2번
    ([F, F, T] + [F, T, T], F),   # 6번 중 3번
    ([F, F, T], F),               # 재확인을 안 돌렸다
    ([F, F, F] + [F, N, N], F),   # 재확인이 상한에 걸렸다
    ([T, T, F], F)])
def test_new_failure_boundary(after, want):
    assert v.new_failure([T, T, T], after) is want
    assert not v.new_failure([F, F, T], after)  # 원래 실패하던 것은 새 실패가 아니다


@pytest.mark.parametrize(("after", "want"), [
    ([T, T, F] + [T, T, F], T),   # 6번 중 4번
    ([T, T, F] + [T, F, F], F),   # 6번 중 3번: 우연히 두 번 통과한 것은 세지 않는다
    ([T, T, T], F),               # 재확인을 안 돌렸다
    ([T, F, F], F),               # 한 번 통과
    ([T, T, T] + [N, N, N], F)])
def test_new_pass_boundary(after, want):
    assert v.new_pass([F, F, T], after) is want
    assert not v.new_pass([T, T, T], after)  # 원래 통과하던 것은 늘어난 것이 아니다


def test_stable_needs_eight_of_nine():
    assert v.stable([T] * 8 + [F]) and v.stable([F] + [T] * 9)
    assert not v.stable([T] * 8) and not v.stable([T] * 7 + [F, F]) and not v.stable([N] * 9 + [T] * 8)


def _p(before, after, history=OK):
    return v.Problem(before, after, history)


GAIN = _p([F, F, F], [T] * 6, [F] * 3)  # 늘 실패하던 것이 고쳐졌다
LUCKY = _p([F, F, F], [F, F, T], [F] * 3)  # 우연히 한 번 통과
SAME = _p([T, T, T], [T, T, T])
BROKE = _p([T, T, T], [F] * 6)
OTHERS = [SAME] * 7


def test_keep_when_a_failing_problem_gets_fixed():
    got = v.judge([GAIN, SAME, SAME, SAME, SAME], OTHERS)
    assert (got.result, got.fixed) == (v.KEEP, (0,))


def test_a_lucky_pass_is_not_counted():
    got = v.judge([LUCKY, SAME, SAME, SAME, SAME], OTHERS)
    assert (got.result, got.fixed) == (v.UNKNOWN, ())
    assert not v.improved([LUCKY, SAME])
    assert v.judge([_p([F, F, F], [T, T, F] + [F, F, F], [F] * 3), SAME], OTHERS).result == v.UNKNOWN


def test_keep_needs_no_new_failure_stable_records_and_seven_other_problems():
    assert v.judge([SAME] * 5, OTHERS).result == v.UNKNOWN
    assert v.judge([GAIN, _p([T, T, T], [T, T, T], [T] * 3)], OTHERS).result == v.WATCH  # 기록이 모자람
    assert v.judge([GAIN, SAME], [SAME] * 6).result == v.WATCH  # 다른 방법의 문제가 모자람
    assert v.judge([GAIN, SAME], [SAME] * 6 + [_p([F, F, T], [F, F, F])]).result == v.KEEP  # 새로 돈 전 결과는 거르지 않는다
    one = v.judge([GAIN, GAIN, BROKE], OTHERS)
    assert one.result == v.UNKNOWN and one.new_failed == (2,) and one.fixed == (0, 1)


def test_worse_needs_two_stable_new_failures():
    assert v.judge([BROKE, BROKE, GAIN]).result == v.WORSE
    shaky = _p(BROKE.before, BROKE.after, [T, F, T])
    assert v.judge([shaky, shaky, SAME]).result == v.UNKNOWN


def test_cost_stops_that_grow_are_worse():
    stopped = _p([T, T, T], [T, T, N])
    assert v.judge([stopped, SAME]).result == v.WORSE
    assert v.judge([_p([T, T, N], [T, T, N]), GAIN], OTHERS).result == v.KEEP
    assert v.judge([stopped, SAME]).cost_stopped == 1


@pytest.mark.parametrize(("lost", "want"), [(2, v.KEEP), (3, v.WATCH), (4, v.WATCH), (5, v.WORSE)])
def test_other_methods_drop_boundaries(lost, want):
    others = [_p([T, T, T], [T, T, F] if n < lost else [T, T, T]) for n in range(7)]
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


OTHER_BROKE = _p([T, T, F], [F] * 6)  # 다른 방법의 문제: 2/3에서 0/3, 재확인도 실패


def test_a_new_failure_in_another_method_counts():
    assert v.judge([GAIN, SAME], [OTHER_BROKE] + [SAME] * 6).result == v.UNKNOWN  # 하나면 유지가 아니다
    got = v.judge([GAIN, SAME], [OTHER_BROKE] * 2 + [SAME] * 5)
    assert (got.result, got.new_failed, got.others_drop) == (v.WORSE, (), 4)  # 저장 형식은 그대로
    assert v.judge([GAIN, BROKE], [OTHER_BROKE] + [SAME] * 6).result == v.WORSE  # 바꾼 방법 1 + 다른 방법 1


def test_a_recovered_or_shaky_failure_in_another_method_is_not_counted():
    recovered = _p([T, T, F], [F, F, F] + [T, T, T])
    assert v.judge([GAIN, SAME], [recovered] + [SAME] * 6).result == v.KEEP
    shaky = _p(OTHER_BROKE.before, OTHER_BROKE.after, [T, F, T])
    got = v.judge([GAIN, SAME], [shaky] * 2 + [SAME] * 5)
    assert (got.result, got.others_drop) == (v.WATCH, 4)  # 통과 감소로만 센다


def test_other_methods_are_not_filtered_by_their_fresh_before_runs():
    """고른 뒤에 새로 돌린 전 결과로 다시 거르면 같은 쏠림이 돌아온다. 새로 돌린 것은 그대로 센다."""
    lucky_pick = _p([F, F, F], [F, F, F])  # 저장 결과로 골랐지만 새로 돌리니 전부 실패
    got = v.judge([GAIN, SAME], [SAME] * 6 + [lucky_pick])
    assert (got.result, got.others_drop) == (v.KEEP, 0)
    fading = [_p([F, F, T], [F, F, F])] * 3 + [SAME] * 4  # 전 1/3 -> 후 0/3 이 셋
    assert v.judge([GAIN, SAME], fading).others_drop == 3


def test_notice_text_is_fixed():
    assert v.NOTICE == "이 비교로는 좋아진 것을 거의 확인하기 어렵습니다. 참고용으로 보세요."
