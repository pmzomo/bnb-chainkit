# bnb-chainkit specification

Version 0.1.1, 1 December 2026

This document explains what bnb-chainkit measures, how it works, when it refuses to answer, and what it cannot do.

## 1. The problem

Some tokens cannot be sold straight after they are bought. Their rules use the block number, the block time, or both:

```solidity
require(block.number > lastBuyBlock[from]);                     // a block rule
require(block.timestamp >= lastBuyTime[from] + 30 seconds);     // a time rule
```

To find these rules, a simulation has to place a purchase and a sale an exact number of blocks and seconds apart. On
BNB Smart Chain, the standard simulation method cannot do that:

| | Real chain | `eth_simulateV1` on BNB Smart Chain |
|---|---|---|
| Time between blocks | about 0.45 seconds | 12 seconds by default, and at least 1 second |
| Neighbouring blocks with the same `block.timestamp` | 219 of 399 in one sample (54.9%) | refused (error `-38021`) |
| Blocks in one request | no limit | 256 |

The sample was 400 blocks in a row, from 136600260 to 136600659. The simulation rules are in the source code of
[bnb-chain/bsc](https://github.com/bnb-chain/bsc/blob/master/internal/ethapi/simulate.go), and the public Geth and Reth
nodes we tested behave in the same way. `bnb-chainkit doctor` shows how any endpoint behaves.

This leads to two kinds of wrong answer:

* **A sale looks possible too early.** With a 30 second rule, 3 blocks on the default clock last 36 seconds, so the
  sale works. On the real chain, about 1 second has passed, so it is blocked.
* **A sale looks blocked when it is not.** If the clock moves 2 minutes but only a few blocks, a rule that needs 20
  blocks still blocks the sale. On the real chain, about 266 blocks have passed.

## 2. State transplant

A state transplant places calls any number of blocks and seconds after other calls, inside the node's block limit. It
uses two standard methods, `eth_createAccessList` and `eth_simulateV1`, with state overrides. It does not need debug
methods or an archive node.

Start from a finalized base block, number N at time t. Run the setup calls in block N + 1 at time T, where
T = t + `max_blocks` + 1. That leaves room for one second for each empty block in step 5.

```mermaid
sequenceDiagram
    participant C as bnb-chainkit
    participant N as Node
    Note over C,N: Read the state left by the setup calls
    loop for each setup call
        C->>N: 1. eth_createAccessList, on top of the state so far
        N-->>C: accounts and storage slots used
        C->>N: 2. eth_simulateV1 with two blocks
        Note over N: Block N+1, time T: the setup calls
        Note over N: Block N+2, time T+1: each contract's code is replaced by a reader
        N-->>C: 3. every slot and balance that was used
    end
    Note over C,N: Run the final calls B blocks and S seconds later
    C->>N: 4. eth_simulateV1 from the same base block, with that state as overrides
    Note over N: 5. Empty blocks N+1 to N+B, at times t+1 to t+B
    Note over N: 6. Block N+1+B, time T+S: the final calls
    N-->>C: results
```

Every request follows the node's rules. The final calls still see the state from block N + 1 at time T, but run in
block N + 1 + B at time T + S. They therefore see exactly B more blocks and S more seconds.

Details:

* Each setup call is traced on top of the state left by the calls before it. This finds storage that is only used
  because of an earlier call.
* The readers are 26 bytes of code. They return `SLOAD`, `BALANCE` or `EXTCODEHASH` for each item in a list. They exist
  only inside the simulation.
* Account code is compared before and after the setup calls. If it changes, the transplant is refused.
* Balances are carried too, including the gas that the sender paid.
* Each read asks for 100,000 gas, plus 5,000 for each item. Reth adds up the gas limits of every call in a block, so
  large fixed limits can make it refuse the request.

### Comparison with the node

When S is at least B, and B is at least 1, the node can also run the same question without a transplant. Both methods
should then give the same result. Measurements compare the status, returned data, logs and gas used for the sale, the
balance it pays into, and a direct transfer. Any difference makes the result `unknown`.

## 3. Proof of what was simulated

Public endpoints often share requests between servers that run different software, or that are at different blocks. A
valid answer with HTTP 200 does not show which block or clock was used. Every `eth_simulateV1` request made by
`Simulator` is therefore checked using its own response:

| Question | Check |
|---|---|
| Did it start from the right block? | The base block is chosen by hash. The first simulated block must name that hash as its parent, and each later block must name the one before it. |
| Did it use the right clock? | Every block must have the requested number and time. |
| Did contracts see that clock? | Every block that contains calls ends with a call to a witness contract, which returns the block number and time it sees. |
| Is it the right chain? | The witness returns the chain id. |
| Did calls get enough gas? | The witness returns the gas it was given. Some nodes share a gas limit between all calls and quietly give less. |

The witness also returns the block difficulty. Real blocks use 1 or 2. If a node shows 0, the report includes a warning,
because a contract could use that to detect a simulation.

`eth_createAccessList` has no similar proof. If it leaves something out, the transplant gives a wrong state. The
comparison with the node is there to catch this.

Each simulator uses a new random address for its witness, and each measurement uses new addresses and a new balance for
the trader. The gas price comes from the node. This package is public, so a token could look for anything that stayed
the same.

## 4. Measuring a token

```mermaid
flowchart TD
    A[Find PancakeSwap v2 and v3 pools] --> B[For each main pool, choose a new finalized block]
    B --> C[Buy at two different times]
    C -->|fails at both| X[buy_failed]
    C -->|works at only one| U[unknown]
    C --> D[Find the rule]
    D --> E[Test both sides of each limit]
    E --> F[Test just before and after it opens, on the real clock]
    F --> G[Test again 1 minute, 1 day and 30 days later]
    G --> H[Compare a transplant with the node]
    H -->|anything does not match| U
    H --> I[Optional: repeat every sale on a second endpoint]
    I -->|different| U
    I --> J[Combine the results of all pools]
```

### 4.1 Pools

* Pools on PancakeSwap v2, and on v3 at fees of 0.01%, 0.05%, 0.25% and 1%.
* Pools that pair the token with WBNB, USDT, USDC or USD1. A stablecoin pool is only used if a pool of the same version
  with at least $10,000 of WBNB can turn BNB into that stablecoin.
* A pool's size is the value of the other token that it holds. It is only used to choose which pools to test. For v3, a
  pool's balance says little about how much it can trade, so results always come from a simulated trade.
* By default, up to 3 pools of at least $1,000 are tested, starting with the largest. A pool smaller than one tenth of
  the largest is only tested if every larger pool blocked the sale or the purchase.

**Rules can depend on the pool.** On 30 November 2026, the token
`0x565d40e2ef60f0b4e5bd0136bb2c58ace83fdaa5` had no waiting rule in its larger pool, and a 30 second rule in its other
main pool. Its source code treats one pool differently. Testing only the largest pool would miss this rule.

### 4.2 Each sale

A new address buys the token with 0.01 BNB, approves the router and sells 99% of what it bought. Another new address
receives the WBNB, so its balance is the amount paid. These sizes can be changed. All results are for the tested size.

Routers usually replace a token's own error message with their own. So, after a blocked sale, the same tokens are also
sent directly to the pool. If that fails too, its message is saved as `token_message`. It never changes the verdict.

A trade that uses at least 95% of its gas and fails may have run out of gas, so the result is `unknown`. This is also
true if a sale works but pays nothing, or if a new address already owns some of the token.

### 4.3 Finding the rule

Let `sells(B, S)` mean that a sale works B blocks and S seconds after the purchase. `M` is the `max_blocks` setting. Its
default is 133 blocks, or about one minute, and it must be from 6 to 250.

| Test | Result | Next step |
|---|---|---|
| `sells(0, 0)` and `sells(1, 0)` | both work | no waiting rule |
| | only the second works | it can be sold from the next block |
| `sells(M, 0)` | works | blocks are enough. Find the smallest number, then check whether time could open the sale sooner |
| `sells(1, S)` for longer waits | works | time is enough. Find the shortest wait |
| `sells(M, S)` for longer waits | works | both are needed. Find both limits |
| | all blocked | `still_blocked`, after also trying to sell 10% |

The longer waits are 1 minute, 1 hour, 1 day, 30 days, 1 year and 5 years. One request tries all six, each in its own
block. M must be at least 6, so these blocks cannot open a block rule while time is being tested. After one of them works, each request tries
up to 24 times in different blocks. This is safe because a blocked sale changes nothing except the sender's gas
payment, and only the first sale that works is used. Finding a two year rule to the exact second takes only a few
requests. This matters because public nodes often remove a block's state after about a minute.

A limit on the size of a sale can look like a full block. If the normal sale is blocked but selling 10% works, the
result is `unknown`, with a suggestion to use a smaller amount.

### 4.4 Checks

1. **Both sides of each limit.** Every corner of the rule is tested alone. For a 30 second rule, 29 seconds must be
   blocked and 30 seconds must work.
2. **The real clock.** Block times are whole seconds. For example, 20 blocks at 0.45 seconds last 9 seconds, and 21
   blocks last 9.45 seconds, which can show as 9 or 10. The last moment that should be blocked uses the longer time.
   The first sale that should work uses the shorter time. Both must match. The block time is the average over the last
   20,000 blocks. If the wait is longer than M blocks, this check is not possible, and the report says so.
3. **Later times.** If the token can be sold, it is tested again M blocks later, 1 day later and 30 days later. If it is
   then blocked, the result is `blocked_later`.
4. **Comparison with the node** (section 2). If the token can be sold, this includes at least one sale that works.
5. **A second endpoint** (optional). It repeats the purchase and every sale from the same block. The amounts must all
   match exactly. If it cannot answer, the report includes a warning. If it gives a different result, the verdict is
   `unknown`.

### 4.5 Combining pools

| Pool results | Token result |
|---|---|
| Any pool is `unknown` | `unknown` |
| Otherwise, any pool is `blocked_later` | `blocked_later` |
| Some pools can sell, and others are `still_blocked` | `mixed` |
| Some pools can sell, and any others are `buy_failed` | the longest wait and the highest cost, with warnings |
| No pool can sell | `still_blocked` if any pool gave that result. Otherwise `buy_failed` |

## 5. Verdicts

| Verdict | Meaning | `can_sell()` |
|---|---|---|
| `no_wait` | It can be sold in the same block | depends on your limits |
| `next_block` | It can be sold from the next block | depends on your limits |
| `wait_blocks`, `wait_seconds` | It can be sold after the given blocks or seconds | depends on your limits |
| `wait_either`, `wait_both` | It needs either limit, or both | depends on your limits |
| `still_blocked` | It was blocked at every moment tested | `False` |
| `buy_failed` | The test purchase failed | `False` |
| `blocked_later` | It could be sold, but was blocked later | `None` |
| `mixed` | It can be sold through some pools but not others | `None` |
| `unknown` | There is no clear answer | `None` |

`None` means unclear, and should never be treated as a yes. `can_sell(within=..., max_cost=...)` returns `True` only if
the longest wait and the highest cost are within the caller's limits. A token with a two year rule can be sold
eventually, but not within a limit of one hour.

## 6. Reports

A report is JSON, with the schema name `bnb-chainkit/report/1`. For each pool, it includes the verdict, the route, the
base block, the trade, every sale test and the moments that were compared. If a second endpoint confirmed the result,
the report includes that too. Amounts are saved as text, because some programs round large numbers.

`replay` repeats each recorded purchase and sale from the same block. First, it checks that the block hash, number and
time match the chain. The node must still have the state from that block. Public nodes often keep it for about a
minute, so older reports need an archive node.

A report may come from someone else, so every value used by `replay` is checked first. `replay` only runs simulations.

## 7. Safety

* **No keys or sending.** The package cannot sign or send transactions.
* **Text from tokens is untrusted.** Revert messages are chosen by the token's author. They could contain terminal
  control codes, or instructions aimed at an AI agent. They are limited to 120 printable ASCII characters on one line,
  and appear only in `token_message` (`untrusted_token_message` in JSON). Cleaning does not make the message true or
  safe to follow. Error messages from the endpoint are cleaned too, and can appear in `detail` and `warnings`.
* **RPC URLs can contain API keys.** Output, reports and errors show only the scheme and host. Redirects are not
  followed.
* **The endpoint can still lie.** The checks in section 3 find mistakes, but a malicious endpoint could invent a full
  set of matching answers. Use an endpoint you trust, and confirm important results with another provider that runs
  different software.

## 8. Limits

* **Rules that use milliseconds are not supported.** The Jenner upgrade is scheduled for mainnet on 8 December 2026 at
  02:30 UTC. It adds a precompile at `0x70` that returns the block time in milliseconds
  ([BEP-706](https://github.com/bnb-chain/BEPs/blob/master/BEPs/BEP-706.md)). This package sets only whole seconds. It
  does not set the millisecond part, which BNB Smart Chain reads from `prevRandao`. On a real chain, a difference of S
  seconds in `block.timestamp` can be almost one second more or less in milliseconds. The wait reported for a rule
  that uses milliseconds can therefore be wrong, even when the verdict looks clear. The witness does not read `0x70`.
  The comparison with the node, the second endpoint and `replay` use the same whole seconds, so none of these checks
  can catch this. Rules that use only `block.number` or `block.timestamp` do not depend on this clock.
* **CAS20 tokens have not been tested.** Jenner also adds the code for CAS20 tokens
  ([BEP-702](https://github.com/bnb-chain/BEPs/blob/master/BEPs/BEP-702.md)). Creating them also needs a separate
  governance step. These tokens run inside the node, not as contract code. The readers in section 2 work by replacing
  a contract's code, so they may not run at a CAS20 address. The package does not detect these tokens. Their addresses
  start with `0xCA52` and then 16 zeros. Do not rely on a result for one, even if it looks clear.
* **A simulation moves the clock, not the rest of the world.** Price feeds and other outside data stay the same. If a
  token needs fresh data, it can look blocked later, just like a trap that starts later. Because the tool cannot tell
  them apart, `blocked_later` counts as unclear. For the same reason, a waiting rule combined with a check for fresh
  data can look like `still_blocked`.
* **Results can change.** Owners may be able to change rules, taxes and permissions at any time. A result is only for
  the tested block, size, address and pools. It is not a security audit or financial advice.
* **Only new addresses are tested.** Rules for particular addresses, such as blocklists, may not appear.
* **The purchase and sale use the same pool.** Buying in one pool and selling in another is not tested. Other
  exchanges, such as PancakeSwap Infinity and Uniswap, are not supported. Neither are tokens that have not been listed
  on PancakeSwap yet.
* **At most 255 blocks** can pass after the setup block. With the longest supported setting for a measurement, 250
  blocks, that is about 112 seconds. Longer tests can move time, but not by the matching number of blocks. A rule that
  needs more blocks looks like `still_blocked`.
* **The search expects a sale to stay open after it opens.** Section 4.4 tests a few later moments, not all of them.
* **A measurement takes place slightly in the future.** Purchases are simulated M + 1 seconds after the base block, or
  134 seconds by default. Buying is also tested 1 second after the base block. If only one of these works, the result is
  `unknown`.
* **Transplants have limits.** Tracing uses the base block's clock, so storage used only at another time can be missed.
  The comparison with the node is there to catch this, but it covers one or two moments, not all of them. Setup calls
  that create or change code are refused. Account nonces are not carried.
* **A contract may still detect the simulation.** For example, it could look at the validator address, block hashes, or
  the difficulty shown by some nodes.

## 9. Related work

* [Issue 935](https://github.com/ethereum/execution-apis/issues/935) in the Ethereum execution APIs compares how
  clients handle repeated timestamps and the default time step in `eth_simulateV1`.
* [Issue 3909](https://github.com/bnb-chain/bsc/issues/3909) in `bnb-chain/bsc` is our report about how
  `eth_simulateV1` handles time on BNB Smart Chain. It includes a script that repeats the tests.
* [Base](https://github.com/base/base/pull/5043) changed its own client to simulate several blocks in one second.
* [Transaction Simulation Evasion](https://github.com/maxamin/transaction-simulation-evasion) is a guide to contracts
  that behave differently when simulated. It recommends running simulations in several contexts.
* ["Why Trick Me"](https://arxiv.org/abs/2309.13501) studies honeypot tokens on decentralized exchanges, including
  traps that start later.
* Local forks made with tools such as Foundry and Hardhat can also set the block number and time. They need more setup
  than a public RPC endpoint, and the developer has to know which clock to use.
