"""Measure when a token can be sold after it is bought, and repeat saved measurements.

A token's rule can depend on the pool, so each main pool is measured separately, from its own new block. If the rules
are different, the report describes the longest wait. If a token sells through some pools but not others, its verdict
is "mixed".

A clear verdict for a pool needs every check to pass:

1. The search finds one rule that explains every sale it tested.
2. Separate tests on both sides of each limit match that rule.
3. Tests at the moments the real chain would reach, just before and just after the sale should open, match too.
   This is not possible if the wait is longer than `max_blocks`, so the report then includes a warning.
4. A normal request and a transplant give exactly the same result, including the gas used. When the token can be
   sold, one of these comparisons uses a sale that works.

Anything else gives Verdict.UNKNOWN and the reason why. Unknown never means safe.

A simulation can move the clock, but not the rest of the world. Outside data, such as price feeds, stays as it was.
A token that needs fresh data can therefore look blocked at a later time, just like a trap that starts later. That is
why Verdict.BLOCKED_LATER counts as unclear.
"""
import secrets
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timezone

from .abi import address
from .constants import CHAIN_ID, WBNB
from .dex import Route, find_routes
from .errors import Inconclusive, InputError, RpcError, SimulationError
from .model import DEFAULT_GAS, Offset
from .node import block_interval, check_chain, client_name, finalized_block, gas_price, has_code, read_block
from .report import SELLABLE, Confirmation, PoolResult, Recording, Report, Verdict
from .rpc import Rpc
from .rules import (
    DAY,
    LADDER,
    LARGEST_MAX_BLOCKS,
    SMALLEST_MAX_BLOCKS,
    Finding,
    Kind,
    check_real_clock,
    find_rule,
    first_blocked_later,
)
from .sale import PurchaseFailed, SaleTester, Trade, try_purchase
from .simulator import Simulator, random_address

ONE_BNB = 10 ** 18

# Far enough ahead that a sale in the longest test is never refused for being late (about 31 years).
_DEADLINE = 10 ** 9

_UNCLEAR = (RpcError, SimulationError, Inconclusive)

# Pools smaller than one tenth of the largest are only tested if the token cannot be traded through larger ones.
_MAIN_POOL_SHARE = 10
_CANNOT_TRADE = (Verdict.STILL_BLOCKED, Verdict.BUY_FAILED)


@dataclass(frozen=True, slots=True)
class Settings:
    spend: int = ONE_BNB // 100            # BNB used for the test purchase, in wei
    sell_percent: int = 99                 # some tokens refuse to sell a whole balance
    max_blocks: int = 133                  # about one minute
    gas: int = DEFAULT_GAS                 # gas limit for each trade
    minimum_liquidity_usd: int = 1_000     # ignore pools smaller than this
    max_pools: int = 3                     # most pools to test

    def __post_init__(self) -> None:
        if not 0 < self.spend <= 1_000 * ONE_BNB:
            raise InputError('The test purchase must be more than 0 and at most 1,000 BNB.')
        if not 1 <= self.sell_percent <= 100:
            raise InputError('The share to sell must be between 1 and 100 percent.')
        if not SMALLEST_MAX_BLOCKS <= self.max_blocks <= LARGEST_MAX_BLOCKS:
            raise InputError(f'max_blocks must be between {SMALLEST_MAX_BLOCKS} and {LARGEST_MAX_BLOCKS}.')
        if not 100_000 <= self.gas <= 10_000_000:
            raise InputError('The gas limit must be between 100,000 and 10,000,000.')
        if self.minimum_liquidity_usd < 1 or self.max_pools < 1:
            raise InputError('The minimum liquidity and the number of pools must be at least 1.')


def measure(token: str, rpc: Rpc, *, confirm: Rpc | None = None, settings: Settings | None = None) -> Report:
    """Find out when `token` can be sold after it is bought. Nothing is signed or sent.

    With `confirm`, a second endpoint repeats every sale test. If it disagrees, the verdict is unknown. Choose one
    that runs different software, such as Reth if `rpc` runs Geth.

    Raises InputError for a bad argument. Every other problem gives Verdict.UNKNOWN.
    """
    token = address(token)
    if token == WBNB:
        raise InputError('WBNB is BNB itself. Use the address of another token.')
    settings = settings or Settings()
    blank = Report(token=token, verdict=Verdict.UNKNOWN, detail='', host=rpc.host,
                   created_at=datetime.now(timezone.utc).isoformat(timespec='seconds'))
    try:
        check_chain(rpc)
        blank = replace(blank, client=client_name(rpc))
        base = finalized_block(rpc)
        if not has_code(rpc, token, base):
            raise InputError('There is no contract at this address on BNB Smart Chain mainnet.')
        routes = find_routes(Simulator(rpc, base, CHAIN_ID), token, settings.minimum_liquidity_usd)
        market = _Market(rpc, block_interval(rpc, base), gas_price(rpc), settings)
    except _UNCLEAR as exc:
        return replace(blank, detail=str(exc))
    if not routes:
        return replace(blank, detail='No PancakeSwap v2 or v3 pool for this token is large enough to test '
                                     f'(at least ${settings.minimum_liquidity_usd:,}).')

    pools: list[PoolResult] = []
    for route in routes[:settings.max_pools]:
        small = route.liquidity_usd * _MAIN_POOL_SHARE < routes[0].liquidity_usd
        if small and any(pool.verdict not in _CANNOT_TRADE for pool in pools):
            break
        result = _measure_pool(market, route)
        # Public nodes only keep the state of a block for about a minute, so confirm each pool straight away.
        pools.append(result if confirm is None else _confirm(result, confirm))
    return _combine(blank, pools)


@dataclass(frozen=True, slots=True)
class Replay:
    """The result of repeating the tests of one pool. If `differences` is empty, everything matched."""

    host: str
    client: str
    tests: int
    differences: tuple[str, ...]


def replay(recording: Recording, rpc: Rpc) -> Replay:
    """Repeat a recorded purchase and every sale test, on the same block.

    The endpoint must still have the state of that block. Public nodes usually keep it for about a minute, so older
    reports need an archive node. Raises RpcError, SimulationError or Inconclusive if the tests cannot be repeated.
    """
    check_chain(rpc)
    client = client_name(rpc)
    base, trade = recording.base, recording.trade
    if read_block(rpc, 'eth_getBlockByHash', base.hash) != base:
        raise SimulationError('The block in this report does not match the chain.')
    simulator = Simulator(rpc, base, CHAIN_ID)
    differences = []
    try:
        received, _ = try_purchase(simulator, trade)
    except PurchaseFailed:
        return Replay(rpc.host, client, 0, ('the purchase, which failed this time',))
    if received != trade.received:
        differences.append('the number of tokens bought')
    tester = SaleTester(simulator, trade)
    for old in recording.evidence:
        if tester.probe(old.at) != old:
            differences.append(f'the sale {_moment(old.at)}')
    return Replay(rpc.host, client, len(recording.evidence), tuple(differences))


def duration(seconds: float) -> str:
    """A rounded length of time for people to read, such as '9.5 seconds' or '2 years'."""
    for size, unit in ((365 * DAY, 'years'), (DAY, 'days'), (3_600, 'hours'), (60, 'minutes')):
        if seconds >= 2 * size:
            return f'{_short(seconds / size)} {unit}'
    number = _short(seconds)
    return f'{number} second' if number == '1' else f'{number} seconds'


@dataclass(frozen=True, slots=True)
class _Market:
    rpc: Rpc
    interval: float
    gas_price: int
    settings: Settings


def _measure_pool(market: _Market, route: Route) -> PoolResult:
    settings = market.settings
    result = PoolResult(route, Verdict.UNKNOWN, '')
    simulator: Simulator | None = None
    tester: SaleTester | None = None
    steady = True
    try:
        base = finalized_block(market.rpc)
        result = replace(result, base=base)
        simulator = Simulator(market.rpc, base, CHAIN_ID)
        trade = Trade(token=route.path[-1], route=route, trader=random_address(), recipient=random_address(),
                      # A round balance would be easy to spot, so add a random amount.
                      balance=settings.spend + ONE_BNB + secrets.randbelow(ONE_BNB), spend=settings.spend,
                      received=0, sold=0, gas=settings.gas, gas_price=market.gas_price,
                      deadline=base.timestamp + _DEADLINE, max_blocks=settings.max_blocks,
                      interval=market.interval)
        received, steady = try_purchase(simulator, trade)
        sold = received * settings.sell_percent // 100
        if not sold:
            raise Inconclusive('The test purchase bought too few tokens to sell.')
        tester = SaleTester(simulator, replace(trade, received=received, sold=sold))
        result = _judge(tester, result)
    except PurchaseFailed as exc:
        result = replace(result, verdict=Verdict.BUY_FAILED, token_message=exc.reason, detail=str(exc))
    except _UNCLEAR as exc:
        result = replace(result, detail=str(exc))
    if tester is not None:
        result = replace(result, trade=tester.trade, evidence=tuple(tester.evidence.values()),
                         token_message=tester.token_message)
    warnings = list(result.warnings)
    if not steady:
        warnings.append('The number of tokens bought changes with time.')
    if simulator is not None and 0 in simulator.difficulties:
        warnings.append('This node shows contracts a difficulty of 0, which never happens on the real chain. A '
                        'contract could use that to detect a simulation. Confirm the result on another node.')
    return replace(result, warnings=tuple(warnings))


def _judge(tester: SaleTester, blank: PoolResult) -> PoolResult:
    """Find the rule, run every check, and describe the result."""
    finding = find_rule(tester)
    warnings: list[str] = []
    blocked_again: Offset | None = None
    if finding.kind is Kind.NEVER:
        _check_sale_size(tester)
    else:
        blocked_again = first_blocked_later(tester, finding)
        if not check_real_clock(tester, finding):
            warnings.append('This wait is too long to test on the real clock. Time was moved forward, but not by '
                            'the matching number of blocks.')
    if finding.kind is not Kind.NONE and tester.sells(Offset(0, 0)):
        warnings.append('It could also be sold in the same block as the purchase, but not in the next block.')

    controls = _control_moments(finding)
    for at in controls:
        if not tester.control(at):
            raise Inconclusive(f'A normal simulation and a transplant gave different results {_moment(at)}.')

    wait = finding.wait(tester.interval)
    result = replace(blank, verdict=_verdict(finding), detail=_describe(finding, tester), controls=controls,
                     blocks=finding.blocks or None, seconds=finding.seconds or None,
                     wait_seconds=None if wait is None else round(wait, 2))
    if blocked_again is not None:
        result = replace(result, verdict=Verdict.BLOCKED_LATER, detail=(
            f'{result.detail} But a sale {_moment(blocked_again)} was blocked. This may be a trap that starts later. '
            'The token may also need fresh outside data, such as a price, which a simulation cannot provide.'))
    sales = sorted((item.at.seconds, item.at.blocks, tester.trade.cost(item.paid))
                   for item in tester.evidence.values() if item.sells)
    if sales:
        costs = [cost for _, _, cost in sales]
        result = replace(result, cost=costs[0])    # the cost of the earliest sale
        if max(costs) - min(costs) > 0.01:
            warnings.append(f'The cost changes with time. It was between {min(costs):.1%} and {max(costs):.1%}.')
        if max(costs) > 0.5:
            warnings.append('Buying and then selling can lose more than half of the money.')
    return replace(result, warnings=tuple(warnings))


def _check_sale_size(tester: SaleTester) -> None:
    """A limit on the size of each sale can look like a full block, so also try a much smaller sale."""
    small = tester.trade.received // 10
    if 0 < small < tester.trade.sold and any(
            tester.sells_amount(small, at) for at in (Offset(1, 0), Offset(1, 30 * DAY))):
        raise Inconclusive('The full sale was blocked, but selling 10% of the tokens worked. There may be a limit on '
                           'the size of each sale. Try a smaller sell percentage.')


def _control_moments(finding: Finding) -> tuple[Offset, ...]:
    """Moments that both methods can run. If the token can be sold, at least one of them is a sale that works."""
    first = Offset(1, 1)
    if finding.kind is Kind.NEVER or finding.allows(first):
        return (first,)
    blocks = max(1, finding.blocks)
    return first, Offset(blocks, max(blocks, finding.seconds))


def _verdict(finding: Finding) -> Verdict:
    if finding == Finding(Kind.BLOCKS, blocks=1):
        return Verdict.NEXT_BLOCK
    return {Kind.NONE: Verdict.NO_WAIT, Kind.BLOCKS: Verdict.WAIT_BLOCKS, Kind.SECONDS: Verdict.WAIT_SECONDS,
            Kind.EITHER: Verdict.WAIT_EITHER, Kind.BOTH: Verdict.WAIT_BOTH,
            Kind.NEVER: Verdict.STILL_BLOCKED}[finding.kind]


def _describe(finding: Finding, tester: SaleTester) -> str:
    blocks = f'{finding.blocks:,} blocks'
    seconds = f'{finding.seconds:,} second' + ('' if finding.seconds == 1 else 's')
    about = f'about {duration(finding.wait(tester.interval) or 0)}'
    match _verdict(finding):
        case Verdict.NO_WAIT:
            return 'No waiting rule was found. It could be sold straight away, even in the same block.'
        case Verdict.NEXT_BLOCK:
            return 'It cannot be sold in the same block as the purchase. It can be sold from the next block.'
        case Verdict.WAIT_BLOCKS:
            return f'It can be sold {blocks} after buying ({about}).'
        case Verdict.WAIT_SECONDS:
            # For a short wait, the rounded version would only repeat the number of seconds.
            return f'It can be sold {seconds} after buying' + (f' ({about}).' if finding.seconds >= 120 else '.')
        case Verdict.WAIT_EITHER:
            return f'It can be sold after {blocks} or {seconds}, whichever comes first ({about}).'
        case Verdict.WAIT_BOTH:
            return f'It can be sold once both {blocks} and {seconds} have passed ({about}).'
        case _:
            return (f'It could not be sold at any moment tested, up to {duration(LADDER[-1])} later. This may be a '
                    f'trap. A rule that needs more than about {tester.max_blocks} blocks, or fresh outside data, '
                    'could look the same.')


def _combine(blank: Report, pools: Sequence[PoolResult]) -> Report:
    """Describe a token from the results of its pools, without hiding a problem in any of them."""
    report = replace(blank, pools=tuple(pools))
    for verdict in (Verdict.UNKNOWN, Verdict.BLOCKED_LATER):
        for pool in pools:
            if pool.verdict is verdict:
                return replace(report, verdict=verdict, detail=f'{pool.route.name}: {pool.detail}')
    sellable = [pool for pool in pools if pool.verdict in SELLABLE]
    blocked = [pool for pool in pools if pool.verdict is Verdict.STILL_BLOCKED]
    if not sellable:
        main = blocked[0] if blocked else pools[0]
        return replace(report, verdict=main.verdict, detail=main.detail)
    if blocked:
        return replace(report, verdict=Verdict.MIXED, detail=(
            f'It could be sold through {sellable[0].route.name}, but not through {blocked[0].route.name}.'))

    slowest = max(sellable, key=lambda pool: pool.wait_seconds or 0.0)
    warnings = [f'The test purchase failed through {pool.route.name}.' for pool in pools if pool not in sellable]
    if any((pool.verdict, pool.blocks, pool.seconds) != (slowest.verdict, slowest.blocks, slowest.seconds)
           for pool in sellable):
        warnings.append('The rule depends on the pool. This is the longest wait that was found.')
    return replace(report, verdict=slowest.verdict, detail=slowest.detail, blocks=slowest.blocks,
                   seconds=slowest.seconds, wait_seconds=slowest.wait_seconds,
                   cost=max(pool.cost or 0.0 for pool in sellable), warnings=tuple(warnings))


def _confirm(result: PoolResult, rpc: Rpc) -> PoolResult:
    recording = Recording.from_result(result)
    if result.verdict is Verdict.UNKNOWN or recording is None:
        return result
    try:
        repeat = replay(recording, rpc)
    except _UNCLEAR as exc:
        return replace(result, warnings=(*result.warnings, f'{rpc.host} could not confirm this result: {exc}'))
    if repeat.differences:
        return replace(result, verdict=Verdict.UNKNOWN,
                       detail=f'{rpc.host} gave a different result for {repeat.differences[0]}.')
    return replace(result, confirmation=Confirmation(repeat.host, repeat.client, repeat.tests))


def _moment(at: Offset) -> str:
    return f'{at.blocks:,} block{"" if at.blocks == 1 else "s"} and {duration(at.seconds)} after the purchase'


def _short(number: float) -> str:
    """At most one decimal place, without a trailing zero."""
    return f'{number:,.1f}'.removesuffix('.0')


__all__ = ['Replay', 'Settings', 'duration', 'measure', 'replay']
