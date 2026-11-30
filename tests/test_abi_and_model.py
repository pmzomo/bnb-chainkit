import pytest
from hypothesis import given
from hypothesis import strategies as st

from bnb_chainkit import abi
from bnb_chainkit.errors import InputError, SimulationError
from bnb_chainkit.model import Call, CallResult, Offset

from .fake_chain import encode, failure, selector

GOOD = '0x' + 'aB' * 20
ZERO = '0x' + '00' * 20


def test_addresses():
    assert abi.address(GOOD) == '0x' + 'ab' * 20
    assert abi.is_address(ZERO)


@pytest.mark.parametrize('bad', [ZERO, '', '0x', 'ab' * 20, '0x' + 'ab' * 19, '0x' + 'ab' * 21, '0x' + 'zz' * 20,
                                 GOOD + '\n', ' ' + GOOD, '0x' + '١' * 40, None, 5, b'0x'])
def test_bad_addresses_are_refused(bad):
    with pytest.raises(InputError):
        abi.address(bad)


def test_words():
    assert abi.word(1) == '0' * 63 + '1'
    assert abi.word(abi.MAX_UINT256) == 'f' * 64
    assert abi.word(GOOD) == '0' * 24 + 'ab' * 20
    assert abi.word(ZERO) == '0' * 64    # contracts can touch the zero address
    assert abi.call_data('0x12345678', 1, GOOD) == '0x12345678' + abi.word(1) + abi.word(GOOD)
    assert abi.words('0x' + abi.word(7) + abi.word(9)) == [7, 9]
    assert abi.words('0x') == []


@pytest.mark.parametrize('bad', [-1, 2 ** 256, '0x12', 'hello'])
def test_bad_words_are_refused(bad):
    with pytest.raises(InputError):
        abi.word(bad)


@pytest.mark.parametrize('bad', [None, 5, '', '0x', '5', '0xzz', '0x' + '1' * 65, '0x1\n', ' 0x1', '-0x1'])
def test_bad_numbers_are_refused(bad):
    with pytest.raises(SimulationError):
        abi.quantity(bad)


@pytest.mark.parametrize('bad', [None, 5, '', 'ab', '0x1', '0xzz', '0x12\n', '0x 1'])
def test_bad_data_is_refused(bad):
    with pytest.raises(SimulationError):
        abi.hex_data(bad)


def test_numbers_and_data():
    assert abi.quantity('0x1A') == 26
    assert abi.hex_data('0xAB') == '0xab'
    with pytest.raises(SimulationError, match='32 byte'):
        abi.words('0x1234')


def test_text_is_made_safe_to_show():
    assert abi.clean('plain text') == 'plain text'
    assert abi.clean('\x1b[31mred\x1b[0m\r\n\x00tab\there') == '[31mred [0m tab here'
    assert abi.clean('‮evil \U0001f600') == 'evil'
    assert abi.clean(None) == 'None'
    assert abi.clean('x' * 500) == 'x' * 117 + '...'
    assert abi.clean('x' * 120) == 'x' * 120


@given(st.text())
def test_cleaned_text_is_always_one_short_printable_line(text):
    cleaned = abi.clean(text)
    assert len(cleaned) <= 120 and all(' ' <= char <= '~' for char in cleaned)


def test_revert_reasons():
    assert abi.revert_reason('0x' + failure('Sender must wait').data.hex()) == 'Sender must wait'
    assert abi.revert_reason('0x' + failure('\x1b[2Jhidden').data.hex()) == '[2Jhidden'
    panic = selector('Panic(uint256)')
    assert abi.revert_reason('0x' + (panic + encode(17)).hex()) == 'Panic(0x11)'
    assert abi.revert_reason('0x' + panic.hex()) == 'custom error 0x4e487b71'    # cut short
    assert abi.revert_reason('0x11c8d0e0') == 'custom error 0x11c8d0e0'
    assert abi.revert_reason('0x') == ''
    assert abi.revert_reason('0x08c379a0') == ''
    huge = selector('Error(string)') + encode(32, 2 ** 255) + b'cut short'
    assert abi.revert_reason('0x' + huge.hex()) == 'cut short'


@given(st.sampled_from([b'', selector('Error(string)'), selector('Panic(uint256)')]), st.binary(max_size=300))
def test_revert_reasons_never_fail(start, rest):
    text = abi.revert_reason('0x' + (start + rest).hex())
    assert len(text) <= 120 and all(' ' <= char <= '~' for char in text)


def test_offsets():
    assert Offset(1, 0) == Offset(blocks=1, seconds=0)
    for blocks, seconds in ((-1, 0), (1, -1), (0, 5)):
        with pytest.raises(InputError):
            Offset(blocks, seconds)


def test_calls():
    call = Call(GOOD, GOOD, '0xAB', value=1, gas=21_000, gas_price=2)
    assert call.rpc() == {'from': GOOD.lower(), 'to': GOOD.lower(), 'data': '0xab', 'value': '0x1', 'gas': '0x5208',
                          'gasPrice': '0x2'}
    for changes in ({'sender': ZERO}, {'to': 'x'}, {'data': 'hello'}, {'value': -1}, {'value': 2 ** 256},
                    {'gas_price': -1}, {'gas': 20_999}):
        with pytest.raises(InputError):
            Call(**{'sender': GOOD, 'to': GOOD, **changes})


def test_a_successful_call_has_no_reason():
    assert CallResult(True, '0x11c8d0e0', 0, (), False).reason == ''
    assert CallResult(False, '0x11c8d0e0', 0, (), False).reason == 'custom error 0x11c8d0e0'
