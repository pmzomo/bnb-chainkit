"""Basic facts about an endpoint and its chain."""
from .abi import clean, quantity
from .constants import CHAIN_ID
from .errors import RpcError, SimulationError
from .model import BaseBlock
from .rpc import Rpc
from .simulator import block_hash

# About 2.5 hours. The network sometimes pauses for a few seconds. Over 1,000 blocks, one pause of 20 seconds was
# seen to change the average by almost 5%. Over this many blocks, the same pause changes it by about 0.3%.
_INTERVAL_BLOCKS = 20_000

# The usual gas price on BNB Smart Chain, 0.05 gwei, used if a node reports 0. A price of 0 would let a contract
# recognise a simulation.
_USUAL_GAS_PRICE = 50_000_000


def check_chain(rpc: Rpc) -> None:
    chain_id = quantity(rpc.call('eth_chainId', []))
    if chain_id != CHAIN_ID:
        raise SimulationError(f'This endpoint is for chain {chain_id}, not BNB Smart Chain mainnet ({CHAIN_ID}).')


def client_name(rpc: Rpc) -> str:
    """The software the node says it runs. This is only shown to people, and is never used for decisions."""
    try:
        return clean(rpc.call('web3_clientVersion', []), 60)
    except RpcError:
        return 'unknown'


def read_block(rpc: Rpc, method: str, block: str) -> BaseBlock:
    raw = rpc.call(method, [block, False])
    if not isinstance(raw, dict):
        raise SimulationError('The node does not have the requested block.')
    return BaseBlock(quantity(raw.get('number')), quantity(raw.get('timestamp')), block_hash(raw.get('hash')))


def finalized_block(rpc: Rpc) -> BaseBlock:
    """The newest block that can no longer be reversed. It is usually 1 to 3 seconds old."""
    return read_block(rpc, 'eth_getBlockByNumber', 'finalized')


def block_interval(rpc: Rpc, base: BaseBlock) -> float:
    """The average number of seconds between recent real blocks."""
    older = read_block(rpc, 'eth_getBlockByNumber', hex(max(base.number - _INTERVAL_BLOCKS, 0)))
    blocks = base.number - older.number
    interval = (base.timestamp - older.timestamp) / blocks if blocks > 0 else 0.0
    if not 0.05 <= interval <= 10:
        raise SimulationError('The time between blocks could not be measured.')
    return round(interval, 4)


def gas_price(rpc: Rpc) -> int:
    return quantity(rpc.call('eth_gasPrice', [])) or _USUAL_GAS_PRICE


def has_code(rpc: Rpc, account: str, base: BaseBlock) -> bool:
    code = rpc.call('eth_getCode', [account, {'blockHash': base.hash}])
    return isinstance(code, str) and code not in ('', '0x')
