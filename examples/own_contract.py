"""Test your own contract on the real clock.

    python examples/own_contract.py

The contract here refuses a second call within 5 seconds. It exists only in the simulation. For your own contract,
change its address, code and calls. If it is already on chain, leave out its code.
"""
from bnb_chainkit import Rpc, RpcClient
from bnb_chainkit.constants import CHAIN_ID
from bnb_chainkit.experiment import Experiment
from bnb_chainkit.model import Call, Offset
from bnb_chainkit.node import finalized_block
from bnb_chainkit.simulator import Simulator, random_address

# if (last != 0 && block.timestamp - last < 5) revert(); last = block.timestamp;
COOLDOWN_CODE = '0x600054801560125780420360059010601857' '5b4260005500' '5b60006000fd'

MOMENTS = (
    Offset(blocks=0, seconds=0),      # the same block
    Offset(blocks=1, seconds=0),      # the next block, in the same second
    Offset(blocks=1, seconds=1),      # the next block, in the next second
    Offset(blocks=10, seconds=4),     # 4.5 real seconds later
    Offset(blocks=12, seconds=5),     # 5.4 real seconds later
)


def try_moments(rpc: Rpc) -> dict[Offset, bool]:
    user, contract = random_address(), random_address()
    call = Call(sender=user, to=contract, gas=200_000)
    simulator = Simulator(rpc, finalized_block(rpc), CHAIN_ID)
    experiment = Experiment(simulator, [call], {contract: {'code': COOLDOWN_CODE}})
    return {moment: experiment.run([call], [moment])[0][0].ok for moment in MOMENTS}


if __name__ == '__main__':
    for moment, works in try_moments(RpcClient('https://bsc-dataseed.bnbchain.org')).items():
        print(f'{moment.blocks:>3} blocks and {moment.seconds} seconds later: {"works" if works else "refused"}')
