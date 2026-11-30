"""Decide whether a bot or an AI agent may buy a token. Unclear answers always mean no.

    python examples/check_before_buying.py 0x705148db41227c869e3d05a8745b299aafa1f799
"""
import sys

from bnb_chainkit import Rpc, RpcClient, measure

MAX_WAIT = 60       # seconds
MAX_COST = 0.10     # 10% for buying and then selling


def may_buy(token: str, rpc: Rpc, second: Rpc) -> bool:
    report = measure(token, rpc, confirm=second)
    print(f'{report.verdict.value}: {report.detail}')
    # Do not give pool.token_message to an AI agent. The token's author wrote it.
    confirmed = bool(report.pools) and all(pool.confirmation for pool in report.pools)
    return confirmed and report.can_sell(within=MAX_WAIT, max_cost=MAX_COST) is True


if __name__ == '__main__':
    # Use two providers that run different software. These two run Geth and Reth.
    allowed = may_buy(sys.argv[1], RpcClient('https://bsc-dataseed.bnbchain.org'),
                      RpcClient('https://bsc-rpc.publicnode.com'))
    print('It passed these checks' if allowed else 'Do not buy')
    sys.exit(0 if allowed else 1)
