"""Run simulated blocks with eth_simulateV1, and refuse any answer that did not use the requested world.

A well formed HTTP 200 does not prove that a node simulated what was asked. Public endpoints often spread requests
over servers that run different software and sit at different heights. So every answer has to prove, in the same
response, which world it used:

* Base block. Requests name the base block by hash. The first simulated block must name that hash as its parent,
  and each later block must name the one before it.
* Clock. Each block header must carry the requested number and time.
* What contracts saw. Every block that contains calls ends with a call to a small witness contract, added only
  inside the simulation. It returns the block number, time and chain id that the EVM really used.
* Gas. The witness also returns the gas it was given. A node with a gas cap can quietly give calls less gas than
  requested, which would make a working sale look blocked.

Helper contracts sit at new random addresses each time, so a contract under test cannot look for them.
"""
import secrets
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from .abi import address, call_data, hex_data, is_address, quantity, words
from .constants import NODE_BLOCK_LIMIT
from .errors import InputError, SimulationError, UnsupportedSetup
from .model import BaseBlock, Call, CallResult, Log, Overrides
from .rpc import Rpc

# Returns (gas left, block number, block time, difficulty, chain id), one 32 byte word each.
WITNESS_CODE = '0x5a600052' '43602052' '42604052' '44606052' '46608052' '60a06000f3'

# The witness uses 21,000 gas for the call itself, plus a little for its own instructions.
_WITNESS_OVERHEAD = 25_000


def random_address() -> str:
    """A new address that nobody has used. It does not need a private key, because nothing is ever signed."""
    return address('0x' + secrets.token_hex(20))


@dataclass(frozen=True, slots=True)
class Block:
    """One simulated block."""

    number: int
    time: int
    calls: tuple[Call, ...] = ()
    overrides: Overrides = field(default_factory=dict)


class Simulator:
    """Simulates blocks on top of one fixed base block, through one endpoint."""

    def __init__(self, rpc: Rpc, base: BaseBlock, chain_id: int, *, witness: str | None = None) -> None:
        self.rpc = rpc
        self.base = base
        self.chain_id = chain_id
        self.witness = witness or random_address()
        # Difficulty values seen by the witness. Real BNB Smart Chain blocks use 1 or 2, and never 0.
        self.difficulties: set[int] = set()

    @property
    def base_reference(self) -> dict[str, str]:
        return {'blockHash': self.base.hash}

    def run(self, blocks: Sequence[Block]) -> list[list[CallResult]]:
        """Simulate the blocks in one request. Returns the call results for each block, in order.

        Blocks must be consecutive, starting right after the base block, and each must be later than the last.
        """
        self._check_request(blocks)
        payload: list[dict[str, Any]] = []
        for index, block in enumerate(blocks):
            overrides = dict(block.overrides)
            if index == 0:
                overrides[self.witness] = {'code': WITNESS_CODE}
            calls = [call.rpc() for call in block.calls]
            if calls:
                calls.append({'to': self.witness, 'gas': hex(_most_gas(block))})
            entry: dict[str, Any] = {'blockOverrides': {'number': hex(block.number), 'time': hex(block.time)},
                                     'calls': calls}
            if overrides:
                entry['stateOverrides'] = overrides
            payload.append(entry)
        answer = self.rpc.call('eth_simulateV1',
                               [{'blockStateCalls': payload, 'validation': False}, self.base_reference])
        return self._read(blocks, answer)

    def access_list(self, call: Call, overrides: Overrides) -> dict[str, set[str]]:
        """The storage slots that a call reads or writes, by contract, when run on top of `overrides`."""
        answer = self.rpc.call('eth_createAccessList', [call.rpc(), self.base_reference, overrides])
        if not isinstance(answer, dict):
            raise SimulationError('eth_createAccessList returned an unexpected answer.')
        if answer.get('error'):
            raise UnsupportedSetup('A setup call fails while its storage use is being traced.')
        entries = answer.get('accessList')
        if not isinstance(entries, list):
            raise SimulationError('eth_createAccessList did not return an access list.')
        touched: dict[str, set[str]] = {}
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get('storageKeys'), list):
                raise SimulationError('eth_createAccessList returned an unreadable entry.')
            slots = {f'0x{quantity(slot):064x}' for slot in entry['storageKeys']}
            touched.setdefault(_account(entry.get('address')), set()).update(slots)
        return touched

    def _check_request(self, blocks: Sequence[Block]) -> None:
        if not blocks:
            raise InputError('There are no blocks to simulate.')
        if len(blocks) > NODE_BLOCK_LIMIT:
            raise InputError(f'A node simulates at most {NODE_BLOCK_LIMIT} blocks past the base block.')
        number, time = self.base.number, self.base.timestamp
        for block in blocks:
            if block.number != number + 1 or block.time <= time:
                raise InputError('Simulated blocks must be consecutive, and each must be later than the last.')
            number, time = block.number, block.time

    def _read(self, blocks: Sequence[Block], answer: Any) -> list[list[CallResult]]:
        if not isinstance(answer, list) or len(answer) != len(blocks):
            raise SimulationError('eth_simulateV1 did not return one result for each block.')
        results: list[list[CallResult]] = []
        parent = self.base.hash
        for block, raw in zip(blocks, answer, strict=True):
            if not isinstance(raw, dict):
                raise SimulationError('eth_simulateV1 returned an unreadable block.')
            if block_hash(raw.get('parentHash')) != parent:
                raise SimulationError('The node did not simulate on top of the requested block.')
            number, time = quantity(raw.get('number')), quantity(raw.get('timestamp'))
            if (number, time) != (block.number, block.time):
                raise SimulationError(f'The node used block {number} at time {time} instead of block '
                                      f'{block.number} at time {block.time}.')
            parent = block_hash(raw.get('hash'))
            outcomes = raw.get('calls')
            # A block with calls also holds one result for the witness.
            if not isinstance(outcomes, list) or len(outcomes) != len(block.calls) + bool(block.calls):
                raise SimulationError('eth_simulateV1 did not return one result for each call.')
            parsed = [_call_result(outcome, call.gas) for call, outcome in zip(block.calls, outcomes, strict=False)]
            if block.calls:
                self._check_witness(block, _call_result(outcomes[-1], _most_gas(block)))
            results.append(parsed)
        return results

    def _check_witness(self, block: Block, result: CallResult) -> None:
        seen = words(result.data) if result.ok else []
        if len(seen) != 5:
            raise SimulationError('The witness contract did not run, so the clock cannot be verified.')
        gas_left, number, time, difficulty, chain_id = seen
        if (number, time) != (block.number, block.time):
            raise SimulationError(f'Contracts saw block {number} at time {time} instead of block {block.number} '
                                  f'at time {block.time}.')
        if chain_id != self.chain_id:
            raise SimulationError(f'Contracts saw chain id {chain_id} instead of {self.chain_id}.')
        if gas_left < _most_gas(block) - _WITNESS_OVERHEAD:
            raise SimulationError('The node gave the calls less gas than requested, so a failure would prove '
                                  'nothing.')
        self.difficulties.add(difficulty)


def block_hash(value: object) -> str:
    data = hex_data(value)
    if len(data) != 66:
        raise SimulationError('The node returned an unreadable block hash.')
    return data


def _most_gas(block: Block) -> int:
    return max(call.gas for call in block.calls)


def _account(value: object) -> str:
    """An address reported by the node. It can be the zero address, which contracts sometimes touch."""
    if not isinstance(value, str) or not is_address(value):
        raise SimulationError('The node returned an unreadable address.')
    return value.lower()


def _call_result(raw: Any, gas: int) -> CallResult:
    if not isinstance(raw, dict) or raw.get('status') not in ('0x0', '0x1'):
        raise SimulationError('eth_simulateV1 returned an unreadable call result.')
    ok = raw['status'] == '0x1'
    gas_used = quantity(raw.get('gasUsed'))
    data = raw.get('returnData', '0x')
    error = raw.get('error')
    if not ok and isinstance(error, dict) and error.get('data'):
        data = error['data']    # some clients put revert data here and leave returnData empty
    logs = raw.get('logs') or []
    if not isinstance(logs, list):
        raise SimulationError('eth_simulateV1 returned unreadable logs.')
    # Calls that run out of gas, even deep inside, use almost their whole limit. So do invalid instructions.
    return CallResult(ok=ok, data=hex_data(data), gas_used=gas_used, logs=tuple(_log(log) for log in logs),
                      out_of_gas=not ok and gas_used * 100 >= gas * 95)


def _log(raw: Any) -> Log:
    if not isinstance(raw, dict) or not isinstance(raw.get('topics'), list):
        raise SimulationError('eth_simulateV1 returned an unreadable log.')
    return _account(raw.get('address')), tuple(hex_data(topic) for topic in raw['topics']), hex_data(raw.get('data'))


def read_call(sender: str, to: str, selector: str, *values: int | str, gas: int = 300_000) -> Call:
    """A simple call that only reads data."""
    return Call(sender=sender, to=to, data=call_data(selector, *values), gas=gas)
