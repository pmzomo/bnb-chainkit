"""A small BNB Smart Chain node that runs in memory, for tests.

A test double that is more forgiving than the real thing hides the bugs it should catch. This one enforces what real
nodes enforce, with the same error codes: number formats, block order, timestamps that always increase, the 256 block
limit, the gas limit of a block (which Reth applies to the sum of its calls), and senders that can pay.

Injected bytecode really runs, in a tiny EVM. Other contracts are Python classes, and they keep everything that
changes in numbered storage slots. A transplant therefore only works if it really carries that storage.

Selectors and encoding are worked out here from scratch, so a mistake in the package cannot hide in its own tests.
"""
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, ClassVar

from eth_hash.auto import keccak

from bnb_chainkit.constants import (
    USD1,
    USDC,
    USDT,
    V2_FACTORY,
    V2_ROUTER,
    V3_FACTORY,
    V3_ROUTER,
    WBNB,
)
from bnb_chainkit.errors import RpcError

ONE = 10 ** 18
BLOCK_GAS_LIMIT = 80_000_000
TOKEN = '0x' + '70' * 20
SIZE = 2 ** 256

Rule = Callable[['Sale'], 'str | None']


def selector(signature: str) -> bytes:
    return keccak(signature.encode())[:4]


def encode(*values: 'int | str') -> bytes:
    return b''.join((int(value, 16) if isinstance(value, str) else value).to_bytes(32, 'big') for value in values)


def slot(*parts: object) -> int:
    return int.from_bytes(keccak(repr(parts).encode()), 'big')


def as_address(value: int) -> str:
    return f'0x{value % 2 ** 160:040x}'


class Revert(Exception):
    def __init__(self, data: bytes = b'') -> None:
        super().__init__(data)
        self.data = data


class OutOfGas(Exception):
    pass


def failure(text: str) -> Revert:
    raw = text.encode()
    return Revert(selector('Error(string)') + encode(32, len(raw)) + raw.ljust(-(-len(raw) // 32) * 32, b'\0'))


@dataclass
class Account:
    balance: int = 0
    code: Any = b''    # bytes, or a Contract
    storage: dict[int, int] = field(default_factory=dict)


State = dict[str, Account]


def copy_state(state: State) -> State:
    return {key: Account(item.balance, item.code, dict(item.storage)) for key, item in state.items()}


@dataclass(frozen=True)
class Environment:
    number: int
    time: int
    difficulty: int
    chain_id: int


class Transaction:
    """One simulated transaction: its gas, its logs, and everything it touches."""

    def __init__(self, state: State, environment: Environment, gas: int) -> None:
        self.state = state
        self.environment = environment
        self.gas = gas
        self.used = 21_000
        self.logs: list[dict[str, Any]] = []
        self.touched: dict[str, set[int]] = {}

    def use(self, gas: int) -> None:
        self.used += gas
        if self.used > self.gas:
            raise OutOfGas

    def account(self, address: str) -> Account:
        return self.state.setdefault(address, Account())

    def call(self, sender: str, to: str, data: bytes, value: int = 0) -> bytes:
        self.use(2_600)
        self.touched.setdefault(to, set())
        saved, logs = copy_state(self.state), len(self.logs)
        try:
            if value:
                if self.account(sender).balance < value:
                    raise Revert
                self.account(sender).balance -= value
                self.account(to).balance += value
            code = self.state[to].code if to in self.state else b''
            context = Context(self, to, sender, data, value)
            return code.run(context) if isinstance(code, Contract) else run_code(code, context)
        except Revert:
            self.state.clear()
            self.state.update(saved)
            del self.logs[logs:]
            raise


@dataclass
class Context:
    tx: Transaction
    address: str
    sender: str
    data: bytes
    value: int

    def load(self, key: int) -> int:
        self.tx.use(2_100)
        self.tx.touched.setdefault(self.address, set()).add(key)
        return self.tx.account(self.address).storage.get(key, 0)

    def store(self, key: int, value: int) -> None:
        self.tx.use(5_000)
        self.tx.touched.setdefault(self.address, set()).add(key)
        self.tx.account(self.address).storage[key] = value

    def argument(self, position: int) -> int:
        start = 4 + 32 * position
        return int.from_bytes(self.data[start:start + 32].ljust(32, b'\0'), 'big')

    def call(self, to: str, signature: str, *values: 'int | str', value: int = 0) -> int:
        result = self.tx.call(self.address, to, selector(signature) + encode(*values), value)
        return int.from_bytes(result[:32], 'big')

    def log(self, signature: str, *indexed: str, amount: int) -> None:
        topics = ['0x' + keccak(signature.encode()).hex(), *('0x' + encode(item).hex() for item in indexed)]
        self.tx.logs.append({'address': self.address, 'topics': topics, 'data': '0x' + encode(amount).hex()})


def run_code(code: bytes, context: Context) -> bytes:
    """A tiny EVM with only the instructions that the package injects."""
    tx, stack, memory, position = context.tx, [], bytearray(), 0

    def grow(end: int) -> None:
        memory.extend(b'\0' * max(0, end - len(memory)))

    def jump(target: int) -> int:
        assert code[target] == 0x5b, 'jumps must land on a JUMPDEST'
        return target

    while position < len(code):
        instruction = code[position]
        position += 1
        tx.use(3)
        if 0x60 <= instruction <= 0x7f:                         # PUSH
            size = instruction - 0x5f
            stack.append(int.from_bytes(code[position:position + size], 'big'))
            position += size
        elif 0x80 <= instruction <= 0x8f:                       # DUP
            stack.append(stack[-(instruction - 0x7f)])
        elif 0x90 <= instruction <= 0x9f:                       # SWAP
            other = -(instruction - 0x8e)
            stack[-1], stack[other] = stack[other], stack[-1]
        elif instruction == 0x00:                               # STOP
            return b''
        elif instruction == 0x01:                               # ADD
            stack.append((stack.pop() + stack.pop()) % SIZE)
        elif instruction == 0x03:                               # SUB
            stack.append((stack.pop() - stack.pop()) % SIZE)
        elif instruction == 0x10:                               # LT
            stack.append(int(stack.pop() < stack.pop()))
        elif instruction == 0x15:                               # ISZERO
            stack.append(int(stack.pop() == 0))
        elif instruction == 0x31:                               # BALANCE
            address = as_address(stack.pop())
            stack.append(tx.state[address].balance if address in tx.state else 0)
        elif instruction == 0x35:                               # CALLDATALOAD
            start = stack.pop()
            stack.append(int.from_bytes(context.data[start:start + 32].ljust(32, b'\0'), 'big'))
        elif instruction == 0x36:                               # CALLDATASIZE
            stack.append(len(context.data))
        elif instruction == 0x3f:                               # EXTCODEHASH
            found = tx.state.get(as_address(stack.pop()))
            if found is None or not (found.code or found.balance):
                stack.append(0)
            else:
                code_bytes = found.code if isinstance(found.code, bytes) else type(found.code).__name__.encode()
                stack.append(int.from_bytes(keccak(code_bytes), 'big'))
        elif instruction == 0x42:                               # TIMESTAMP
            stack.append(tx.environment.time)
        elif instruction == 0x43:                               # NUMBER
            stack.append(tx.environment.number)
        elif instruction == 0x44:                               # DIFFICULTY
            stack.append(tx.environment.difficulty)
        elif instruction == 0x46:                               # CHAINID
            stack.append(tx.environment.chain_id)
        elif instruction == 0x52:                               # MSTORE
            start = stack.pop()
            grow(start + 32)
            memory[start:start + 32] = stack.pop().to_bytes(32, 'big')
        elif instruction == 0x54:                               # SLOAD
            stack.append(context.load(stack.pop()))
        elif instruction == 0x55:                               # SSTORE
            key = stack.pop()
            context.store(key, stack.pop())
        elif instruction == 0x56:                               # JUMP
            position = jump(stack.pop())
        elif instruction == 0x57:                               # JUMPI
            target = stack.pop()
            position = jump(target) if stack.pop() else position
        elif instruction == 0x5a:                               # GAS
            stack.append(tx.gas - tx.used)
        elif instruction == 0x5b:                               # JUMPDEST
            pass
        elif instruction == 0xf3:                               # RETURN
            start, size = stack.pop(), stack.pop()
            grow(start + size)
            return bytes(memory[start:start + size])
        elif instruction == 0xfd:                               # REVERT
            raise Revert
        else:                                                   # an invalid instruction uses all of the gas
            raise OutOfGas
    return b''


class Contract:
    """Runs the method whose signature matches the call. Methods return one number."""

    methods: ClassVar[dict[str, str]] = {}

    def run(self, context: Context) -> bytes:
        for signature, name in self.methods.items():
            if context.data[:4] == selector(signature):
                return encode(getattr(self, name)(context))
        raise Revert


@dataclass(frozen=True)
class Sale:
    """What a token's rule can see when someone sells."""

    blocks: int      # since the seller last bought
    seconds: int
    amount: int
    held: int
    pool: str
    time: int


class Token(Contract):
    methods: ClassVar[dict[str, str]] = {
        'balanceOf(address)': 'balance_of',
        'approve(address,uint256)': 'approve',
        'transfer(address,uint256)': 'transfer',
        'transferFrom(address,address,uint256)': 'transfer_from',
        'deposit()': 'deposit',
    }

    def __init__(self, *, rule: Rule | None = None, buy_rule: Callable[[Context], 'str | None'] | None = None,
                 tax: int = 0, phantom: int = 0, sell_tax: Callable[[Sale], int] | None = None) -> None:
        self.rule = rule
        self.buy_rule = buy_rule
        self.tax = tax              # percent taken from every buy and sale
        self.phantom = phantom      # a fake balance shown for every address
        self.sell_tax = sell_tax
        self.pools: set[str] = set()

    def balance_of(self, context: Context) -> int:
        return context.load(slot('balance', as_address(context.argument(0)))) + self.phantom

    def approve(self, context: Context) -> int:
        context.store(slot('allowed', context.sender, as_address(context.argument(0))), context.argument(1))
        return 1

    def transfer(self, context: Context) -> int:
        return self.move(context, context.sender, as_address(context.argument(0)), context.argument(1))

    def transfer_from(self, context: Context) -> int:
        owner, amount = as_address(context.argument(0)), context.argument(2)
        if context.load(slot('allowed', owner, context.sender)) < amount:
            raise failure('not allowed')
        return self.move(context, owner, as_address(context.argument(1)), amount)

    def deposit(self, context: Context) -> int:
        key = slot('balance', context.sender)
        context.store(key, context.load(key) + context.value)
        return 1

    def move(self, context: Context, source: str, target: str, amount: int) -> int:
        held, environment = context.load(slot('balance', source)), context.tx.environment
        if held < amount:
            raise failure('balance too low')
        taken = amount * self.tax // 100 if self.pools & {source, target} else 0
        if source in self.pools:
            if self.buy_rule and (problem := self.buy_rule(context)):
                raise failure(problem)
            context.store(slot('block', target), environment.number)
            context.store(slot('time', target), environment.time)
        elif target in self.pools:
            sale = Sale(environment.number - context.load(slot('block', source)),
                        environment.time - context.load(slot('time', source)), amount, held, target,
                        environment.time)
            if self.rule and (problem := self.rule(sale)):
                if problem == 'burn all gas':
                    raise OutOfGas
                raise failure(problem)
            if self.sell_tax:
                taken = amount * self.sell_tax(sale) // 100
        context.store(slot('balance', source), held - amount)
        key = slot('balance', target)
        context.store(key, context.load(key) + amount - taken)
        context.log('Transfer(address,address,uint256)', source, target, amount=amount - taken)
        return 1


class Factory(Contract):
    methods: ClassVar[dict[str, str]] = {'getPair(address,address)': 'find', 'getPool(address,address,uint24)': 'find'}

    def find(self, context: Context) -> int:
        tokens = sorted(as_address(context.argument(position)) for position in (0, 1))
        fee = context.argument(2) if len(context.data) > 68 else 0
        return context.load(slot('pool', *tokens, fee))


class Pool(Contract):
    methods: ClassVar[dict[str, str]] = {'swap(address,address,address)': 'swap'}

    def __init__(self, fee: int) -> None:
        self.fee = fee    # in hundredths of a basis point

    def swap(self, context: Context) -> int:
        source, target, recipient = (as_address(context.argument(position)) for position in range(3))
        reserve_in, reserve_out = context.load(slot('reserve', source)), context.load(slot('reserve', target))
        received = context.call(source, 'balanceOf(address)', context.address) - reserve_in
        if received <= 0:
            raise failure('INSUFFICIENT_INPUT_AMOUNT')
        after_fee = received * (1_000_000 - self.fee)
        amount = after_fee * reserve_out // (reserve_in * 1_000_000 + after_fee)
        context.call(target, 'transfer(address,uint256)', recipient, amount)
        for token in (source, target):
            context.store(slot('reserve', token), context.call(token, 'balanceOf(address)', context.address))
        return amount


class Router(Contract):
    methods: ClassVar[dict[str, str]] = {
        'swapExactETHForTokensSupportingFeeOnTransferTokens(uint256,address[],address,uint256)': 'v2_buy',
        'swapExactTokensForTokensSupportingFeeOnTransferTokens(uint256,uint256,address[],address,uint256)': 'v2_sell',
        'exactInput((bytes,address,uint256,uint256,uint256))': 'v3_swap',
    }

    def v2_buy(self, context: Context) -> int:
        path, recipient, deadline = self.addresses(context, 1), as_address(context.argument(2)), context.argument(3)
        return self.trade(context, path, [0] * (len(path) - 1), recipient, deadline, context.value)

    def v2_sell(self, context: Context) -> int:
        path, recipient, deadline = self.addresses(context, 2), as_address(context.argument(3)), context.argument(4)
        return self.trade(context, path, [0] * (len(path) - 1), recipient, deadline, context.argument(0))

    def v3_swap(self, context: Context) -> int:
        start = 4 + context.argument(0)
        path_at, recipient, deadline, amount, least = (
            int.from_bytes(context.data[start + 32 * item:start + 32 * item + 32], 'big') for item in range(5))
        assert least == 0
        size = int.from_bytes(context.data[start + path_at:start + path_at + 32], 'big')
        packed = context.data[start + path_at + 32:start + path_at + 32 + size]
        assert len(packed) == size and (size - 20) % 23 == 0, 'a v3 path is badly packed'
        path = ['0x' + packed[at:at + 20].hex() for at in range(0, size, 23)]
        fees = [int.from_bytes(packed[at + 20:at + 23], 'big') for at in range(0, size - 20, 23)]
        return self.trade(context, path, fees, as_address(recipient), deadline, amount)

    @staticmethod
    def addresses(context: Context, position: int) -> list[str]:
        start = context.argument(position) // 32
        return [as_address(context.argument(start + 1 + item)) for item in range(context.argument(start))]

    def trade(self, context: Context, path: list[str], fees: list[int], recipient: str, deadline: int,
              amount: int) -> int:
        if deadline < context.tx.environment.time:
            raise failure('EXPIRED')
        factory = V3_FACTORY if any(fees) else V2_FACTORY
        pools = []
        for source, target, fee in zip(path[:-1], path[1:], fees, strict=True):
            found = (context.call(factory, 'getPool(address,address,uint24)', source, target, fee) if fee
                     else context.call(factory, 'getPair(address,address)', source, target))
            pools.append(as_address(found))
        if context.value:
            assert path[0] == WBNB and context.value == amount
            context.call(WBNB, 'deposit()', value=amount)
            context.call(WBNB, 'transfer(address,uint256)', pools[0], amount)
        else:
            try:
                context.call(path[0], 'transferFrom(address,address,uint256)', context.sender, pools[0], amount)
            except Revert as exc:    # real routers hide the token's own message too
                raise failure('STF' if any(fees) else 'TransferHelper: TRANSFER_FROM_FAILED') from exc
        result = 0
        for position, pool in enumerate(pools):
            target = pools[position + 1] if position + 1 < len(pools) else recipient
            result = context.call(pool, 'swap(address,address,address)', path[position], path[position + 1], target)
        return result


def number(value: object) -> int:
    """Real nodes refuse numbers with leading zeros."""
    assert isinstance(value, str) and re.fullmatch('0x(0|[1-9a-f][0-9a-f]*)', value), f'bad number {value!r}'
    return int(value, 16)


def hex_bytes(value: object) -> bytes:
    assert isinstance(value, str) and re.fullmatch('0x([0-9a-f]{2})*', value), f'bad data {value!r}'
    return bytes.fromhex(value[2:])


class FakeNode:
    """The RPC interface. Each option copies a way that real nodes differ or fail."""

    def __init__(self, name: str = 'node') -> None:
        self.host = f'https://{name}.test'
        self.client: Any = f'{name}/v1'
        self.chain_id = 56
        self.head = 100_000_000
        self.price = 50_000_000
        self.state: State = {}
        self.requests: list[str] = []
        self.errors: dict[str, RpcError] = {}                       # method: error to raise
        self.tamper: Callable[[str, Any], Any] = lambda _, answer: answer
        self.difficulty = 2
        self.default_step = 12
        self.allow_repeats = False                                  # allow two blocks with the same time
        self.ignore_time = False                                    # use the default clock, and say so
        self.hide_time = False                                      # use the default clock, but report ours
        self.gas_budget = 10 ** 12                                  # gas shared by every call in a request
        self.data_in_return = False                                 # where revert data goes
        self.seconds_per_100_blocks = 45

    # Chain -------------------------------------------------------------------------------------
    def block(self, height: int) -> dict[str, str]:
        return {'number': hex(height), 'timestamp': hex(1_700_000_000 + height * self.seconds_per_100_blocks // 100),
                'hash': '0x' + keccak(f'block {height}'.encode()).hex()}

    @property
    def finalized(self) -> int:
        return self.head - 3

    def call(self, method: str, params: list[Any]) -> Any:
        self.requests.append(method)
        if method in self.errors:
            raise self.errors[method]
        handler = getattr(self, method, None)
        if handler is None:
            raise RpcError(f'{method}: not found', code=-32601)
        return self.tamper(method, handler(*params))

    def eth_chainId(self) -> str:
        return hex(self.chain_id)

    def web3_clientVersion(self) -> Any:
        return self.client

    def eth_gasPrice(self) -> str:
        return hex(self.price)

    def eth_getBlockByNumber(self, height: str, full: bool) -> dict[str, str]:
        assert full is False
        return self.block(self.finalized if height == 'finalized' else number(height))

    def eth_getBlockByHash(self, block_hash: str, full: bool) -> 'dict[str, str] | None':
        assert full is False
        found = [height for height in range(self.head - 400, self.head + 1) if self.block(height)['hash'] == block_hash]
        return self.block(found[0]) if found else None

    def eth_getCode(self, address: str, reference: dict[str, str]) -> str:
        self.base(reference)
        return '0x60' if address in self.state and self.state[address].code else '0x'

    def base(self, reference: dict[str, str]) -> dict[str, str]:
        assert set(reference) == {'blockHash'}, 'blocks must be chosen by hash'
        block = self.eth_getBlockByHash(reference['blockHash'], False)
        if block is None:
            raise RpcError('historical state is not available', code=-32000)
        return block

    # Simulation --------------------------------------------------------------------------------
    @staticmethod
    def override(state: State, overrides: dict[str, dict[str, Any]]) -> None:
        for address, values in overrides.items():
            assert re.fullmatch('0x[0-9a-f]{40}', address) and set(values) <= {'balance', 'code', 'stateDiff'}
            account = state.setdefault(address, Account())
            if 'balance' in values:
                account.balance = number(values['balance'])
            if 'code' in values:
                account.code = hex_bytes(values['code'])
            for key, value in values.get('stateDiff', {}).items():
                assert len(hex_bytes(key)) == len(hex_bytes(value)) == 32
                account.storage[int(key, 16)] = int(value, 16)

    @staticmethod
    def execute(state: State, environment: Environment, call: dict[str, str], gas: int,
                ) -> tuple[bool, bytes, Transaction]:
        assert set(call) <= {'from', 'to', 'data', 'value', 'gas', 'gasPrice'}
        sender, value = call.get('from', '0x' + '00' * 20), number(call.get('value', '0x0'))
        price = number(call.get('gasPrice', '0x0'))
        if state.setdefault(sender, Account()).balance < gas * price + value:
            raise RpcError('insufficient funds for gas * price + value', code=-38014)
        tx = Transaction(state, environment, gas)
        saved = copy_state(state)
        try:
            ok, data = True, tx.call(sender, call['to'], hex_bytes(call.get('data', '0x')), value)
        except Revert as exc:
            ok, data = False, exc.data
        except OutOfGas:
            ok, data, tx.used = False, b'', gas
            state.clear()
            state.update(saved)
            tx.logs.clear()
        state.setdefault(sender, Account()).balance -= tx.used * price
        return ok, data, tx

    def eth_createAccessList(self, call: dict[str, str], reference: dict[str, str],
                             overrides: dict[str, Any]) -> dict[str, Any]:
        block, state = self.base(reference), copy_state(self.state)
        self.override(state, overrides)
        environment = Environment(number(block['number']), number(block['timestamp']), self.difficulty, self.chain_id)
        ok, _, tx = self.execute(state, environment, call, number(call['gas']))
        answer: dict[str, Any] = {'gasUsed': hex(tx.used), 'accessList': [
            {'address': address, 'storageKeys': [f'0x{key:064x}' for key in keys]}
            for address, keys in tx.touched.items() if keys or address not in (call['from'], call['to'])]}
        return answer if ok else {**answer, 'error': 'execution reverted'}

    def eth_simulateV1(self, payload: dict[str, Any], reference: dict[str, str]) -> list[dict[str, Any]]:
        assert set(payload) == {'blockStateCalls', 'validation'} and payload['validation'] is False
        base, state, budget = self.base(reference), copy_state(self.state), self.gas_budget
        height, time, parent = number(base['number']), number(base['timestamp']), base['hash']
        if len(payload['blockStateCalls']) > 256:
            raise RpcError('too many blocks', code=-38026)
        answer = []
        for entry in payload['blockStateCalls']:
            assert set(entry) <= {'blockOverrides', 'stateOverrides', 'calls'}
            chosen = entry.get('blockOverrides', {})
            assert set(chosen) <= {'number', 'time'}
            wanted = number(chosen['number']) if 'number' in chosen else height + 1
            assert wanted == height + 1, 'the package must fill every gap itself'
            step = time + self.default_step
            chosen_time = number(chosen['time']) if 'time' in chosen and not self.ignore_time else step
            if chosen_time < time or (chosen_time == time and not self.allow_repeats):
                raise RpcError(f'block timestamps must be in order: {chosen_time} <= {time}', code=-38021)
            height, time = wanted, chosen_time
            self.override(state, entry.get('stateOverrides', {}))
            if sum(number(call['gas']) for call in entry['calls']) > BLOCK_GAS_LIMIT:
                raise RpcError("Block gas limit exceeded by the block's transactions", code=-38015)
            environment = Environment(height, step if self.hide_time else time, self.difficulty, self.chain_id)
            results = []
            for call in entry['calls']:
                ok, data, tx = self.execute(state, environment, call, min(number(call['gas']), budget))
                budget -= tx.used
                results.append(self.result(ok, data, tx))
            block_hash = '0x' + keccak(f'{parent} {height} {time}'.encode()).hex()
            answer.append({'number': hex(height), 'timestamp': hex(time), 'parentHash': parent, 'hash': block_hash,
                           'calls': results})
            parent = block_hash
        return answer

    def result(self, ok: bool, data: bytes, tx: Transaction) -> dict[str, Any]:
        text = '0x' + data.hex()
        if ok:
            return {'status': '0x1', 'returnData': text, 'gasUsed': hex(tx.used), 'logs': tx.logs}
        error: dict[str, Any] = {'code': 3, 'message': 'execution reverted'}
        if self.data_in_return:
            return {'status': '0x0', 'returnData': text, 'gasUsed': hex(tx.used), 'logs': [], 'error': error}
        return {'status': '0x0', 'returnData': '0x', 'gasUsed': hex(tx.used), 'logs': [],
                'error': {**error, 'data': text}}

    # Contracts ---------------------------------------------------------------------------------
    def add_token(self, address: str = TOKEN, **options: Any) -> str:
        self.state[address] = Account(code=Token(**options))
        return address

    def add_pool(self, version: int, quote: str, token: str, quote_amount: int, token_amount: int = 10 ** 9 * ONE,
                 fee: int = 2500) -> str:
        """Create a pool for two tokens. v2 pools always charge 0.25%."""
        pool = as_address(slot('pool address', version, quote, token, fee))
        account = Account(code=Pool(fee))
        factory = self.state[V2_FACTORY if version == 2 else V3_FACTORY]
        factory.storage[slot('pool', *sorted((quote, token)), 0 if version == 2 else fee)] = int(pool, 16)
        for item, amount in ((quote, quote_amount), (token, token_amount)):
            account.storage[slot('reserve', item)] = amount
            self.state[item].storage[slot('balance', pool)] = amount
            self.state[item].code.pools.add(pool)
        self.state[pool] = account
        return pool


def make_node(name: str = 'node') -> FakeNode:
    """A node with PancakeSwap, the quote tokens, and deep pools between BNB (at $600) and stablecoins."""
    node = FakeNode(name)
    for address in (WBNB, USDT, USDC, USD1):
        node.add_token(address)
    for address in (V2_FACTORY, V3_FACTORY):
        node.state[address] = Account(code=Factory())
    for address in (V2_ROUTER, V3_ROUTER):
        node.state[address] = Account(code=Router())
    node.add_pool(2, WBNB, USDT, 1_000 * ONE, 600_000 * ONE)
    node.add_pool(3, WBNB, USDT, 2_000 * ONE, 1_200_000 * ONE, fee=500)
    node.add_pool(3, WBNB, USDT, 1 * ONE, 600 * ONE, fee=100)    # too small to be used as a hub
    return node


def make_market(name: str = 'node', **options: Any) -> FakeNode:
    """A node with one token, which trades through one v2 pool worth about $60,000 on the BNB side."""
    node = make_node(name)
    node.add_token(**options)
    node.add_pool(2, WBNB, TOKEN, 100 * ONE)
    return node
