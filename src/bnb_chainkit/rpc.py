"""JSON-RPC client for one endpoint.

There is deliberately no failover inside this client. Every step of a measurement has to see the same chain, so
mixing endpoints halfway through would be a source of wrong answers. To try another endpoint, start a new
measurement with it.

Three rules protect the caller:

* A response counts only if it is valid JSON-RPC and answers this exact request. HTTP 200 alone proves nothing.
* Only failures that may go away are retried: network errors, rate limits and server errors.
* RPC URLs often contain API keys, so errors and reports only ever show the scheme and host.
"""
import itertools
import time
from collections.abc import Callable
from typing import Any, Protocol
from urllib.parse import urlsplit

import requests

from ._version import __version__
from .abi import clean
from .errors import InputError, RpcError

_ids = itertools.count(1)
_RATE_LIMIT_CODES = {429, -32005, -32029}
_RATE_LIMIT_TEXT = ('rate limit', 'too many requests')


class Rpc(Protocol):
    """Anything that can answer JSON-RPC calls. `host` must be safe to show."""

    @property
    def host(self) -> str: ...

    def call(self, method: str, params: list[Any]) -> Any: ...


class RpcClient:
    def __init__(self, url: str, *, timeout: float = 30.0, attempts: int = 3, backoff: float = 0.5,
                 session: requests.Session | None = None, sleep: Callable[[float], None] = time.sleep) -> None:
        try:
            parts = urlsplit(url)
            hostname, port = parts.hostname, parts.port
        except ValueError:
            hostname, port = None, None
        if not hostname or parts.scheme not in ('http', 'https'):
            raise InputError('An RPC URL must start with http:// or https:// and include a host name.')
        if attempts < 1:
            raise InputError('At least one attempt is needed.')
        self._url = url
        self._host = f'{parts.scheme}://{hostname}' + (f':{port}' if port else '')
        self._timeout = timeout
        self._attempts = attempts
        self._backoff = backoff
        self._sleep = sleep
        if session is None:
            session = requests.Session()
            session.headers['User-Agent'] = f'bnb-chainkit/{__version__}'
        self._session = session

    @property
    def host(self) -> str:
        """Scheme and host only. The path, query and any login are left out because they can hold secrets."""
        return self._host

    def __repr__(self) -> str:
        return f'RpcClient({self._host!r})'

    def call(self, method: str, params: list[Any]) -> Any:
        attempt = 1
        while True:
            try:
                return self._once(method, params)
            except RpcError as exc:
                if not exc.transient or attempt >= self._attempts:
                    raise
            self._sleep(self._backoff * 2 ** (attempt - 1))
            attempt += 1

    def _once(self, method: str, params: list[Any]) -> Any:
        request_id = next(_ids)
        request = {'jsonrpc': '2.0', 'id': request_id, 'method': method, 'params': params}
        try:
            # A redirect could send the request, and any key in it, somewhere the caller did not choose.
            response = self._session.post(self._url, json=request, timeout=self._timeout, allow_redirects=False)
        except requests.RequestException as exc:
            # The text of these exceptions can include the full URL. Keep only the type, and drop the original.
            raise RpcError(f'{method}: {type(exc).__name__}', transient=True) from None
        status = response.status_code
        try:
            body = response.json()
        except ValueError:
            body = None
        if isinstance(body, dict) and body.get('error'):
            raise _answer_error(method, status, body['error'])
        if status != 200:
            raise RpcError(f'{method}: HTTP {status}', code=status, transient=status == 429 or status >= 500)
        if not isinstance(body, dict) or 'result' not in body or body.get('id') != request_id:
            raise RpcError(f'{method}: the response is not a valid answer to this request', transient=True)
        return body['result']


def _answer_error(method: str, status: int, error: Any) -> RpcError:
    details = error if isinstance(error, dict) else {'message': error}
    code = details.get('code') if isinstance(details.get('code'), int) else None
    message = clean(details.get('message', 'unknown error'))
    limited = code in _RATE_LIMIT_CODES or any(text in message.lower() for text in _RATE_LIMIT_TEXT)
    return RpcError(f'{method}: {message}', code=code, transient=limited or status == 429 or status >= 500)
