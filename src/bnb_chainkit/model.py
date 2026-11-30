"""Plain data types shared by the simulation modules."""
from dataclasses import dataclass
from typing import Any

from .abi import MAX_UINT256, address, hex_data, revert_reason
from .errors import InputError, SimulationError

# JSON-RPC state overrides: {address: {'balance': ..., 'code': ..., 'stateDiff': {...}}}
Overrides = dict[str, dict[str, Any]]

# A log without the fields that depend on the simulated transaction: (address, topics, data)
Log = tuple[str, tuple[str, ...], str]

DEFAULT_GAS = 3_000_000


@dataclass(frozen=True, slots=True)
class BaseBlock:
    """The real block that every simulation in one measurement starts from."""

    number: int
    timestamp: int
    hash: str


@dataclass(frozen=True, slots=True)
class Offset:
    """A moment after the setup block: this many blocks and this many seconds later.

    Offset(0, 0) means inside the setup block itself. On BNB Smart Chain, Offset(1, 0) is an ordinary case: more
    than half of all neighbouring blocks share the same timestamp.
    """

    blocks: int
    seconds: int

    def __post_init__(self) -> None:
        if self.blocks < 0 or self.seconds < 0:
            raise InputError('Blocks and seconds cannot be negative.')
        if self.blocks == 0 and self.seconds:
            raise InputError('Time cannot pass inside one block. Use at least 1 block.')


@dataclass(frozen=True, slots=True)
class Call:
    """One simulated transaction. Nothing is ever signed or sent."""

    sender: str
    to: str
    data: str = '0x'
    value: int = 0
    gas: int = DEFAULT_GAS
    gas_price: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(self, 'sender', address(self.sender))
        object.__setattr__(self, 'to', address(self.to))
        try:
            object.__setattr__(self, 'data', hex_data(self.data))
        except SimulationError as exc:
            raise InputError('Call data must be hex, such as 0x1a2b.') from exc
        if not 0 <= self.value <= MAX_UINT256 or not 0 <= self.gas_price <= MAX_UINT256:
            raise InputError('Value and gas price must fit in 256 bits and cannot be negative.')
        if self.gas < 21_000:
            raise InputError('A transaction needs at least 21,000 gas.')

    def rpc(self) -> dict[str, str]:
        return {'from': self.sender, 'to': self.to, 'data': self.data, 'value': hex(self.value),
                'gas': hex(self.gas), 'gasPrice': hex(self.gas_price)}


@dataclass(frozen=True, slots=True)
class CallResult:
    """What one simulated call did. `data` is the returned data, or the revert data when `ok` is False."""

    ok: bool
    data: str
    gas_used: int
    logs: tuple[Log, ...]
    out_of_gas: bool

    @property
    def reason(self) -> str:
        """Why the call failed, as reported by the contract (untrusted text)."""
        return '' if self.ok else revert_reason(self.data)
