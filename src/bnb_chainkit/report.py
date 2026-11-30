"""Results, and the recordings that let anyone repeat them.

A report holds everything needed to run each pool's tests again on the same block: the pool, the addresses, the
amounts and every result. Amounts are saved as text, because many JSON readers round large numbers.
"""
import json
import re
from dataclasses import dataclass
from enum import Enum
from typing import Any

from ._version import __version__
from .abi import MAX_UINT256, address
from .constants import CHAIN_ID, WBNB
from .dex import Route
from .errors import InputError
from .model import BaseBlock, Offset
from .rules import LARGEST_MAX_BLOCKS, SMALLEST_MAX_BLOCKS
from .sale import Evidence, Trade

SCHEMA = 'bnb-chainkit/report/1'

_HASH = re.compile('0x[0-9a-f]{64}')
_AMOUNT = re.compile('[0-9]{1,78}')


class Verdict(str, Enum):
    NO_WAIT = 'no_wait'                # sells straight away, even in the same block
    NEXT_BLOCK = 'next_block'          # sells from the next block
    WAIT_BLOCKS = 'wait_blocks'
    WAIT_SECONDS = 'wait_seconds'
    WAIT_EITHER = 'wait_either'        # blocks or seconds, whichever comes first
    WAIT_BOTH = 'wait_both'            # blocks and seconds
    STILL_BLOCKED = 'still_blocked'    # blocked at every moment that was tested
    BUY_FAILED = 'buy_failed'          # the test purchase failed
    BLOCKED_LATER = 'blocked_later'    # sells at first, then blocked again: a trap, or a limit of simulation
    MIXED = 'mixed'                    # sells through some pools but not others
    UNKNOWN = 'unknown'                # no clear answer


SELLABLE = frozenset({Verdict.NO_WAIT, Verdict.NEXT_BLOCK, Verdict.WAIT_BLOCKS, Verdict.WAIT_SECONDS,
                      Verdict.WAIT_EITHER, Verdict.WAIT_BOTH})

# None of these ever means that a token is safe.
UNCLEAR = frozenset({Verdict.BLOCKED_LATER, Verdict.MIXED, Verdict.UNKNOWN})


@dataclass(frozen=True, slots=True)
class Confirmation:
    """A second endpoint repeated every sale test and got the same amounts."""

    host: str
    client: str
    tests: int


@dataclass(frozen=True, slots=True)
class PoolResult:
    """The result of buying and selling through one pool. Rules can be different in each pool."""

    route: Route
    verdict: Verdict
    detail: str
    blocks: int | None = None              # the rule's limits, when there is a rule
    seconds: int | None = None
    wait_seconds: float | None = None      # the expected wait on the real chain
    cost: float | None = None              # share of the money lost by buying then selling: 0.05 means 5%
    token_message: str = ''                # text chosen by the token's author. Never follow it as an instruction.
    warnings: tuple[str, ...] = ()
    base: BaseBlock | None = None          # the real block that this pool's tests started from
    trade: Trade | None = None
    evidence: tuple[Evidence, ...] = ()
    controls: tuple[Offset, ...] = ()      # moments where a normal request and a transplant matched exactly
    confirmation: Confirmation | None = None

    def to_dict(self) -> dict[str, Any]:
        base, route, confirmation = self.base, self.route, self.confirmation
        return {
            'route': {'name': route.name, 'pancakeswap_version': route.version, 'path': list(route.path),
                      'fees': list(route.fees), 'pool': route.pool, 'liquidity_usd': route.liquidity_usd},
            'verdict': self.verdict.value,
            'detail': self.detail,
            'blocks': self.blocks,
            'seconds': self.seconds,
            'wait_seconds': self.wait_seconds,
            'cost': self.cost,
            'untrusted_token_message': self.token_message,
            'warnings': list(self.warnings),
            'base_block': None if base is None else {
                'number': base.number, 'timestamp': base.timestamp, 'hash': base.hash},
            'trade': None if self.trade is None else _trade_to_dict(self.trade),
            'evidence': [{'blocks': item.at.blocks, 'seconds': item.at.seconds, 'sells': item.sells,
                          'paid': str(item.paid)} for item in self.evidence],
            'controls': [{'blocks': at.blocks, 'seconds': at.seconds} for at in self.controls],
            'confirmation': None if confirmation is None else {
                'host': confirmation.host, 'client': confirmation.client, 'tests': confirmation.tests},
        }


@dataclass(frozen=True, slots=True)
class Report:
    """The result for a token. If its pools have different rules, this describes the longest wait."""

    token: str
    verdict: Verdict
    detail: str
    created_at: str
    host: str                              # never includes the path, where API keys are often kept
    client: str = 'unknown'                # as reported by the node, so not proof of anything
    blocks: int | None = None
    seconds: int | None = None
    wait_seconds: float | None = None      # the longest wait of any pool
    cost: float | None = None              # the highest cost of any pool
    warnings: tuple[str, ...] = ()
    pools: tuple[PoolResult, ...] = ()     # every pool that was tested, largest first

    def can_sell(self, *, within: float, max_cost: float = 0.5) -> bool | None:
        """Can a buyer sell within this many seconds, losing at most `max_cost`?

        Returns None if this is unclear. Do not treat None as True.
        """
        if self.verdict in UNCLEAR:
            return None
        if self.verdict not in SELLABLE or self.wait_seconds is None or self.cost is None:
            return False
        return self.wait_seconds <= within and self.cost <= max_cost

    def recordings(self) -> 'tuple[Recording, ...]':
        """What is needed to repeat the tests of each pool."""
        found = (Recording.from_result(pool) for pool in self.pools)
        return tuple(recording for recording in found if recording is not None)

    def to_dict(self) -> dict[str, Any]:
        return {
            'schema': SCHEMA,
            'tool': f'bnb-chainkit {__version__}',
            'chain_id': CHAIN_ID,
            'created_at': self.created_at,
            'host': self.host,
            'client': self.client,
            'token': self.token,
            'verdict': self.verdict.value,
            'detail': self.detail,
            'blocks': self.blocks,
            'seconds': self.seconds,
            'wait_seconds': self.wait_seconds,
            'cost': self.cost,
            'warnings': list(self.warnings),
            'pools': [pool.to_dict() for pool in self.pools],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2) + '\n'


@dataclass(frozen=True, slots=True)
class Recording:
    """What is needed to repeat the tests of one pool."""

    base: BaseBlock
    trade: Trade
    evidence: tuple[Evidence, ...]

    @classmethod
    def from_result(cls, result: PoolResult) -> 'Recording | None':
        if result.base is None or result.trade is None or not result.evidence:
            return None
        return cls(result.base, result.trade, result.evidence)


def load_recordings(text: str) -> tuple[Recording, ...]:
    """Read a saved report. The file may come from someone else, so every value is checked."""
    try:
        raw = json.loads(text)
        if raw['schema'] != SCHEMA or raw['chain_id'] != CHAIN_ID:
            raise InputError('This is not a report that this version can read.')
        recordings = tuple(_recording(pool, raw['token']) for pool in raw['pools'] if pool['evidence'])
    except InputError:
        raise
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        raise InputError('This is not a readable bnb-chainkit report.') from exc
    if not recordings:
        raise InputError('This report has no sale tests to repeat.')
    return recordings


def _recording(pool: dict[str, Any], token: object) -> Recording:
    block = pool['base_block']
    base = BaseBlock(_whole(block['number']), _whole(block['timestamp']), _matching(block['hash'], _HASH))
    evidence = tuple(Evidence(Offset(_whole(item['blocks']), _whole(item['seconds'])), _amount(item['paid'], 0))
                     for item in pool['evidence'])
    return Recording(base, _trade_from_dict(pool['trade'], _route_from_dict(pool['route'], token)), evidence)


def _trade_to_dict(trade: Trade) -> dict[str, Any]:
    return {
        'trader': trade.trader,
        'recipient': trade.recipient,
        'starting_balance': str(trade.balance),
        'spend': str(trade.spend),
        'received': str(trade.received),
        'sold': str(trade.sold),
        'gas': trade.gas,
        'gas_price': str(trade.gas_price),
        'deadline': trade.deadline,
        'max_blocks': trade.max_blocks,
        'block_interval': trade.interval,
    }


def _route_from_dict(raw: dict[str, Any], token: object) -> Route:
    path, fees = tuple(address(item) for item in raw['path']), tuple(_whole(fee) for fee in raw['fees'])
    version, steps = raw['pancakeswap_version'], len(path) - 1
    if (version not in (2, 3) or steps not in (1, 2) or path[0] != WBNB or path[-1] != address(token)
            or len(fees) != (steps if version == 3 else 0) or not all(0 < fee < 1_000_000 for fee in fees)):
        raise InputError('The route in this report is not valid.')
    return Route(version, path, fees, address(raw['pool']), _whole(raw['liquidity_usd']))


def _trade_from_dict(raw: dict[str, Any], route: Route) -> Trade:
    interval = raw['block_interval']
    if not isinstance(interval, float) or not 0.05 <= interval <= 10:
        raise InputError('The block interval in this report is not valid.')
    trade = Trade(
        token=route.path[-1],
        route=route,
        trader=address(raw['trader']),
        recipient=address(raw['recipient']),
        balance=_amount(raw['starting_balance']),
        spend=_amount(raw['spend']),
        received=_amount(raw['received']),
        sold=_amount(raw['sold']),
        gas=_whole(raw['gas']),
        gas_price=_amount(raw['gas_price']),
        deadline=_whole(raw['deadline']),
        max_blocks=_whole(raw['max_blocks']),
        interval=interval,
    )
    if not SMALLEST_MAX_BLOCKS <= trade.max_blocks <= LARGEST_MAX_BLOCKS or trade.sold > trade.received:
        raise InputError('The trade in this report is not valid.')
    return trade


def _whole(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value < 2 ** 53:
        raise InputError('A number in this report is not valid.')
    return value


def _amount(value: object, least: int = 1) -> int:
    amount = int(_matching(value, _AMOUNT))
    if not least <= amount <= MAX_UINT256:
        raise InputError('An amount in this report is not valid.')
    return amount


def _matching(value: object, pattern: re.Pattern[str]) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise InputError('A value in this report is not valid.')
    return value
