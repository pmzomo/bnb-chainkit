"""Checks against public BNB Smart Chain nodes. Skipped unless BNB_CHAINKIT_LIVE=1 (CI also runs them weekly).

Tokens can change their rules, so each expected rule is read from the token's own contract when the test runs.
"""
import os

import pytest
from eth_hash.auto import keccak

from bnb_chainkit import RpcClient, Verdict, check_endpoint, measure
from bnb_chainkit.abi import call_data, words
from bnb_chainkit.constants import (
    QUOTES,
    USDT,
    V2_FACTORY,
    V2_ROUTER,
    V3_FACTORY,
    V3_FEES,
    V3_ROUTER,
    WBNB,
)

pytestmark = [pytest.mark.live,
              pytest.mark.skipif(os.environ.get('BNB_CHAINKIT_LIVE') != '1', reason='set BNB_CHAINKIT_LIVE=1 to run')]

GETH, RETH = 'https://bsc-dataseed.bnbchain.org', 'https://bsc-rpc.publicnode.com'
CAKE = '0x0e09fabb73bd3ade0a17ecc321fd13a19e81ce82'
ETH = '0x2170ed0880ac9a755fd29b2688956bd959f933f8'


def read(to, signature, *values):
    data = call_data('0x' + keccak(signature.encode()).hex()[:8], *values)
    [value] = words(RpcClient(GETH).call('eth_call', [{'to': to, 'data': data}, 'latest']))
    return value


@pytest.mark.parametrize('url', [GETH, RETH])
def test_both_kinds_of_node_can_be_used(url):
    check = check_endpoint(RpcClient(url))
    assert check.usable, check.problems
    assert check.exact_moments == 4 and 0.1 < check.block_interval < 1


def test_addresses_match_the_chain():
    for router, factory, wrapped in ((V2_ROUTER, V2_FACTORY, 'WETH()'), (V3_ROUTER, V3_FACTORY, 'WETH9()')):
        assert read(router, 'factory()') == int(factory, 16)
        assert read(router, wrapped) == int(WBNB, 16)
    assert all(read(token, 'decimals()') == 18 for token in QUOTES)
    assert all(read(V3_FACTORY, 'feeAmountTickSpacing(uint24)', fee) > 0 for fee in V3_FEES)
    assert read(V2_FACTORY, 'getPair(address,address)', WBNB, USDT) > 0


@pytest.mark.parametrize(('token', 'version'), [(CAKE, None), (ETH, 3)])
def test_ordinary_tokens_have_no_wait(token, version):
    report = measure(token, RpcClient(RETH), confirm=RpcClient(GETH))
    assert report.verdict is Verdict.NO_WAIT, report.detail
    assert 0 < report.cost < 0.03
    assert version is None or report.pools[0].route.version == version


@pytest.mark.parametrize(('token', 'getter'), [
    ('0x705148db41227c869e3d05a8745b299aafa1f799', 'COLDTIME()'),
    ('0xaf588a95b857c2259f57f810ac9402e52813fe38', 'coldTime()'),
])
@pytest.mark.parametrize(('first', 'second'), [(GETH, RETH), (RETH, GETH)])
def test_the_measured_wait_matches_the_contract(token, getter, first, second):
    report = measure(token, RpcClient(first), confirm=RpcClient(second))
    assert (report.verdict, report.seconds) == (Verdict.WAIT_SECONDS, read(token, getter)), report.detail
    assert all(pool.confirmation for pool in report.pools), report.pools[0].warnings
