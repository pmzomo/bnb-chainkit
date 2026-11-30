"""Saved reports, the endpoint check, and the command line tool."""
import json
import subprocess
import sys

import pytest

import bnb_chainkit
from bnb_chainkit import cli
from bnb_chainkit.constants import DEFAULT_RPC, USDT, WBNB
from bnb_chainkit.doctor import MOMENTS, check_endpoint
from bnb_chainkit.errors import InputError, RpcError
from bnb_chainkit.measure import measure
from bnb_chainkit.report import SELLABLE, UNCLEAR, PoolResult, Recording, Report, Verdict, load_recordings

from .fake_chain import ONE, TOKEN, make_market, make_node


def wait_30(sale):
    return None if sale.seconds >= 30 else 'please wait'


@pytest.fixture(scope='module')
def report():
    """A report with a v3 pool and a v2 pool, confirmed by a second node."""
    nodes = []
    for name in ('node', 'second'):
        node = make_node(name)
        node.add_token(rule=wait_30)
        node.add_pool(3, USDT, TOKEN, 90_000 * ONE, fee=2500)
        node.add_pool(2, WBNB, TOKEN, 100 * ONE)
        nodes.append(node)
    return measure(TOKEN, nodes[0], confirm=nodes[1])


# Saved reports ---------------------------------------------------------------------------------------------------

def test_every_verdict_is_either_sellable_unclear_or_a_no():
    no = {Verdict.STILL_BLOCKED, Verdict.BUY_FAILED}
    assert SELLABLE | UNCLEAR | no == set(Verdict)
    assert not SELLABLE & UNCLEAR and not (SELLABLE | UNCLEAR) & no
    for verdict in Verdict:
        answer = Report(TOKEN, verdict, '', '', '', wait_seconds=1.0, cost=0.1).can_sell(within=5)
        assert answer is (True if verdict in SELLABLE else None if verdict in UNCLEAR else False)
    # A result without a wait or a cost is never a yes.
    assert Report(TOKEN, Verdict.NO_WAIT, '', '', '', cost=0.1).can_sell(within=5) is False
    assert Report(TOKEN, Verdict.NO_WAIT, '', '', '', wait_seconds=1.0).can_sell(within=5) is False


def test_a_saved_report_gives_the_same_recordings(report):
    assert len(report.pools) == 2
    assert load_recordings(report.to_json()) == report.recordings()


def test_saved_reports_are_complete(report):
    saved = json.loads(report.to_json())
    assert (saved['schema'], saved['chain_id'], saved['verdict']) == ('bnb-chainkit/report/1', 56, 'wait_seconds')
    assert saved['tool'] == f'bnb-chainkit {bnb_chainkit.__version__}'
    for pool in saved['pools']:
        assert pool['untrusted_token_message'] == 'please wait'
        assert isinstance(pool['trade']['spend'], str)    # large numbers are saved as text
        assert pool['confirmation']['tests'] == len(pool['evidence'])
        assert {item['sells'] for item in pool['evidence']} == {True, False}


def test_a_report_without_tests_can_be_saved_but_not_repeated():
    empty = PoolResult(route=measure(TOKEN, make_market()).pools[0].route, verdict=Verdict.UNKNOWN, detail='x')
    assert Recording.from_result(empty) is None
    saved = Report(TOKEN, Verdict.UNKNOWN, '', '', '', pools=(empty,)).to_json()
    assert json.loads(saved)['pools'][0]['base_block'] is None
    with pytest.raises(InputError, match='no sale tests'):
        load_recordings(saved)


@pytest.mark.parametrize('text', ['', 'text', '[]', '{}', 'null', '5', '{"schema": "bnb-chainkit/report/1"}',
                                  '[' * 100_000])
def test_files_that_are_not_reports_are_refused(text):
    with pytest.raises(InputError):
        load_recordings(text)


def at(*path, value):
    def change(saved):
        for key in path[:-1]:
            saved = saved[key]
        saved[path[-1]] = value
    return change


POOL, TRADE, ROUTE = ('pools', 0), ('pools', 0, 'trade'), ('pools', 0, 'route')


@pytest.mark.parametrize('change', [
    at('schema', value='other'),
    at('chain_id', value=1),
    at('token', value=USDT),                              # not the token at the end of the path
    at('token', value=None),
    at('pools', value=None),
    at('pools', value=[5]),
    at(*POOL, 'base_block', value=None),
    at(*POOL, 'base_block', 'number', value=-1),
    at(*POOL, 'base_block', 'number', value=True),
    at(*POOL, 'base_block', 'number', value=1.5),
    at(*POOL, 'base_block', 'timestamp', value=2 ** 53),
    at(*POOL, 'base_block', 'hash', value='0x12'),
    at(*POOL, 'base_block', 'hash', value=5),
    at(*POOL, 'evidence', value=[{'blocks': 0, 'seconds': 5, 'paid': '0'}]),
    at(*POOL, 'evidence', value=[{'blocks': 1, 'seconds': 5, 'paid': '-1'}]),
    at(*POOL, 'evidence', value=[{'blocks': 1, 'seconds': 5, 'paid': 7}]),
    at(*POOL, 'evidence', value=[{'blocks': 1, 'seconds': 5, 'paid': '9' * 78}]),
    at(*POOL, 'evidence', value=[{'blocks': 1, 'seconds': 5, 'paid': '1\n'}]),
    at(*POOL, 'evidence', value=[5]),
    at(*POOL, 'trade', value=None),
    at(*TRADE, 'trader', value='text'),
    at(*TRADE, 'recipient', value='0x' + '00' * 20),
    at(*TRADE, 'spend', value='0'),
    at(*TRADE, 'spend', value='1e18'),
    at(*TRADE, 'sold', value=str(10 ** 60)),              # more than was bought
    at(*TRADE, 'gas', value='3000000'),
    at(*TRADE, 'max_blocks', value=5),
    at(*TRADE, 'max_blocks', value=251),
    at(*TRADE, 'block_interval', value=0.0),
    at(*TRADE, 'block_interval', value=1),
    at(*TRADE, 'block_interval', value=float('nan')),
    at(*TRADE, 'block_interval', value=10 ** 400),
    at(*ROUTE, 'pancakeswap_version', value=4),
    at(*ROUTE, 'path', value=[WBNB]),
    at(*ROUTE, 'path', value=[USDT, TOKEN]),
    at(*ROUTE, 'path', value=[WBNB, USDT, USDT, TOKEN]),
    at(*ROUTE, 'path', value=5),
    at(*ROUTE, 'fees', value=[]),
    at(*ROUTE, 'fees', value=[0, 2500]),
    at(*ROUTE, 'fees', value=[500, 1_000_000]),
    at(*ROUTE, 'pool', value=None),
    at(*ROUTE, 'liquidity_usd', value=-5),
])
def test_changed_reports_are_refused(report, change):
    saved = json.loads(report.to_json())
    change(saved)
    with pytest.raises(InputError):
        load_recordings(json.dumps(saved))


# Endpoint check --------------------------------------------------------------------------------------------------

def test_a_good_endpoint():
    check = check_endpoint(make_node())
    assert check.usable and check.problems == () and check.warnings == ()
    assert (check.host, check.client) == ('https://node.test', 'node/v1')
    assert (check.block_interval, check.default_step, check.allows_same_timestamp) == (0.45, 12, False)
    assert check.exact_moments == len(MOMENTS) == 4


def test_an_endpoint_with_other_rules_is_described():
    node = make_node()
    node.allow_repeats, node.default_step, node.difficulty = True, 1, 0
    check = check_endpoint(node)
    assert check.usable and check.allows_same_timestamp and check.default_step == 1
    assert 'difficulty of 0' in check.warnings[0]


def test_an_endpoint_that_fails():
    node = make_node()
    node.errors['eth_simulateV1'] = RpcError('eth_simulateV1: not found', code=-32601)
    check = check_endpoint(node)
    assert not check.usable and check.problems == ('eth_simulateV1: not found',) and check.block_interval is None

    node = make_node()
    node.chain_id = 1
    assert 'chain 1' in check_endpoint(node).problems[0]

    node = make_node()
    node.hide_time = True
    assert 'instead of block' in check_endpoint(node).problems[0]


def test_only_the_timestamp_error_means_that_repeats_are_refused():
    node, original = make_node(), make_node().__class__.eth_simulateV1

    def fail_on_repeats(payload, reference):
        times = [block.get('blockOverrides', {}).get('time') for block in payload['blockStateCalls']]
        if len(times) == 2 and times[0] and times[0] == times[1]:
            raise RpcError('something else', code=-32000)
        return original(node, payload, reference)

    node.eth_simulateV1 = fail_on_repeats
    assert check_endpoint(node).problems == ('something else',)


@pytest.mark.parametrize('answer', [None, [], [1, 2]])
def test_an_endpoint_with_unreadable_answers(answer):
    node = make_node()
    node.tamper = lambda method, real: answer if method == 'eth_simulateV1' else real
    assert 'one result for each block' in check_endpoint(node).problems[0]


def test_a_transplant_that_does_not_work_is_a_problem():
    """A node that leaves out storage would make a transplanted contract forget when it was last used."""
    node = make_node()

    def forget(method, real):
        return {**real, 'accessList': []} if method == 'eth_createAccessList' else real

    node.tamper = forget
    check = check_endpoint(node)
    assert not check.usable and check.exact_moments == 0
    assert 'did not see the requested 1 blocks and 1 seconds' in check.problems[0]
    assert 'gave different results' in check.problems[-1]


# Command line ----------------------------------------------------------------------------------------------------

@pytest.fixture
def run(monkeypatch, capsys):
    """Run the tool against fake nodes. Returns the exit code, the output and the errors."""
    nodes = {}

    def start(*arguments, **by_url):
        nodes.update({f'https://{name}.test': node for name, node in by_url.items()})
        code = cli.main([str(item) for item in arguments])
        output = capsys.readouterr()
        return code, output.out, output.err

    monkeypatch.delenv(cli.RPC_VARIABLE, raising=False)
    monkeypatch.setattr(cli, 'RpcClient', lambda url: nodes[url])
    return start


def test_measure_prints_a_readable_result(run):
    code, out, _ = run('measure', TOKEN, '--rpc', 'https://a.test', '--confirm', 'https://b.test',
                       a=make_market(rule=wait_30, tax=1), b=make_market('second', rule=wait_30, tax=1))
    assert code == cli.YES
    assert out.isascii() and '—' not in out
    for text in ('Result     wait_seconds', 'can be sold 30 seconds after buying', 'Wait       30 seconds',
                 'Cost       2.', 'Node       https://node.test (node/v1)',
                 'Pool       PancakeSwap v2 (BNB > token), about $60,000',
                 'Token says "please wait" (text from the token, which cannot be trusted)',
                 'sale tests and 2 exact comparisons, from block 99,999,997',
                 'sale tests, by https://second.test (second/v1)'):
        assert text in out


def test_measure_exit_codes(run):
    def code(*extra, **market):
        return run('measure', TOKEN, '--rpc', 'https://a.test', *extra, a=make_market(**market))[0]

    assert code() == cli.YES == 0
    assert code('--max-wait', '29', rule=wait_30) == cli.NO
    assert code('--max-wait', '30', rule=wait_30) == cli.YES
    assert code('--max-cost', '5', tax=5) == cli.NO
    assert code(rule=lambda sale: None if sale.seconds >= 63_072_000 else 'locked') == cli.NO    # two years
    assert code(rule=lambda sale: 'never') == cli.NO
    assert code(rule=lambda sale: 'burn all gas') == cli.UNCLEAR == 3
    assert code('--gas', '1') == cli.BAD_INPUT == 2


def test_measure_shows_unclear_results_and_warnings(run):
    node = make_market(rule=lambda sale: 'Stale price' if sale.seconds > 3_600 else None)
    node.difficulty = 0
    code, out, _ = run('measure', TOKEN, '--rpc', 'https://a.test', a=node)
    assert code == cli.UNCLEAR and 'blocked_later' in out and 'Warning    This node shows' in out
    assert '1 exact comparison, from' in out

    empty = make_node()
    empty.add_token()
    code, out, _ = run('measure', TOKEN, '--rpc', 'https://a.test', a=empty)
    assert code == cli.UNCLEAR and 'No PancakeSwap' in out and 'Pool' not in out.replace('PancakeSwap', '')


def test_measure_can_save_json_for_replay(run, tmp_path):
    path = tmp_path / 'report.json'
    market = {'rule': wait_30}
    code, out, _ = run('measure', TOKEN, '--rpc', 'https://a.test', '--json', '--output', path,
                       '--spend', '0.05', '--sell-percent', '50', '--max-blocks', '100', '--max-pools', '1',
                       '--min-liquidity', '500', '--gas', '2000000', a=make_market(**market))
    assert code == cli.YES and json.loads(out) == json.loads(path.read_text())
    trade = json.loads(out)['pools'][0]['trade']
    assert (trade['spend'], trade['max_blocks'], trade['gas']) == (str(5 * 10 ** 16), 100, 2_000_000)
    assert int(trade['sold']) == int(trade['received']) // 2

    code, out, _ = run('replay', path, '--rpc', 'https://b.test', b=make_market('second', **market))
    assert code == cli.YES and 'Same       the purchase and all' in out and 'https://second.test' in out
    code, out, _ = run('replay', path, '--rpc', 'https://b.test', b=make_market('second'))
    assert code == cli.NO and 'Different  the sale' in out and 'Same' not in out

    old = make_market()
    old.head += 5_000
    code, out, err = run('replay', path, '--rpc', 'https://b.test', b=old)
    assert code == cli.UNCLEAR and out == '' and 'No clear answer' in err


def test_replay_refuses_bad_files(run, tmp_path, monkeypatch):
    path = tmp_path / 'report.json'
    assert run('replay', path)[0] == cli.BAD_INPUT
    path.write_bytes(b'\xff\xfe not a report')
    assert run('replay', path)[0] == cli.BAD_INPUT
    monkeypatch.setattr(cli, '_LARGEST_REPORT', 3)
    code, _, err = run('replay', path)
    assert code == cli.BAD_INPUT and 'too large' in err


def test_a_file_that_cannot_be_written_is_not_a_yes(run, tmp_path):
    code, _, err = run('measure', TOKEN, '--rpc', 'https://a.test', '--output', tmp_path, a=make_market())
    assert code == cli.UNCLEAR and err


def test_doctor(run):
    code, out, _ = run('doctor', '--rpc', 'https://a.test', a=make_node())
    assert code == cli.YES
    for text in ('every 0.45 seconds', '12 seconds for each simulated block', 'same timestamp are refused',
                 'Exact      4 of 4', 'Result     this endpoint can be used'):
        assert text in out

    other = make_node()
    other.allow_repeats, other.difficulty = True, 0
    out = run('doctor', '--rpc', 'https://a.test', a=other)[1]
    assert 'same timestamp are allowed' in out and 'Warning    Contracts see' in out

    broken = make_node()
    broken.chain_id = 1
    code, out, _ = run('doctor', '--rpc', 'https://a.test', a=broken)
    assert code == cli.NO and 'Problem    ' in out and 'cannot be used' in out and 'Exact' not in out


def test_the_endpoint_can_come_from_the_environment(monkeypatch, run):
    parse = lambda: cli._parser().parse_args(['doctor']).rpc    # noqa: E731
    assert parse() == DEFAULT_RPC
    monkeypatch.setenv(cli.RPC_VARIABLE, 'https://mine.test/key')
    assert parse() == 'https://mine.test/key'
    with pytest.raises(SystemExit):
        cli._parser().parse_args(['--help'])


def test_help_never_shows_the_endpoint(monkeypatch, capsys):
    monkeypatch.setenv(cli.RPC_VARIABLE, 'https://mine.test/secret-key')
    for arguments in (['--help'], ['measure', '--help'], ['replay', '--help'], ['doctor', '--help']):
        with pytest.raises(SystemExit) as caught:
            cli.main(arguments)
        assert caught.value.code == 0
        assert 'secret-key' not in capsys.readouterr().out


@pytest.mark.parametrize('arguments', [
    [], ['unknown'], ['measure'], ['measure', TOKEN, '--spend', 'lots'], ['measure', TOKEN, '--spend', '1e-19'],
    ['measure', TOKEN, '--spend', 'nan'], ['measure', TOKEN, '--spend', '1e999999'],
    ['measure', TOKEN, '--spend', '1' * 30], ['measure', TOKEN, '--max-wait=-1'],
    ['measure', TOKEN, '--max-cost', 'inf'], ['measure', TOKEN, '--max-blocks', '1.5'],
])
def test_bad_commands_are_refused(arguments, capsys):
    with pytest.raises(SystemExit) as caught:
        cli.main(arguments)
    assert caught.value.code == cli.BAD_INPUT
    capsys.readouterr()


def test_bad_values_are_refused(capsys):
    assert cli.main(['measure', TOKEN, '--rpc', 'ftp://node.test']) == cli.BAD_INPUT
    assert cli.main(['measure', 'nonsense', '--rpc', 'http://node.test']) == cli.BAD_INPUT
    assert capsys.readouterr().err.count('Error: ') == 2


def test_the_tool_runs_as_a_module():
    done = subprocess.run([sys.executable, '-m', 'bnb_chainkit.cli', '--version'], capture_output=True, text=True,
                          timeout=60, check=True)
    assert done.stdout.strip() == f'bnb-chainkit {bnb_chainkit.__version__}'


def test_every_public_name_exists():
    assert all(hasattr(bnb_chainkit, name) for name in bnb_chainkit.__all__)
