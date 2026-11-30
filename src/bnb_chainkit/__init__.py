"""bnb_chainkit: measure when a BNB Smart Chain token can be sold after it is bought, on the chain's real clock.

Everything is simulated. Nothing is signed, deployed or sent, and no key or wallet is needed.

    from bnb_chainkit import RpcClient, measure

    report = measure('0x705148db41227c869e3d05a8745b299aafa1f799', RpcClient('https://bsc-rpc.publicnode.com'))
    print(report.verdict.value, report.detail)
    if report.can_sell(within=60) is not True:    # None means unknown, which is never safe
        print('Do not buy')

Developers can use the same clock with their own contracts:

    bnb_chainkit.experiment    run any calls, then any other calls an exact number of blocks and seconds later
    bnb_chainkit.simulator     eth_simulateV1, with proof of the block, clock and gas that were really used
    bnb_chainkit.doctor        check an endpoint and its simulation clock
"""
from ._version import __version__
from .doctor import EndpointCheck, check_endpoint
from .errors import (
    ChainkitError,
    Inconclusive,
    InputError,
    RpcError,
    SetupFailed,
    SimulationError,
    UnsupportedSetup,
)
from .measure import Replay, Settings, measure, replay
from .report import PoolResult, Recording, Report, Verdict, load_recordings
from .rpc import Rpc, RpcClient

__all__ = [
    'ChainkitError',
    'EndpointCheck',
    'Inconclusive',
    'InputError',
    'PoolResult',
    'Recording',
    'Replay',
    'Report',
    'Rpc',
    'RpcClient',
    'RpcError',
    'Settings',
    'SetupFailed',
    'SimulationError',
    'UnsupportedSetup',
    'Verdict',
    '__version__',
    'check_endpoint',
    'load_recordings',
    'measure',
    'replay',
]
