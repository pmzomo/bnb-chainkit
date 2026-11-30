# Changelog

All important changes are listed here. This project follows [Semantic Versioning](https://semver.org/).

## 0.1.1 (2026-12-01)

This release only changes the documentation and version number. The way tokens are measured is the same.

* Warns that rules using the Jenner upgrade's millisecond clock cannot be measured correctly. The upgrade is scheduled
  for mainnet on 8 December 2026 at 02:30 UTC. A result can look clear but still be wrong.
* Warns that CAS20 tokens have not been tested and are not detected.
* Links to our [report](https://github.com/bnb-chain/bsc/issues/3909) about how `eth_simulateV1` handles time on BNB
  Smart Chain.

## 0.1.0 (2026-11-30)

First release.

* `measure`: finds out when a token can be sold after it is bought, exact to the block or second. It tells apart rules
  that depend on blocks, time, either or both. It tests each main PancakeSwap v2 and v3 pool separately, and reports
  the longest wait.
* Checks on both sides of every limit, on the real clock, at later times, and for limits on the size of a sale. An
  exact comparison with a normal simulation includes the gas used.
* Unclear results are never a yes. They include tokens that sell in some pools but not others, and tokens that are
  blocked later, which can be a trap or a limit of simulation.
* `replay` and `--confirm`: repeat every sale test on the same block, with another endpoint or different software.
* `doctor`: checks an endpoint and shows how its simulation clock works.
* `experiment`: runs any calls, then any other calls an exact number of blocks and seconds later. This includes
  moments that `eth_simulateV1` refuses, such as the next block in the same second.
* `simulator`: proves which block, clock, chain and gas limit each response used, and refuses the rest.
