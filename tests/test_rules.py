"""The search, tested against thousands of made up rules."""
import itertools
import math
from collections.abc import Sequence

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from bnb_chainkit.errors import Inconclusive
from bnb_chainkit.model import Offset
from bnb_chainkit.rules import (
    DAY,
    LADDER,
    LARGEST_MAX_BLOCKS,
    SMALLEST_MAX_BLOCKS,
    Finding,
    Kind,
    check_real_clock,
    find_rule,
    first_blocked_later,
    real_clock_limits,
)


class Model:
    """Answers from a rule. It also checks that every request is one that a node can run."""

    def __init__(self, allows, max_blocks=133, interval=0.45):
        self.allows = allows
        self.max_blocks = max_blocks
        self.interval = interval
        self.requests = 0
        self._known: dict[Offset, bool] = {}

    def sells(self, at: Offset) -> bool:
        if at not in self._known:
            self.requests += 1
            assert at.blocks <= self.max_blocks, 'a transplant cannot start this late'
            self._known[at] = self.allows(at)
        return self._known[at]

    def first_sale(self, at: Sequence[Offset]) -> int | None:
        self.requests += 1
        assert at[0].blocks <= self.max_blocks and at[-1].blocks <= 255
        for earlier, later in itertools.pairwise(at):
            assert later.seconds - earlier.seconds >= later.blocks - earlier.blocks >= 1
        return next((position for position, moment in enumerate(at) if self.allows(moment)), None)


limits = st.integers(1, LARGEST_MAX_BLOCKS)
settings_range = st.integers(SMALLEST_MAX_BLOCKS, LARGEST_MAX_BLOCKS)
intervals = st.floats(0.2, 3.0)


@given(finding=st.builds(Finding, st.just(Kind.SECONDS), st.just(0), st.integers(1, LADDER[-1])),
       max_blocks=settings_range, interval=intervals)
@settings(max_examples=400, deadline=None)
def test_finds_any_time_rule_exactly(finding, max_blocks, interval):
    world = Model(finding.allows, max_blocks, interval)
    assert find_rule(world) == finding
    check_real_clock(world, finding)
    assert first_blocked_later(world, finding) is None


def test_even_a_two_year_rule_needs_few_requests():
    # Public nodes forget a block's state after about a minute, so the search has to be quick.
    world = Model(Finding(Kind.SECONDS, 0, 63_072_000).allows)
    assert find_rule(world) == Finding(Kind.SECONDS, 0, 63_072_000)
    assert world.requests <= 14


@given(blocks=limits, max_blocks=settings_range, interval=intervals)
@settings(max_examples=400, deadline=None)
def test_finds_any_block_rule_exactly(blocks, max_blocks, interval):
    rule = Finding(Kind.BLOCKS, blocks)
    world = Model(rule.allows, max_blocks, interval)
    if blocks <= max_blocks:
        assert find_rule(world) == rule
        assert check_real_clock(world, rule) or blocks * interval > max_blocks * interval - 1
    else:
        # Too many blocks to test. The ladder can reach a few more than max_blocks, but that is never called a rule.
        try:
            assert find_rule(world).kind is Kind.NEVER
        except Inconclusive:
            assert blocks <= max_blocks + len(LADDER)


@given(blocks=limits, seconds=st.integers(1, LADDER[-1]), max_blocks=settings_range, interval=intervals)
@settings(max_examples=600, deadline=None)
def test_finds_rules_that_need_both(blocks, seconds, max_blocks, interval):
    rule = Finding(Kind.BOTH, blocks, seconds)
    world = Model(rule.allows, max_blocks, interval)
    if blocks == 1:    # every sale after the purchase block has 1 block, so only time matters
        assert find_rule(world) == Finding(Kind.SECONDS, 0, seconds)
    elif blocks <= max_blocks:
        assert find_rule(world) == rule
        check_real_clock(world, rule)
    else:
        try:
            assert find_rule(world).kind is Kind.NEVER
        except Inconclusive:
            assert blocks <= max_blocks + len(LADDER)


@given(blocks=limits, seconds=st.integers(1, 10_000), max_blocks=settings_range, interval=intervals)
@example(blocks=SMALLEST_MAX_BLOCKS + 1, seconds=4_230, max_blocks=SMALLEST_MAX_BLOCKS, interval=1.0)
@settings(max_examples=600, deadline=None)
def test_finds_rules_that_need_either(blocks, seconds, max_blocks, interval):
    rule = Finding(Kind.EITHER, blocks, seconds)
    world = Model(rule.allows, max_blocks, interval)
    found = find_rule(world)
    if blocks == 1:
        assert found == Finding(Kind.BLOCKS, 1)
    elif blocks > max_blocks:
        assert found == Finding(Kind.SECONDS, 0, seconds)
    elif seconds <= math.ceil(blocks * interval):
        assert found == rule
    else:    # time could open the sale too, but never before the blocks have passed
        assert found == Finding(Kind.BLOCKS, blocks)
    check_real_clock(world, found)
    if blocks == 1:
        expected = interval    # a sale can only happen in a block, so the shortest wait is one block
    else:
        expected = rule.wait(interval) if blocks <= max_blocks else seconds
    assert found.wait(interval) == pytest.approx(expected)


def test_no_rule_and_blocked_forever():
    assert find_rule(Model(lambda at: True)) == Finding(Kind.NONE)
    never = find_rule(Model(lambda at: False))
    assert never == Finding(Kind.NEVER) and never.wait(0.45) is None and not never.allows(Offset(9, 9))
    assert Finding(Kind.NONE).wait(0.45) == 0
    assert not check_real_clock(Model(lambda at: False), never)


def test_a_sale_that_only_works_in_the_same_block_is_not_called_open():
    rule = Finding(Kind.SECONDS, 0, 30)
    assert find_rule(Model(lambda at: at.blocks == 0 or rule.allows(at))) == rule


def test_real_clock_moments():
    # 21 blocks at 0.45 seconds last 9.45 seconds, which whole second timestamps can show as 9 or 10.
    assert real_clock_limits(Finding(Kind.BLOCKS, 21), 0.45, 133) == (Offset(20, 9), Offset(21, 9))
    # A 30 second rule can open at block 67 (30.15 seconds). At block 64 (28.8 seconds) it must still be blocked.
    assert real_clock_limits(Finding(Kind.SECONDS, 0, 30), 0.45, 133) == (Offset(64, 29), Offset(67, 30))
    assert real_clock_limits(Finding(Kind.BLOCKS, 1), 0.45, 133) == (Offset(0, 0), Offset(1, 0))
    assert real_clock_limits(Finding(Kind.NONE), 0.45, 133) == (Offset(0, 0), Offset(1, 0))
    assert real_clock_limits(Finding(Kind.SECONDS, 0, 3_600), 0.45, 133) is None


@pytest.mark.parametrize('wrong', [Offset(64, 29), Offset(67, 30)])
def test_a_rule_that_fails_on_the_real_clock_is_refused(wrong):
    rule = Finding(Kind.SECONDS, 0, 30)
    world = Model(lambda at: rule.allows(at) != (at == wrong))
    assert find_rule(world) == rule
    with pytest.raises(Inconclusive, match='real clock'):
        check_real_clock(world, rule)


def test_different_answers_near_the_limit_are_refused():
    class Changing(Model):
        def sells(self, at):
            return at == Offset(1, 60) or (at == Offset(1, 29) and self.requests > 2)

    with pytest.raises(Inconclusive, match='near the limit'):
        find_rule(Changing(Finding(Kind.SECONDS, 0, 30).allows))


@pytest.mark.parametrize(('rule', 'blocked', 'expected'), [
    (Finding(Kind.NONE), lambda at: at.seconds >= DAY, Offset(1, DAY)),
    (Finding(Kind.NONE), lambda at: at.seconds >= 30 * DAY, Offset(1, 30 * DAY)),
    (Finding(Kind.NONE), lambda at: at.blocks > 100, Offset(133, 59)),
    (Finding(Kind.BOTH, 5, 100), lambda at: at.seconds > DAY, Offset(5, 100 + DAY)),
])
def test_finds_a_block_that_starts_later(rule, blocked, expected):
    assert first_blocked_later(Model(lambda at: rule.allows(at) and not blocked(at)), rule) == expected


def test_the_smallest_setting_covers_every_step_of_the_ladder():
    """With a lower limit, the extra blocks of the ladder once opened a block rule during a test of time."""
    assert SMALLEST_MAX_BLOCKS >= len(LADDER)
    rule = Finding(Kind.EITHER, 2, 4_230)
    with pytest.raises(Inconclusive):
        find_rule(Model(rule.allows, max_blocks=1))


def test_there_is_always_room_for_the_ladder():
    world = Model(Finding(Kind.BOTH, LARGEST_MAX_BLOCKS, LADDER[-1]).allows, LARGEST_MAX_BLOCKS)
    assert find_rule(world) == Finding(Kind.BOTH, LARGEST_MAX_BLOCKS, LADDER[-1])
