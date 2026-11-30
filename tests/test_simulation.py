"""The simulator and the state transplant, including nodes that give wrong or dishonest answers."""
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from bnb_chainkit.abi import words
from bnb_chainkit.doctor import RECORDER_CODE
from bnb_chainkit.errors import InputError, RpcError, SetupFailed, SimulationError, UnsupportedSetup
from bnb_chainkit.experiment import MOST_BLOCKS, Experiment, is_native
from bnb_chainkit.model import Call, Offset
from bnb_chainkit.node import finalized_block
from bnb_chainkit.simulator import WITNESS_CODE, Block, Simulator, random_address

from .fake_chain import ONE, Account, Contract, FakeNode, as_address, encode, failure, selector, slot

USER, TARGET = '0x' + 'a1' * 20, '0x' + 'b2' * 20
CALL = Call(USER, TARGET, gas=200_000)


def simulator(node):
    return Simulator(node, finalized_block(node), 56)


def one_block(sim, *calls, **options):
    return sim.run([Block(sim.base.number + 1, sim.base.timestamp + 1, calls, **options)])


class Echo(Contract):
    def run(self, context):
        context.log('Echo(uint256)', context.sender, amount=5)
        return encode(7)


def echo_node():
    node = FakeNode()
    node.state[TARGET] = Account(code=Echo())
    return node


# Simulator -------------------------------------------------------------------------------------------------------

def test_results_are_returned_without_the_witness():
    sim = simulator(echo_node())
    [[result]] = one_block(sim, CALL)
    assert result.ok and words(result.data) == [7] and result.gas_used > 21_000 and not result.out_of_gas
    [(address, topics, data)] = result.logs
    assert address == TARGET and len(topics) == 2 and words(data) == [5]
    assert sim.difficulties == {2}


def test_the_witness_runs_only_where_there_are_calls():
    node = echo_node()
    sim, sent = simulator(node), []
    original = node.eth_simulateV1
    node.eth_simulateV1 = lambda payload, reference: sent.append(payload) or original(payload, reference)
    number, time = sim.base.number, sim.base.timestamp
    results = sim.run([Block(number + 1, time + 1), Block(number + 2, time + 2, (CALL, CALL))])
    assert [len(block) for block in results] == [0, 2]
    first, second = sent[0]['blockStateCalls']
    assert first['calls'] == [] and first['stateOverrides'] == {sim.witness: {'code': WITNESS_CODE}}
    assert len(second['calls']) == 3 and 'stateOverrides' not in second


def test_helper_addresses_are_new_every_time():
    node = echo_node()
    assert simulator(node).witness != simulator(node).witness
    assert random_address() != random_address()


@pytest.mark.parametrize('steps', [[], [(2, 2)], [(1, 0)], [(1, 5), (2, 5)], [(1, 1), (3, 3)], [(1, 5), (2, 4)],
                                   [(step, step) for step in range(1, 258)]])
def test_impossible_requests_are_never_sent(steps):
    node = echo_node()
    sim = simulator(node)
    with pytest.raises(InputError):
        sim.run([Block(sim.base.number + number, sim.base.timestamp + time) for number, time in steps])
    assert 'eth_simulateV1' not in node.requests


def test_the_largest_request_works():
    sim = simulator(echo_node())
    assert len(sim.run([Block(sim.base.number + step, sim.base.timestamp + step) for step in range(1, 257)])) == 256


@pytest.mark.parametrize(('option', 'value', 'problem'), [
    ('ignore_time', True, 'The node used block'),            # runs the default clock, and says so
    ('hide_time', True, 'Contracts saw block'),              # runs the default clock, but reports ours
    ('gas_budget', 300_000, 'less gas than requested'),      # quietly gives less gas
])
def test_a_node_that_does_something_else_is_refused(option, value, problem):
    node = echo_node()
    sim = simulator(node)
    setattr(node, option, value)
    with pytest.raises(SimulationError, match=problem):
        one_block(sim, *[CALL] * 10)


def test_a_different_chain_is_refused():
    node = echo_node()
    sim = simulator(node)
    node.chain_id = 1
    with pytest.raises(SimulationError, match='chain id 1 instead of 56'):
        one_block(sim, CALL)


def test_a_node_without_the_block_is_an_error_and_not_an_answer():
    node = echo_node()
    sim = simulator(node)
    node.head += 5_000
    with pytest.raises(RpcError, match='historical state'):
        one_block(sim, CALL)


def change(**values):
    return lambda answer: answer[0].update(values)


def change_call(position=0, **values):
    return lambda answer: answer[0]['calls'][position].update(values)


@pytest.mark.parametrize('damage', [
    change(parentHash='0x' + '11' * 32),
    change(parentHash=None),
    change(parentHash='0x1234'),
    change(hash='nonsense'),
    change(number='0x1'),
    change(number=None),
    change(timestamp='0x1'),
    change(calls=None),
    change(calls=[]),
    lambda answer: answer.append(answer[0]),
    lambda answer: answer.clear(),
    lambda answer: answer.__setitem__(0, 'text'),
    lambda answer: answer[0]['calls'].pop(),
    lambda answer: answer[0]['calls'].__setitem__(0, None),
    change_call(status='0x2'),
    change_call(status=None),
    change_call(gasUsed=None),
    change_call(returnData='oops'),
    change_call(logs='oops'),
    change_call(logs=['oops']),
    change_call(logs=[{'address': TARGET, 'topics': None, 'data': '0x'}]),
    change_call(logs=[{'address': 'oops', 'topics': [], 'data': '0x'}]),
    change_call(logs=[{'address': TARGET, 'topics': [5], 'data': '0x'}]),
    change_call(logs=[{'address': TARGET, 'topics': [], 'data': None}]),
    change_call(-1, status='0x0'),
    change_call(-1, returnData='0x'),
    change_call(-1, returnData='0x1234'),
])
def test_damaged_answers_are_refused(damage):
    node = echo_node()
    sim = simulator(node)
    node.tamper = lambda method, answer: (damage(answer) and None) or answer
    with pytest.raises(SimulationError):
        one_block(sim, CALL)


@pytest.mark.parametrize('answer', [None, {}, 'text', 5])
def test_unexpected_answers_are_refused(answer):
    node = echo_node()
    sim = simulator(node)
    node.tamper = lambda method, _: answer
    with pytest.raises(SimulationError):
        one_block(sim, CALL)


def test_each_block_must_follow_the_one_before():
    node = echo_node()
    sim = simulator(node)
    node.tamper = lambda method, answer: answer[1].update(parentHash='0x' + '22' * 32) or answer
    with pytest.raises(SimulationError, match='on top of'):
        sim.run([Block(sim.base.number + step, sim.base.timestamp + step) for step in (1, 2)])


def test_missing_logs_mean_no_logs():
    node = echo_node()
    sim = simulator(node)
    node.tamper = lambda method, answer: answer[0]['calls'][0].pop('logs') and answer
    assert one_block(sim, CALL)[0][0].logs == ()


class Refuses(Contract):
    def run(self, context):
        raise failure('no thanks')


@pytest.mark.parametrize('data_in_return', [False, True])
def test_revert_reasons_are_found_wherever_the_client_puts_them(data_in_return):
    node = echo_node()
    node.data_in_return = data_in_return
    node.state[TARGET] = Account(code=Refuses())
    [[result]] = one_block(simulator(node), CALL)
    assert not result.ok and result.reason == 'no thanks' and not result.out_of_gas


def test_running_out_of_gas_is_noticed():
    node = echo_node()
    node.state[TARGET] = Account(code=bytes.fromhex('fe'))    # an invalid instruction uses all of the gas
    [[result]] = one_block(simulator(node), CALL)
    assert result.out_of_gas and result.reason == ''


@pytest.mark.parametrize(('answer', 'error'), [
    (None, SimulationError),
    ({'accessList': None}, SimulationError),
    ({'accessList': ['text']}, SimulationError),
    ({'accessList': [{'address': TARGET}]}, SimulationError),
    ({'accessList': [{'address': 'text', 'storageKeys': []}]}, SimulationError),
    ({'accessList': [{'address': TARGET, 'storageKeys': ['text']}]}, SimulationError),
    ({'accessList': [], 'error': 'execution reverted'}, UnsupportedSetup),
])
def test_bad_access_lists_are_refused(answer, error):
    node = echo_node()
    sim = simulator(node)
    node.tamper = lambda method, _: answer
    with pytest.raises(error):
        sim.access_list(CALL, {})


def test_access_lists_are_tidied():
    node = echo_node()
    sim = simulator(node)
    zero = '0x' + '00' * 20    # contracts can touch the zero address
    node.tamper = lambda method, _: {'accessList': [
        {'address': TARGET.upper().replace('X', 'x'), 'storageKeys': ['0x1', '0x' + '0' * 63 + '1']},
        {'address': TARGET, 'storageKeys': ['0x02']}, {'address': zero, 'storageKeys': []}]}
    assert sim.access_list(CALL, {}) == {TARGET: {f'0x{1:064x}', f'0x{2:064x}'}, zero: set()}


# State transplant ------------------------------------------------------------------------------------------------

def recorder(node=None, max_blocks=133):
    return Experiment(simulator(node or FakeNode()), [CALL], {TARGET: {'code': RECORDER_CODE}}, max_blocks=max_blocks)


@given(blocks=st.integers(1, 133), seconds=st.integers(0, 10 ** 8))
@settings(max_examples=60, deadline=None)
def test_a_contract_sees_exactly_the_requested_clock(blocks, seconds):
    [[result]] = recorder().transplanted([CALL], [Offset(blocks, seconds)])
    assert words(result.data) == [blocks, seconds]


def test_the_node_itself_cannot_run_the_real_clock():
    """This is the reason the transplant exists. If it fails, the fake node is too forgiving."""
    node = FakeNode()
    base = finalized_block(node)
    times = [{'blockOverrides': {'time': hex(base.timestamp + 1)}, 'calls': []}] * 2
    with pytest.raises(RpcError, match='in order') as caught:
        node.call('eth_simulateV1', [{'blockStateCalls': times, 'validation': False}, {'blockHash': base.hash}])
    assert caught.value.code == -38021


@given(st.lists(st.tuples(st.integers(1, 20), st.integers(0, 500)), min_size=1, max_size=5))
@settings(max_examples=50, deadline=None)
def test_a_transplant_matches_the_node_wherever_both_can_run(steps):
    offsets, blocks, seconds = [], 0, 0
    for more_blocks, spare in steps:
        blocks, seconds = blocks + more_blocks, seconds + more_blocks + spare
        offsets.append(Offset(blocks, seconds))
    assert is_native(offsets)
    experiment = recorder()
    native = experiment.native([CALL, CALL], offsets)
    assert native == experiment.transplanted([CALL, CALL], offsets) == experiment.run([CALL, CALL], offsets)
    assert words(native[0][0].data) == [offsets[0].blocks, offsets[0].seconds]


@pytest.mark.parametrize(('offsets', 'expected'), [
    ([Offset(1, 1)], True), ([Offset(1, 60)], True), ([Offset(5, 5), Offset(6, 6)], True),
    ([Offset(1, 0)], False), ([Offset(10, 4)], False), ([Offset(0, 0)], False),
    ([Offset(1, 1), Offset(1, 2)], False), ([Offset(1, 9), Offset(3, 10)], False),
])
def test_which_moments_the_node_can_run(offsets, expected):
    assert is_native(offsets) is expected


def test_run_picks_the_right_method():
    node = FakeNode()
    experiment = recorder(node)
    assert words(experiment.run([CALL], [Offset(0, 0)])[0][0].data) == [0, 0]
    experiment.run([CALL], [Offset(2, 5)])
    assert 'eth_createAccessList' not in node.requests    # neither needed a transplant
    experiment.run([CALL], [Offset(2, 0)])
    assert node.requests.count('eth_createAccessList') == 1
    used = len(node.requests)
    experiment.run([CALL], [Offset(9, 3)])
    assert len(node.requests) == used + 1    # the captured state is used again


def test_the_most_blocks_fit_inside_the_node_limit():
    [[result]] = recorder(max_blocks=MOST_BLOCKS).transplanted([CALL], [Offset(MOST_BLOCKS, 0)])
    assert words(result.data) == [MOST_BLOCKS, 0]


def test_bad_experiments_are_refused():
    sim = simulator(FakeNode())
    for options in ({'setup': []}, {'max_blocks': 0}, {'max_blocks': MOST_BLOCKS + 1},
                    {'overrides': {TARGET: {'state': {}}}}):
        with pytest.raises(InputError):
            Experiment(**{'simulator': sim, 'setup': [CALL], **options})
    experiment = recorder(max_blocks=10)
    for offsets in ([], [Offset(0, 0)], [Offset(11, 1)], [Offset(2, 5), Offset(4, 6)]):
        with pytest.raises(InputError):
            experiment.transplanted([CALL], offsets)
    with pytest.raises(InputError):
        experiment.native([CALL], [Offset(1, 0)])


class Chain(Contract):
    """Call 1 sets a number. Call 2 writes to a slot that depends on it, and pays 5 wei to the zero address."""

    def run(self, context):
        if context.data[:4] == selector('first()'):
            context.store(slot('where'), 1234)
        elif context.data[:4] == selector('second()'):
            context.store(slot('entry', context.load(slot('where'))), 99)
            context.tx.call(context.address, as_address(0), b'', 5)
        else:
            return encode(context.load(slot('entry', 1234)), context.load(slot('untouched')))
        return b''


def test_storage_found_only_because_of_an_earlier_call_is_carried():
    node = FakeNode()
    node.state[TARGET] = Account(balance=50, code=Chain())
    setup = [Call(USER, TARGET, '0x' + selector(name).hex(), gas=300_000) for name in ('first()', 'second()')]
    start = {TARGET.upper().replace('X', 'x'): {'stateDiff': {f'0x{slot("untouched"):064x}': f'0x{7:064x}'}}}
    experiment = Experiment(simulator(node), setup, start)
    [[result]] = experiment.transplanted([CALL], [Offset(1, 0)])
    assert words(result.data) == [99, 7]
    state = experiment.captured()
    assert state[TARGET]['balance'] == hex(45) and state[as_address(0)]['balance'] == hex(5)


def test_fees_paid_during_setup_are_carried():
    call = Call(USER, TARGET, gas=200_000, gas_price=10)
    experiment = Experiment(simulator(echo_node()), [call], {USER: {'balance': hex(ONE)}})
    spent = ONE - int(experiment.captured()[USER]['balance'], 16)
    assert 210_000 < spent < 2_000_000


@pytest.mark.parametrize('offset', [Offset(0, 0), Offset(1, 1)])
def test_a_failed_setup_is_an_error(offset):
    node = FakeNode()
    node.state[TARGET] = Account(code=Refuses())
    with pytest.raises(SetupFailed) as caught:
        Experiment(simulator(node), [CALL], {}).run([CALL], [offset])
    assert caught.value.position == 1 and caught.value.reason == 'no thanks'
    assert 'no thanks' not in str(caught.value)    # contract text stays out of messages


def test_a_setup_that_cannot_be_traced_is_an_error():
    node = FakeNode()
    node.state[TARGET] = Account(code=Refuses())
    with pytest.raises(UnsupportedSetup, match='traced'):
        Experiment(simulator(node), [CALL], {}).captured()


def test_a_setup_that_works_only_when_traced_is_an_error():
    class WorksAtBase(Contract):
        def run(self, context):
            if context.tx.environment.number > 99_999_997:
                raise failure('too late')
            return b''

    node = FakeNode()
    node.state[TARGET] = Account(code=WorksAtBase())
    with pytest.raises(SetupFailed):
        Experiment(simulator(node), [CALL], {}).captured()


def test_new_contract_code_cannot_be_carried():
    class Creator(Contract):
        def run(self, context):
            context.tx.account(as_address(77)).code = b'\x00'
            context.tx.call(context.address, as_address(77), b'')
            return b''

    node = FakeNode()
    node.state[TARGET] = Account(code=Creator())
    with pytest.raises(UnsupportedSetup, match='contract code'):
        Experiment(simulator(node), [CALL], {}).captured()


@pytest.mark.parametrize('position', [0, 1])
@pytest.mark.parametrize('damage', [{'returnData': '0x'}, {'status': '0x0'}])
def test_state_that_cannot_be_read_back_is_an_error(position, damage):
    node = FakeNode()
    experiment = recorder(node)

    def tamper(method, answer):
        if method == 'eth_simulateV1':
            answer[position]['calls'][0].update(damage)
        return answer

    node.tamper = tamper
    with pytest.raises(SimulationError, match='could not be read back'):
        experiment.captured()


def test_reads_stay_inside_the_block_gas_limit():
    """Reth adds up the gas limits of all calls in a block. Asking for 10 million gas per read once broke it."""
    class Wide(Contract):
        def run(self, context):
            for item in range(12):
                context.tx.call(context.address, as_address(5_000 + item), b'')
            return b''

    node = FakeNode()
    node.state[TARGET] = Account(code=Wide())
    for item in range(12):
        node.state[as_address(5_000 + item)] = Account(code=bytes.fromhex('6001600055'))    # write to slot 0
    experiment = Experiment(simulator(node), [Call(USER, TARGET, gas=1_000_000)], {})
    assert sum('stateDiff' in values for values in experiment.captured().values()) == 12
