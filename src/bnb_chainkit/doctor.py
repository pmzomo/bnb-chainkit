"""Check whether an endpoint can be used for measurements, and how its simulation clock behaves."""
from dataclasses import dataclass
from typing import Any

from .abi import quantity, words
from .constants import CHAIN_ID
from .errors import RpcError, SimulationError
from .experiment import Experiment
from .model import BaseBlock, Call, Offset
from .node import block_interval, check_chain, client_name, finalized_block
from .rpc import Rpc
from .simulator import Simulator, random_address

# Returns how many blocks and seconds have passed since its last call, then saves the current block and time.
RECORDER_CODE = ('0x60005443036000526001544203602052'    # work out both differences
                 '4360005542600155'                      # save the current block number and time
                 '60406000f3')                           # return both differences

# Moments that happen on the real chain. A normal request cannot run the second, third or fourth.
MOMENTS = (Offset(1, 1), Offset(1, 0), Offset(3, 1), Offset(133, 60))

_TIMESTAMP_ERROR = -38021    # "block timestamps must be in order"


@dataclass(frozen=True, slots=True)
class EndpointCheck:
    """`problems` lists everything that stops measurements. If it is empty, the endpoint can be used."""

    host: str
    client: str
    problems: tuple[str, ...]
    warnings: tuple[str, ...] = ()
    block_interval: float | None = None             # seconds between real blocks
    default_step: int | None = None                 # seconds a simulated block adds when no time is given
    allows_same_timestamp: bool | None = None       # can two simulated blocks have the same time?
    exact_moments: int = 0                          # how many of MOMENTS a contract saw exactly

    @property
    def usable(self) -> bool:
        return not self.problems


def check_endpoint(rpc: Rpc) -> EndpointCheck:
    """Test everything a measurement needs. The test contract exists only inside the simulation."""
    client = 'unknown'
    try:
        check_chain(rpc)
        client = client_name(rpc)
        base = finalized_block(rpc)
        interval = block_interval(rpc, base)
        step = _default_step(rpc, base)
        same = _allows_same_timestamp(rpc, base)
        simulator = Simulator(rpc, base, CHAIN_ID)
        exact, problems = _try_moments(simulator)
    except (RpcError, SimulationError) as exc:
        return EndpointCheck(rpc.host, client, (str(exc),))
    warnings = []
    if 0 in simulator.difficulties:
        warnings.append('Contracts see a difficulty of 0, which never happens on the real chain. A contract could use '
                        'that to detect a simulation.')
    return EndpointCheck(rpc.host, client, tuple(problems), tuple(warnings), interval, step, same, exact)


def _default_step(rpc: Rpc, base: BaseBlock) -> int:
    """Seconds added by a simulated block when the request does not choose a time."""
    first, second = _raw(rpc, base, [{'calls': []}, {'calls': []}])
    return quantity(second.get('timestamp')) - quantity(first.get('timestamp'))


def _allows_same_timestamp(rpc: Rpc, base: BaseBlock) -> bool:
    time = {'time': hex(base.timestamp + 1)}
    try:
        _raw(rpc, base, [{'blockOverrides': time, 'calls': []}, {'blockOverrides': time, 'calls': []}])
    except RpcError as exc:
        if exc.code != _TIMESTAMP_ERROR:
            raise
        return False
    return True


def _try_moments(simulator: Simulator) -> tuple[int, list[str]]:
    """Run a contract that reports how much time it saw pass, and compare that with what was requested."""
    user, recorder = random_address(), random_address()
    call = Call(user, recorder, gas=200_000)
    experiment = Experiment(simulator, [call], {recorder: {'code': RECORDER_CODE}}, max_blocks=133)
    exact, problems = 0, []
    for at in MOMENTS:
        seen = words(experiment.transplanted([call], [at])[0][0].data)
        if seen == [at.blocks, at.seconds]:
            exact += 1
        else:
            problems.append(f'A contract did not see the requested {at.blocks} blocks and {at.seconds} seconds.')
    if experiment.native([call], [Offset(1, 1)]) != experiment.transplanted([call], [Offset(1, 1)]):
        problems.append('A normal simulation and a transplant gave different results.')
    return exact, problems


def _raw(rpc: Rpc, base: BaseBlock, blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A plain request, without the usual checks, because it tests what the node does by itself."""
    answer = rpc.call('eth_simulateV1', [{'blockStateCalls': blocks, 'validation': False}, {'blockHash': base.hash}])
    if not isinstance(answer, list) or len(answer) != len(blocks) or not all(isinstance(b, dict) for b in answer):
        raise SimulationError('eth_simulateV1 did not return one result for each block.')
    return answer
