"""The examples and the README code, run against the fake node."""
import importlib.util
import re
from pathlib import Path

import pytest

import bnb_chainkit
from bnb_chainkit.errors import RpcError

from .fake_chain import TOKEN, FakeNode, make_market

ROOT = Path(__file__).resolve().parent.parent


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'examples' / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_own_contract():
    results = load('own_contract').try_moments(FakeNode())
    assert [(at.blocks, at.seconds, works) for at, works in results.items()] == [
        (0, 0, False), (1, 0, False), (1, 1, False), (10, 4, False), (12, 5, True)]


def test_check_before_buying():
    may_buy = load('check_before_buying').may_buy
    rule = {'rule': lambda sale: None if sale.seconds >= 30 else 'wait'}
    slow = {'rule': lambda sale: None if sale.seconds >= 90 else 'wait'}
    assert may_buy(TOKEN, make_market(**rule), make_market(**rule)) is True
    assert may_buy(TOKEN, make_market(**slow), make_market(**slow)) is False
    assert may_buy(TOKEN, make_market(tax=10), make_market(tax=10)) is False
    assert may_buy(TOKEN, make_market(**rule), make_market(**slow)) is False    # the nodes disagree
    down = make_market()
    down.errors['eth_chainId'] = RpcError('down')
    assert may_buy(TOKEN, make_market(), down) is False                         # nothing was confirmed
    assert may_buy(TOKEN, down, make_market()) is False


def test_the_readme_code_works(monkeypatch, capsys):
    blocks = re.findall(r'```python\n(.*?)```', (ROOT / 'README.md').read_text(encoding='utf-8'), re.S)
    assert len(blocks) == 2
    token = '0x705148db41227c869e3d05a8745b299aafa1f799'

    def node(url):
        market = make_market(rule=lambda sale: None if sale.seconds >= 30 else 'wait')
        market.state[token] = market.state[TOKEN]
        return market

    monkeypatch.setattr(bnb_chainkit, 'RpcClient', node)
    monkeypatch.setattr(bnb_chainkit, 'measure',
                        lambda token, rpc, confirm, real=bnb_chainkit.measure: real(TOKEN, rpc, confirm=confirm))
    exec(blocks[0], {})
    assert capsys.readouterr().out.splitlines() == [
        'wait_seconds', 'It can be sold 30 seconds after buying.', 'It passed these checks']
    exec(blocks[1], {})
    shown = re.search(r'```text\n(.*?)```', (ROOT / 'README.md').read_text(encoding='utf-8'), re.S).group(1)
    assert capsys.readouterr().out == shown


@pytest.mark.parametrize('name', ['README.md', 'CHANGELOG.md', 'CONTRIBUTING.md', 'SECURITY.md',
                                  'docs/SPECIFICATION.md'])
def test_documents_have_no_em_dashes(name):
    assert '—' not in (ROOT / name).read_text(encoding='utf-8')
