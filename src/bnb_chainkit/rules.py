"""Work out the rule that decides when a token can be sold after it is bought.

This module does not use the network. It asks a `World` whether a sale works at given moments, so the logic can be
tested against thousands of made up rules.

Blocks and time are moved separately, which shows which of them a rule depends on:

* Only blocks move: B blocks later, in the same second. The real chain cannot do this for many blocks, but it shows
  whether the number of blocks is enough on its own.
* Only time moves: 1 block and S seconds later.

The search assumes that once a sale opens, it stays open. `first_blocked_later` tests that at later moments.
"""
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Protocol

from .errors import Inconclusive
from .experiment import MOST_BLOCKS
from .model import Offset

DAY = 86_400

# Waits to try when blocks alone are not enough: 1 minute, 1 hour, 1 day, 30 days, 1 year and 5 years.
LADDER = (60, 3_600, DAY, 30 * DAY, 365 * DAY, 5 * 365 * DAY)

# Every step of the ladder needs its own block. Those blocks must not open a block rule while time is being tested, so
# `max_blocks`, which is known not to be enough alone, must cover them all. They must also fit in the node's limit.
SMALLEST_MAX_BLOCKS = len(LADDER)
LARGEST_MAX_BLOCKS = MOST_BLOCKS - len(LADDER) + 1

_MOMENTS_PER_REQUEST = 24


class World(Protocol):
    """Answers questions about sales. Implementations raise an error when there is no clear answer."""

    @property
    def max_blocks(self) -> int:
        """The most blocks to wait."""

    @property
    def interval(self) -> float:
        """Seconds between real blocks."""

    def sells(self, at: Offset) -> bool:
        """Does a sale at this moment work?"""

    def first_sale(self, at: Sequence[Offset]) -> int | None:
        """Try these moments in order, and return the position of the first sale that works."""


class Kind(Enum):
    NONE = 'none'          # no waiting rule was found
    BLOCKS = 'blocks'      # enough blocks must pass
    SECONDS = 'seconds'    # enough time must pass
    EITHER = 'either'      # enough blocks or enough time, whichever comes first
    BOTH = 'both'          # enough blocks and enough time
    NEVER = 'never'        # blocked at every moment that was tested


@dataclass(frozen=True, slots=True)
class Finding:
    """A rule. A limit that the rule does not use is 0."""

    kind: Kind
    blocks: int = 0
    seconds: int = 0

    def allows(self, at: Offset) -> bool:
        """Does this rule allow a sale at this moment?"""
        enough_blocks, enough_time = at.blocks >= self.blocks, at.seconds >= self.seconds
        if self.kind is Kind.NEVER:
            return False
        if self.kind is Kind.EITHER:
            return enough_blocks or enough_time
        return enough_blocks and enough_time

    def wait(self, interval: float) -> float | None:
        """The expected wait on the real chain, in seconds. None if no tested wait was long enough."""
        if self.kind is Kind.NEVER:
            return None
        pick = min if self.kind is Kind.EITHER else max
        return pick(self.blocks * interval, float(self.seconds))


def find_rule(world: World) -> Finding:
    """Find the rule, then test both sides of every limit, one moment at a time."""
    finding = _search(world)
    _check_limits(world, finding)
    return finding


def real_clock_limits(finding: Finding, interval: float, max_blocks: int) -> tuple[Offset, Offset] | None:
    """On the real chain: the last moment that should be blocked, and the first that should sell.

    Timestamps are whole seconds, so a number of real blocks can be rounded down or up to whole seconds. The blocked
    moment uses the longer reading and the sale uses the shorter one, so both must hold however the seconds fall.
    Returns None if the sale opens after more than `max_blocks` real blocks.
    """
    first = next((blocks for blocks in range(1, max_blocks + 1)
                  if finding.allows(Offset(blocks, math.floor(blocks * interval)))), None)
    if first is None:
        return None
    last = next((blocks for blocks in range(first, 0, -1)
                 if not finding.allows(Offset(blocks, math.ceil(blocks * interval)))), 0)
    return Offset(last, math.ceil(last * interval)), Offset(first, math.floor(first * interval))


def check_real_clock(world: World, finding: Finding) -> bool:
    """Test what the rule predicts on the real clock. False means the wait is too long to test this way."""
    limits = real_clock_limits(finding, world.interval, world.max_blocks)
    if limits is None:
        return False
    blocked, sells = limits
    # When nothing is blocked, not even the same block, there is only the sale to test.
    if (not finding.allows(blocked) and world.sells(blocked)) or not world.sells(sells):
        raise Inconclusive('The rule that was found does not match what happens on the real clock.')
    return True


def first_blocked_later(world: World, finding: Finding) -> Offset | None:
    """Return the first later moment when a sale is blocked again, or None if it stays open."""
    blocks = max(1, finding.blocks)
    moments = (Offset(world.max_blocks, math.floor(world.max_blocks * world.interval)),
               Offset(blocks, finding.seconds + DAY),
               Offset(blocks, finding.seconds + 30 * DAY))
    return next((at for at in moments if finding.allows(at) and not world.sells(at)), None)


def _search(world: World) -> Finding:
    same_block = world.sells(Offset(0, 0))
    if world.sells(Offset(1, 0)):
        return Finding(Kind.NONE) if same_block else Finding(Kind.BLOCKS, blocks=1)
    if world.sells(Offset(world.max_blocks, 0)):
        return _blocks_are_enough(world)
    return _time_is_needed(world)


def _blocks_are_enough(world: World) -> Finding:
    blocks = _smallest(lambda count: world.sells(Offset(count, 0)), 1, world.max_blocks)
    # Time might open the sale too. That only matters if it could happen before the blocks have passed.
    limit = math.ceil(blocks * world.interval)
    if world.sells(Offset(1, limit)):
        return Finding(Kind.EITHER, blocks, _smallest(lambda wait: world.sells(Offset(1, wait)), 0, limit))
    return Finding(Kind.BLOCKS, blocks)


def _time_is_needed(world: World) -> Finding:
    # Each step needs its own block, but never more than `max_blocks`, which is known not to be enough alone. Check the
    # step that worked with only 1 block, to see whether time is enough alone.
    step = world.first_sale([Offset(1 + position, wait) for position, wait in enumerate(LADDER)])
    if step is not None and world.sells(Offset(1, LADDER[step])):
        return Finding(Kind.SECONDS, seconds=_shortest_wait(world, 1, step))

    top = world.max_blocks
    step = world.first_sale([Offset(top + position, wait) for position, wait in enumerate(LADDER)])
    if step is None:
        return Finding(Kind.NEVER)
    if not world.sells(Offset(top, LADDER[step])):
        raise Inconclusive(f'A sale may need more than {top} blocks as well as time. Try a larger max_blocks.')
    seconds = _shortest_wait(world, top, step)
    blocks = _smallest(lambda count: world.sells(Offset(count, LADDER[step])), 1, top)
    return Finding(Kind.BOTH, blocks, seconds)


def _smallest(works: Callable[[int], bool], low: int, high: int) -> int:
    """The smallest value that works. `low` is known not to work, and `high` is known to work."""
    while high - low > 1:
        middle = (low + high) // 2
        if works(middle):
            high = middle
        else:
            low = middle
    return high


def _shortest_wait(world: World, first_block: int, step: int) -> int:
    """The shortest wait that works, between one step of the ladder and the step before it.

    Each request tries several moments, one block apart. That is safe because a blocked sale changes nothing, and
    only the first sale that works is used. The extra blocks cannot change the answer either: starting at block 1,
    they stay within `max_blocks`, which is known not to be enough alone. Starting at `max_blocks`, there are
    already enough blocks.
    """
    low, high = (LADDER[step - 1] if step else 0), LADDER[step]
    room = world.max_blocks if first_block == 1 else MOST_BLOCKS - first_block + 1
    while high - low > 1:
        waits = _spread(low, high, min(room, _MOMENTS_PER_REQUEST))
        hit = world.first_sale([Offset(first_block + position, wait) for position, wait in enumerate(waits)])
        if hit is None:
            low = waits[-1]
        else:
            high = waits[hit]
            low = waits[hit - 1] if hit else low
    return high


def _spread(low: int, high: int, count: int) -> list[int]:
    """Up to `count` different whole numbers, spread evenly between `low` and `high` but not including them."""
    if high - low - 1 <= count:
        return list(range(low + 1, high))
    return [low + (high - low) * part // (count + 1) for part in range(1, count + 1)]


def _check_limits(world: World, finding: Finding) -> None:
    """Test every corner of the rule directly, one moment at a time, against what the rule predicts."""
    if finding.kind in (Kind.NONE, Kind.NEVER):
        return
    blocks = {finding.blocks - 1, finding.blocks} if finding.blocks else {1}
    seconds = {finding.seconds - 1, finding.seconds} if finding.seconds else {0}
    for count in sorted(blocks):
        for wait in sorted(seconds):
            at = Offset(count, wait if count else 0)
            if world.sells(at) != finding.allows(at):
                raise Inconclusive('Testing again near the limit gave a different result from the search.')
