"""Test real sales of one token through one route, at any moment after the purchase."""
from collections.abc import Sequence
from dataclasses import dataclass

from .abi import call_data, words
from .constants import WBNB
from .dex import BALANCE_OF, TRANSFER, Route, Terms, approve_call, buy_call, sell_call
from .errors import Inconclusive, SimulationError
from .experiment import Experiment
from .model import Call, CallResult, Offset
from .simulator import Block, Simulator, random_address, read_call


class PurchaseFailed(Exception):
    """The test purchase does not work, so there is nothing to sell.

    `reason` comes from a contract, so it is untrusted text. It is kept out of the message on purpose.
    """

    def __init__(self, message: str, reason: str = '') -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class Trade:
    """Everything needed to repeat the same test. All amounts are in the smallest unit (wei)."""

    token: str
    route: Route
    trader: str            # a new address for each measurement, so a token cannot recognise it
    recipient: str         # another new address, which receives the WBNB from the sale
    balance: int           # BNB the trader starts with
    spend: int             # BNB used to buy
    received: int          # tokens bought
    sold: int              # tokens sold
    gas: int
    gas_price: int
    deadline: int
    max_blocks: int
    interval: float        # seconds between real blocks

    @property
    def terms(self) -> Terms:
        return Terms(self.trader, self.deadline, self.gas, self.gas_price)

    def cost(self, paid: int) -> float:
        """The share of the money lost by buying and then selling, including pool fees and token taxes."""
        return round(1 - (paid * self.received) / (self.spend * self.sold), 6)


@dataclass(frozen=True, slots=True)
class Evidence:
    """The result of one simulated sale. `paid` is the WBNB received, and is 0 if the sale was blocked."""

    at: Offset
    paid: int

    @property
    def sells(self) -> bool:
        return self.paid > 0


def try_purchase(simulator: Simulator, trade: Trade) -> tuple[int, bool]:
    """Buy at two moments: straight away, and at the time used by every sale test.

    Returns the tokens received at the second moment, and whether both moments gave the same amount.
    """
    base = simulator.base
    soon = _purchase(simulator, trade, base.timestamp + 1)
    later = _purchase(simulator, trade, base.timestamp + trade.max_blocks + 1)
    if isinstance(soon, int) and isinstance(later, int):
        return later, soon == later
    if isinstance(soon, PurchaseFailed) and isinstance(later, PurchaseFailed):
        raise soon
    raise Inconclusive('The purchase works at one moment but not a little earlier or later.')


def _purchase(simulator: Simulator, trade: Trade, time: int) -> int | PurchaseFailed:
    """The number of tokens received, or why the purchase failed."""
    balance = read_call(trade.trader, trade.token, BALANCE_OF, trade.trader)
    block = Block(simulator.base.number + 1, time, (balance, buy_call(trade.route, trade.terms, trade.spend), balance),
                  {trade.trader: {'balance': hex(trade.balance)}})
    before, purchase, after = simulator.run([block])[0]
    if _amount(before):
        raise Inconclusive('The token says that a new, unused address already owns some of it.')
    _check_gas(purchase, trade)
    if not purchase.ok:
        return PurchaseFailed('The test purchase was refused.', purchase.reason)
    return _amount(after) or PurchaseFailed('The test purchase went through but delivered no tokens.')


class SaleTester:
    """Buys once, then tests sales at any moment afterwards. This is the `World` used to find the rule."""

    def __init__(self, simulator: Simulator, trade: Trade) -> None:
        self.trade = trade
        self.max_blocks = trade.max_blocks
        self.interval = trade.interval
        self.evidence: dict[Offset, Evidence] = {}
        self.token_message = ''
        setup = (buy_call(trade.route, trade.terms, trade.spend), approve_call(trade.route, trade.terms, trade.token))
        self.experiment = Experiment(simulator, setup, {trade.trader: {'balance': hex(trade.balance)}},
                                     max_blocks=trade.max_blocks)
        self._sell = sell_call(trade.route, trade.terms, trade.recipient, trade.sold)
        self._paid = read_call(random_address(), WBNB, BALANCE_OF, trade.recipient)
        self._direct = Call(trade.trader, trade.token, call_data(TRANSFER, trade.route.pool, trade.sold),
                            gas=trade.gas, gas_price=trade.gas_price)

    def probe(self, at: Offset) -> Evidence:
        """Test one sale at one moment. Each moment is only tested once."""
        if at not in self.evidence:
            sale, paid, direct = self.experiment.run(self._calls(), [at])[0]
            self.evidence[at] = Evidence(at, self._result(sale, paid))
            # Routers replace the token's own message with their own. Moving the same tokens straight to the pool
            # shows what the token says. This only adds an explanation, and never changes a result.
            if not sale.ok and not direct.ok and not self.token_message:
                self.token_message = direct.reason
        return self.evidence[at]

    def sells(self, at: Offset) -> bool:
        return self.probe(at).sells

    def first_sale(self, at: Sequence[Offset]) -> int | None:
        for position, (sale, paid) in enumerate(self.experiment.run((self._sell, self._paid), at)):
            if self._result(sale, paid):
                return position
        return None

    def control(self, at: Offset) -> bool:
        """Compare a normal request with a transplant at a moment that both can run.

        Every result must match exactly, including the returned data, the logs and the gas used.
        """
        calls = self._calls()
        return self.experiment.native(calls, [at]) == self.experiment.transplanted(calls, [at])

    def sells_amount(self, amount: int, at: Offset) -> bool:
        """Test a sale of a different size. It is not kept as evidence."""
        sell = sell_call(self.trade.route, self.trade.terms, self.trade.recipient, amount)
        sale, paid = self.experiment.run((sell, self._paid), [at])[0]
        return self._result(sale, paid) > 0

    def _calls(self) -> tuple[Call, ...]:
        return self._sell, self._paid, self._direct

    def _result(self, sale: CallResult, paid: CallResult) -> int:
        """The WBNB paid by a sale, or 0 if it was blocked."""
        _check_gas(sale, self.trade)
        if not sale.ok:
            return 0
        amount = _amount(paid)
        if not amount:
            raise Inconclusive('The sale went through but paid nothing.')
        return amount


def _check_gas(result: CallResult, trade: Trade) -> None:
    if result.out_of_gas:
        raise Inconclusive(f'A trade used almost all of its {trade.gas:,} gas, so it may have run out. This can also '
                           'be a trap. Try a higher gas limit.')


def _amount(result: CallResult) -> int:
    values = words(result.data) if result.ok else []
    if len(values) != 1:
        raise SimulationError('A token balance could not be read.')
    return values[0]
