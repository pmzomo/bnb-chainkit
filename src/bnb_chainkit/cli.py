"""Command line tool.

    bnb-chainkit measure TOKEN     find out when a token can be sold after it is bought
    bnb-chainkit replay REPORT     repeat the tests in a saved report
    bnb-chainkit doctor            check whether an endpoint can be used

Exit codes are meant for scripts. 0 is the only code that means "yes":

    0    measure: it can be sold within --max-wait, and costs at most --max-cost
         replay: every test gave the same result        doctor: the endpoint can be used
    1    measure: it cannot       replay: something was different       doctor: the endpoint cannot be used
    2    the command or its input was not valid
    3    no clear answer. This never means that a token is safe
"""
import argparse
import os
import sys
from collections.abc import Sequence
from decimal import Decimal, InvalidOperation
from pathlib import Path

from ._version import __version__
from .constants import DEFAULT_RPC
from .doctor import MOMENTS, check_endpoint
from .errors import ChainkitError, InputError
from .measure import ONE_BNB, Settings, duration, measure, replay
from .report import PoolResult, Report, load_recordings
from .rpc import RpcClient

YES, NO, BAD_INPUT, UNCLEAR = 0, 1, 2, 3

RPC_VARIABLE = 'BNB_CHAINKIT_RPC'

_LARGEST_REPORT = 5_000_000    # bytes


def main(arguments: Sequence[str] | None = None) -> int:
    options = _parser().parse_args(arguments)
    try:
        result: int = options.run(options)
        return result
    except InputError as exc:
        print(f'Error: {exc}', file=sys.stderr)
        return BAD_INPUT
    except (ChainkitError, OSError) as exc:
        print(f'No clear answer: {exc}', file=sys.stderr)
        return UNCLEAR


def _measure(options: argparse.Namespace) -> int:
    settings = Settings(spend=options.spend, sell_percent=options.sell_percent, max_blocks=options.max_blocks,
                        gas=options.gas, minimum_liquidity_usd=options.min_liquidity, max_pools=options.max_pools)
    confirm = RpcClient(options.confirm) if options.confirm else None
    report = measure(options.token, RpcClient(options.rpc), confirm=confirm, settings=settings)
    if options.output:
        Path(options.output).write_text(report.to_json(), encoding='utf-8')
    print(report.to_json() if options.json else _describe(report), end='')
    answer = report.can_sell(within=options.max_wait, max_cost=options.max_cost / 100)
    return UNCLEAR if answer is None else YES if answer else NO


def _replay(options: argparse.Namespace) -> int:
    path = Path(options.report)
    if not path.is_file() or path.stat().st_size > _LARGEST_REPORT:
        raise InputError('The report was not found, or it is too large.')
    recordings = load_recordings(path.read_text(encoding='utf-8', errors='replace'))
    rpc = RpcClient(options.rpc)
    same = True
    for recording in recordings:
        result = replay(recording, rpc)
        print(f'Pool       {recording.trade.route.name}')
        print(f'Node       {result.host} ({result.client})')
        for difference in result.differences:
            print(f'Different  {difference}')
        if not result.differences:
            print(f'Same       the purchase and all {result.tests} sale tests')
        same = same and not result.differences
    return YES if same else NO


def _doctor(options: argparse.Namespace) -> int:
    check = check_endpoint(RpcClient(options.rpc))
    print(f'Node       {check.host} ({check.client})')
    if check.block_interval is not None:
        same = 'allowed' if check.allows_same_timestamp else 'refused'
        print(f'Real       one block every {check.block_interval} seconds')
        print(f'Default    {check.default_step} seconds for each simulated block')
        print(f'Repeats    two simulated blocks with the same timestamp are {same}')
        print(f'Exact      {check.exact_moments} of {len(MOMENTS)} test moments')
    for problem in check.problems:
        print(f'Problem    {problem}')
    for warning in check.warnings:
        print(f'Warning    {warning}')
    print('Result     ' + ('this endpoint can be used' if check.usable else 'this endpoint cannot be used'))
    return YES if check.usable else NO


def _describe(report: Report) -> str:
    lines = [f'Token      {report.token}', f'Result     {report.verdict.value}', f'           {report.detail}']
    if report.wait_seconds:
        lines.append(f'Wait       {duration(report.wait_seconds)}')
    if report.cost is not None:
        lines.append(f'Cost       {report.cost:.2%} for buying and then selling')
    lines += [f'Warning    {warning}' for warning in report.warnings]
    lines.append(f'Node       {report.host} ({report.client})')
    for pool in report.pools:
        lines += ['', *_describe_pool(pool)]
    return '\n'.join(lines) + '\n'


def _describe_pool(pool: PoolResult) -> list[str]:
    lines = [f'Pool       {pool.route.name}, about ${pool.route.liquidity_usd:,}',
             f'           {pool.verdict.value}: {pool.detail}']
    if pool.cost is not None:
        lines.append(f'Cost       {pool.cost:.2%} for buying and then selling')
    if pool.token_message:
        lines.append(f'Token says "{pool.token_message}" (text from the token, which cannot be trusted)')
    if pool.base is not None and pool.controls:
        comparisons = f'{len(pool.controls)} exact comparison' + ('' if len(pool.controls) == 1 else 's')
        lines.append(f'Checked    {len(pool.evidence)} sale tests and {comparisons}, from block {pool.base.number:,}')
    if pool.confirmation is not None:
        lines.append(f'Confirmed  all {pool.confirmation.tests} sale tests, by {pool.confirmation.host} '
                     f'({pool.confirmation.client})')
    return lines + [f'Warning    {warning}' for warning in pool.warnings]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='bnb-chainkit', formatter_class=argparse.RawDescriptionHelpFormatter,
        description='Measure when a BNB Smart Chain token can be sold after it is bought. Everything is simulated. '
                    'Nothing is signed or sent.',
        epilog=f'The endpoint comes from --rpc, then {RPC_VARIABLE}, then {DEFAULT_RPC}.\n'
               'Exit codes: 0 yes, 1 no, 2 bad input, 3 no clear answer (never means safe).')
    parser.add_argument('--version', action='version', version=f'bnb-chainkit {__version__}')
    commands = parser.add_subparsers(required=True, metavar='COMMAND')

    endpoint = argparse.ArgumentParser(add_help=False)
    endpoint.add_argument('--rpc', metavar='URL', default=os.environ.get(RPC_VARIABLE) or DEFAULT_RPC,
                          help='endpoint to use. A key inside the URL is never shown or saved.')

    defaults = Settings()
    command = commands.add_parser('measure', parents=[endpoint],
                                  help='find out when a token can be sold after it is bought')
    command.set_defaults(run=_measure)
    command.add_argument('token', help='token address')
    command.add_argument('--confirm', metavar='URL',
                         help='repeat every sale test on a second endpoint, ideally with different software')
    command.add_argument('--max-wait', type=_number, default=3600.0, metavar='SECONDS',
                         help='longest acceptable wait, for the exit code (default: 3600)')
    command.add_argument('--max-cost', type=_number, default=50.0, metavar='PERCENT',
                         help='highest acceptable cost of buying and then selling, for the exit code (default: 50)')
    command.add_argument('--spend', type=_bnb, default=defaults.spend, metavar='BNB',
                         help='size of the simulated purchase (default: 0.01)')
    command.add_argument('--sell-percent', type=int, default=defaults.sell_percent, metavar='PERCENT',
                         help='share of the tokens to sell (default: %(default)s)')
    command.add_argument('--max-blocks', type=int, default=defaults.max_blocks, metavar='BLOCKS',
                         help='most blocks to wait, at 0.45 seconds each (default: %(default)s, about 1 minute)')
    command.add_argument('--max-pools', type=int, default=defaults.max_pools, metavar='POOLS',
                         help='most pools to test, largest first (default: %(default)s)')
    command.add_argument('--min-liquidity', type=int, default=defaults.minimum_liquidity_usd, metavar='USD',
                         help='ignore pools smaller than this (default: %(default)s)')
    command.add_argument('--gas', type=int, default=defaults.gas, metavar='GAS',
                         help='gas limit for each trade (default: %(default)s)')
    command.add_argument('--json', action='store_true', help='print the full report as JSON')
    command.add_argument('--output', metavar='FILE', help='also save the full report as JSON, for replay')

    command = commands.add_parser('replay', parents=[endpoint], help='repeat the tests in a saved report')
    command.set_defaults(run=_replay)
    command.add_argument('report', help='report saved with: measure --output FILE')

    command = commands.add_parser('doctor', parents=[endpoint], help='check whether an endpoint can be used')
    command.set_defaults(run=_doctor)
    return parser


def _number(text: str) -> float:
    value = _decimal(text)
    if value < 0:
        raise argparse.ArgumentTypeError('it cannot be negative')
    return float(value)


def _bnb(text: str) -> int:
    """An exact amount of BNB, in wei."""
    wei = _decimal(text) * ONE_BNB
    if wei != wei.to_integral_value():
        raise argparse.ArgumentTypeError('BNB has at most 18 decimal places')
    return int(wei)


def _decimal(text: str) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation:
        value = Decimal('NaN')
    if not value.is_finite() or len(text) > 25 or abs(value.adjusted()) > 25:
        raise argparse.ArgumentTypeError('expected a number')
    return value


if __name__ == '__main__':
    sys.exit(main())
