import traceback

import pytest
import requests

from bnb_chainkit import __version__
from bnb_chainkit.errors import InputError, RpcError
from bnb_chainkit.rpc import RpcClient

SECRET = 'my-secret-key'
URL = f'https://user:{SECRET}@node.test:8443/v1/{SECRET}?key={SECRET}'


class Response:
    def __init__(self, body=None, status=200, text=None):
        self.status_code = status
        self.body = body
        self.text = text

    def json(self):
        if self.text is not None:
            raise requests.exceptions.JSONDecodeError('not JSON', self.text, 0)
        return self.body


class Session:
    """Returns each item in turn. An exception is raised, and a function gets the request."""

    def __init__(self, *items):
        self.items = list(items)
        self.requests = []
        self.headers = {'User-Agent': 'my app'}

    def post(self, url, **options):
        self.requests.append((url, options))
        item = self.items.pop(0)
        if isinstance(item, Exception):
            raise item
        return item(options['json']) if callable(item) else item


def answer(result):
    return lambda request: Response({'jsonrpc': '2.0', 'id': request['id'], 'result': result})


def problem(error, status=200):
    return lambda request: Response({'jsonrpc': '2.0', 'id': request['id'], 'error': error}, status)


def client(*items, **options):
    session, waits = Session(*items), []
    return RpcClient(URL, session=session, sleep=waits.append, **options), session, waits


def test_a_call_sends_one_request_and_returns_the_result():
    rpc, session, waits = client(answer('0x38'))
    assert rpc.call('eth_chainId', ['x']) == '0x38'
    [(url, options)] = session.requests
    assert url == URL and options['json']['method'] == 'eth_chainId' and options['json']['params'] == ['x']
    assert options['allow_redirects'] is False and options['timeout'] == 30.0
    assert waits == []


def test_null_is_a_valid_result():
    assert client(answer(None))[0].call('m', []) is None


def test_temporary_failures_are_tried_again_with_longer_waits():
    rpc, session, waits = client(requests.ConnectionError('down'), Response(status=503), answer(1))
    assert rpc.call('m', []) == 1
    assert len(session.requests) == 3 and waits == [0.5, 1.0]


@pytest.mark.parametrize('item', [
    requests.Timeout('slow'),
    Response(status=429),
    Response(status=500),
    Response(text='<html>'),
    Response(['not', 'a', 'dict']),
    Response({'jsonrpc': '2.0', 'id': -1, 'result': 'for another request'}),
    lambda request: Response({'jsonrpc': '2.0', 'id': request['id']}),
    problem({'code': -32005, 'message': 'slow down'}),
    problem({'code': -32029, 'message': 'x'}),
    problem({'code': 15, 'message': 'You reached the Rate Limit'}),
    problem({'message': 'Too Many Requests'}),
    problem({'code': 1, 'message': 'busy'}, status=429),
    problem('a text error', status=502),
])
def test_temporary_failures_stop_after_the_last_attempt(item):
    rpc, session, waits = client(item, item, attempts=2)
    with pytest.raises(RpcError) as caught:
        rpc.call('m', [])
    assert caught.value.transient and len(session.requests) == 2 and waits == [0.5]


@pytest.mark.parametrize(('item', 'code', 'text'), [
    (problem({'code': -38021, 'message': 'block timestamps must be in order'}), -38021, 'timestamps must be in order'),
    (problem({'code': 'text', 'message': 'odd'}), None, 'odd'),
    (problem('a text error'), None, 'a text error'),
    (problem({'code': 3}), 3, 'unknown error'),
    (problem({'code': 3, 'message': '\x1b[31mred'}), 3, 'm: [31mred'),
    (Response(status=401), 401, 'HTTP 401'),
    (Response(status=302), 302, 'HTTP 302'),    # redirects are never followed
])
def test_other_failures_are_final(item, code, text):
    rpc, session, waits = client(item)
    with pytest.raises(RpcError, match=text.replace('[', r'\[')) as caught:
        rpc.call('m', [])
    assert caught.value.code == code and not caught.value.transient
    assert len(session.requests) == 1 and waits == []


def test_secrets_in_the_url_are_never_shown():
    rpc, _, _ = client(requests.ConnectionError(f'failed to reach {URL}'), attempts=1)
    assert rpc.host == 'https://node.test:8443'
    assert SECRET not in repr(rpc)
    try:
        rpc.call('m', [])
    except RpcError as exc:
        assert str(exc) == 'm: ConnectionError'
        assert SECRET not in ''.join(traceback.format_exception(exc))
    else:
        pytest.fail('the call should have failed')


def test_only_our_own_session_is_changed():
    _, session, _ = client()
    assert session.headers['User-Agent'] == 'my app'
    assert RpcClient('http://node.test')._session.headers['User-Agent'] == f'bnb-chainkit/{__version__}'
    assert RpcClient('http://node.test').host == 'http://node.test'


@pytest.mark.parametrize('url', ['', 'node.test', 'ftp://node.test', 'https://', 'file:///etc/passwd',
                                 'https://node.test:notaport', 'https://[broken'])
def test_bad_urls_are_refused(url):
    with pytest.raises(InputError):
        RpcClient(url)


def test_at_least_one_attempt_is_needed():
    with pytest.raises(InputError):
        RpcClient('https://node.test', attempts=0)
