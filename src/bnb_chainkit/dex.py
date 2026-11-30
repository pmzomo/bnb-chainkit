"""Find PancakeSwap v2 and v3 pools for a token, and build the calls that buy and sell through them.

Pool size is only used to choose which pools to test. Every result comes from a simulated trade, so a rough size is
enough. That matters most for v3, where a pool's balance says little about how much it can really trade.
"""
from collections.abc import Sequence
from dataclasses import dataclass

from .abi import MAX_UINT256, call_data, word, words
from .constants import (
    QUOTES,
    STABLES,
    SYMBOLS,
    USDT,
    V2_FACTORY,
    V2_ROUTER,
    V3_FACTORY,
    V3_FEES,
    V3_ROUTER,
    WBNB,
)
from .errors import SimulationError
from .model import Call
from .simulator import Block, Simulator, random_address, read_call

GET_PAIR = '0xe6a43905'      # getPair(address,address)
GET_POOL = '0x1698ee82'      # getPool(address,address,uint24)
BALANCE_OF = '0x70a08231'    # balanceOf(address)
APPROVE = '0x095ea7b3'       # approve(address,uint256)
TRANSFER = '0xa9059cbb'      # transfer(address,uint256)
V2_BUY = '0xb6f9de95'        # swapExactETHForTokensSupportingFeeOnTransferTokens(uint256,address[],address,uint256)
V2_SELL = '0x5c11d795'       # swapExactTokensForTokensSupportingFeeOnTransferTokens(
#                              uint256,uint256,address[],address,uint256)
V3_SWAP = '0xc04b8d59'       # exactInput((bytes,address,uint256,uint256,uint256))

# A pool used only to turn BNB into a stablecoin must be deep enough not to affect the price.
MINIMUM_HUB_USD = 10_000

_ONE = 10 ** 18


@dataclass(frozen=True, slots=True)
class Route:
    """A way to trade a token. `path` goes from WBNB to the token, and selling follows it backwards."""

    version: int                # PancakeSwap version: 2 or 3
    path: tuple[str, ...]
    fees: tuple[int, ...]       # v3 only: the fee of each step, in hundredths of a basis point
    pool: str                   # the pool that holds the token
    liquidity_usd: int          # rough value of the other token in that pool

    @property
    def router(self) -> str:
        return V2_ROUTER if self.version == 2 else V3_ROUTER

    @property
    def name(self) -> str:
        steps = ' > '.join(['BNB', *(SYMBOLS.get(token, 'other') for token in self.path[1:-1]), 'token'])
        if self.version == 2:
            return f'PancakeSwap v2 ({steps})'
        # A token can have several v3 pools, so the name includes the fee of the pool that holds the token.
        return f'PancakeSwap v3 at {self.fees[-1] / 10_000:g}% ({steps})'


@dataclass(frozen=True, slots=True)
class Terms:
    """The details shared by every transaction in a test."""

    trader: str
    deadline: int
    gas: int
    gas_price: int


def buy_call(route: Route, terms: Terms, spend: int) -> Call:
    """Buy the token with BNB. The trader receives the tokens."""
    if route.version == 2:
        data = call_data(V2_BUY, 0, 0x80, terms.trader, terms.deadline) + _address_list(route.path)
    else:
        data = _v3_swap(route.path, route.fees, terms.trader, terms.deadline, spend)
    return Call(terms.trader, route.router, data, value=spend, gas=terms.gas, gas_price=terms.gas_price)


def approve_call(route: Route, terms: Terms, token: str) -> Call:
    """Let the router move the trader's tokens."""
    return Call(terms.trader, token, call_data(APPROVE, route.router, MAX_UINT256), gas=terms.gas,
                gas_price=terms.gas_price)


def sell_call(route: Route, terms: Terms, recipient: str, amount: int) -> Call:
    """Sell the token for WBNB. A separate new address receives the WBNB, so its balance is the amount paid."""
    path, fees = route.path[::-1], route.fees[::-1]
    if route.version == 2:
        data = call_data(V2_SELL, amount, 0, 0xa0, recipient, terms.deadline) + _address_list(path)
    else:
        data = _v3_swap(path, fees, recipient, terms.deadline, amount)
    return Call(terms.trader, route.router, data, gas=terms.gas, gas_price=terms.gas_price)


def find_routes(simulator: Simulator, token: str, minimum_usd: int) -> list[Route]:
    """Routes whose pool holds at least `minimum_usd` of the other token, largest first."""
    reader = random_address()
    direct = _find_pools(simulator, reader, [(quote, token) for quote in QUOTES if quote != token])
    hubs = _find_pools(simulator, reader, [(WBNB, stable) for stable in STABLES])
    priced = next((pool for pool in hubs if pool.version == 2 and pool.other == USDT), None)
    if priced is None:
        raise SimulationError('The BNB price could not be read from PancakeSwap.')

    # How much of its first token each pool holds, plus the USDT side of the pool that gives the BNB price.
    balances = _read_values(simulator, [
        *(read_call(reader, pool.quote, BALANCE_OF, pool.address) for pool in (*direct, *hubs)),
        read_call(reader, USDT, BALANCE_OF, priced.address)])
    held = dict(zip((*direct, *hubs), balances, strict=False))
    if not held[priced] or not balances[-1]:
        raise SimulationError('The BNB price could not be read from PancakeSwap.')

    def value(pool: '_Pool') -> int:
        amount = held[pool]
        return (amount * balances[-1] // held[priced] if pool.quote == WBNB else amount) // _ONE

    def hub_for(pool: '_Pool') -> '_Pool | None':
        matches = [hub for hub in hubs if hub.other == pool.quote and hub.version == pool.version
                   and value(hub) >= MINIMUM_HUB_USD]
        return max(matches, key=value, default=None)

    routes = []
    for pool in direct:
        size = value(pool)
        if size < minimum_usd:
            continue
        fees = (pool.fee,) if pool.version == 3 else ()
        if pool.quote == WBNB:
            routes.append(Route(pool.version, (WBNB, token), fees, pool.address, size))
        elif hub := hub_for(pool):
            hub_fees = (hub.fee,) if hub.version == 3 else ()
            routes.append(Route(pool.version, (WBNB, pool.quote, token), hub_fees + fees, pool.address, size))
    return sorted(routes, key=lambda route: route.liquidity_usd, reverse=True)


@dataclass(frozen=True, slots=True)
class _Pool:
    version: int
    quote: str
    other: str
    fee: int
    address: str


def _find_pools(simulator: Simulator, reader: str, pairs: Sequence[tuple[str, str]]) -> list[_Pool]:
    """Look up the v2 pool and every v3 pool for each pair of tokens, in one request."""
    wanted: list[tuple[int, str, str, int]] = []
    calls: list[Call] = []
    for quote, other in pairs:
        wanted.append((2, quote, other, 0))
        calls.append(read_call(reader, V2_FACTORY, GET_PAIR, quote, other))
        for fee in V3_FEES:
            wanted.append((3, quote, other, fee))
            calls.append(read_call(reader, V3_FACTORY, GET_POOL, quote, other, fee))
    found = zip(wanted, _read_values(simulator, calls), strict=True)
    # A factory answers with the zero address when there is no pool.
    return [_Pool(version, quote, other, fee, f'0x{value:040x}')
            for (version, quote, other, fee), value in found if 0 < value < 2 ** 160]


def _read_values(simulator: Simulator, calls: Sequence[Call]) -> list[int]:
    """Run calls that each return one value, in one request."""
    block = Block(simulator.base.number + 1, simulator.base.timestamp + 1, tuple(calls))
    values = []
    for result in simulator.run([block])[0]:
        returned = words(result.data) if result.ok else []
        if len(returned) != 1:
            raise SimulationError('A PancakeSwap pool could not be read.')
        values.append(returned[0])
    return values


def _address_list(addresses: Sequence[str]) -> str:
    return word(len(addresses)) + ''.join(word(item) for item in addresses)


def _v3_swap(path: Sequence[str], fees: Sequence[int], recipient: str, deadline: int, amount: int) -> str:
    """exactInput, whose path packs each token (20 bytes) and fee (3 bytes) without padding."""
    packed = path[0][2:] + ''.join(f'{fee:06x}{token[2:]}' for fee, token in zip(fees, path[1:], strict=True))
    padded = packed.ljust(-(-len(packed) // 64) * 64, '0')
    return (call_data(V3_SWAP, 0x20, 0xa0, recipient, deadline, amount, 0) + word(len(packed) // 2) + padded)
