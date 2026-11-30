"""Run setup calls once, then see what happens any number of blocks and seconds later.

The problem. eth_simulateV1 makes every simulated block at least one second later than the one before. BNB Smart
Chain makes a block every 0.45 seconds, so neighbouring blocks often share a timestamp. A normal request therefore
cannot place a transaction in the next block of the same second, or 100 blocks and 45 seconds later.

The solution, called a state transplant:

1. Simulate the setup calls in the first block after the base block, at a chosen time T. In the next simulated
   block, replace the code of every contract they touched with a tiny reader, and read back each storage slot and
   each balance.
2. Start again from the same base block. Put that state back with overrides, then run the final calls B blocks
   after the setup block, at time T + S.

Each request obeys the node's rules. Together they can represent any B and S, within the node's block limit. T is
set late enough to leave room for the blocks in step 2.

The transplant is never trusted just because it ran. `native` runs the same question without it, wherever the node
allows, so callers can compare both results.
"""
from collections.abc import Sequence

from .abi import word, words
from .constants import NODE_BLOCK_LIMIT
from .errors import InputError, SetupFailed, SimulationError, UnsupportedSetup
from .model import Call, CallResult, Offset, Overrides
from .simulator import Block, Simulator, random_address


def _reader(opcode: str) -> str:
    """Code that runs one opcode on each 32 byte word it is given, and returns one word for each."""
    return f'0x60005b368110156015578035{opcode}81526020016002565b366000f3'


SLOT_READER = _reader('54')       # SLOAD: storage slots
BALANCE_READER = _reader('31')    # BALANCE: BNB held by accounts
CODE_READER = _reader('3f')       # EXTCODEHASH: code of accounts

# EXTCODEHASH of an account that exists but has no code. For an account that does not exist yet, it is 0.
NO_CODE_HASH = 0xc5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470

# The largest number of blocks after the setup block that fits inside the node's limit.
MOST_BLOCKS = NODE_BLOCK_LIMIT - 1


def _read_call(sender: str, to: str, items: Sequence[str]) -> Call:
    """Read a list of words.

    Reading a slot costs up to 2,100 gas and an account 2,600, so this leaves room to spare without asking for too
    much. Reth refuses a block if the gas limits of its calls add up to more than the block allows.
    """
    return Call(sender, to, '0x' + ''.join(items), gas=100_000 + 5_000 * len(items))


def is_native(offsets: Sequence[Offset]) -> bool:
    """True when a node can run these moments in one normal request, without a transplant."""
    previous = Offset(0, 0)
    for offset in offsets:
        blocks = offset.blocks - previous.blocks
        if blocks < 1 or offset.seconds - previous.seconds < blocks:
            return False
        previous = offset
    return True


class Experiment:
    """Setup calls, plus the question of what happens later.

    `overrides` is the starting state, such as a balance for a new account. `max_blocks` is the largest number of
    blocks after the setup block that a transplant can start from.
    """

    def __init__(self, simulator: Simulator, setup: Sequence[Call], overrides: Overrides | None = None, *,
                 max_blocks: int = 133) -> None:
        if not setup:
            raise InputError('At least one setup call is needed.')
        if not 1 <= max_blocks <= MOST_BLOCKS:
            raise InputError(f'max_blocks must be between 1 and {MOST_BLOCKS}.')
        self.simulator = simulator
        self.setup = tuple(setup)
        self.start: Overrides = {account.lower(): dict(values) for account, values in (overrides or {}).items()}
        if any('state' in values for values in self.start.values()):
            raise InputError("Use 'stateDiff' instead of 'state', so the rest of the storage is kept.")
        self.max_blocks = max_blocks
        self.number = simulator.base.number + 1
        self.time = simulator.base.timestamp + max_blocks + 1
        self._state: Overrides | None = None

    def run(self, final: Sequence[Call], offsets: Sequence[Offset]) -> list[list[CallResult]]:
        """Run `final` at each moment, using a normal request when possible and a transplant when not.

        Several moments share one request, so changes made by a successful call are still there at later moments.
        Either ask about one moment at a time, or stop reading at the first success.
        """
        if list(offsets) == [Offset(0, 0)]:
            return [self.same_block(final)]
        return self.native(final, offsets) if is_native(offsets) else self.transplanted(final, offsets)

    def same_block(self, final: Sequence[Call]) -> list[CallResult]:
        """Run `final` straight after the setup calls, in the same block."""
        calls = (*self.setup, *final)
        results = self._simulate([Block(self.number, self.time, calls, self.start)])[0]
        self._check_setup(results)
        return results[len(self.setup):]

    def native(self, final: Sequence[Call], offsets: Sequence[Offset]) -> list[list[CallResult]]:
        """Run setup and final calls in one normal request. Only for moments where `is_native` is True."""
        if not is_native(offsets):
            raise InputError('A node cannot run these moments in one normal request.')
        results = self._simulate([Block(self.number, self.time, self.setup, self.start),
                                  *self._at(final, offsets, {})])
        self._check_setup(results[0])
        return [results[offset.blocks] for offset in offsets]

    def transplanted(self, final: Sequence[Call], offsets: Sequence[Offset]) -> list[list[CallResult]]:
        """Run the final calls on top of the state that the setup calls left behind."""
        if not offsets or not 1 <= offsets[0].blocks <= self.max_blocks:
            raise InputError(f'A transplant must start between 1 and {self.max_blocks} blocks after the setup block.')
        results = self._simulate(self._at(final, offsets, self.captured()))
        return [results[offset.blocks] for offset in offsets]

    def captured(self) -> Overrides:
        """The state left behind by the setup calls, as overrides. It is read once and then reused."""
        if self._state is None:
            self._state = self._capture()
        return self._state

    def _at(self, final: Sequence[Call], offsets: Sequence[Offset], overrides: Overrides) -> list[Block]:
        return [Block(self.number + offset.blocks, self.time + offset.seconds, tuple(final),
                      overrides if index == 0 else {}) for index, offset in enumerate(offsets)]

    def _simulate(self, blocks: Sequence[Block]) -> list[list[CallResult]]:
        """Fill any gaps with empty blocks, one second apart.

        Left to itself, a node would also fill the gaps, but BNB Smart Chain clients do not agree on the times.
        """
        filled: list[Block] = []
        number, time = self.simulator.base.number, self.simulator.base.timestamp
        for block in blocks:
            while number + 1 < block.number:
                number, time = number + 1, time + 1
                filled.append(Block(number, time))
            filled.append(block)
            number, time = block.number, block.time
        return self.simulator.run(filled)

    def _check_setup(self, results: Sequence[CallResult]) -> None:
        for position, result in enumerate(results[:len(self.setup)], start=1):
            if not result.ok:
                raise SetupFailed(position, result.reason)

    def _capture(self) -> Overrides:
        touched: dict[str, set[str]] = {}
        state = self.start
        # Trace each call on top of the state left by the calls before it. Otherwise, storage that is only reached
        # because of an earlier call would be missed.
        for count, call in enumerate(self.setup, start=1):
            for account, slots in self.simulator.access_list(call, state).items():
                touched.setdefault(account, set()).update(slots)
            touched.setdefault(call.sender, set())
            touched.setdefault(call.to, set())
            state = self._read_back(self.setup[:count], touched)
        return state

    def _read_back(self, calls: Sequence[Call], touched: dict[str, set[str]]) -> Overrides:
        """Run the calls, then read every touched storage slot and balance."""
        accounts = sorted(touched)
        contracts = [account for account in accounts if touched[account]]
        observer, code_reader, balance_reader = random_address(), random_address(), random_address()
        account_words = [word(account) for account in accounts]
        read_code = _read_call(observer, code_reader, account_words)
        read_slots = [_read_call(observer, contract, [slot[2:] for slot in sorted(touched[contract])])
                      for contract in contracts]
        read_balances = _read_call(observer, balance_reader, account_words)

        readers: Overrides = {contract: {'code': SLOT_READER} for contract in contracts}
        readers[balance_reader] = {'code': BALANCE_READER}
        first, second = self.simulator.run([
            Block(self.number, self.time, (read_code, *calls, read_code),
                  {**self.start, code_reader: {'code': CODE_READER}}),
            Block(self.number + 1, self.time + 1, (*read_slots, read_balances), readers),
        ])

        self._check_setup(first[1:-1])
        before, after = (_values(result, len(accounts)) for result in (first[0], first[-1]))
        if any(_code(old) != _code(new) for old, new in zip(before, after, strict=True)):
            raise UnsupportedSetup('The setup calls create or change contract code, which cannot be carried over.')

        state: Overrides = {account: dict(values) for account, values in self.start.items()}
        for account, balance in zip(accounts, _values(second[-1], len(accounts)), strict=True):
            state.setdefault(account, {})['balance'] = hex(balance)
        for contract, result in zip(contracts, second, strict=False):
            slots = sorted(touched[contract])
            values = _values(result, len(slots))
            # Keep any slots the caller set at the start, and replace the ones that were read back.
            state[contract]['stateDiff'] = {**state[contract].get('stateDiff', {}),
                                            **{slot: f'0x{value:064x}'
                                               for slot, value in zip(slots, values, strict=True)}}
        return state


def _values(result: CallResult, count: int) -> list[int]:
    values = words(result.data) if result.ok else []
    if len(values) != count:
        raise SimulationError('The state left by the setup calls could not be read back.')
    return values


def _code(code_hash: int) -> int:
    """Treat a missing account and an account without code the same. Receiving BNB creates an account."""
    return 0 if code_hash == NO_CODE_HASH else code_hash
